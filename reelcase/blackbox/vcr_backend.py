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
from .atomic_io import atomic_write_text

import json
import os
import sys
import uuid
from contextlib import contextmanager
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

    vcr_module = _load_vcr()
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body_bytes,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    played = False
    # record 旁路也走与主录制同一原子上下文：tmp -> 非空校验 -> os.replace，
    # 失败保留原 cassette，绝不把终态 cassette 写成空/半截内容。
    cassette_cm = (
        _atomic_record_context(vcr_module, cassette_path)
        if mode == "record"
        else vcr_module.use_cassette(str(cassette_path), record_mode="none")
    )
    with cassette_cm as tape:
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


@contextmanager
def _record_context(vcr_module, final_path, tmp_path):
    """重录到临时文件，成功且非空才原子替换；失败保留原 cassette。

    原实现在录制前 `unlink()` 旧文件，若 use_cassette / 请求失败会永久丢失
    golden master。这里改为 vcrpy 只写 `*.tmp`，退出上下文无异常时校验非空，
    再 `os.replace()` 原子覆盖；任何异常路径都只清理 tmp，不碰原文件。
    """
    try:
        with vcr_module.use_cassette(str(tmp_path), record_mode="once") as tape:
            yield tape
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise RuntimeError(f"VCR 录制未产生有效 cassette: {tmp_path}")
        os.replace(tmp_path, final_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _atomic_record_context(vcr_module, cassette_path):
    """为任一录制入口建立同目录临时 cassette 的原子录制上下文。

    两个录制入口（一等 http 字段与兼容路径 http_post_json）共用这一实现，
    避免任一旁路绕过 tmp -> 非空校验 -> os.replace 保护链。
    """
    cassette_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cassette_path.with_name(
        f".{cassette_path.stem}.{uuid.uuid4().hex}{cassette_path.suffix}"
    )
    return _record_context(vcr_module, cassette_path, tmp_path)


def cassette_context(cassette, mode="replay", root=None):
    """一等 http 字段的后端：返回 use_cassette 上下文管理器（不写请求逻辑）。

    mode=replay -> record_mode="none"（离线回放，cassette 必须已存在）；
    mode=record -> record_mode="once"，强制重录旧 cassette：先写到同目录的
    临时文件，录制成功且非空后原子 os.replace 覆盖，失败保留原文件。
    fakes 里的代码只管用 urllib 发真实请求，是否回放由本上下文决定。
    """
    if mode not in ("replay", "record"):
        raise ValueError(f"未知的 http.mode: {mode}")
    cassette_path = resolve_cassette(cassette, root=root)
    vcr_module = _load_vcr()
    if mode == "replay":
        if not cassette_path.is_file():
            raise FileNotFoundError(f"VCR cassette 不存在: {cassette_path}")
        return vcr_module.use_cassette(str(cassette_path), record_mode="none")

    # 随机临时名由 _atomic_record_context 生成：保留原后缀供 vcrpy 选序列化器，
    # 同时避免并发重录互相覆盖。
    return _atomic_record_context(vcr_module, cassette_path)


def redact_cassette(cassette, redactor, root=None):
    """录制结束后把 cassette 落盘内容整体过一遍 Redactor（就地重写）。

    vcrpy 写 YAML 时不会脱敏；响应体里的 gs:// 私钥路径、令牌等若不处理，
    会明文留在 cassettes/ 里随仓库扩散。返回命中的脱敏次数。
    """
    path = resolve_cassette(cassette, root=root)
    text = path.read_text(encoding="utf-8")
    redacted = redactor.redact(text)
    if redacted != text:
        atomic_write_text(path, redacted)
    return redactor.count_hits(text)
