"""Bridge 兼容门面解析器。

使拆分后的子模块在测试通过 mock.patch.object(bridge, "...") 注入替身时，
依然能够透明地命中根模块 bridge 上的属性覆盖。
"""
from __future__ import annotations

import sys
from typing import TypeVar

T = TypeVar("T")


def resolve(name: str, default: T) -> T:
    mod = sys.modules.get("bridge")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default
