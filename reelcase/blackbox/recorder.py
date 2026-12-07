"""真实调用录制（v0.4.0 record-first）：捕获一次真实函数调用，转成可回放数据。

设计边界（诚实声明）：
  * v1 只承诺"干净函数 + 显式触发的一次调用"——调用方自己决定何时触发；
  * 捕获边界只到入口函数的参数与返回值，不做 playback 式多层拦截；
  * 参数/返回值必须能 JSON 序列化才可回放；不能时记录 repr 并把
    replayable 置 False（宁可明说不可回放，不静默丢语义）。

用法一：一次性录制（推荐，不改目标代码）
    from reelcase.blackbox.recorder import record_once
    record_once("path/to/mod.py", "fn", args=(1, 2), out="workbench.recordings.json")

用法二：装饰器（跑一次真实流程期间持续收集，跑完记得摘除）
    from reelcase.blackbox.recorder import record
    @record(out="workbench.recordings.json")
    def handle(payload): ...

随后用 bridge 命令 blackbox_record_case 把录制文件转成清单 Case。
"""
from __future__ import annotations

import base64
import asyncio
import functools
import importlib.util
import inspect
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_RECORDINGS = "workbench.recordings.jsonl"


def json_safe(value, warnings=None, path=""):
    """转成 JSON 可表达的结构；不可序列化时降级 repr 并记录警告。

    返回 (safe_value, warnings)。bytes 走 base64 特殊编码以保留数据；
    其余不可序列化对象降级 {"$repr": "..."}，调用方据此判 replayable。
    """
    warnings = [] if warnings is None else warnings
    where = path or "<root>"

    def _note(text):
        warnings.append(f"{where}: {text}")

    if value is None or isinstance(value, (bool, int, float, str)):
        return value, warnings
    if isinstance(value, bytes):
        # base64 双向对称：executors._resolve_input 回放时解码回真实 bytes，无损。
        return {"$bytes": base64.b64encode(value).decode("ascii")}, warnings
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                _note(f"dict 键 {key!r} 非字符串，降级 str(key)")
            result[str(key)] = json_safe(item, warnings, f"{path}.{key}")[0]
        return result, warnings
    if isinstance(value, (list, tuple)):
        return [json_safe(item, warnings, f"{path}[{i}]")[0] for i, item in enumerate(value)], warnings
    if isinstance(value, datetime):
        _note(f"datetime 以 isoformat 记录（{path}），回放得到的是字符串")
        return value.isoformat(), warnings
    if isinstance(value, (set, frozenset)):
        _note(f"set 以排序列表记录（{path}），回放得到 list")
        return sorted(json_safe(item, warnings, path)[0] for item in value), warnings
    _note(f"{type(value).__name__} 不可 JSON 序列化，降级为 repr 字符串")
    return {"$repr": repr(value)}, warnings


def _decode_safe(value):
    """录制侧还原调用入参：$bytes 特殊形状转回真实 bytes。"""
    if isinstance(value, dict) and "$bytes" in value and len(value) == 1:
        try:
            return base64.b64decode(value["$bytes"])
        except (ValueError, TypeError):
            return value
    return value


def _bind_inputs(fn, args, kwargs):
    """把 (args, kwargs) 按签名绑定成 {参数名: 值}，产出回放所需 inputs/input_order。

    返回 (inputs, input_order, warnings, replayable)。未传的默认值一并记录
    （apply_defaults）；self/cls 剔除；变长参数无法按名回放时标记不可回放。
    """
    warnings = []
    sig = inspect.signature(fn)
    qualname_parts = getattr(fn, "__qualname__", "").split(".")
    is_method = (
        len(qualname_parts) > 1
        and qualname_parts[-2] not in ("<module>", "<locals>")
    )
    try:
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
    except TypeError as exc:
        return None, [], [f"参数绑定失败（{exc}），无法构造回放入参"], False

    mapped = {name: _decode_safe(value) for name, value in bound.arguments.items()}
    inputs = {}
    input_order = []
    for param in sig.parameters.values():
        if param.name not in mapped:
            continue  # *args/**kwargs 形参本身没有实参
        if is_method and param.name in ("self", "cls"):
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            if mapped[param.name]:
                warnings.append(
                    f"变长参数 {param.name} 收到了实参，无法按参数名回放，标记不可回放"
                )
            continue
        safe, param_warnings = json_safe(mapped[param.name], path=param.name)
        warnings.extend(param_warnings)
        inputs[param.name] = safe
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            input_order.append(param.name)

    if is_method:
        warnings.append(
            "录制目标是实例/类方法；ast_function 后端只支持模块级函数，转 Case 时需改为可独立调用的形式"
        )
    return inputs, input_order, warnings, True


def _source_path(fn):
    try:
        return Path(inspect.getsourcefile(fn) or "").resolve().as_posix()
    except (TypeError, OSError):
        return ""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _base_record(fn, args, kwargs):
    """构造录制记录骨架（绑参部分，不调用函数）。"""
    inputs, input_order, warnings, ok = _bind_inputs(fn, args, kwargs)
    return {
        "symbol": getattr(fn, "__name__", "?"),
        "path": _source_path(fn),
        "inputs": inputs or {},
        "input_order": input_order,
        "replayable": ok and not warnings,
        "warnings": warnings,
        "recorded_at": _now(),
    }


def _finish_return(record, result, exception):
    """把真实调用的返回值/异常写进录制记录（含序列化降级）。"""
    if exception is not None:
        record["return_value"] = None
        record["exception"] = {"type": type(exception).__name__, "message": str(exception)}
    else:
        record["exception"] = None
        safe_return, rv_warnings = json_safe(result, path="<return>")
        record["return_value"] = safe_return
        record["warnings"] = record["warnings"] + rv_warnings
        record["replayable"] = record["replayable"] and not rv_warnings


