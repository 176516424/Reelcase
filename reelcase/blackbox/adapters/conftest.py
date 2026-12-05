from .. import paths
"""pytest 全局配置：可选注入 BLACKBOX_PYDEPS，并把框架根目录注入 sys.path。

pytest/vcrpy 是可选依赖：只有显式设置 BLACKBOX_PYDEPS 指向安装目录时才注入，
不设置时 blackbox.py CLI 与 verify_framework.py 仍零第三方可跑。
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = paths.ROOT
_pydeps = os.environ.get("BLACKBOX_PYDEPS", "").strip()

for path in ((Path(_pydeps) if _pydeps else None), ROOT):
    if path is None or not path.is_dir():
        continue
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)

from .. import cli as blackbox  # noqa: E402 - 必须在 ROOT 注入 sys.path 后导入


def pytest_configure(config):
    config.addinivalue_line("markers", "vcr: 依赖 VCR.py cassette 回放的场景")
    config.addinivalue_line("markers", "glb: GLB cert renew 主链场景")
    config.addinivalue_line("markers", "smoke: 框架核心自检场景")
    config.addinivalue_line("markers", "external: 引用外部项目源码的跨项目场景")
    config.addinivalue_line("markers", "quick: 指定文件+函数直接跑的开发期便捷入口")


def pytest_collection_modifyitems(items):
    """按场景文件名动态挂标记：VCR / GLB / smoke。"""
    for item in items:
        param = item.callspec.params.get("scenario_path") if hasattr(item, "callspec") else None
        if param is None:
            continue
        name = Path(param).stem
        path = Path(param)
        marks = []
        if "glb" in name:
            marks.append("glb")
        if "vcr" in name:
            marks.append("vcr")
        if blackbox.is_private_scenario(path):
            marks.append("external")
        if not marks:
            marks.append("smoke")
        for mark in marks:
            item.add_marker(getattr(pytest.mark, mark))
