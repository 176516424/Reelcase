"""开发期便捷入口演示：用仓库内自包含靶验证 blackbox fixture 三行用法。

本文件不 import pytest —— fixture 从 pytest_quick 导入后由 pytest 按名字注入。
"""
from .pytest_quick import blackbox  # noqa: F401 - pytest fixture，供下方测试注入


def test_quick_entry(blackbox):
    """指定文件 + 函数直接跑，不需要写场景 JSON。"""
    r = blackbox(
        "examples/sample_target.py",
        "load_secret",
        inputs={"key": "fixture-token"},
        deps={"fetch_remote": {"kind": "record"}},
        expect={"return": {"equals": "fixture-token"}},
    )
    assert r["passed"]
    assert r["report"]["return_value"] == "fixture-token"
