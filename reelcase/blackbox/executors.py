"""三种执行后端：ast_function / import_call / subprocess。

ast_function 只读读取目标源码：ast.parse 定位 FunctionDef -> 单独 compile 成新
Module -> 在隔离 namespace 里注入顶层依赖与 deps -> exec（装饰器此时求值）-> 调用。
严禁 import 目标模块，严禁把函数体复制进框架。
"""
from __future__ import annotations

from . import paths

import ast
import asyncio
import builtins
import functools
import importlib.util
import inspect
import os
import signal
import subprocess
import sys
import threading
import types
from contextlib import contextmanager
from pathlib import Path


# 子进程输出采集上限：超限只保留前缀并记 warning，不让内存/pipe 被大输出撑爆。
_MAX_SUBPROCESS_OUTPUT = 4 * 1024 * 1024


def resolve_path(path, root):
    candidate = Path(path)
    return candidate if candidate.is_absolute() else Path(root) / candidate


def base_result():
    return {
        "return_value": None,
        "exception": None,
        "stdout": "",
        "stderr": "",
        "return_code": None,
        "timed_out": False,
        "stdout_detached": False,
        "warnings": [],
    }


def exc_info(exc):
    info = {
        "type": type(exc).__name__,
        "message": str(exc),
        "framework_error": False,
    }
    # v0.16.0：附带调用栈（文件/行号/函数/源码行），让报告能显示"哪行、什么
    # 内容报错"。AST 后端 compile 用真实源码路径，行号直接对应源文件。
    # 异常路径才导入 traceback，且只读源码失败时静默留空，不影响主流程。
    try:
        import traceback as _tb
        frames = []
        for frame in _tb.extract_tb(exc.__traceback__)[-8:]:
            line = (frame.line or "").strip()
            if not line and frame.filename and not frame.filename.startswith("<"):
                try:
                    with open(frame.filename, encoding="utf-8", errors="replace") as fh:
                        for i, text in enumerate(fh, 1):
                            if i == frame.lineno:
                                line = text.strip()
                                break
                except OSError:
                    pass
            frames.append({
                "file": frame.filename,
                "line": frame.lineno,
                "function": frame.name,
                "source": line,
            })
        info["traceback"] = frames
    except Exception:  # noqa: BLE001 - 追踪信息是增强项，失败不影响报告
        info["traceback"] = []
    return info


# 顶层依赖注入清单：最近一次 ast_function 运行的追溯信息，供报告生成器读取。
_INJECTION_NOT_LITERAL = object()
_LAST_INJECTION = {}


def get_last_injection():
    """返回最近一次顶层依赖注入清单的副本（报告生成用）。"""
    return {
        "constants": [dict(item) for item in _LAST_INJECTION.get("constants", [])],
        "imports": [dict(item) for item in _LAST_INJECTION.get("imports", [])],
        "assignments": [dict(item) for item in _LAST_INJECTION.get("assignments", [])],
        "refs": list(_LAST_INJECTION.get("refs", [])),
    }


def _literal_value(node):
    """递归判定字面量常量，只读取 Constant / tuple / list / dict / set。

    遇到任何其他表达式（包括调用、推导式、运算）返回哨兵，绝不执行任意代码。
    """
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        values = []
        for element in node.elts:
            value = _literal_value(element)
            if value is _INJECTION_NOT_LITERAL:
                return _INJECTION_NOT_LITERAL
            values.append(value)
        try:
            if isinstance(node, ast.Tuple):
                return tuple(values)
            if isinstance(node, ast.List):
                return values
            return set(values)
        except TypeError:
            return _INJECTION_NOT_LITERAL
    if isinstance(node, ast.Dict):
        result = {}
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:  # ** 展开不是字面量
                return _INJECTION_NOT_LITERAL
            key = _literal_value(key_node)
            value = _literal_value(value_node)
            if key is _INJECTION_NOT_LITERAL or value is _INJECTION_NOT_LITERAL:
                return _INJECTION_NOT_LITERAL
            try:
                result[key] = value
            except TypeError:  # 不可哈希的键
                return _INJECTION_NOT_LITERAL
        return result
    return _INJECTION_NOT_LITERAL


def _allowed_dynamic_call(node, allowed_names):
    """动态赋值白名单：Name(...) / Module.Call(...)，且根名字在允许集合内。

    ``__import__`` 等形式明确拒绝——不能借顶层赋值执行任意副作用代码。
    """
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id != "__import__" and func.id in allowed_names
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id != "__import__" and func.value.id in allowed_names
    return False


