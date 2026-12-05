"""通用 Python 黑盒回放核心（从 09_通用黑盒回放框架 迁移）。

零第三方依赖；pytest / VCR 仅在 `adapters/` 可选层使用。
导入本包不会执行任何场景。
"""
from __future__ import annotations

from . import paths

__all__ = ["paths", "configure", "run_scenario", "run"]


def configure(root=None, py_deps=None):
    """设置本次运行的根路径，并可选注入 BLACKBOX_PYDEPS 目录。"""
    import sys

    paths.set_root(root)
    if py_deps:
        from pathlib import Path

        candidate = Path(py_deps)
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
    return paths.ROOT


def run_scenario(scenario_path, **kwargs):
    from . import harness

    return harness.run_scenario(scenario_path, **kwargs)


def run(path, symbol, **kwargs):
    from . import quickrun

    return quickrun.run(path, symbol, **kwargs)
