"""GLB cert renew 的 HTTP 一等字段版受控替身模块。

与 glbrenew_vcr_fakes.py（兼容路径）的区别：
  * `_run_script_group` 直接用 urllib 发 POST /replace，**不知道 cassette 的存在**；
    回放/录制由场景 JSON 的 http 字段在 harness 层统一决定——改 JSON 即切换，
    不用改 fakes，也不存在写死的 mode="replay"。
  * 其余对象替身（MiniYaml / BucketHelper / app / 装饰器 / 锁等）保持一致。

工厂返回 (namespace_dict, calls_list)，由框架展开注入目标函数 namespace。
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace

_LOG = logging.getLogger("glb.renew.http_first")


class MiniYAMLError(Exception):
    pass


class MiniYaml:
    YAMLError = MiniYAMLError

    @staticmethod
    def _scalar(token):
        token = (token or "").strip()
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


def _dump_cert_table(table):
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
                        lines.append(f"    {json.dumps(str(key))}: {json.dumps(item, ensure_ascii=False)}")
                else:
                    lines.append(f"    {json.dumps(str(info), ensure_ascii=False)}")
        else:
            lines.append(f"{json.dumps(str(proxy))}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


class ReplayGcpLogger:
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
    args = dict(args or {})
    url = args.get("url") or "https://glb-agent.internal.example.com/replace"
    cert_table = args.get("cert_table") or {}
    calls_list = []
    script_state = {"last_result": None, "http_status": None}

    class BucketHelperMock:
        class BucketFileError(Exception):
            pass

        def __init__(self, gs_uri, logger=None):
            self.gs_uri = gs_uri
            self.logger = logger

        def download_blob(self, destination_file_name):
            with open(destination_file_name, "w", encoding="utf-8") as handle:
                handle.write(_dump_cert_table(cert_table))
            return True

    def _post_replace(domain, proxy):
        body_bytes = json.dumps({"domain": domain, "proxy": proxy}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body_bytes,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                status = response.status
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {"raw": raw}
        return status, body

    def _run_script_group(cmd, timeout, env=None):
        env = dict(env or {})
        domain = env.get("DOMAIN", "")
        proxy = env.get("TARGET_HTTPS_PROXY_NAME", "")
        status, body = _post_replace(domain, proxy)
        result = str(body.get("result") or default_result)
        script_state["last_result"] = result
        script_state["http_status"] = status
        gcplog.log_structured(
            {
                "message": "POST /replace answered",
                "vcr_replayed": True,
                "vcr_status": status,
                "result": result,
            },
            level="info",
            node="http_first",
            route="/replace",
        )
        calls_list.append({
            "name": "_run_script_group",
            "args": [cmd, timeout, {
                "DOMAIN": domain,
                "TARGET_HTTPS_PROXY_NAME": proxy,
                "http_status": status,
            }],
            "kwargs": {},
        })
        stdout = (
            f"renew_sslcert.sh: cert={env.get('CERT_FILE', '')} "
            f"key={env.get('KEY_FILE', '')}\nRESULT={result}\n"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    gcplog = ReplayGcpLogger()

    class AppStub:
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
        gcplog.log_structured(payload, level="info", lang="shell", script=script_name, route=route, node="run_script")
        if stdout.strip():
            print(stdout.strip())

    def _jsonify(value):
        if not isinstance(value, dict):
            return value
        merged = dict(value)
        marker = script_state.get("last_result")
        if marker:
            merged[marker] = True
        merged["vcr_replayed"] = True
        return merged

    namespace = {
        "gcplog": gcplog,
        "gcp_logger_util": SimpleNamespace(GcpLogger=ReplayGcpLogger),
        "yaml": MiniYaml(),
        "jsonify": _jsonify,
        "app": AppStub(),
        "_serialize_renewal": lambda fn: fn,
        "BucketHelper": BucketHelperMock,
        "_run_script_group": _run_script_group,
        "_log_script_output": _log_script_output,
        "_renew_lock": threading.Lock(),
        "_renew_cleanup_failed": threading.Event(),
        "_GS_URI_RE": re.compile(r"gs://[^\s]+"),
    }
    return namespace, calls_list


def make_updated(args):
    return _build(args, "updated")


def make_skipped(args):
    return _build(args, "skipped_stale")