def _inject_top_level(tree, namespace, path, result, allowed_names=None):
    """从目标文件顶层 AST 注入依赖，分三类（v0.8.0）：

    * 字面量常量：纯数据直接求值进 namespace，绝不执行任意代码；
    * import 语句：按源码顺序 exec（stub_imports 预装后缺失依赖命中桩模块）；
    * 简单动态赋值（v0.8.0 新增）：单 Name 目标、且值是白名单调用形式，如
      ``app = Flask(__name__)``（Flask 在 stub_imports/deps 允许集合内）。
      其它形式（如 ``x = __import__('os').system(...)``）记录 warning 后跳过，
      避免把“只读纯函数”的边界扩大成任意代码执行面。
    """
    allowed_names = set(allowed_names or ())
    constants = []
    imports = []
    assignments = []
    dynamic = []
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            if len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name):
                value = _literal_value(statement.value)
                if value is not _INJECTION_NOT_LITERAL:
                    namespace[statement.targets[0].id] = value
                    constants.append({"name": statement.targets[0].id, "value": value})
                else:
                    dynamic.append(statement)
        elif isinstance(statement, ast.AnnAssign):
            if isinstance(statement.target, ast.Name) and statement.value is not None:
                value = _literal_value(statement.value)
                if value is not _INJECTION_NOT_LITERAL:
                    namespace[statement.target.id] = value
                    constants.append({"name": statement.target.id, "value": value})
                else:
                    dynamic.append(statement)
        elif isinstance(statement, (ast.Import, ast.ImportFrom)):
            label = ast.unparse(statement)
            snippet = ast.Module(body=[statement], type_ignores=[])
            ast.fix_missing_locations(snippet)
            try:
                exec(compile(snippet, str(path), "exec"), namespace)
            except BaseException as exc:
                warning = f"顶层 import 失败: {label} -> {type(exc).__name__}: {exc}"
                result["warnings"].append(warning)
                imports.append({"statement": label, "status": "failed", "warning": warning})
                # SystemExit/KeyboardInterrupt 属于 BaseException，不能穿透进程。
                if not isinstance(exc, Exception):
                    result["exception"] = exc_info(exc)
            else:
                imports.append({"statement": label, "status": "ok", "warning": ""})
    for statement in dynamic:
        label = ast.unparse(statement)
        value = statement.value
        if not _allowed_dynamic_call(value, allowed_names):
            warning = f"顶层赋值未放行（非白名单调用形式）: {label} -> 已跳过"
            result["warnings"].append(warning)
            assignments.append({"statement": label, "status": "skipped", "warning": warning})
            continue
        snippet = ast.Module(body=[statement], type_ignores=[])
        ast.fix_missing_locations(snippet)
        try:
            exec(compile(snippet, str(path), "exec"), namespace)
        except BaseException as exc:
            warning = f"顶层赋值失败: {label} -> {type(exc).__name__}: {exc}"
            result["warnings"].append(warning)
            assignments.append({"statement": label, "status": "failed", "warning": warning})
            if not isinstance(exc, Exception):
                result["exception"] = exc_info(exc)
        else:
            assignments.append({"statement": label, "status": "ok", "warning": ""})
    return {"constants": constants, "imports": imports, "assignments": assignments}


def _resolve_input(value, dep_objects):
    """解析入参里的引用形状，把替身对象/录制数据绑到函数入参。

    JSON 无法表达任意 Python 对象（runner / logger / config 等）。
    场景可在 inputs 里写 {\"$dep\": \"<替身全局名>\"}，框架从 deps 的 namespace 取真实对象注入。
    录制产生的 {\"$bytes\": base64} 形状解码回真实 bytes（recorder 约定，双向对称）。
    非该形状的值原样返回，完全向后兼容。
    """
    if isinstance(value, dict) and len(value) == 1:
        if "$dep" in value and isinstance(value["$dep"], str):
            name = value["$dep"]
            if dep_objects is None or name not in dep_objects:
                raise KeyError(f"inputs.$dep 引用了不存在的替身: {name!r}")
            return dep_objects[name]
        if "$bytes" in value and isinstance(value["$bytes"], str):
            import base64 as _b64
            try:
                return _b64.b64decode(value["$bytes"])
            except (ValueError, TypeError):
                return value
    return value


