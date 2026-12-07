"""黑盒替身工厂扫描、参数匹配、self 桩模板与纯度静态分析。"""
from __future__ import annotations

import ast
import builtins
import re
from pathlib import Path

from reelcase.bridge.io_utils import _atomic_write_text


def _pair_global_stub_factories(entry: dict, sibling_entries: list,
                                factories: list[dict]) -> list[str]:
    """v0.17.6：stub_imports 声明的全局模块自动配套 *fns factory。

    草稿生成器只知道给自定义类型参数配 factory；但目标函数顶层 `from state
    import acquire_local_lock` 被 stub 后，`with acquire_local_lock(...)` 需要
    deps.state_fns 这类全局桩工厂，否则 `_Stub` 不支持 context manager 直接
    TypeError。配套优先级：
      1. 清单里其它 Case 已经在用的同名/同模块 factory（保证语义一致）；
      2. blackbox_stubs 里 token 命中模块名且以 _fns 结尾的工厂。
    返回新接入的 deps 键名列表。
    """
    modules = [str(m) for m in (entry.get("stub_imports") or [])]
    if not modules:
        return []
    deps = entry.setdefault("deps", {})
    paired = []
    for mod in modules:
        key = f"{mod}_fns"
        if key in deps or any(
                isinstance(v, dict) and v.get("kind") == "factory"
                and mod in str(v.get("factory") or "").lower()
                for v in deps.values()):
            continue
        fac = None
        for other in sibling_entries or []:
            if not isinstance(other, dict):
                continue
            for dep_key, dep_val in (other.get("deps") or {}).items():
                if not isinstance(dep_val, dict) or dep_val.get("kind") != "factory":
                    continue
                if dep_key == key or dep_key.endswith("_fns") and \
                        mod in str(dep_val.get("factory") or "").lower():
                    fac = dict(dep_val)
                    break
            if fac:
                break
        if fac is None:
            for cand in factories or []:
                tokens = cand.get("tokens") or []
                if mod in tokens and ("fns" in tokens
                                      or str(cand.get("stem") or "").endswith("_fns")):
                    fac = {"kind": "factory", "module": cand["module"],
                           "factory": cand["factory"], "args": {}}
                    break
        if fac:
            deps[key] = fac
            paired.append(key)
    return paired

# 注解里出现这些内置词时属于标量/容器，直接用 sample_value 填字面量即可，
# 不必找 factory（避免 int/bool/dict 误匹配到名字相近的 factory）。
_SAMPLE_BUILTIN_HINTS = (
    "bool", "int", "float", "str", "bytes", "list", "tuple", "set",
    "dict", "mapping", "sequence", "iterable", "any", "object", "none",
)

