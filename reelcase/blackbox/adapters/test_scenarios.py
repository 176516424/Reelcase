"""pytest 参数化测试套件：驱动所有场景 JSON，断言 harness 的逐条检查结果。

运行：
    python run_pytest.py -q
    python run_pytest.py -q -m glb      # 只跑 GLB cert renew 主链
    python run_pytest.py -q -m vcr      # 只跑 VCR.py 回放场景
    python run_pytest.py -q -m external # 只跑跨项目引用场景

场景来源（自动收集）：
    examples/          框架自带示例
    examples_external/ 跨项目引用场景（本框架落地用）
    BLACKBOX_SCENARIO_DIRS 环境变量：额外场景目录，os.pathsep 分隔，供其他项目接入

每个场景一个 pytest 用例；harness 返回的 checks 会展开成带 detail 的断言，
失败信息可直接定位到具体断言项。

私有场景（target.path 为框架 ROOT 之外的绝对路径）默认 SKIP，
显式设置 BLACKBOX_INCLUDE_PRIVATE=1 才执行，保证仓库 checkout 后自包含可跑。
"""
from __future__ import annotations

from .. import paths

import os
from pathlib import Path

import pytest

from .. import cli as blackbox  
from .. import harness
ROOT = paths.ROOT
EXAMPLES = ROOT / "examples"
EXTERNAL = ROOT / "examples_external"


def _scenario_dirs():
    dirs = [EXAMPLES, EXTERNAL]
    for raw in os.environ.get("BLACKBOX_SCENARIO_DIRS", "").split(os.pathsep):
        raw = raw.strip()
        if raw:
            path = Path(raw)
            dirs.append(path if path.is_absolute() else ROOT / path)
    return dirs


def _all_scenarios():
    found = []
    for directory in _scenario_dirs():
        if directory.is_dir():
            found.extend(directory.glob("*.json"))
    # 去重并按相对路径排序，保证跨目录收集稳定。
    unique = {p.resolve(): p for p in found}
    return sorted(unique.values(), key=lambda p: str(p.resolve()))


@pytest.mark.parametrize("scenario_path", _all_scenarios(), ids=lambda p: p.stem)
def test_scenario(scenario_path):
    path = Path(scenario_path)
    if blackbox.is_private_scenario(path):
        if not blackbox.include_private():
            pytest.skip("private path not included")
        target = blackbox._scenario_target_path(path)
        if not target or not Path(target).is_file():
            pytest.skip(f"private path not found: {target}")
    result = harness.run_scenario(path)
    failed = [check for check in result["checks"] if not check["passed"]]
    message = (
        f"场景 {path.stem} 失败；run_dir={result['run_dir']}\n"
        + "\n".join(f"  - {c['name']}: {c['detail']}" for c in failed)
    )
    assert result["passed"], message