def _call_function(fn, scenario, dep_objects=None):
    from . import framework_presets  # noqa: PLC0415

    inputs = scenario.get("inputs") or {}
    order = scenario.get("input_order") or []
    resolved = {key: _resolve_input(value, dep_objects) for key, value in inputs.items()}
    resolved = framework_presets.coerce_call_inputs(fn, resolved)
    args = [resolved[key] for key in order]
    kwargs = {key: value for key, value in resolved.items() if key not in order}
    ret = fn(*args, **kwargs)
    if inspect.isawaitable(ret):
        return asyncio.run(ret)
    return ret


def _invoke(fn, scenario, result, dep_objects=None, *, stop_on_call=False):
    try:
        if stop_on_call:
            breakpoint()  # noqa: T100 - 调试模式显式在进入目标函数前中断
        result["return_value"] = _call_function(fn, scenario, dep_objects)
    except BaseException as exc:  # noqa: BLE001 - 需要把业务异常作为数据返回
        result["exception"] = exc_info(exc)
    return result


def _target_timeout(scenario, config):
    """场景 target.timeout 优先，否则用 framework_config.json 的 default_timeout。

    语义边界：只覆盖“目标函数调用”这一段（含进程内守护线程 / 子进程进程组）。
    不覆盖 factory 展开、顶层 import/赋值 exec、AST 解析与模块加载——这些来自
    allowlist 但仍是可执行代码，由各自的软超时/看门狗负责；若确实卡死，需由
    caller 进程级超时兜底。result.warnings 会提示这一边界。
    """
    timeout = (scenario.get("target") or {}).get("timeout")
    if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0:
        return timeout
    return config.get("default_timeout", 30)


def _invoke_with_timeout(fn, scenario, result, dep_objects, timeout):
    """只给目标函数调用套守护线程超时，不包 AST 解析/模块 exec/deps 工厂。

    诚实边界：守护线程无法强杀；超时后后台调用可能仍在运行。隔离上下文
    （net_guard / env / stub）由调用方的 with 块管理，会随本函数返回而退出，
    因此后台线程可能在无隔离状态下继续运行——框架无法在进程内强制延长这些
    上下文的生命周期而不阻塞报告。这里至少保证主线程不再读取后台线程可能
    并发写入的 result：工作线程只写自己的私有字典，未超时才拷回报告；超时
    则直接标记，避免竞态读到半成品数据。
    """
    # S-Run-5 的诚实边界：target.timeout 只覆盖目标调用这一段。
    result["warnings"].append(
        "target.timeout 只覆盖目标函数调用，不覆盖 factory 展开与顶层 import/赋值 exec；"
        "factory 由 framework_config.json 的 factory_timeout 软超时兜底。"
    )
    thread_result = {}
    thread = threading.Thread(
        target=_invoke, args=(fn, scenario, thread_result, dep_objects), daemon=True
    )
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        detail = (
            f"目标函数调用超过 {timeout} 秒，已返回超时报告；"
            "守护线程无法强杀，后台调用可能仍在运行（且隔离上下文已退出）"
        )
        result["exception"] = {
            "type": "TimeoutExpired",
            "message": detail,
            "detail": detail,
            "framework_error": False,
        }
        result["timed_out"] = True
        result["warnings"].append(
            "超时后不再读取守护线程的 result；net_guard/env/stub 上下文可能已退出，"
            "后台调用的真实外连或写盘不受框架隔离承诺保护。"
        )
    else:
        # 线程已结束，私有字典不再被写入，可以安全并入报告。
        result.update(thread_result)
    return result


# 注入顺序（W1）：env / deps 必须在 exec_module 之前就绪，才能拦住模块顶层副作用。
_MISSING = object()


@contextmanager
def _temporary_env(env):
    """把场景 env 注入 os.environ，退出时精确恢复（含删除原本不存在的键）。"""
    values = env or {}
    saved = {str(key): os.environ.get(str(key), _MISSING) for key in values}
    for key, value in values.items():
        os.environ[str(key)] = str(value)
    try:
        yield
    finally:
        for key, previous in saved.items():
            if previous is _MISSING:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