def capture_call(fn, args=(), kwargs=None):
    """调用一次 fn(*args, **kwargs) 并捕获参数/返回值/异常（函数会被真实调用）。"""
    kwargs = dict(kwargs or {})
    record = _base_record(fn, args, kwargs)
    try:
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result):
            result = asyncio.run(result)
        exception = None
    except BaseException as exc:  # noqa: BLE001 - 业务异常作为数据记录
        result, exception = None, exc
    _finish_return(record, result, exception)
    return record


def _append(path, record):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _load_module_object(module_path):
    """按路径加载目标模块对象（录制专用模块名）；结束后恢复 sys.path/sys.modules。"""
    path = Path(module_path).resolve()
    spec = importlib.util.spec_from_file_location("_blackbox_record_target_", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载目标模块: {path}")
    module = importlib.util.module_from_spec(spec)
    parent = str(path.parent)
    inserted = parent not in sys.path
    if inserted:
        sys.path.insert(0, parent)
    sys.modules["_blackbox_record_target_"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop("_blackbox_record_target_", None)
        if inserted and parent in sys.path:
            sys.path.remove(parent)
    return module


def load_function(module_path, symbol):
    """按文件路径加载模块级函数（import_call 同款加载方式）。

    模块父目录临时加入 sys.path，同目录的本地依赖（from state import ...）才能命中；
    结束后精确恢复。注意：录制要求目标模块可导入——顶层 import 的第三方库
    （flask 等）必须已安装，除非走 tolerant=True 的桩模块通道（见
    load_function_tolerant）。
    """
    module = _load_module_object(module_path)
    fn = getattr(module, symbol, None)
    if fn is None or not callable(fn):
        raise LookupError(f"模块 {Path(module_path).name} 中未找到可调用对象 {symbol}")
    return fn


def load_function_tolerant(module_path, symbol):
    """容错加载：顶层 import 缺失的第三方库用桩模块顶住（v0.7.0 录制去侵入）。

    先静态找出缺失的顶层 import；加载期间如仍缺依赖（函数内延迟 import 等）
    逐个补桩重试（最多 5 轮）。返回 (fn, stubbed_imports, warnings)。
    桩是显式声明的替身：名单会随录制进入清单（stub_imports），回放侧装同一批桩，
    录制与回放行为一致。
    """
    from . import import_stubs  # noqa: PLC0415

    warnings = []
    stub_requests = list(import_stubs.missing_import_names(module_path))
    attempts = 0
    while True:
        try:
            with import_stubs.stub_modules(stub_requests) as installed:
                module = _load_module_object(module_path)
                fn = getattr(module, symbol, None)
                if fn is None or not callable(fn):
                    raise LookupError(
                        f"模块 {Path(module_path).name} 中未找到可调用对象 {symbol}"
                    )
                stubbed = list(installed)
                if stubbed:
                    warnings.append(
                        "顶层 import 未安装，录制期间用桩模块顶住: "
                        + ", ".join(stubbed)
                        + "；桩名单会写入清单（stub_imports），回放侧装同一批桩"
                    )
                return fn, stubbed, warnings
        except ModuleNotFoundError as exc:
            attempts += 1
            name = getattr(exc, "name", "") or ""
            root = name.split(".")[0] if name else ""
            if attempts >= 5 or not root or root in stub_requests:
                raise
            stub_requests.append(root)


def record_once(module_path, symbol, args=(), kwargs=None, out=None, tolerant=False):
    """加载模块级函数并真实调用一次，录制参数/返回值/异常，追加到 out（JSONL）。

    tolerant=True（v0.7.0）：模块顶层 import 缺失的第三方库自动用桩模块顶住，
    录制记录会带 stubbed_imports 名单与说明警告；转 Case 时名单写入
    entry.stub_imports，回放侧装同一批桩，行为一致。
    """
    stubbed, stub_warnings = [], []
    if tolerant:
        fn, stubbed, stub_warnings = load_function_tolerant(module_path, symbol)
    else:
        fn = load_function(module_path, symbol)
    record = capture_call(fn, args, kwargs)
    if stubbed:
        record["stubbed_imports"] = stubbed
        record["warnings"] = record["warnings"] + stub_warnings
    _append(out or DEFAULT_RECORDINGS, record)
    return record


def record(out=None):
    """装饰器工厂：包裹模块级函数，每次真实调用都被录制（跑完记得摘除装饰器）。

    装饰器不会二次调用函数——录制的是本次真实调用的入参与返回值。
    """
    target = out or DEFAULT_RECORDINGS

    def decorator(fn):
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                rec = _base_record(fn, args, kwargs)
                try:
                    result = await fn(*args, **kwargs)
                    exception = None
                except BaseException as exc:  # noqa: BLE001
                    result, exception = None, exc
                _finish_return(rec, result, exception)
                _append(target, rec)
                return result
            return async_wrapper

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            rec = _base_record(fn, args, kwargs)
            try:
                result = fn(*args, **kwargs)
                exception = None
            except BaseException as exc:  # noqa: BLE001
                result, exception = None, exc
            _finish_return(rec, result, exception)
            _append(target, rec)
            return result
        return wrapper
    return decorator


def load_recordings(path):
    """读取 JSONL 录制文件；返回记录列表（空文件/不存在返回空列表）。"""
    target = Path(path)
    if not target.is_file():
        return []
    records = []
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            records.append({"replayable": False, "warnings": [f"录制行损坏，已跳过: {line[:120]}"]})
    return records
