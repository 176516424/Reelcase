"""GLB cert renew 受控替身模块（只读参照 08_GLB_Local_Replay/replay_core.py 54-266 移植）。

零第三方依赖：MiniYaml stub 代替 PyYAML；不 import Flask / GCP / google.auth。
每个工厂返回 (namespace_dict, calls_list)：dict 由框架展开注入目标 namespace，
calls_list 在运行时由 _run_script_group 追加记录，框架执行后并入 deps_calls。
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
from types import SimpleNamespace

_LOG = logging.getLogger("glb.renew.replay")


class MiniYAMLError(Exception):
    """最小 YAML stub 的异常类型，供 main.py 的 except yaml.YAMLError 使用。"""


class MiniYaml:
    """仅解析本回放场景 cert table 所需的最小 YAML stub（无 PyYAML 依赖）。"""

    YAMLError = MiniYAMLError

    @staticmethod
    def _scalar(token):
        token = token.strip()
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
            if token[0] == '"':
                try:
                    return json.loads(token)
                except Exception:
                    return token[1:-1]
            return token[1:-1]
        low = token.lower()
        if low in ("true", "yes"):
            return True
        if low in ("false", "no"):
            return False
        if low in ("null", "~", ""):
            return None
        if re.fullmatch(r"-?\d+", token):
            return int(token)
        if re.fullmatch(r"-?\d+\.\d+", token):
            return float(token)
        return token

    @classmethod
    def safe_load(cls, stream):
        text = stream.read() if hasattr(stream, "read") else stream
        text = (text or "").strip()
        if not text or text in ("---", "null", "~"):
            return None
        if text == "{}":
            return {}
        try:
            return json.loads(text)
        except Exception:
            pass
        root = {}
        stack = [(-1, root)]
        for raw in text.splitlines():
            line = raw.rstrip()
            if not line.strip() or line.strip().startswith("#") or line.strip() == "---":
                continue
            indent = len(line) - len(line.lstrip(" "))
            content = line.strip()
            while len(stack) > 1 and indent <= stack[-1][0]:
                stack.pop()
            parent = stack[-1][1]
            if ":" not in content:
                continue
            key_token, _, value_token = content.partition(":")
            key = cls._scalar(key_token)
            value_token = value_token.strip()
            if value_token == "":
                child = {}
                parent[key] = child
                stack.append((indent, child))
            else:
                parent[key] = cls._scalar(value_token)
        return root


def dump_cert_table(table):
    """把场景 cert_table 序列化为 MiniYaml.safe_load 可解析的缩进式 YAML。"""
    if not table:
        return "{}\n"
    lines = []
    for proxy, value in table.items():
        if isinstance(value, dict):
            lines.append(f"{json.dumps(str(proxy))}:")
            for cn, info in value.items():
                lines.append(f"  {json.dumps(str(cn))}:")
                if isinstance(info, dict):
                    for key, item in info.items():
                        lines.append(
                            f"    {json.dumps(str(key))}: "
                            f"{json.dumps(item, ensure_ascii=False)}"
                        )
                else:
                    lines.append(f"    {json.dumps(str(info), ensure_ascii=False)}")
        else:
            lines.append(f"{json.dumps(str(proxy))}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


class ReplayGcpLogger:
    """记录结构化日志到 logging 根处理器（由框架采集进日志时间线）。"""

    def __init__(self, default_label=None):
        self.default_label = dict(default_label or {})

    def log_structured(self, payload, level="info", **labels):
        if isinstance(payload, dict):
            message = str(payload.get("message", ""))
            extra = {k: v for k, v in payload.items() if k != "message"}
        else:
            message = str(payload)
            extra = {}
        merged = dict(self.default_label)
        merged.update(labels)
        line = " ".join(
            part for part in (
                message,
                json.dumps(extra, ensure_ascii=False) if extra else "",
                json.dumps(merged, ensure_ascii=False) if merged else "",
            ) if part
        )
        emit = getattr(_LOG, level, None) if level in ("debug", "info", "warning", "error", "critical") else None
        (emit or _LOG.info)(line)


def _build(args, default_result):
    """构造一个场景所需的全部替身对象与共享调用记录。"""
    args = dict(args or {})
    script_results = dict(args.get("script_results") or {})
    if not script_results:
        script_results = {"api.example.com": default_result}
    cert_table = args.get("cert_table") or {}
    calls_list = []
    script_state = {"last_result": None}

    class BucketHelperMock:
        class BucketFileError(Exception):
            pass

        def __init__(self, gs_uri, logger=None):
            self.gs_uri = gs_uri
            self.logger = logger

        def download_blob(self, destination_file_name):
            with open(destination_file_name, "w", encoding="utf-8") as handle:
                handle.write(dump_cert_table(cert_table))
            return True

    def _run_script_group(cmd, timeout, env=None):
        env = dict(env or {})
        domain = env.get("DOMAIN", "")
        proxy = env.get("TARGET_HTTPS_PROXY_NAME", "")
        result = script_results.get(domain, default_result)
        script_state["last_result"] = result
        # 只记录与 renew 相关的 env 子集，避免把完整 os.environ 写进报告。
        # 每项 dict 由框架转换成 DepCall，供 deps_calls 展示与 deps_called 断言。
        calls_list.append({
            "name": "_run_script_group",
            "args": [cmd, timeout, {
                "DOMAIN": domain,
                "TARGET_HTTPS_PROXY_NAME": proxy,
                "CERT_FILE": env.get("CERT_FILE", ""),
                "KEY_FILE": env.get("KEY_FILE", ""),
                "ALLOW_SAN_REMOVAL": env.get("ALLOW_SAN_REMOVAL", ""),
            }],
            "kwargs": {},
        })
        stdout = (
            f"renew_sslcert.sh: cert={env.get('CERT_FILE', '')} "
            f"key={env.get('KEY_FILE', '')}\n"
        )
        stderr = ""
        if result == "failed":
            stdout += "ERROR=replace failed\n"
            stderr = "renew_sslcert.sh exit 1\n"
            raise subprocess.CalledProcessError(1, cmd, output=stdout, stderr=stderr)
        if result == "timeout":
            raise subprocess.TimeoutExpired(
                cmd, timeout, output=stdout, stderr="renew_sslcert.sh timed out\n"
            )
        stdout += f"RESULT={result}\n"
        return subprocess.CompletedProcess(cmd, 0, stdout, stderr)

    gcplog = ReplayGcpLogger()

    class AppStub:
        """不注册真实 Flask 路由；把 (body, status) 响应归一为 body 便于断言。"""

        @staticmethod
        def route(*args, **kwargs):
            def register(handler):
                def wrapped(*a, **kw):
                    response = handler(*a, **kw)
                    if isinstance(response, tuple) and len(response) == 2:
                        body, status = response
                        if isinstance(body, dict):
                            body = dict(body)
                            body["http_status"] = status
                        return body
                    return response

                wrapped.__name__ = handler.__name__
                return wrapped

            return register

    def _log_script_output(script_name, route, result=None, timed_out=False, context="", secret_paths=()):
        """移植 replay_core 的脚本输出记录：结构化日志 + 一行 stdout 便于报告展示。"""
        stdout = getattr(result, "stdout", "") or ""
        stderr = getattr(result, "stderr", "") or ""
        payload = {
            "message": f"{script_name} succeeded for {context}" if not timed_out
            else f"{script_name} timed out for {context}",
            "returncode": getattr(result, "returncode", None),
        }
        if stdout:
            payload["stdout"] = stdout
        if stderr:
            payload["stderr"] = stderr
        gcplog.log_structured(
            payload,
            level="info" if not timed_out else "error",
            lang="shell", script=script_name, route=route, node="run_script",
        )
        if stdout.strip():
            print(stdout.strip())

    def _jsonify(value):
        """恒等序列化，并把最近一次脚本结果作为诊断键写回 body，便于断言主链结果。"""
        if not isinstance(value, dict):
            return value
        merged = dict(value)
        marker = script_state.get("last_result")
        if marker:
            merged[marker] = True
        return merged

    namespace = {
        "gcplog": gcplog,
        "gcp_logger_util": SimpleNamespace(GcpLogger=ReplayGcpLogger),
        "yaml": MiniYaml(),
        "jsonify": _jsonify,
        # 装饰器已就位：app.route 替身归一响应体，_serialize_renewal 为恒等装饰器。
        "app": AppStub(),
        "_serialize_renewal": lambda fn: fn,
        "BucketHelper": BucketHelperMock,
        "_run_script_group": _run_script_group,
        "_log_script_output": _log_script_output,
        "_renew_lock": threading.Lock(),
        "_renew_cleanup_failed": threading.Event(),
        "_GS_URI_RE": re.compile(r"gs://[^\s]+"),
    }
    os.environ.setdefault("CERT_FILES_TABLE", "gs://fixture-bucket/cert_table.yaml")
    return namespace, calls_list


def make_happy(args):
    """happy：renew_sslcert.sh 返回 RESULT=updated。"""
    return _build(args, "updated")


def make_skip(args):
    """skip_stale：renew_sslcert.sh 返回 RESULT=skipped_stale。"""
    return _build(args, "skipped_stale")
