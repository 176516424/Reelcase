"""pytest 便捷入口（可选层）：提供 blackbox fixture，测试里三行即可跑指定文件+函数。

只有本适配层 import pytest；核心引擎与 quickrun.py 保持零第三方依赖。
用法（在测试模块里导入 fixture 即可注入）：

    from pytest_quick import blackbox

    def test_x(blackbox):
        r = blackbox("examples/sample_target.py", "load_secret", ...)
        assert r["passed"]
"""
import pytest

from .. import quickrun
@pytest.fixture
def blackbox():
    """返回 quickrun.run：blackbox(path, symbol, inputs=..., deps=..., expect=...)。"""
    return quickrun.run