def _scan_stub_factories(root: Path) -> list[dict]:
    """扫描 root/blackbox_stubs/*.py 顶层 `def make_xxx(args)` 工厂。

    返回 [{module, factory, stem, tokens}]；tokens 是工厂名去掉 make_ 前缀后
    的小写词元，用于和参数注解匹配（make_release -> ['release']）。
    只读、失败即跳过，绝不让扫描异常破坏 Case 生成主流程。
    """
    stub_dir = Path(root) / "blackbox_stubs"
    if not stub_dir.is_dir():
        return []
    found = []
    for path in sorted(stub_dir.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            continue
        names = []
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("make_") or node.name == "make_self":
                continue
            names.append(node.name)
        if not names:
            continue
        for factory in names:
            stem = factory[len("make_"):]
            tokens = [t for t in re.split(r"[_\W]+", stem.lower()) if t]
            found.append({
                "module": f"blackbox_stubs/{path.name}",
                "factory": factory,
                "stem": stem,
                "tokens": tokens,
            })
    return found

def _match_param_factory(annotation: str, param_name: str, factories: list[dict]) -> dict | None:
    """按参数注解/名字匹配 stub factory；匹配不到返回 None。

    匹配规则（保守，宁缺勿滥）：
      1. 注解含内置标量词 -> 不匹配（字面量足够）；
      2. 注解去修饰后的类型词（ReleaseSpec -> releasespec / release）与工厂
         token 互相包含/前缀匹配 -> 命中；
      3. 注解为空时用参数名与工厂 token 精确匹配（release -> make_release）。
    """
    ann = (annotation or "").strip()
    ann_lower = ann.lower()
    if any(hint in ann_lower for hint in _SAMPLE_BUILTIN_HINTS):
        return None
    # 取注解里的类型词：ReleaseSpec / Optional[ReleaseSpec] / list[Foo] 等
    type_words = [w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", ann) if w]
    # 去掉常见修饰词，保留实体类型词
    type_words = [w for w in type_words if w not in ("optional", "union", "annotated", "typing", "list", "dict", "set", "tuple")]
    name_lower = (param_name or "").lower()
    for fac in factories:
        for token in fac["tokens"]:
            for word in type_words + [name_lower]:
                if not word:
                    continue
                if word == token or word.startswith(token) or token.startswith(word):
                    return fac
    return None

SELF_STUB_TEMPLATE = '''"""Reelcase 自动生成的 self 替身骨架（v0.9.0 声明式 factory 替身）。

make_self(args) 的 args 来自 entry.deps.self.args（纯 JSON，改清单即可调整替身，
无需编辑本文件）。声明式通道（均可选）：

  * "attrs":   {"config.upgrade_deadline_sec": 300, "lock": "threading.Lock"}
               点分路径设字面量；值 "threading.Lock" 特殊形式会创建真实锁对象；
  * "returns": {"_get_service": {...}} 方法名 → JSON 返回值（每次调用深拷贝）；
  * "raise":   {"_run_smoke_check": {"type": "RuntimeError", "message": "..."}}

未声明的属性访问回退嵌套替身（Happy-Path：任意深度可用、调用返回
status=200 响应对象、布尔上下文恒真）。复杂语义（状态机、时间推进）仍可
直接在本文件里写 Python——JSON 声明覆盖不到的部分才需要动代码。
"""
import builtins as _builtins
import copy as _copy
import threading as _threading


class _Response:
    """模拟 HTTP 响应对象：status 默认 200，其余属性按需挂。"""

    status = 200

    def __init__(self, **attributes):
        self.__dict__.update(attributes)

    def json(self):
        return {}

    def raise_for_status(self):
        return None


class AutoSelfStub:
    def __init__(self, overrides=None):
        object.__setattr__(self, "_overrides", dict(overrides or {}))

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        overrides = object.__getattribute__(self, "_overrides")
        if name in overrides:
            return overrides[name]
        stub = AutoSelfStub()
        object.__setattr__(self, name, stub)
        return stub

    def __call__(self, *args, **kwargs):
        return _Response()

    def __repr__(self):
        return "AutoSelfStub(<happy-path>)"


_DECLARATIVE_KEYS = ("attrs", "returns", "raise")


def _special_value(value):
    if value == "threading.Lock":
        return _threading.Lock()
    if value == "threading.RLock":
        return _threading.RLock()
    return value


def _apply_declarative(stub, args):
    """把声明式 args 落成 stub 实例属性。"""
    for dotted, value in (args.get("attrs") or {}).items():
        parts = [p for p in str(dotted).split(".") if p]
        node = stub
        for part in parts[:-1]:
            node = getattr(node, part)
        object.__setattr__(node, parts[-1], _special_value(value))
    for name, value in (args.get("returns") or {}).items():
        def _returned(_v=value):
            return _copy.deepcopy(_v)
        object.__setattr__(stub, str(name), _returned)
    for name, spec in (args.get("raise") or {}).items():
        if isinstance(spec, dict):
            exc_name = str(spec.get("type") or "RuntimeError")
            message = str(spec.get("message") or exc_name)
        else:
            exc_name, message = str(spec), str(name)
        cls = getattr(_builtins, exc_name, None)
        if not isinstance(cls, type) or not issubclass(cls, BaseException):
            raise ValueError(f"deps.self.args.raise.{name}: 未知的内置异常类型 {exc_name!r}")

        def _raised(_c=cls, _m=message):
            raise _c(_m)
        object.__setattr__(stub, str(name), _raised)


def make_self(args):
    """factory 入口：args 来自 entry.deps.self.args（JSON 声明式替身，见模块 docstring）。"""
    args = dict(args or {})
    plain = {k: v for k, v in args.items() if k not in _DECLARATIVE_KEYS}
    stub = AutoSelfStub(plain)
    _apply_declarative(stub, args)
    return stub
'''

def _ensure_self_stub(root, case_name: str) -> dict:
    """在工作区根 blackbox_stubs/ 下生成（或复用）self factory 替身骨架。

    该目录在 scene_loader.factory_allowed 中内置放行，无需修改 framework_config.json。
    """
    stub_dir = Path(root) / "blackbox_stubs"
    stub_dir.mkdir(parents=True, exist_ok=True)
    stub_path = stub_dir / f"self_{case_name}.py"
    if not stub_path.is_file():
        _atomic_write_text(stub_path, SELF_STUB_TEMPLATE)
    return {
        "module": f"blackbox_stubs/self_{case_name}.py",
        "factory": "make_self",
        "path": str(stub_path),
    }

_SAFE_ANNOTATION_TOKENS = {    "str", "int", "float", "bool", "list", "dict", "tuple", "set", "bytes",
    "frozenset", "object", "None", "Any", "Optional", "Union", "Sequence",
    "Mapping", "Iterable", "List", "Dict", "Tuple", "Set", "FrozenSet",
    "ByteString", "Text", "Callable", "Literal",
}

def _annotation_is_safe(annotation: str) -> bool:
    """只允许能用 JSON 字面量表达的参数注解，避免 AI 编造自定义对象。"""
    if not annotation:
        return True
    return set(re.findall(r"[A-Za-z_]\w*", annotation)) <= _SAFE_ANNOTATION_TOKENS

def _literal_assignment_names(tree: ast.Module) -> set[str]:
    """ast_function 后端真正会注入的模块级名字：字面量赋值、import、函数/类。"""
    names = set()
    for statement in tree.body:
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            for alias in statement.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(statement.name)
        elif isinstance(statement, ast.Assign):
            try:
                ast.literal_eval(statement.value)
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                continue
            for target in statement.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            if statement.value is not None:
                try:
                    ast.literal_eval(statement.value)
                except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                    continue
                names.add(statement.target.id)
    return names

def _declared_return_type(annotation: str) -> str | None:
    """把返回注解归一成基础类型名，用于核对 AI 的 return.type 断言。"""
    if not annotation:
        return None
    base = re.sub(r"\s*\|\s*None\b", "", annotation)
    base = re.sub(r"^(?:Optional|Union)\s*\[", "", base)
    first = re.split(r"[\[,\]]", base)[0].strip().lower()
    # AI 断言集合里 None 的类型名是 NoneType，注解 -> None 必须归一到同一口径。
    return "NoneType" if first == "none" else (first or None)

def _function_is_self_contained(fn: ast.AST, safe_globals: set[str]) -> bool:
    """函数只能引用内置名、自身参数/局部变量或后端会注入的模块级名字。"""
    local = set(dir(builtins)) | {fn.name} | safe_globals
    for node in ast.walk(fn):
        if isinstance(node, ast.arg):
            local.add(node.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            local.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                local.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            local.add(node.name)
    used = {
        node.id for node in ast.walk(fn)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    return not (used - local)


def _infer_self_stub_attrs(fn_node: ast.FunctionDef | ast.AsyncFunctionDef | None) -> dict:
    """静态扫描类方法体内的 self.<attr> 用法，推导声明式 deps.self.args.attrs 初值。"""
    if fn_node is None:
        return {}
    attrs: dict[str, object] = {}

    def _self_attr(node: ast.AST) -> str | None:
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in ("self", "cls")
            and not node.attr.startswith("__")
        ):
            return node.attr
        return None

    for node in ast.walk(fn_node):
        # with self.lock:
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                a = _self_attr(item.context_expr)
                if a:
                    attrs[a] = "threading.RLock"
        # self.retries > 0 / self.count + 1
        elif isinstance(node, ast.Compare):
            left_a = _self_attr(node.left)
            if left_a and left_a not in attrs and node.comparators:
                comp = node.comparators[0]
                if isinstance(comp, ast.Constant):
                    if isinstance(comp.value, bool):
                        attrs[left_a] = False
                    elif isinstance(comp.value, int):
                        attrs[left_a] = comp.value + 1 if comp.value >= 0 else 1
                    elif isinstance(comp.value, float):
                        attrs[left_a] = 1.0
                    elif isinstance(comp.value, str):
                        attrs[left_a] = comp.value or "sample"
        elif isinstance(node, ast.BinOp):
            for side, other in ((node.left, node.right), (node.right, node.left)):
                a = _self_attr(side)
                if a and a not in attrs and isinstance(other, ast.Constant):
                    if isinstance(other.value, int) and not isinstance(other.value, bool):
                        attrs[a] = 1
                    elif isinstance(other.value, float):
                        attrs[a] = 1.0
                    elif isinstance(other.value, str):
                        attrs[a] = "sample"
        # self.cfg.get(...) / self.items.append(...) / self.name.strip()
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            a = _self_attr(node.func.value)
            if a and a not in attrs:
                m = node.func.attr
                if m in ("get", "keys", "values", "items", "setdefault", "update"):
                    attrs[a] = {}
                elif m in ("append", "extend", "pop", "sort"):
                    attrs[a] = []
                elif m in ("strip", "lstrip", "rstrip", "split", "lower", "upper", "startswith", "endswith", "replace"):
                    attrs[a] = "sample"
        # len(self.items)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len" and node.args:
            a = _self_attr(node.args[0])
            if a and a not in attrs:
                attrs[a] = []
        # for x in self.items:
        elif isinstance(node, ast.For):
            a = _self_attr(node.iter)
            if a and a not in attrs:
                attrs[a] = []
    return attrs
