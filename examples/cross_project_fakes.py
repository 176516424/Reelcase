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


def make_mask_patterns(cfg=None):
    """一次性注入 mask_sensitive_data 依赖的三个动态全局正则。

    框架把 deps.*.args 作为单个字典位置参数传给 factory；args.dep_name 用来证明
    回调确实收到了替身名，缺失时直接报错，便于阴性对照。返回 dict 会被展开成
    多个全局引用，因此一个 factory 即可覆盖同一函数的多个全局依赖。
    """
    cfg = dict(cfg or {})
    dep_name = cfg.get("dep_name")
    if not isinstance(dep_name, str) or not dep_name:
        raise ValueError("make_mask_patterns 需要 args.dep_name（框架传入的替身名）")
    return {
        "SENSITIVE_KEY_PATTERN": re.compile(
            r"(-----BEGIN[ A-Z0-9_-]*PRIVATE KEY-----[\s\S]*?-----END[ A-Z0-9_-]*PRIVATE KEY-----)",
            re.IGNORECASE,
        ),
        "AUTH_TOKEN_PATTERN": re.compile(
            r"(AuthorizationToken[:= ]+)([A-Za-z0-9_\-\.]{12,})", re.IGNORECASE
        ),
        "BEARER_TOKEN_PATTERN": re.compile(
            r"(Bearer\s+)([A-Za-z0-9_\-\.]{12,})", re.IGNORECASE
        ),
    }


def make_custom_exception(cfg=None):
    """注册一个自定义异常子类，供 09 框架 _exception_matches 继承判定回放。

    框架的 _exception_matches 只按 builtins 中的名字解析异常类；测试替身把自定义
    类登记为可解析名字后，即可验证「自定义子类 -> 父类」的继承判定分支。
    """
    import builtins

    cfg = dict(cfg or {})
    dep_name = cfg.get("dep_name")
    if not isinstance(dep_name, str) or not dep_name:
        raise ValueError("make_custom_exception 需要 args.dep_name")
    base_name = cfg.get("base") or "ValueError"
    base = getattr(builtins, base_name, None)
    if not isinstance(base, type) or not issubclass(base, BaseException):
        raise ValueError(f"未知异常基类: {base_name}")
    cls = type(dep_name, (base,), {})
    setattr(builtins, dep_name, cls)
    return {"__CUSTOM_EXCEPTION__": cls}