def _preinstall_substitutes(module, substitutes, saved_modules):
    """在 exec_module 之前把替身装到模块对象。

    简单名字直接 setattr 到即将 exec 的模块；点分模块路径（如 storage.Client）
    另建替身模块并预置 sys.modules，使模块顶层的 import / 属性访问命中替身，
    而不是真实依赖。sys.modules 的原有条目由 _restore_modules 精确恢复。
    """
    dotted = {}
    for name, substitute in (substitutes or {}).items():
        if not isinstance(name, str):
            continue
        if "." not in name:
            setattr(module, name, substitute)
            continue
        parts = name.split(".")
        dotted.setdefault(parts[0], []).append((parts[1:], substitute))

    for root_name, members in dotted.items():
        fake_root = types.ModuleType(root_name)
        for parts, substitute in members:
            holder = fake_root
            for part in parts[:-1]:
                child = getattr(holder, part, None)
                if not isinstance(child, types.ModuleType):
                    child = types.ModuleType(f"{root_name}.{part}")
                    setattr(holder, part, child)
                holder = child
            setattr(holder, parts[-1], substitute)
        saved_modules[root_name] = sys.modules.get(root_name, _MISSING)
        sys.modules[root_name] = fake_root
        setattr(module, root_name, fake_root)


def _restore_modules(saved_modules):
    """exec 窗口结束后恢复 sys.modules，避免污染宿主进程。"""
    for name, previous in saved_modules.items():
        if previous is _MISSING:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous


def _load_names(node):
    """收集节点内所有 Load 上下文的 Name（含装饰器、默认值、注解）。"""
    names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            names.add(sub.id)
    return names


def _include_refs(tree, node, target_symbol):
    """include_refs：从目标文件顶层抽出被引用的函数/类闭包（仅同文件，保序）。

    08 的做法是抽五个函数；这里做成可选开关，按引用关系定界：目标函数直接或
    间接引用的同文件顶层 FunctionDef/AsyncFunctionDef/ClassDef 一并注入，
    跨文件 import 的符号不在覆盖范围（那是 fakes 的职责）。
    v0.8.0 起目标可以是类体方法（node 为方法节点，引用闭包照常按顶层符号
    提取）；方法内经 self 调用的兄弟方法不属于闭包——那是 self 替身的职责。
    返回 (included_defs, included_names)。
    """
    top_defs = {}
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            top_defs.setdefault(statement.name, statement)
    order = {name: index for index, name in enumerate(top_defs)}
    included = []
    included_names = set()
    queue = _load_names(node) - {target_symbol}
    while queue:
        name = queue.pop()
        definition = top_defs.get(name)
        if definition is None or name in included_names:
            continue
        included.append(definition)
        included_names.add(name)
        queue |= _load_names(definition) - {name} - included_names
    included.sort(key=lambda item: order[item.name])
    return included, included_names


