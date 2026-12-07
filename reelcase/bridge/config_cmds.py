"""桥接层基础命令：健康检查、AI 配置管理、分析、传统单测生成与 Demo。"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

from reelcase import __version__, aiconfig, analyzer, demo, engine
from reelcase.bridge.ai_helpers import _presets, _profiles, _require_ai_profile
from reelcase.bridge.io_utils import _atomic_write_text, _FileGuard


def cmd_ping(_req: dict) -> dict:
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "executable": sys.executable,
    }

def cmd_config_get(_req: dict) -> dict:
    cfg = aiconfig.AIConfig.load()
    return {
        "active": cfg.active,
        "config_path": str(aiconfig.config_file()),
        "profiles": _profiles(cfg),
        "presets": _presets(),
    }

def _save_config_guarded(cfg, guard: _FileGuard) -> Path:
    """config.json 写前复核 mtime+size；原子写由 AI 路的 aiconfig.save 负责。"""
    guard.check()  # 需 AI 路配合：aiconfig.save 内部改原子写
    path = Path(cfg.save())
    if not path.is_file():
        raise RuntimeError(f"配置写入失败：目标文件不存在 {path}")
    return path

def cmd_config_add(req: dict) -> dict:
    config_path = aiconfig.config_file()
    guard = _FileGuard(config_path)
    cfg = aiconfig.AIConfig.load()
    name = req.get("name", "").strip()
    if not name:
        raise ValueError("名称不能为空")
    preset = req.get("preset", "custom")
    opts = {}
    for field in ("base_url", "key", "api_key", "model", "planner_model",
                  "generator_model", "triage_model", "note"):
        if field in req and req[field] not in (None, ""):
            # 面板发 key，AIProfile 只认 api_key：统一归一，避免密钥静默丢弃，
            # 同时让预设自带 api_key 在显式给出 api_key/key 时被正确覆盖。
            opts["api_key" if field == "key" else field] = req[field]
    # strata/ollama 预设自带占位 api_key：显式带上，避免 core 的
    # "没给 api_key 就删掉预设 key" 逻辑把本地预设改坏（与 core 路修复不冲突）。
    if "api_key" not in opts:
        preset_key = aiconfig.PRESETS.get(preset, {}).get("api_key")
        if preset_key:
            opts["api_key"] = preset_key
    cfg.add(name, preset, **opts)
    path = _save_config_guarded(cfg, guard)
    return {"added": name, "config_path": str(path), "profile": _profiles(cfg)[name]}

def cmd_config_use(req: dict) -> dict:
    guard = _FileGuard(aiconfig.config_file())
    cfg = aiconfig.AIConfig.load()
    cfg.use(req.get("name", ""))
    _save_config_guarded(cfg, guard)
    return {"active": cfg.active}

def cmd_config_remove(req: dict) -> dict:
    guard = _FileGuard(aiconfig.config_file())
    cfg = aiconfig.AIConfig.load()
    name = req.get("name", "")
    if name not in cfg.profiles:
        raise ValueError(f"配置档不存在：{name}")
    del cfg.profiles[name]
    if cfg.active == name:
        cfg.active = next(iter(cfg.profiles), "")
    _save_config_guarded(cfg, guard)
    return {"removed": name, "active": cfg.active}

def cmd_config_test(req: dict) -> dict:
    cfg = aiconfig.AIConfig.load()
    name = req.get("name") or cfg.active
    if not name or name not in cfg.profiles:
        raise ValueError(f"配置档不存在：{name}")
    ok, msg = aiconfig.test_connection(cfg.profiles[name])
    return {"ok": ok, "message": msg, "name": name}

def cmd_analyze(req: dict) -> dict:
    path = req.get("path", "")
    if not path or not Path(path).is_file():
        raise ValueError(f"文件不存在：{path}")
    source = Path(path).read_text(encoding="utf-8", errors="replace")
    a = analyzer.analyze_source(source, path)
    return a.to_dict()

def cmd_generate(req: dict) -> dict:
    path = req.get("path", "")
    if not path or not Path(path).is_file():
        raise ValueError(f"文件不存在：{path}")
    cfg = aiconfig.AIConfig.load()
    profile = _require_ai_profile(cfg, req)
    rounds = int(req.get("rounds", 3) or 3)
    output = req.get("output") or None
    before_text = None
    if output and Path(output).is_file():
        before_text = Path(output).read_text(encoding="utf-8", errors="replace")

    # 把 engine 的进度日志重定向到 stderr，最终 JSON 走 stdout
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        tf = engine.Reelcase(profile, rounds=rounds, verbose=True, keep_on_disk=bool(output))
        result = tf.generate(path, output_path=output)
    finally:
        sys.stdout = real_stdout
    return _validate_generated_output(result, output, before_text)

def _validate_generated_output(result: dict, output: str | None,
                               before_text: str | None) -> dict:
    """二次校验 output_path：未通过校验/内容不符时拒绝落盘并还原原文件。

    engine 路会做前置校验；此层是 bridge 侧兜底，防止旧 engine 写盘假绿。
    """
    if not isinstance(result, dict):
        return result
    out_path = result.get("output_path") or output
    if not out_path:
        return result
    target = Path(out_path)
    if not target.is_file():
        return result
    text = target.read_text(encoding="utf-8", errors="replace")
    problem = None
    if not result.get("ok"):
        problem = result.get("error") or "生成测试未通过校验"
    elif result.get("test_source") is not None and text != result["test_source"]:
        problem = "落盘内容与校验通过的生成结果不一致"
    else:
        try:
            compile(text, str(target), "exec")
        except SyntaxError as exc:
            problem = f"落盘测试存在语法错误：{exc}"
    if problem is None:
        return result
    if before_text is None:
        target.unlink(missing_ok=True)
    elif text != before_text:
        _atomic_write_text(target, before_text)
    return {**result, "ok": False, "output_path": None,
            "error": f"拒绝落盘未通过校验的测试：{problem}"}

def cmd_demo(_req: dict) -> dict:
    """运行 mock 全流程，把 demo 的 stdout 日志捕获后返回。"""
    import contextlib
    import io
    from reelcase.demo import run_demo

    buf = io.StringIO()
    real_stdout = sys.stdout
    sys.stdout = buf
    try:
        code = run_demo([])
    finally:
        sys.stdout = real_stdout
    return {"returncode": code, "log": buf.getvalue()}


def cmd_license_status(req: dict) -> dict:  # noqa: ARG001
    """返回当前离线授权状态与特性分层（v0.28.0）。"""
    from reelcase import licensing
    status = licensing.load_active_license()
    return {"ok": True, **status}


def cmd_license_activate(req: dict) -> dict:
    """校验并激活离线授权码到本地 ~/.reelcase/license.json（v0.28.0）。"""
    from reelcase import licensing
    token = str(req.get("token") or "").strip()
    if not token:
        raise ValueError("请输入授权码")
    info = licensing.save_license(token)
    return {"ok": True, **info}


def cmd_license_deactivate(req: dict) -> dict:  # noqa: ARG001
    """移除本机离线授权文件（退回 Community 版）。"""
    from reelcase import licensing
    removed = licensing.clear_license()
    return {"ok": True, "removed": removed, **licensing.load_active_license()}
