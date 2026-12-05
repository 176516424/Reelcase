"""Python 源码静态分析（AST）——净室实现。

对标 KeelTest 的 resources/python/ast_analyzer.py：
提取函数签名、类、依赖、异常分支、构造类型等，输出结构化 JSON 供规划/生成阶段使用。
不执行用户代码，纯 ast 解析。
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field, asdict
from pathlib import Path


@dataclass
class ParamInfo:
    name: str
    annotation: str = ""
    default: str = ""
    kind: str = "positional"


@dataclass
class FunctionInfo:
    name: str
    qualname: str
    line: int
    params: list[ParamInfo] = field(default_factory=list)
    returns: str = ""
    is_method: bool = False
    is_async: bool = False
    decorators: list[str] = field(default_factory=list)
    raises: list[str] = field(default_factory=list)
    exception_handlers: list[str] = field(default_factory=list)
    constructs: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    docstring: str = ""


@dataclass
class ClassInfo:
    name: str
    line: int
    bases: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)


@dataclass
class Analysis:
    path: str
    module_imports: list[str] = field(default_factory=list)
    from_imports: list[str] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    functions: list[FunctionInfo] = field(default_factory=list)
    module_level_names: list[str] = field(default_factory=list)
    uses_pydantic: bool = False
    uses_fastapi: bool = False
    uses_django: bool = False
    uses_async: bool = False
    lines: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)


def _unparse(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _decorator_name(d: ast.expr) -> str:
    if isinstance(d, ast.Call):
        return _unparse(d.func)
    return _unparse(d)


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str):
        self.result = Analysis(path=path)
        self._class_stack: list[str] = []

    def visit_Import(self, node: ast.Import):
        for a in node.names:
            self.result.module_imports.append(a.name if a.asname is None
                                              else f"{a.name} as {a.asname}")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        mod = node.module or ""
        for a in node.names:
            self.result.from_imports.append(f"{mod}.{a.name}" if mod else a.name)
            if mod.startswith("pydantic"):
                self.result.uses_pydantic = True
            if mod.startswith("fastapi"):
                self.result.uses_fastapi = True
            if mod.startswith("django"):
                self.result.uses_django = True
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef):
        qn = ".".join(self._class_stack + [node.name])
        self.result.classes.append(ClassInfo(
            name=node.name,
            line=node.lineno,
            bases=[_unparse(b) for b in node.bases],
            methods=[n.name for n in node.body
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))],
        ))
        self.result.module_level_names.append(node.name)
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef):
        qn = ".".join(self._class_stack + [node.name])
        is_async = isinstance(node, ast.AsyncFunctionDef)
        if is_async:
            self.result.uses_async = True

        params: list[ParamInfo] = []
        args = node.args
        defaults = list(args.defaults)
        pos = args.posonlyargs + args.args
        # 默认值右对齐
        offset = len(pos) - len(defaults)
        for i, a in enumerate(pos):
            d = defaults[i - offset] if i >= offset else None
            params.append(ParamInfo(
                name=a.arg,
                annotation=_unparse(a.annotation),
                default=_unparse(d),
                kind="positional-only" if a in args.posonlyargs else "positional",
            ))
        for a, d in zip(args.kwonlyargs, args.kw_defaults):
            params.append(ParamInfo(a.arg, _unparse(a.annotation), _unparse(d), "keyword-only"))
        if args.vararg:
            params.append(ParamInfo("*" + args.vararg.arg, _unparse(args.vararg.annotation), "", "var-args"))
        if args.kwarg:
            params.append(ParamInfo("**" + args.kwarg.arg, _unparse(args.kwarg.annotation), "", "var-kw"))

        raises: list[str] = []
        handlers: list[str] = []
        constructs: list[str] = []
        calls: list[str] = []

        for sub in ast.walk(node):
            if isinstance(sub, ast.Raise):
                raises.append(_unparse(sub.exc) or "bare-raise")
            elif isinstance(sub, ast.ExceptHandler):
                h = _unparse(sub.type) or "bare-except"
                if h not in handlers:
                    handlers.append(h)
            elif isinstance(sub, ast.Call):
                f = _unparse(sub.func)
                if f:
                    calls.append(f)
                # 构造 Pydantic 模型 / 常见类型
                if ("Model" in f or "Settings" in f or f in ("BaseModel", "datetime", "Decimal")):
                    constructs.append(f)

        info = FunctionInfo(
            name=node.name,
            qualname=qn,
            line=node.lineno,
            params=params,
            returns=_unparse(node.returns),
            is_method=bool(self._class_stack),
            is_async=is_async,
            decorators=[_decorator_name(d) for d in node.decorator_list],
            raises=list(dict.fromkeys(raises)),
            exception_handlers=handlers,
            constructs=list(dict.fromkeys(constructs)),
            calls=list(dict.fromkeys(calls)),
            docstring=(ast.get_docstring(node) or "")[:500],
        )
        self.result.functions.append(info)
        if not self._class_stack:
            self.result.module_level_names.append(node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef):
        self._function(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef):
        self._function(node)
        self.generic_visit(node)


def analyze_source(source: str, path: str = "<string>") -> Analysis:
    tree = ast.parse(source, filename=path)
    v = _Visitor(path)
    v.visit(tree)
    v.result.lines = len(source.splitlines())
    return v.result


def analyze_file(path: str | Path) -> Analysis:
    p = Path(path)
    source = p.read_text(encoding="utf-8", errors="replace")
    return analyze_source(source, str(p))


def analyze_project(root: str | Path, max_files: int = 200) -> dict:
    """扫描项目下所有 .py 文件，输出项目级摘要（供规划阶段用）。"""
    root = Path(root)
    files: list[dict] = []
    for p in sorted(root.rglob("*.py")):
        if any(part in {".git", "__pycache__", ".venv", "venv", "node_modules"}
               for part in p.parts):
            continue
        if len(files) >= max_files:
            break
        try:
            a = analyze_file(p)
            files.append({
                "path": str(p.relative_to(root)),
                "classes": [c.name for c in a.classes],
                "functions": [f.qualname for f in a.functions],
                "imports": a.module_imports[:20],
                "lines": a.lines,
            })
        except (SyntaxError, OSError):
            continue
    return {
        "root": str(root),
        "python_files": len(files),
        "files": files,
        "top_level_modules": sorted({Path(f["path"]).stem for f in files}),
    }


def cli(args: list[str]) -> int:
    if not args:
        print("用法：reelcase analyze <file.py|project_dir> [--json]", file=sys.stderr)
        return 2
    target = args[0]
    p = Path(target)
    if p.is_dir():
        data = analyze_project(p)
    elif p.is_file():
        data = analyze_file(p).to_dict()
    else:
        print(f"路径不存在：{target}", file=sys.stderr)
        return 2
    if "--json" in args:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        if "functions" in data:
            print(f"文件：{data['path']}（{data['lines']} 行）")
            print(f"导入：{', '.join(data['module_imports']) or '无'}")
            print(f"类：{', '.join(c['name'] for c in data['classes']) or '无'}")
            print(f"函数（{len(data['functions'])}）：")
            for f in data["functions"]:
                sig = ", ".join(f"{p2['name']}: {p2['annotation'] or '?'}" for p2 in f["params"])
                raises = f" raises={f['raises']}" if f["raises"] else ""
                print(f"  L{f['line']:<4} {f['qualname']}({sig}) -> {f['returns'] or '?'}{raises}")
        else:
            print(f"项目：{data['root']} — {data['python_files']} 个 Python 文件")
            for f in data["files"][:30]:
                print(f"  {f['path']}: {', '.join(f['functions'][:5])}")
    return 0


import sys  # noqa: E402  (cli 使用)
