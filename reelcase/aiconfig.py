"""可配置 AI 后端 —— Reelcase 的一等公民模块。

设计目标：不绑定任何厂商，用户填 base_url + key + model 即可用任意
OpenAI 兼容 API（OpenAI / DeepSeek / 通义 / Moonshot / Ollama /
WebChatBridge 本地桥接等）。零第三方依赖，纯标准库 urllib。

借鉴 KeelTest 的分层模型思路（规划用强模型、生成用便宜模型），
但把模型选择权完全交给用户配置文件。
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field, asdict
from pathlib import Path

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

    # ---------- 持久化 ----------
    def save(self, path: Path | None = None) -> Path:
        path = path or config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "active": self.active,
            "profiles": {k: asdict(v) for k, v in self.profiles.items()},
        }
        # 用 0600 创建，避免 write_text 再 chmod 之间的权限窗口。
        # Windows 上 os.open 的 mode 只影响 CRT 标志，ACL 由 icacls 管理，
        # 标准库无法可靠收紧；这里不额外调用外部命令，记录限制即可。
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2))
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)  # 含 key，收紧权限（POSIX）
            except OSError:
                pass
        return path

    @classmethod
    def load(cls, path: Path | None = None) -> "AIConfig":
        path = path or config_file()
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return cls()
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
        return cls(active=active if isinstance(active, str) else "", profiles=profiles)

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

class AIError(RuntimeError):
    pass


def chat(profile: AIProfile, messages: list[dict], *, stage: str = "generator",
         temperature: float | None = None, max_tokens: int | None = None,
         response_format: dict | None = None) -> str:
    """调用 OpenAI 兼容 /chat/completions，返回 assistant 文本。

    response_format={"type":"json_object"} 时要求服务端返回 JSON
    （不支持的服务端会忽略，调用方需自行容错解析）。
    """
    url = profile.base_url.rstrip("/") + "/chat/completions"
    body: dict = {
        "model": profile.model_for(stage),
        "messages": messages,
        "temperature": profile.temperature if temperature is None else temperature,
        "max_tokens": profile.max_tokens if max_tokens is None else max_tokens,
    }
    if response_format:
        body["response_format"] = response_format
    if profile.extra_body:
        body.update(profile.extra_body)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {profile.api_key}",
    }
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=profile.timeout) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:400]
        raise AIError(f"HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise AIError(f"连接失败：{e.reason}（检查 base_url 与网络）") from e
    except json.JSONDecodeError as e:
        raise AIError(f"返回非 JSON：{e}") from e

    try:
        return result["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as e:
        raise AIError(f"返回结构异常：{str(result)[:300]}") from e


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
    cmd = args[0] if args else "show"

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
        path = cfg.save()
        print(f"已添加配置档「{name}」→ {path}")
        print(cfg.describe())
        return 0

    if cmd == "use":
        if len(args) < 2:
            print("用法：reelcase ai use <名称>", file=sys.stderr)
            return 2
        p = cfg.use(need(args[1]))
        cfg.save()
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
        cfg.save()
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