def _run_ast_function(scenario, deps, config, root, *, debug_mode=False, stop_on_call=False, ast_override_node=None):
    global _LAST_INJECTION
    from . import import_stubs  # noqa: PLC0415

    target = scenario["target"]
    path = resolve_path(target["path"], root).resolve()
    source = path.read_bytes()  # 只读，框架不写目标文件
    text = source.decode("utf-8")
    tree = ast.parse(text, filename=str(path))
    symbol = target["symbol"]

    node = None
    owner_class = None
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name == symbol:
            node = statement
            break
    if node is None:
        # v0.8.0：类体方法（一层嵌套类）查找。方法以普通函数形式抽取执行，
        # self/cls 接收者由 deps 替身自动绑定（仅当首参名为 self/cls 且替身存在）。
        for statement in tree.body:
            if not isinstance(statement, ast.ClassDef):
                continue
            for item in statement.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                    node = item
                    owner_class = statement.name
                    break
            if node is not None:
                break
    if node is None:
        raise LookupError(f"目标源码中未找到函数 {symbol}")
    if ast_override_node is not None:
        node = ast_override_node

    result = base_result()
    namespace = {
        "__name__": "__blackbox_ast__",
        "__file__": str(path),
        "__builtins__": builtins,
    }
    stub_names = target.get("stub_imports") or []
    with import_stubs.stub_modules(stub_names):
        # env 在目标调用前注入，返回（含超时）后精确恢复，进程内后端与 subprocess 同口径。
        with _temporary_env(scenario.get("env")):
            # dataclasses 等装饰器会经 sys.modules[cls.__module__].__dict__ 解析字符串注解
            # （from __future__ import annotations 的文件必然走这条路径），因此 exec 窗口内
            # 把隔离 namespace 注册为临时模块，退出时恢复原状。
            module_key = "__blackbox_ast__"
            saved_module = sys.modules.get(module_key)
            temp_module = types.ModuleType(module_key)
            temp_module.__dict__.update(namespace)
            sys.modules[module_key] = temp_module
            try:
                # 函数默认参数等在 exec 函数定义时求值，必须先注入顶层依赖。
                # 动态赋值只放行白名单名字（stub_imports + 显式替身），避免
                # 顶层任意代码借赋值表达式执行。
                allowed = set(stub_names) | set(deps.substitutes())
                _LAST_INJECTION = _inject_top_level(
                    tree, namespace, path, result, allowed_names=allowed
                )
                # include_refs：把同文件被引用的函数/类闭包一并进行 namespace（deps 之后、
                # 目标函数之前注入，因此显式声明的替身优先级更高，可覆盖同名闭包）。
                if target.get("include_refs"):
                    included_defs, included_names = _include_refs(tree, node, symbol)
                    if included_defs:
                        module = ast.Module(body=included_defs, type_ignores=[])
                        ast.fix_missing_locations(module)
                        exec(compile(module, str(path), "exec"), namespace)
                    _LAST_INJECTION["refs"] = sorted(included_names)
                # deps 必须在 exec 函数定义之前注入：装饰器（如 @app.route / @_serialize_renewal）
                # 在 exec 时即求值；显式声明的替身同样覆盖同名的字面量常量与闭包。
                namespace.update(deps.substitutes())

                module = ast.Module(body=[node], type_ignores=[])
                ast.fix_missing_locations(module)
                code = compile(module, str(path), "exec")
                try:
                    exec(code, namespace)  # 执行的是目标源码 AST，不是场景字段
                except BaseException as exc:
                    if isinstance(exc, Exception):
                        raise
                    # 默认参数/装饰器等在 exec 期求值时可能抛 SystemExit/
                    # KeyboardInterrupt；它们不属于 Exception，穿透会直接终止
                    # bridge 进程（且 SystemExit(None) 退出码为 0，假绿）。
                    result["exception"] = exc_info(exc)
                    result["warnings"].append(
                        f"目标顶层 exec 抛出 {type(exc).__name__}，已转为结构化错误（进程不退出）"
                    )
                    return result
            finally:
                if saved_module is None:
                    sys.modules.pop(module_key, None)
                else:
                    sys.modules[module_key] = saved_module
            fn = namespace[symbol]
            substitutes = deps.substitutes()
            # v0.8.0：类体方法的接收者绑定。仅当目标来自类体、首参名为 self/cls
            # 且 deps 提供了同名替身时，把替身对象绑定为首参；模块级函数不受影响
            # （替身仍走全局命名空间注入，避免改变既有入参语义）。
            params = node.args.args
            first = params[0].arg if params else None
            if owner_class and first in ("self", "cls") and first in substitutes:
                fn = functools.partial(fn, substitutes[first])
            if debug_mode:
                return _invoke(fn, scenario, result, substitutes, stop_on_call=stop_on_call)
            return _invoke_with_timeout(
                fn, scenario, result, substitutes, _target_timeout(scenario, config)
            )


def _run_import_call(scenario, deps, config, root, *, debug_mode=False, stop_on_call=False):
    from . import import_stubs  # noqa: PLC0415

    target = scenario["target"]
    path = resolve_path(target["path"], root).resolve()
    spec = importlib.util.spec_from_file_location("_blackbox_target_", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载目标模块: {path}")
    module = importlib.util.module_from_spec(spec)
    parent = str(path.parent)
    inserted = parent not in sys.path
    if inserted:
        sys.path.insert(0, parent)
    substitutes = deps.substitutes()
    result = base_result()
    saved_modules = {}
    # exec 前必须把目标模块注册进 sys.modules：dataclass / typing 在
    # exec_module 期间会按 cls.__module__ 回查 sys.modules 解析字符串注解，
    # 未注册时 sys.modules.get() 返回 None 直接 AttributeError。
    registered = False
    if "_blackbox_target_" not in sys.modules:
        sys.modules["_blackbox_target_"] = module
        registered = True
    try:
        # W1：先注入 env / deps（含 stub_imports 桩模块），再 exec_module——
        # 模块顶层副作用才能命中替身。
        with import_stubs.stub_modules(target.get("stub_imports") or []):
            with _temporary_env(scenario.get("env")):
                try:
                    _preinstall_substitutes(module, substitutes, saved_modules)
                    spec.loader.exec_module(module)
                except BaseException as exc:
                    if isinstance(exc, Exception):
                        raise
                    result["exception"] = exc_info(exc)
                    result["warnings"].append(
                        f"目标模块顶层 exec 抛出 {type(exc).__name__}，已转为结构化错误（进程不退出）"
                    )
                    return result
                finally:
                    _restore_modules(saved_modules)
                # exec 之后重申简单替身：模块顶层若重新绑定同名全局，调用期仍用替身。
                for name, substitute in substitutes.items():
                    if isinstance(name, str) and "." not in name:
                        setattr(module, name, substitute)
                if debug_mode:
                    return _invoke(
                        getattr(module, target["symbol"]),
                        scenario,
                        result,
                        substitutes,
                        stop_on_call=stop_on_call,
                    )
                return _invoke_with_timeout(
                    getattr(module, target["symbol"]),
                    scenario,
                    result,
                    substitutes,
                    _target_timeout(scenario, config),
                )
    finally:
        if registered:
            sys.modules.pop("_blackbox_target_", None)
        if inserted and parent in sys.path:
            sys.path.remove(parent)


def _spawn_new_group_kwargs():
    """让子进程自成进程组：POSIX start_new_session，Windows 新进程组 + 无窗口。

    Windows 上不能用 subprocess.run(timeout=)：它超时后 kill 直接子进程，再
    无超时地二次 communicate()，会被仍持有管道写端的孙进程永久拖住。
    """
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flags}
    return {"start_new_session": True}


