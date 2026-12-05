"""静态校验器 —— 净室实现 KeelTest 的 5 类校验。

对标 KeelTest out/generator/validators/*：
- structure: 测试函数/类结构、fixture 位置
- assertion: 脆弱断言、可疑断言
- mocking: MagicMock 误用、placeholder 模块名
- semantic: 异常测试、类型混淆、datetime 遮蔽
- anti_cheat: 反作弊（改源码/删断言/改测试数据骗过测试）

不执行代码，纯 AST + 正则。
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass


@dataclass
class Issue:
    severity: str       # error / warning
    category: str
    message: str
    line: int = 0

    def __str__(self) -> str:
        loc = f" L{self.line}" if self.line else ""
        return f"[{self.severity.upper()}/{self.category}]{loc} {self.message}"


class Validator:
    def __init__(self):
        self.issues: list[Issue] = []

    def add(self, severity: str, category: str, message: str, line: int = 0):
        self.issues.append(Issue(severity, category, message, line))

    def validate(self, test_source: str, original_source: str = "") -> list[Issue]:
        self.issues = []
        self._syntax(test_source)
        try:
            tree = ast.parse(test_source)
        except SyntaxError:
            return self.issues
        self._structure(tree, test_source)
        self._assertion(tree, test_source)
        self._mocking(tree, test_source)
        self._semantic(tree, test_source)
        self._anti_cheat(tree, test_source, original_source)
        return self.issues

    # ---- 1. 语法 ----
    def _syntax(self, src: str):
        try:
            ast.parse(src)
        except SyntaxError as e:
            self.add("error", "syntax", f"语法错误：{e.msg}", e.lineno or 0)

    # ---- 2. 结构 ----
    def _structure(self, tree: ast.AST, src: str):
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if (isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and any(_is_fixture(d) for d in item.decorator_list)):
                        self.add("warning", "structure",
                                 "不要在测试类内定义 @pytest.fixture；改为模块级 fixture。",
                                 item.lineno)
        # 是否至少有一个测试函数
        tests = [n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name.startswith("test_")]
        if not tests:
            self.add("error", "structure", "没有找到任何 test_* 函数。")

    # ---- 3. 断言 ----
    def _assertion(self, tree: ast.AST, src: str):
        # AST 判定恒真断言：覆盖 assert (True) / assert 1==1 / assert bool(1)
        # 等子串匹配漏掉的写法；只折叠常量，不执行任何求值。
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                value = _constant_value(node.test)
                if value is not _UNKNOWN and value:
                    self.add("error", "assertion",
                             "恒真断言（常量表达式恒为真）无意义。", node.lineno)
        # pytest.raises 未用 match 时提示（仅 warning）
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node.func) == "pytest.raises":
                if not node.keywords and node.args:
                    self.add("warning", "assertion",
                             "pytest.raises 建议加 match= 断言异常消息，避免误判。", node.lineno)

    # ---- 4. Mock ----
    def _mocking(self, tree: ast.AST, src: str):
        if "your_module" in src:
            for i, line in enumerate(src.splitlines(), 1):
                if "your_module" in line:
                    self.add("error", "mocking", "占位模块名 your_module 未替换为真实模块。", i)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = _call_name(node.func)
                if name.endswith("MagicMock") or name == "MagicMock":
                    for kw in node.keywords:
                        if kw.arg == "name":
                            self.add("warning", "mocking",
                                     "MagicMock(name=...) 的 name 是 mock 内部标识，不是被 mock 对象名。",
                                     node.lineno)
                if name in ("patch", "mock.patch"):
                    for a in node.args:
                        if isinstance(a, ast.Constant) and isinstance(a.value, str) and "your_" in a.value:
                            self.add("error", "mocking", "patch 目标含占位前缀 your_。", node.lineno)
        if "mocker" in src and re.search(r"\bmocker\b", src):
            self.add("warning", "mocking",
                     "检测到 mocker fixture（pytest-mock），本项目未声明依赖 pytest-mock。")

    # ---- 5. 语义 ----
    def _semantic(self, tree: ast.AST, src: str):
        # exception as string
        if re.search(r"pytest\.raises\(\s*['\"]", src):
            for i, line in enumerate(src.splitlines(), 1):
                if re.search(r"pytest\.raises\(\s*['\"]", line):
                    self.add("error", "semantic", "pytest.raises 参数是字符串而非异常类型。", i)
        # datetime 遮蔽
        if "from datetime import datetime" in src and re.search(r"datetime\.datetime\(", src):
            self.add("error", "semantic",
                     "from datetime import datetime 会遮蔽模块；datetime.datetime() 将失败。")
        # try/except 代替 pytest.raises
        for node in ast.walk(tree):
            if isinstance(node, ast.Try):
                self.add("warning", "semantic",
                         "用 try/except 测试异常；建议改用 pytest.raises()。", node.lineno)

    # ---- 6. 反作弊（KeelTest 的核心设计） ----
    def _anti_cheat(self, tree: ast.AST, test_src: str, original_src: str):
        # 测试中不得重新定义被测函数（同名 def）
        if original_src:
            try:
                orig = ast.parse(original_src)
                orig_funcs = {n.name for n in ast.walk(orig)
                              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
                for node in ast.walk(tree):
                    if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and node.name in orig_funcs and not node.name.startswith("test_")):
                        self.add("error", "anti_cheat",
                                 f"测试中重新定义了被测函数 {node.name}()，等于替换了真实实现。",
                                 node.lineno)
            except SyntaxError:
                pass
        # 删除/注释掉断言的痕迹
        for i, line in enumerate(test_src.splitlines(), 1):
            if re.search(r"#\s*assert\b", line):
                self.add("error", "anti_cheat", "被注释掉的断言——不得通过删断言让测试通过。", i)
        # 修改被测对象的明显痕迹
        if re.search(r"monkeypatch\.setattr\([^,]+,\s*['\"](\w+)['\"]", test_src):
            # 只提示，因为合理 mock 也会用 setattr
            self.add("warning", "anti_cheat",
                     "检查 monkeypatch.setattr 是否改变了被测函数的真实行为（允许 mock 依赖，不改被测逻辑）。")


_UNKNOWN = object()


def _constant_value(node: ast.AST):
    """在 AST 层折叠纯常量表达式；不可折叠返回 _UNKNOWN（绝不执行代码）。"""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
        value = _constant_value(node.operand)
        if value is _UNKNOWN:
            return _UNKNOWN
        try:
            if isinstance(node.op, ast.Not):
                return not value
            return -value if isinstance(node.op, ast.USub) else +value
        except TypeError:
            return _UNKNOWN
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
        values = [_constant_value(v) for v in node.values]
        if any(v is _UNKNOWN for v in values):
            return _UNKNOWN
        try:
            return (all(values) if isinstance(node.op, ast.And) else any(values))
        except TypeError:
            return _UNKNOWN
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
        left = _constant_value(node.left)
        right = _constant_value(node.comparators[0])
        if left is _UNKNOWN or right is _UNKNOWN:
            return _UNKNOWN
        op = node.ops[0]
        try:
            if isinstance(op, ast.Eq):
                return left == right
            if isinstance(op, ast.NotEq):
                return left != right
            if isinstance(op, ast.Lt):
                return left < right
            if isinstance(op, ast.LtE):
                return left <= right
            if isinstance(op, ast.Gt):
                return left > right
            if isinstance(op, ast.GtE):
                return left >= right
        except TypeError:
            return _UNKNOWN
        return _UNKNOWN
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "bool" and len(node.args) == 1 and not node.keywords):
        value = _constant_value(node.args[0])
        if value is not _UNKNOWN:
            try:
                return bool(value)
            except TypeError:
                return _UNKNOWN
    return _UNKNOWN


def _is_fixture(d: ast.expr) -> bool:
    n = _call_name(d)
    return "fixture" in n


def _call_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _call_name(node.func)
    return ""


def validate(test_source: str, original_source: str = "") -> list[Issue]:
    return Validator().validate(test_source, original_source)


def format_issues(issues: list[Issue]) -> str:
    if not issues:
        return "✅ 静态校验通过（无问题）"
    errors = [i for i in issues if i.severity == "error"]
    warns = [i for i in issues if i.severity == "warning"]
    lines = [f"静态校验：{len(errors)} 个错误，{len(warns)} 个警告"]
    for i in errors + warns:
        lines.append("  " + str(i))
    return "\n".join(lines)
