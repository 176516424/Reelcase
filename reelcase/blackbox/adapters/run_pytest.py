"""pytest 启动器：可选注入 BLACKBOX_PYDEPS 后调用 pytest.main()。

pytest/vcrpy 是可选依赖：显式设置 BLACKBOX_PYDEPS=<dir> 才把该目录加入 sys.path；
不设置则只跑零依赖自检与 CLI 场景，不注入任何硬编码路径。

用法：
    BLACKBOX_PYDEPS=<dir> python run_pytest.py -q        # 跑全部场景
    BLACKBOX_PYDEPS=<dir> python run_pytest.py -m glb    # 只跑 GLB 主链
    BLACKBOX_PYDEPS=<dir> python run_pytest.py -m vcr    # 只跑 VCR 回放场景
"""
from __future__ import annotations

from .. import paths

import os
import sys
from pathlib import Path

ROOT = paths.ROOT
_pydeps = os.environ.get("BLACKBOX_PYDEPS", "").strip()
if _pydeps:
    PYDEPS = Path(_pydeps)
    if PYDEPS.is_dir() and str(PYDEPS) not in sys.path:
        sys.path.insert(0, str(PYDEPS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402 - 必须在 sys.path 注入后导入


if __name__ == "__main__":
    sys.exit(pytest.main(sys.argv[1:]))