def _terminate_process_group(proc):
    """超时后按进程组整体终止，杜绝孙进程残留与管道无超时等待。"""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
            )
        except Exception:
            pass  # taskkill 不可用/进程已退出时回退到直接 kill
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def _cap_output(text, result, channel):
    """大输出保护：超过上限则截断并记录 warning，不让内存被撑爆。"""
    if not text:
        return ""
    if len(text) <= _MAX_SUBPROCESS_OUTPUT:
        return text
    result["warnings"].append(
        f"子进程 {channel} 输出超过 {_MAX_SUBPROCESS_OUTPUT} 字符，已截断（保留前缀）。"
    )
    return text[:_MAX_SUBPROCESS_OUTPUT]

def _decode_timeout_output(output):
    """Normalize TimeoutExpired output, which may be bytes despite text=True."""
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output or ""


def _run_subprocess(scenario, config, root, *, debug_mode=False):
    target = scenario["target"]
    path = resolve_path(target["path"], root)
    argv = [str(arg) for arg in (target.get("argv") or [])]
    command = [sys.executable, str(path)] + argv

    env = os.environ.copy()
    env.update({str(k): str(v) for k, v in (scenario.get("env") or {}).items()})
    cwd = target.get("cwd") or str(root)
    timeout = None if debug_mode else _target_timeout(scenario, config)

    result = base_result()
    proc = None
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=cwd,
            **_spawn_new_group_kwargs(),
        )
        try:
            stdout, stderr = proc.communicate(
                input=scenario.get("stdin") or "", timeout=timeout
            )
        except subprocess.TimeoutExpired as exc:
            # communicate 已并发收完可用输出；超时后绝不无超时地二次 communicate。
            result["exception"] = exc_info(exc)
            result["timed_out"] = True
            result["warnings"].append(
                f"子进程超过 {timeout} 秒，已按进程组整体终止；"
                "孙进程持有的输出管道已丢弃，不再无超时等待。"
            )
            _terminate_process_group(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            result["stdout"] = _cap_output(
                _decode_timeout_output(exc.stdout), result, "stdout"
            )
            result["stderr"] = _cap_output(
                _decode_timeout_output(exc.stderr), result, "stderr"
            )
            return result
        result["stdout"] = _cap_output(stdout, result, "stdout")
        result["stderr"] = _cap_output(stderr, result, "stderr")
        result["return_code"] = proc.returncode
        return result
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_process_group(proc)


def run(scenario, deps, config, root, *, debug_mode=False, stop_on_call=False, ast_override_node=None):
    global _LAST_INJECTION
    _LAST_INJECTION = {}  # 每次运行重置，避免其他后端复用上一次的清单
    kind = scenario["target"]["kind"]
    if kind == "ast_function":
        return _run_ast_function(
            scenario, deps, config, root,
            debug_mode=debug_mode, stop_on_call=stop_on_call,
            ast_override_node=ast_override_node,
        )
    if kind == "import_call":
        return _run_import_call(
            scenario, deps, config, root,
            debug_mode=debug_mode, stop_on_call=stop_on_call,
        )
    if kind == "subprocess":
        return _run_subprocess(scenario, config, root, debug_mode=debug_mode)
    raise ValueError(f"不支持的执行后端: {kind}")
