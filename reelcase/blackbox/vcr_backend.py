"""VCR.py 录制/回放后端：为黑盒场景提供真实的 HTTP 交互回放能力。

设计要点：
  * 只有显式声明 vcr 的场景才会加载 vcrpy；框架核心仍可脱离第三方库运行（blackbox CLI）。
  * 默认 replay（record_mode="none"），离线可跑，绝不触发真实网络。
  * record 模式允许用户显式开启，从真实服务录制 cassette；录制内容统一经 Redactor 脱敏。
  * 本模块把 urllib.request 的调用交给 VCR 拦截，返回结构化结果供 deps.factory 使用。

依赖：vcrpy 是可选的——显式设置 BLACKBOX_PYDEPS=<dir> 指向安装目录时才注入 sys.path，
不设置时本模块仍可导入，只有真正用到 VCR 功能时才尝试加载 vcrpy。
"""
from __future__ import annotations

from . import paths

import json
import os
import sys
from pathlib import Path

ROOT = paths.ROOT
_pydeps = os.environ.get("BLACKBOX_PYDEPS", "").strip()
if _pydeps:
    PYDEPS = Path(_pydeps)
    if str(PYDEPS) not in sys.path and PYDEPS.is_dir():
        sys.path.insert(0, str(PYDEPS))

# 延迟导入：只有真正用到 VCR 功能时才导入第三方库，避免污染框架核心的零依赖路径。
_vcr = None


def _load_vcr():
    global _vcr
    if _vcr is None:
        import vcr as _vcr_module

        _vcr = _vcr_module
    return _vcr


def resolve_cassette(name, root=None):
    """把 cassette 名称解析为路径；允许绝对路径或 cassettes/ 下的相对名。"""
    path = Path(name)
    if not path.is_absolute():
        path = (Path(root) if root else ROOT) / "cassettes" / name
    if path.suffix != ".yaml":
        path = path.with_suffix(".yaml")
    return path


def http_post_json(url, payload, cassette, mode="replay", timeout=5, root=None):
    """在 VCR cassette 包裹下发一次 POST JSON 请求，返回 (status, body_dict, played)。

    mode:
      replay — record_mode="none"，纯离线回放，缺交互则抛异常；
      record — record_mode="once"，允许真实网络并把交互写入 cassette。

    注意：这是一等 http 字段出现前的兼容路径；新场景优先用场景 JSON 的
    http 字段（harness 层统一包裹，fakes 只管发请求），本函数保留供旧场景。
    """
    import urllib.error
    import urllib.request

    cassette_path = resolve_cassette(cassette, root=root)
    if mode not in ("replay", "record"):
        raise ValueError(f"未知的 VCR 模式: {mode}")
    if mode == "replay" and not cassette_path.is_file():
        raise FileNotFoundError(f"VCR cassette 不存在: {cassette_path}")

    record_mode = "none" if mode == "replay" else "once"
    vcr_module = _load_vcr()
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body_bytes,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    played = False
    with vcr_module.use_cassette(str(cassette_path), record_mode=record_mode) as tape:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                status = response.status
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read().decode("utf-8", errors="replace")
        played = bool(getattr(tape, "play_count", 0)) or bool(getattr(tape, "play_counts", []))
    try:
        payload_out = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        payload_out = {"raw": raw}
    return status, payload_out, played


def cassette_context(cassette, mode="replay", root=None):
    """一等 http 字段的后端：返回 use_cassette 上下文管理器（不写请求逻辑）。

    mode=replay -> record_mode="none"（离线回放，cassette 必须已存在）；
    mode=record -> record_mode="once"，且进入前删除已有 cassette（强制重录，
    否则 vcrpy 的 once 语义是"文件存在就只回放"，端口/参数一变就报
    CannotOverwriteExistingCassetteException，违背"改 JSON 即重录"的直觉）。
    fakes 里的代码只管用 urllib 发真实请求，是否回放由本上下文决定。
    """
    if mode not in ("replay", "record"):
        raise ValueError(f"未知的 http.mode: {mode}")
    cassette_path = resolve_cassette(cassette, root=root)
    if mode == "replay" and not cassette_path.is_file():
        raise FileNotFoundError(f"VCR cassette 不存在: {cassette_path}")
    if mode == "record" and cassette_path.is_file():
        cassette_path.unlink()
    vcr_module = _load_vcr()
    record_mode = "none" if mode == "replay" else "once"
    return vcr_module.use_cassette(str(cassette_path), record_mode=record_mode)


def redact_cassette(cassette, redactor, root=None):
    """录制结束后把 cassette 落盘内容整体过一遍 Redactor（就地重写）。

    vcrpy 写 YAML 时不会脱敏；响应体里的 gs:// 私钥路径、令牌等若不处理，
    会明文留在 cassettes/ 里随仓库扩散。返回命中的脱敏次数。
    """
    path = resolve_cassette(cassette, root=root)
    text = path.read_text(encoding="utf-8")
    redacted = redactor.redact(text)
    if redacted != text:
        path.write_text(redacted, encoding="utf-8")
    return redactor.count_hits(text)
