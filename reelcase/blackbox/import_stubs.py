"""缺失顶层 import 的桩模块（v0.7.0 录制去侵入）。

目标模块顶层 import 的第三方库未安装时（flask 等）：
  * 录制侧：record_once(tolerant=True) 用桩模块顶住 import 让模块可加载，
    桩名单记进录制（stubbed_imports），转 Case 时随之写入清单；
  * 回放侧：清单 target.stub_imports 声明桩名单，执行前预装同一批桩，
    保证录制与回放行为一致。

桩是显式声明的替身：录制警告与报告会注明，绝不冒充真实依赖——
桩的任何属性/调用返回的也是桩，不能当真实数据断言。
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import sys
import types
from pathlib import Path

_MISSING = object()


class _Stub:
    """链式替身：任意属性访问/调用都返回新桩，便于录制期间顶住依赖链。"""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str):
        if attr.startswith("__") and attr.endswith("__"):
            raise AttributeError(attr)
        return _Stub(f"{self._name}.{attr}")

    def __call__(self, *args, **kwargs):
        return _Stub(f"{self._name}()")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    def __getitem__(self, key):
        return _Stub(f"{self._name}[{key!r}]")

    def __iter__(self):
        return iter(())

    def __len__(self) -> int:
        return 0

    def __contains__(self, item) -> bool:
        return False

    def __repr__(self) -> str:
        return f"<stub {self._name}>"

    def __str__(self) -> str:
        return self._name


def _make_stub_module(name: str) -> types.ModuleType:
    module = types.ModuleType(name)
    # PEP 562：模块级 __getattr__，未定义属性一律返回桩对象。
    module.__getattr__ = lambda attr, _n=name: _Stub(f"{_n}.{attr}")
    module.__is_stub__ = True
    module.__path__ = []  # 标记为 package，点分子模块 import 走 sys.modules 预装
    return module


def _expand_names(names):
    """把点分名字展开成需要预装的根与各级前缀（import a.b 需要同时有 a 与 a.b）。"""
    ordered = []
    seen = set()
    for name in names or []:
        if not isinstance(name, str) or not name.strip():
            continue
        root = name.strip()
        parts = root.split(".")
        for index in range(1, len(parts) + 1):
            prefix = ".".join(parts[:index])
            if prefix not in seen:
                seen.add(prefix)
                ordered.append(prefix)
    return ordered


def missing_import_names(module_path) -> list:
    """目标文件顶层 import 中、当前解释器找不到的第三方库根名（静态 find_spec 检查）。"""
    text = Path(module_path).read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(text, filename=str(module_path))
    roots = set()
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(statement, ast.ImportFrom) and statement.module and statement.level == 0:
            roots.add(statement.module.split(".")[0])
    missing = []
    for name in sorted(roots):
        if name in sys.modules:
            continue
        try:
            if importlib.util.find_spec(name) is None:
                missing.append(name)
        except (ImportError, ValueError, AttributeError):
            missing.append(name)
    return missing


@contextlib.contextmanager
def stub_modules(names):
    """把桩模块预装进 sys.modules；退出时精确恢复原状。

    yield 实际安装的根名列表（已展开点分前缀）。
    """
    installed = {}
    try:
        for name in _expand_names(names):
            installed[name] = sys.modules.get(name, _MISSING)
            sys.modules[name] = _make_stub_module(name)
        yield sorted(installed)
    finally:
        for name, previous in installed.items():
            if previous is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
