"""零第三方便捷 API：指定文件 + 函数直接跑，不写场景 JSON。

纯标准库实现；非法输入交给 scene_loader.SchemaError，由 harness 原样抛出。
导入本模块不会执行任何场景。
"""
from __future__ import annotations

from . import paths

import json
import shutil
import tempfile
from pathlib import Path

from . import harness
ROOT = paths.ROOT
def run(path, symbol, *, inputs=None, deps=None, expect=None,
        kind="ast_function", root=None, name=None, timeout=None):
    """按文件 + 符号跑一次回放，返回 harness.run_scenario 的完整结果 dict。

    path 相对 root（默认框架根目录）解析；timeout 非 None 时写入 target.timeout。
    """
    scene = {
        "schema_version": "v1",
        "name": name or f"quick_{symbol}",
        "description": "quickrun 便捷入口：指定文件 + 函数直接跑",
        "target": {
            "path": str(path),
            "kind": kind,
            "symbol": symbol,
            "argv": [],
            "cwd": None,
        },
        "inputs": dict(inputs or {}),
        "deps": dict(deps or {}),
        "expect": dict(expect or {}),
    }
    if timeout is not None:
        scene["target"]["timeout"] = timeout

    tmp_dir = tempfile.mkdtemp(prefix="blackbox_quick_")
    try:
        scene_path = Path(tmp_dir) / "scene.json"
        scene_path.write_text(
            json.dumps(scene, ensure_ascii=False), encoding="utf-8"
        )
        return harness.run_scenario(scene_path, root=root or ROOT)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
