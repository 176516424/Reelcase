"""跨项目矩阵专用 factory 替身：复刻 05_Tools/dedup.py 的动态构造常量。

VARIABLE_PATTERNS 由 re.compile(...) 在模块加载时构造，不是字面量，
AST 抽取单函数时不会自动注入；通过 deps.factory 显式提供即可回放真实行为。
本文件命中 framework_config.json 的 examples/*fakes*.py 白名单。
"""
from __future__ import annotations

import re

VARIABLE_PATTERNS = (
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), " <ip> "),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", re.I), " <uuid> "),
    (re.compile(r"\b[a-f0-9]{32,64}\b", re.I), " <hash> "),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[tT ][0-9:.+\-zZ]+\b"), " <time> "),
    (re.compile(r"\b\d+\b"), " <n> "),
)


def make_variable_patterns(dep_name=None):
    """供 deps.VARIABLE_PATTERNS.factory 调用（框架会传入替身名）。"""
    return VARIABLE_PATTERNS
