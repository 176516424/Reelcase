"""迁移后的共享根路径。

原框架把核心 .py 平铺在框架根，所有模块用 `Path(__file__).parent` 当 ROOT。
迁移到 reelcase-vscode 后核心收进 `reelcase/blackbox/` 包，ROOT 改由此模块统一提供：

* 直接以 `python -m reelcase.blackbox.cli ...` 运行时，ROOT 为扩展根目录；
* 由 bridge.py 调用时，每次请求先按工作区根调用 `set_root()`，保持原框架
  "在工作区根读 workbench.json / refs.json、写 runs/" 的行为。

每个 bridge 请求都是独立 Python 进程，因此设置一次即可，不存在跨请求串扰。
"""
from __future__ import annotations

from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parents[2]
ROOT = PKG_ROOT


def set_root(path: str | Path | None = None) -> Path:
    """设定本次运行的框架根；空值回退到扩展根目录。"""
    global ROOT
    ROOT = Path(path).resolve() if path else PKG_ROOT
    return ROOT


def data_path(name: str) -> Path:
    """优先当前根下的文件，缺失时回退到扩展根目录的随包数据。"""
    candidate = ROOT / name
    if candidate.exists():
        return candidate
    return PKG_ROOT / name


def config_path() -> Path:
    """framework_config.json 的实际路径（可由工作区根覆盖）。"""
    return data_path("framework_config.json")


def config_path_for(root: str | Path | None = None) -> Path:
    """按给定根构造配置路径，缺失时回退到当前根的 config_path()。

    `run_scenario(root=...)` 等显式指定根的入口用本函数，避免配置仍从
    `paths.ROOT` 读取而与本次运行根不一致（跨根切换的历史缺陷）。
    """
    base = Path(root).resolve() if root else ROOT
    candidate = base / "framework_config.json"
    return candidate if candidate.is_file() else config_path()
