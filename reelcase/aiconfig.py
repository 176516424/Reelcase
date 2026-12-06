"""可配置 AI 后端 —— Reelcase 的一等公民模块。

设计目标：不绑定任何厂商，用户填 base_url + key + model 即可用任意
OpenAI 兼容 API（OpenAI / DeepSeek / 通义 / Moonshot / Ollama /
WebChatBridge 本地桥接等）。零第三方依赖，纯标准库 urllib。

借鉴 KeelTest 的分层模型思路（规划用强模型、生成用便宜模型），
但把模型选择权完全交给用户配置文件。
"""

from __future__ import annotations

import getpass
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path


class AIError(RuntimeError):
    """AI 链路统一异常（超时 / HTTP / 连接 / 解析失败都归一到这里）。"""


# 请求总期限兜底常量；实际默认取 profile.timeout（120s）
CHAT_TOTAL_DEADLINE = 120
# 服务端"模型不存在/404/invalid model"错误关键字，用于触发回退主 model
_MODEL_ERROR_HINTS = ("404", "invalid model", "model not found",
                      "does not exist", "unknown model", "model does not")


def _atomic_write_text(path: Path, text: str) -> None:
    """同目录临时文件 + fsync + os.replace 原子写；失败时清理临时文件。

    用 0600 创建临时文件，避免 write_text 与 chmod 之间的权限窗口。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _harden_config_acl(path: Path) -> None:
    """收紧配置文件权限：POSIX chmod 0600；Windows icacls 去继承并仅授当前用户。

    任何失败只记 warning，不抛异常；但绝不留空实现静默跳过。
    """
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError as e:
            print(f"警告：无法收紧配置文件权限（{path}）：{e}", file=sys.stderr)
        return

    user = ""
    try:
        user = getpass.getuser()
    except Exception:
        pass
    user = user or os.environ.get("USERNAME") or os.environ.get("USER") or ""

    cmd = ["icacls", str(path), "/inheritance:r"]
    if user:
        cmd += ["/grant:r", f"{user}:(F)"]
    else:
        # 无法可靠获取用户时，至少去掉继承，绝不静默跳过
        print(f"警告：无法确定当前用户，仅移除 {path} 的 ACL 继承，请手动确认权限。",
              file=sys.stderr)
    try:
        # 不使用 text=True：icacls 在中文 Windows 输出 GBK，强制 UTF-8 解码会抛异常
        done = subprocess.run(cmd, shell=False, capture_output=True, timeout=15)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout).decode("utf-8", "replace").strip()[:200]
            print(f"警告：icacls 收紧配置权限失败（{path}）：{detail}", file=sys.stderr)
        else:
            # Windows 的 os.chmod/stat mode 位不反映 NTFS ACL，显式记录该平台限制
            try:
                bits = os.stat(path).st_mode & 0o777
                if bits & 0o077:
                    print(f"警告：{path} 的 mode 位为 {bits:o}（Windows 不反映 NTFS ACL）；"
                          "已用 icacls 收紧，实际权限请以 icacls 查询为准。",
                          file=sys.stderr)
            except OSError:
                pass
    except (OSError, subprocess.SubprocessError) as e:
        print(f"警告：icacls 收紧配置权限失败（{path}）：{e}", file=sys.stderr)


# ---------- 配置路径 ----------

def config_dir() -> Path:
    """配置目录：优先项目内 .reelcase/，否则用户目录 ~/.reelcase/。"""
    proj = Path.cwd() / ".reelcase"
    if proj.exists():
        return proj
    return Path.home() / ".reelcase"


def config_file() -> Path:
    return config_dir() / "config.json"


# ---------- 内置预设 ----------

PRESETS: dict[str, dict] = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "planner_model": "gpt-4o",
        "note": "OpenAI 官方",
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "planner_model": "deepseek-reasoner",
        "note": "DeepSeek（深度求索）",
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "planner_model": "qwen-max",
        "note": "阿里云百炼通义千问（OpenAI 兼容模式）",
    },
    "moonshot": {
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "planner_model": "moonshot-v1-32k",
        "note": "月之暗面 Kimi",
    },
    "webbridge": {
        "base_url": "http://127.0.0.1:8000/v1",
        "model": "gpt-4o",
        "planner_model": "gpt-4o",
        "note": "WebChatBridge 本地桥接（ChatGPT 网页 → OpenAI 兼容接口）",
    },
    "strata": {
        "base_url": "http://127.0.0.1:8080/v1",
        "model": "qwen3.8-flash-next-q2_0",
        "planner_model": "qwen3.8-flash-next-q2_0",
        "api_key": "strata",
        "extra_body": {
            "chat_template_kwargs": {"enable_thinking": False},
        },
        "note": "本地 Strata 推理引擎（OpenAI 兼容，默认关闭思考）",
    },
    "ollama": {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5-coder:7b",
        "planner_model": "qwen2.5-coder:7b",
        "api_key": "ollama",
        "note": "Ollama 本地模型（无需真实 key）",
    },
    "custom": {
        "base_url": "",
        "model": "",
        "planner_model": "",
        "note": "自定义 OpenAI 兼容端点",
    },
}


@dataclass
class AIUsage:
    """单次 AI 调用的 token 计量；usage 由服务端返回，缺失时给出粗估。"""
    profile: str = ""
    model: str = ""
    stage: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated: bool = False
    elapsed_ms: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class AIProfile:
    name: str
    base_url: str
    model: str
    api_key: str = ""
    planner_model: str = ""      # 规划阶段（留空则用 model）
    generator_model: str = ""    # 生成阶段（留空则用 model）
    triage_model: str = ""       # 失败分诊（留空则用 model）
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout: int = 120
    note: str = ""
    extra_body: dict = field(default_factory=dict)  # 透传 OpenAI 兼容扩展字段（如关思考）
    max_tokens_per_run: int = 0      # 单次调用 token 预算上限；0=不限
    max_tokens_per_session: int = 0  # 会话累计 token 预算上限；0=不限

    def model_for(self, stage: str) -> str:
        """按阶段选模型（分层模型），未设置则回退到主 model。"""
        return {
            "planner": self.planner_model,
            "generator": self.generator_model,
            "triage": self.triage_model,
        }.get(stage, "") or self.model


@dataclass
class AIConfig:
    active: str = ""
    profiles: dict[str, AIProfile] = field(default_factory=dict)
    # 载入坏文件且无可用 .bak 时的标记，供 UI 显示；非 force 时禁止 save 覆盖
    load_error: str = ""
    # 跨档降级顺序：active 用尽后依次尝试这里的 profile 名（须在 profiles 中存在）
    fallback_profiles: list[str] = field(default_factory=list)

    def resolve_fallbacks(self, active: str | None = None) -> list[AIProfile]:
        """返回 [active, *fallbacks]，去重且跳过不存在的名字。"""
        name = active or self.active
        order: list[str] = []
        for candidate in [name, *self.fallback_profiles]:
            if candidate and candidate in self.profiles and candidate not in order:
                order.append(candidate)
        return [self.profiles[n] for n in order]

    # ---------- 持久化 ----------
    def save(self, path: Path | None = None, *, force: bool = False) -> Path:
        path = path or config_file()
        if self.load_error and not force:
            raise AIError(
                f"配置文件 {path} 载入时出错（{self.load_error}）；"
                "为避免静默丢失配置，拒绝覆盖坏文件，确认后请使用 force=True。"
            )
        data = {
            "active": self.active,
            "profiles": {k: asdict(v) for k, v in self.profiles.items()},
        }
        if self.fallback_profiles:
            data["fallback_profiles"] = list(self.fallback_profiles)
        try:
            payload = json.dumps(data, ensure_ascii=False, indent=2)
        except (TypeError, ValueError) as e:
            raise AIError(f"配置序列化失败，未写入任何文件：{e}") from e

        # 替换前把旧配置备份为 .bak（原子）；只备份合法内容，避免坏文件覆盖好的 .bak
        if path.exists():
            try:
                old_text = path.read_text(encoding="utf-8")
            except OSError:
                old_text = ""
            if old_text:
                try:
                    json.loads(old_text)
                except json.JSONDecodeError:
                    pass  # 坏文件不备份，保留已有 .bak
                else:
                    try:
                        _atomic_write_text(Path(str(path) + ".bak"), old_text)
                    except OSError as e:
                        print(f"警告：备份旧配置失败（{path}.bak）：{e}", file=sys.stderr)

        _atomic_write_text(path, payload)
        _harden_config_acl(path)
        return path

    @classmethod
    def _from_data(cls, data: dict) -> "AIConfig":
        if not isinstance(data, dict):
            print("警告：AI 配置文件根节点不是 object，已忽略。", file=sys.stderr)
            return cls()
        raw_profiles = data.get("profiles", {})
        if not isinstance(raw_profiles, dict):
            print("警告：AI 配置文件 profiles 不是 object，已忽略全部配置档。", file=sys.stderr)
            return cls()
        profiles = {}
        for k, v in raw_profiles.items():
            if not isinstance(k, str) or not isinstance(v, dict):
                print(f"警告：配置档 {k!r} 格式非法，已跳过。", file=sys.stderr)
                continue
            try:
                profiles[k] = AIProfile(**{
                    f: v[f] for f in AIProfile.__dataclass_fields__ if f in v
                })
            except TypeError as exc:
                print(f"警告：配置档 {k!r} 字段非法（{exc}），已跳过。", file=sys.stderr)
        active = data.get("active", "")
        raw_fallbacks = data.get("fallback_profiles", [])
        fallbacks = (
            [n for n in raw_fallbacks if isinstance(n, str)]
            if isinstance(raw_fallbacks, list) else []
        )
        return cls(
            active=active if isinstance(active, str) else "",
            profiles=profiles,
            fallback_profiles=fallbacks,
        )

    @classmethod
    def _recover(cls, path: Path, reason: str) -> "AIConfig":
        """坏文件恢复：优先 .bak；否则返回带 load_error 标记的空配置。"""
        bak = Path(str(path) + ".bak")
        if bak.exists():
            try:
                bak_text = bak.read_text(encoding="utf-8")
            except OSError:
                bak_text = ""
            if bak_text:
                try:
                    bak_data = json.loads(bak_text)
                except json.JSONDecodeError:
                    bak_data = None
                if isinstance(bak_data, dict):
                    print(f"警告：配置文件 {path} 损坏（{reason}），已从 {bak} 恢复。",
                          file=sys.stderr)
                    return cls._from_data(bak_data)
        msg = (f"配置文件 {path} 损坏（{reason}），且 .bak 不可用；"
               "未加载任何配置，已阻止静默覆盖。")
        print(f"警告：{msg}", file=sys.stderr)
        cfg = cls()
        cfg.load_error = msg
        return cfg

    @classmethod
    def load(cls, path: Path | None = None) -> "AIConfig":
        path = path or config_file()
        if not path.exists():
            return cls()
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as e:
            return cls._recover(path, f"读取失败：{e}")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            return cls._recover(path, f"JSON 解析失败：{e}")
        return cls._from_data(data)

    # ---------- 管理 ----------
    def add(self, name: str, preset: str = "custom", **overrides) -> AIProfile:
        if preset not in PRESETS:
            raise ValueError(f"未知预设：{preset}。可选：{', '.join(PRESETS)}")
        base = dict(PRESETS[preset])
        base.pop("note", None)
        base.update({k: v for k, v in overrides.items() if v not in (None, "")})
        # 预设自带的 api_key（strata / ollama 的本地占位 key）必须保留；
        # 只有显式传入非空 --key 才会被上面的 update 覆盖。
        p = AIProfile(name=name, **{f: base[f] for f in AIProfile.__dataclass_fields__
                                    if f != "name" and f in base})
        self.profiles[name] = p
        if not self.active:
            self.active = name
        return p

    def use(self, name: str) -> AIProfile:
        if name not in self.profiles:
            raise ValueError(f"配置档不存在：{name}")
        self.active = name
        return self.profiles[name]

    def active_profile(self) -> AIProfile | None:
        if self.active and self.active in self.profiles:
            return self.profiles[self.active]
        # 只有一个配置档时自动使用
        if len(self.profiles) == 1:
            return next(iter(self.profiles.values()))
        return None

    @staticmethod
    def mask_key(key: str) -> str:
        if not key:
            return "(未设置)"
        if len(key) <= 8:
            return "*" * len(key)
        return key[:4] + "*" * (len(key) - 8) + key[-4:]

    def describe(self) -> str:
        lines = [f"当前生效：{self.active or '(无)'}", ""]
        for name, p in self.profiles.items():
            flag = "●" if name == self.active else "○"
            lines.append(f"{flag} {name}")
            lines.append(f"    base_url : {p.base_url}")
            lines.append(f"    model    : {p.model}")
            if p.planner_model:
                lines.append(f"    planner  : {p.planner_model}")
            if p.generator_model:
                lines.append(f"    generator: {p.generator_model}")
            if p.triage_model:
                lines.append(f"    triage   : {p.triage_model}")
            lines.append(f"    api_key  : {self.mask_key(p.api_key)}")
            if p.note:
                lines.append(f"    备注     : {p.note}")
        return "\n".join(lines)


# ---------- OpenAI 兼容 API 调用 ----------

def _is_model_error(exc: BaseException) -> bool:
    """判断是否为服务端"模型不存在/404/invalid model"类错误。"""
    msg = str(exc).lower()
    return any(hint in msg for hint in _MODEL_ERROR_HINTS)


def _extract_usage(result: dict, profile: AIProfile, stage: str,
                   elapsed_ms: int, messages: list[dict], text: str) -> AIUsage:
    """从 OpenAI 兼容响应提取 usage；缺失时按字符粗估并标记 estimated。"""
    raw = result.get("usage") if isinstance(result, dict) else None
    if isinstance(raw, dict):
        prompt = int(raw.get("prompt_tokens") or 0)
        completion = int(raw.get("completion_tokens") or 0)
        total = int(raw.get("total_tokens") or (prompt + completion))
        return AIUsage(
            profile=profile.name, model=profile.model_for(stage), stage=stage,
            prompt_tokens=prompt, completion_tokens=completion, total_tokens=total,
            estimated=False, elapsed_ms=elapsed_ms,
        )
    # 粗估：中文/多数非 ASCII 约 1 字符 1 token，ASCII 约 4 字符 1 token
    def _rough(text_value: str) -> int:
        if not text_value:
            return 0
        non_ascii = sum(1 for ch in text_value if ord(ch) > 127)
        ascii_n = len(text_value) - non_ascii
        return non_ascii + (ascii_n // 4 + 1)
    prompt = sum(_rough(str(m.get("content", ""))) for m in messages)
    completion = _rough(text)
    return AIUsage(
        profile=profile.name, model=profile.model_for(stage), stage=stage,
        prompt_tokens=prompt, completion_tokens=completion,
        total_tokens=prompt + completion, estimated=True, elapsed_ms=elapsed_ms,
    )


def record_usage(profile: AIProfile, text: str, usage: AIUsage,
                 usage_out: list[AIUsage] | None = None) -> str:
    """记录 usage 并执行单次 token 预算闸门；返回原文本。"""
    if usage_out is not None:
        usage_out.append(usage)
    cap = profile.max_tokens_per_run
    if cap > 0 and usage.total_tokens > cap:
        raise AIError(
            f"单次 token 预算超限：{usage.total_tokens} > {cap}"
            f"（模型 {usage.model}，profile {profile.name}）"
        )
    return text


def chat(profile: AIProfile, messages: list[dict], *, stage: str = "generator",
         temperature: float | None = None, max_tokens: int | None = None,
         response_format: dict | None = None,
         fallback_model: str | None = None,
         usage_out: list[AIUsage] | None = None) -> str:
    """调用 OpenAI 兼容 /chat/completions，返回 assistant 文本。

    response_format={"type":"json_object"} 时要求服务端返回 JSON
    （不支持的服务端会忽略，调用方需自行容错解析）。

    [S-AI-1] urlopen 的 timeout 只作用于单次 socket read；慢速滴流端点会让
    resp.read() 永久 pending。这里叠加独立线程计时看门狗作为总期限，到期强制
    关闭 response，并把原生 TimeoutError/socket.timeout 归一为 AIError。
    [S-AI-6] 分层模型名错误（404/invalid model）时回退一次主 model。
    """
    model = profile.model_for(stage)
    if fallback_model is None and model != profile.model:
        fallback_model = profile.model
    total = float(profile.timeout or CHAT_TOTAL_DEADLINE)
    url = profile.base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {profile.api_key}",
    }

    def _body(use_model: str) -> bytes:
        payload: dict = {
            "model": use_model,
            "messages": messages,
            "temperature": profile.temperature if temperature is None else temperature,
            "max_tokens": profile.max_tokens if max_tokens is None else max_tokens,
        }
        if response_format:
            payload["response_format"] = response_format
        if profile.extra_body:
            payload.update(profile.extra_body)
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _request(use_model: str) -> tuple[str, AIUsage]:
        started = time.monotonic()
        req = urllib.request.Request(url, data=_body(use_model),
                                     headers=headers, method="POST")
        state: dict = {"resp": None, "timed_out": False}

        def _expire():
            state["timed_out"] = True
            resp = state["resp"]
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass

        timer = threading.Timer(total, _expire)
        timer.daemon = True
        timer.start()
        try:
            with urllib.request.urlopen(req, timeout=profile.timeout) as resp:
                state["resp"] = resp
                deadline_at = time.monotonic() + total
                chunks: list[bytes] = []
                while True:
                    if state["timed_out"] or time.monotonic() >= deadline_at:
                        raise AIError(f"请求 timeout：总期限 {total:g}s 内未收到完整响应（慢速滴流）")
                    # read1 只取当前可读字节，避免 read(n) 在滴流下等到凑满 n 字节
                    chunk = resp.read1(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
                if state["timed_out"]:
                    raise AIError(f"请求 timeout：总期限 {total:g}s 内响应读取被中断")
                result = json.loads(b"".join(chunks).decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")[:400]
            raise AIError(f"HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise AIError(f"连接失败：{e.reason}（检查 base_url 与网络）") from e
        except AIError:
            raise
        except (TimeoutError, socket.timeout) as e:
            # 原生 TimeoutError / socket.timeout 不是 URLError 子类，需显式归一
            raise AIError(f"请求 timeout（总期限 {total:g}s）：{e}") from e
        except json.JSONDecodeError as e:
            if state["timed_out"]:
                raise AIError(f"请求 timeout：总期限 {total:g}s 内响应未完成即结束") from e
            raise AIError(f"返回非 JSON：{e}") from e
        except OSError as e:
            if state["timed_out"]:
                raise AIError(f"请求 timeout（总期限 {total:g}s）：响应读取被中断") from e
            raise AIError(f"连接失败：{e}") from e
        except Exception as e:
            if state["timed_out"]:
                raise AIError(f"请求 timeout（总期限 {total:g}s）：响应读取被中断（{e}）") from e
            raise AIError(f"AI 请求异常：{e}") from e
        finally:
            timer.cancel()

        try:
            text = result["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise AIError(f"返回结构异常：{str(result)[:300]}") from e
        usage = _extract_usage(
            result, profile, stage, int((time.monotonic() - started) * 1000),
            messages, text,
        )
        return text, usage

    def _record(text: str, usage: AIUsage) -> str:
        return record_usage(profile, text, usage, usage_out)

    try:
        text, usage = _request(model)
        return _record(text, usage)
    except AIError as exc:
        if fallback_model and fallback_model != model and _is_model_error(exc):
            try:
                text, usage = _request(fallback_model)
                return _record(text, usage)
            except AIError as exc2:
                raise AIError(
                    f"{exc2}（分层模型 {model} 返回 404/invalid model，"
                    f"已回退主 model {fallback_model} 仍失败）"
                ) from exc2
        raise


def chat_with_fallback(config: AIConfig, messages: list[dict], *,
                       stage: str = "generator", usage_out: list[AIUsage] | None = None,
                       temperature: float | None = None, max_tokens: int | None = None,
                       response_format: dict | None = None,
                       active: str | None = None,
                       session_used: int = 0) -> str:
    """跨 profile 降级调用：active 用尽后按 config.fallback_profiles 依次尝试。

    每个 profile 内部仍走 chat()（含同档 404 分层模型回退）。
    只有所有 profile 都失败才抛 AIError，错误信息含每个 profile 的失败原因。
    session_used 为调用方累计已用 token；若任一 profile 设置了
    max_tokens_per_session 且 session_used + 本次预算超限，则跳过该 profile。
    """
    profiles = config.resolve_fallbacks(active)
    if not profiles:
        raise AIError("没有可用的 AI profile（检查 active 与 fallback_profiles）")
    errors: list[str] = []
    for idx, profile in enumerate(profiles):
        cap = profile.max_tokens_per_session
        if cap > 0 and session_used >= cap:
            errors.append(f"{profile.name}: 会话预算已用尽（{session_used}/{cap}）")
            print(f"[AI 降级] 跳过 {profile.name}：会话预算已用尽（{session_used}/{cap}）",
                  file=sys.stderr)
            continue
        try:
            # 单次 profile 的 usage 先收集到局部，成功后再并入外部 usage_out
            local_usage: list[AIUsage] = []
            text = chat(profile, messages, stage=stage,
                        temperature=temperature, max_tokens=max_tokens,
                        response_format=response_format, usage_out=local_usage)
            if usage_out is not None:
                usage_out.extend(local_usage)
            if idx > 0:
                print(f"[AI 降级] 已切到 profile {profile.name}（第 {idx + 1} 档）",
                      file=sys.stderr)
            return text
        except AIError as exc:
            errors.append(f"{profile.name}: {exc}")
            print(f"[AI 降级] {profile.name} 失败：{exc}", file=sys.stderr)
    raise AIError("所有 AI profile 均失败 → " + " | ".join(errors))


def strip_code_fence(text: str) -> str:
    """去掉 AI 常见的 ```python ... ``` 围栏。"""
    s = text.strip()
    m = re.match(r"^```[a-zA-Z0-9_+-]*\s*\n(.*?)\n```\s*$", s, re.S)
    if m:
        return m.group(1).strip()
    if s.startswith("```") and s.endswith("```"):
        return s[3:-3].strip()
    return s


def extract_json(text: str) -> dict | list:
    """从可能带围栏/前后缀的文本中解析 JSON。"""
    s = strip_code_fence(text)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    # 找第一个 { 或 [ 到最后一个 } 或 ]
    for opening, closing in (("{", "}"), ("[", "]")):
        i, j = s.find(opening), s.rfind(closing)
        if i >= 0 and j > i:
            try:
                return json.loads(s[i:j + 1])
            except json.JSONDecodeError:
                continue
    raise AIError(f"无法从返回中提取 JSON：{s[:300]}")


def test_connection(profile: AIProfile) -> tuple[bool, str]:
    """连通性自测：发一条最短请求。"""
    try:
        reply = chat(profile, [
            {"role": "user", "content": "Reply with exactly: OK"},
        ], stage="generator", max_tokens=16)
        return True, f"OK（{profile.model_for('generator')}）：{reply.strip()[:60]}"
    except AIError as e:
        return False, str(e)


# ---------- CLI 子命令 ----------

def cli(args: list[str]) -> int:
    cfg = AIConfig.load()
    force = "--force" in args
    args = [a for a in args if a != "--force"]
    cmd = args[0] if args else "show"

    # 坏文件载入后禁止静默覆盖：写操作必须显式 --force
    if cfg.load_error and cmd in ("add", "use", "remove"):
        print(f"错误：{cfg.load_error} 请在确认后加 --force 重试。", file=sys.stderr)
        return 2

    def need(name: str) -> str:
        if name not in cfg.profiles:
            print(f"错误：配置档不存在：{name}", file=sys.stderr)
            raise SystemExit(2)
        return name

    if cmd == "list":
        print(cfg.describe() or "尚未配置任何 AI 后端。用 `reelcase ai add` 添加。")
        return 0

    if cmd == "add":
        if len(args) < 2:
            print("用法：reelcase ai add <名称> [--preset 预设] [--base-url URL] "
                  "[--key KEY] [--model MODEL] [--planner MODEL]", file=sys.stderr)
            return 2
        name = args[1]
        opts: dict[str, str] = {}
        i = 2
        while i < len(args):
            a = args[i]
            if a.startswith("--") and i + 1 < len(args):
                opts[a[2:].replace("-", "_")] = args[i + 1]
                i += 2
            else:
                i += 1
        preset = opts.pop("preset", "custom")
        # api_key 兼容 --key / --api_key
        if "key" in opts:
            opts["api_key"] = opts.pop("key")
        p = cfg.add(name, preset, **opts)
        p.note = opts.get("note", PRESETS.get(preset, {}).get("note", ""))
        path = cfg.save(force=force)
        print(f"已添加配置档「{name}」→ {path}")
        print(cfg.describe())
        return 0

    if cmd == "use":
        if len(args) < 2:
            print("用法：reelcase ai use <名称>", file=sys.stderr)
            return 2
        p = cfg.use(need(args[1]))
        cfg.save(force=force)
        print(f"已切换当前 AI：{p.name}（{p.model}）")
        return 0

    if cmd == "remove":
        if len(args) < 2:
            print("用法：reelcase ai remove <名称>", file=sys.stderr)
            return 2
        name = need(args[1])
        del cfg.profiles[name]
        if cfg.active == name:
            cfg.active = next(iter(cfg.profiles), "")
        cfg.save(force=force)
        print(f"已删除配置档：{name}")
        return 0

    if cmd == "test":
        name = args[1] if len(args) > 1 else cfg.active
        if not name:
            print("没有生效的配置档。", file=sys.stderr)
            return 2
        p = cfg.profiles[need(name)]
        print(f"测试 {name}（{p.base_url}）…")
        ok, msg = test_connection(p)
        print(("✅ " if ok else "❌ ") + msg)
        return 0 if ok else 1

    if cmd == "presets":
        print("内置预设：\n")
        for k, v in PRESETS.items():
            print(f"  {k:12s} {v['base_url'] or '(需指定)'}")
            print(f"  {'':12s} model={v['model'] or '(需指定)'} — {v['note']}")
        return 0

    # 默认 show
    print(cfg.describe() or "尚未配置。先执行：reelcase ai add myai --preset deepseek --key sk-xxx")
    print(f"\n配置文件：{config_file()}")
    return 0
