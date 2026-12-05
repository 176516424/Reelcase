"""场景加载与 Schema v1 校验。

严格规则：
  * 只使用 json.load 读取场景，绝不 eval/exec 任何场景字段；
  * 未知字段必须报错并列出字段名（任意层级名为 _comment 的键视为注释，加载时丢弃）；
  * 未提供字段由 normalize() 填入默认值。
"""
from __future__ import annotations

from . import paths

import fnmatch
import json
import sys
from pathlib import Path

ALLOWED_TOP = {
    "schema_version", "name", "description", "target", "inputs", "input_order",
    "env", "stdin", "deps", "expect", "network", "http", "scrubbers",
}
ALLOWED_NETWORK = {"mode", "allow_hosts"}
NETWORK_MODES = {"block", "allow"}
ALLOWED_HTTP = {"mode", "cassette", "redact"}
HTTP_MODES = {"record", "replay"}
ALLOWED_TARGET = {"path", "kind", "symbol", "argv", "cwd", "include_refs", "timeout", "stub_imports"}
ALLOWED_DEP = {"kind", "value", "exc", "module", "factory", "args"}
ALLOWED_EXPECT = {
    "return", "raises", "stdout_contains", "logs_any", "logs_none", "deps_called",
    "snapshot",
}
ALLOWED_SNAPSHOT_SPEC = {"refresh"}
ALLOWED_SCRUBBER = {"pattern", "replacement"}
ALLOWED_RETURN_SPEC = {"equals", "contains", "type"}
ALLOWED_DEPS_CALLED_SPEC = {"min", "max", "args_contain"}
TARGET_KINDS = {"ast_function", "import_call", "subprocess"}
DEP_KINDS = {"return", "raise", "identity", "record", "factory"}


class SchemaError(ValueError):
    """场景配置不合法。"""


# 内置噪声掩码预设：快照 diff 前替换时间戳 / UUID，避免无关字段漂移导致误报。
PRESET_SCRUBBERS = {
    "timestamps": [
        (r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?", "[TIMESTAMP]"),
        (r"\d{4}-\d{2}-\d{2}", "[DATE]"),
    ],
    "uuids": [
        (r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "[UUID]"),
    ],
}


def strip_comments(obj):
    """递归丢弃任意层级的 _comment 键，返回新对象。"""
    if isinstance(obj, dict):
        return {k: strip_comments(v) for k, v in obj.items() if k != "_comment"}
    if isinstance(obj, list):
        return [strip_comments(v) for v in obj]
    return obj


def _check_keys(obj, allowed, where, errors):
    for key in sorted(set(obj) - allowed):
        errors.append(f"{where}.{key}" if where else key)


def _require_str(value, label, errors, allow_none=False):
    if value is None and allow_none:
        return
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label}(必填字符串)")


def _require_str_list(value, label, errors):
    if value is None:
        return
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        errors.append(f"{label}(字符串数组)")


def validate(data, config=None, root=None):
    """校验已去除注释的场景对象，返回归一化后的新对象。

    config/root 可选：给定时 factory allowlist 按本次运行根与配置判定，
    不依赖任何 import 时快照，保证跨根切换一致。
    """
    if not isinstance(data, dict):
        raise SchemaError("场景根节点必须是 JSON object")

    errors = []
    _check_keys(data, ALLOWED_TOP, "", errors)

    schema_version = data.get("schema_version", "v1")
    if "schema_version" not in data:
        print(
            "warn: 场景缺少 schema_version，按 v1 处理: %s" % data.get("name", "<unknown>"),
            file=sys.stderr,
        )
    elif not isinstance(schema_version, str):
        errors.append("schema_version(字符串)")

    _require_str(data.get("name"), "name", errors)
    description = data.get("description", "")
    if description is None:
        description = ""
    if not isinstance(description, str):
        errors.append("description(字符串)")

    target = data.get("target")
    if not isinstance(target, dict):
        errors.append("target(必填 object)")
        target = {}
    else:
        _check_keys(target, ALLOWED_TARGET, "target", errors)
    _require_str(target.get("path"), "target.path", errors)
    kind = target.get("kind")
    if kind not in TARGET_KINDS:
        errors.append("target.kind(必须是 ast_function/import_call/subprocess)")
    if kind in ("ast_function", "import_call"):
        _require_str(target.get("symbol"), "target.symbol", errors)
    argv = target.get("argv", [])
    if argv is None:
        argv = []
    if not isinstance(argv, list) or any(not isinstance(x, str) for x in argv):
        errors.append("target.argv(字符串数组)")
    cwd = target.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        errors.append("target.cwd(字符串或 null)")
    include_refs = target.get("include_refs", False)
    if not isinstance(include_refs, bool):
        errors.append("target.include_refs(布尔)")
    if include_refs and kind == "subprocess":
        errors.append("target.include_refs(仅 ast_function 后端支持)")
    stub_imports = target.get("stub_imports") or []
    _require_str_list(stub_imports, "target.stub_imports", errors)
    if stub_imports and kind == "subprocess":
        errors.append("target.stub_imports(仅进程内后端支持)")
    timeout = target.get("timeout")
    if timeout is not None and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        errors.append("target.timeout(正数，数字)")

    inputs = data.get("inputs", {})
    if inputs is None:
        inputs = {}
    if not isinstance(inputs, dict):
        errors.append("inputs(object)")
        inputs = {}
    input_order = data.get("input_order", [])
    if input_order is None:
        input_order = []
    if not isinstance(input_order, list) or any(not isinstance(x, str) for x in input_order):
        errors.append("input_order(字符串数组)")
        input_order = []
    else:
        missing = [k for k in input_order if k not in inputs]
        if missing:
            errors.append("input_order(引用了 inputs 中不存在的键: %s)" % ", ".join(missing))

    env = data.get("env", {})
    if env is None:
        env = {}
    if not isinstance(env, dict):
        errors.append("env(object)")
    stdin = data.get("stdin", "")
    if stdin is None:
        stdin = ""
    if not isinstance(stdin, str):
        errors.append("stdin(字符串)")

    deps = data.get("deps", {})
    if deps is None:
        deps = {}
    if not isinstance(deps, dict):
        errors.append("deps(object)")
        deps = {}
    else:
        for dep_name, spec in deps.items():
            where = f"deps.{dep_name}"
            if not isinstance(spec, dict):
                errors.append(f"{where}(object)")
                continue
            _check_keys(spec, ALLOWED_DEP, where, errors)
            dep_kind = spec.get("kind")
            if dep_kind not in DEP_KINDS:
                errors.append(f"{where}.kind(必须是 return/raise/identity/record)")
            if dep_kind == "raise":
                exc = spec.get("exc", "RuntimeError")
                if exc is not None and not isinstance(exc, str):
                    errors.append(f"{where}.exc(异常类名字符串)")
            if dep_kind == "factory":
                _require_str(spec.get("module"), f"{where}.module", errors)
                _require_str(spec.get("factory"), f"{where}.factory", errors)
                dep_args = spec.get("args", {})
                if dep_args is None:
                    dep_args = {}
                if not isinstance(dep_args, dict):
                    errors.append(f"{where}.args(object)")

    expect = data.get("expect", {})
    if expect is None:
        expect = {}
    if not isinstance(expect, dict):
        errors.append("expect(object)")
        expect = {}
    else:
        _check_keys(expect, ALLOWED_EXPECT, "expect", errors)
        if "return" in expect:
            ret_spec = expect["return"]
            if isinstance(ret_spec, dict):
                _check_keys(ret_spec, ALLOWED_RETURN_SPEC, "expect.return", errors)
                if len(ret_spec) != 1:
                    errors.append("expect.return(只能含 equals/contains/type 之一)")
        raises = expect.get("raises")
        if raises is not None and not isinstance(raises, str):
            errors.append("expect.raises(异常类名字符串或 null)")
        snapshot = expect.get("snapshot")
        if snapshot is not None and not isinstance(snapshot, (bool, dict)):
            errors.append("expect.snapshot(布尔或 {refresh: 布尔})")
        elif isinstance(snapshot, dict):
            _check_keys(snapshot, ALLOWED_SNAPSHOT_SPEC, "expect.snapshot", errors)
            if "refresh" in snapshot and not isinstance(snapshot["refresh"], bool):
                errors.append("expect.snapshot.refresh(布尔)")
        for key in ("stdout_contains", "logs_any", "logs_none"):
            _require_str_list(expect.get(key, []), f"expect.{key}", errors)
        deps_called = expect.get("deps_called", {})
        if deps_called is None:
            deps_called = {}
        if not isinstance(deps_called, dict):
            errors.append("expect.deps_called(object)")
        else:
            for dep_name, spec in deps_called.items():
                where = f"expect.deps_called.{dep_name}"
                if not isinstance(spec, dict):
                    errors.append(f"{where}(object)")
                    continue
                _check_keys(spec, ALLOWED_DEPS_CALLED_SPEC, where, errors)
                for bound in ("min", "max"):
                    if bound in spec and (
                        not isinstance(spec[bound], int) or isinstance(spec[bound], bool)
                    ):
                        errors.append(f"{where}.{bound}(整数)")
                _require_str_list(spec.get("args_contain", []), f"{where}.args_contain", errors)

    network = data.get("network", {})
    if network is None:
        network = {}
    if not isinstance(network, dict):
        errors.append("network(object)")
        network = {}
    else:
        _check_keys(network, ALLOWED_NETWORK, "network", errors)
        mode = network.get("mode", "block")
        if mode not in NETWORK_MODES:
            errors.append("network.mode(必须是 block/allow)")
        _require_str_list(network.get("allow_hosts", []), "network.allow_hosts", errors)

    scrubbers = data.get("scrubbers") or []
    if not isinstance(scrubbers, list):
        errors.append("scrubbers(数组)")
        scrubbers = []
    else:
        for index, item in enumerate(scrubbers):
            if isinstance(item, str):
                if item not in PRESET_SCRUBBERS:
                    errors.append(f"scrubbers[{index}](未知预设: {item}，可用: {', '.join(sorted(PRESET_SCRUBBERS))})")
            elif isinstance(item, dict):
                _check_keys(item, ALLOWED_SCRUBBER, f"scrubbers[{index}]", errors)
                if not isinstance(item.get("pattern"), str) or not item["pattern"].strip():
                    errors.append(f"scrubbers[{index}].pattern(必填正则字符串)")
                if "replacement" in item and not isinstance(item["replacement"], str):
                    errors.append(f"scrubbers[{index}].replacement(字符串)")
            else:
                errors.append(f"scrubbers[{index}](预设名字符串或 {{pattern, replacement}})")

    http = data.get("http")
    if http is not None:
        if not isinstance(http, dict):
            errors.append("http(object)")
            http = {}
        else:
            _check_keys(http, ALLOWED_HTTP, "http", errors)
            http_mode = http.get("mode", "replay")
            if http_mode not in HTTP_MODES:
                errors.append("http.mode(必须是 record/replay)")
            _require_str(http.get("cassette"), "http.cassette", errors)
            redact = http.get("redact", True)
            if not isinstance(redact, bool):
                errors.append("http.redact(布尔)")

    if errors:
        raise SchemaError("场景 schema 校验失败，未知字段或非法字段: " + "; ".join(errors))
    check_factory_access(deps, root=root, config=config)

    return {
        "schema_version": schema_version,
        "name": data["name"],
        "description": description,
        "target": {
            "path": target["path"],
            "kind": target["kind"],
            "symbol": target.get("symbol"),
            "argv": list(argv),
            "cwd": cwd,
            "include_refs": bool(include_refs),
            "timeout": timeout,
            "stub_imports": list(stub_imports),
        },
        "inputs": dict(inputs),
        "input_order": list(input_order),
        "env": {str(k): str(v) for k, v in env.items()},
        "stdin": stdin,
        "deps": {k: dict(v) for k, v in deps.items()},
        "expect": dict(expect),
        "network": {
            "mode": mode,
            "allow_hosts": list(network.get("allow_hosts") or []),
        },
        "scrubbers": list(scrubbers),
        "http": (
            {
                "mode": http_mode,
                "cassette": http["cassette"],
                "redact": bool(redact),
            }
            if http
            else None
        ),
    }


def factory_allowed(module_path, root=None, config=None):
    """factory 模块路径是否命中 framework_config.json 的 factory_allowlist。

    allowlist 支持相对框架根目录的文件通配（如 examples/*fakes*.py）、绝对路径通配
    以及以 / 结尾的目录前缀。校验只比较路径，不执行模块代码。
    v0.8.0：工作区根下 blackbox_stubs/ 目录（框架自动生成的 self 替身骨架）
    内置放行，无需用户修改 framework_config.json。
    """
    if config is None:
        # 实时读 paths.ROOT（原模块级 ROOT 是 import 时快照，set_root 后不跟随）。
        with paths.config_path().open("r", encoding="utf-8") as handle:
            config = json.load(handle)
    root_path = Path(root).resolve() if root else paths.ROOT.resolve()
    path = Path(module_path)
    if not path.is_absolute():
        path = root_path / path
    resolved = str(path.resolve()).replace("\\", "/")
    try:
        relative = str(path.resolve().relative_to(root_path)).replace("\\", "/")
    except ValueError:
        relative = ""
    if relative.startswith("blackbox_stubs/"):
        return True
    for raw_pattern in config.get("factory_allowlist") or []:
        pattern = str(raw_pattern).replace("\\", "/")
        if pattern.endswith("/"):
            if relative.startswith(pattern) or resolved.startswith(pattern):
                return True
        elif fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(resolved, pattern):
            return True
    return False


def check_factory_access(deps, root=None, config=None):
    """校验所有 factory 替身的 module 均在 allowlist 内，否则拒绝整个场景。"""
    for dep_name, spec in (deps or {}).items():
        if not isinstance(spec, dict) or spec.get("kind") != "factory":
            continue
        module = spec.get("module")
        if not factory_allowed(module, root=root, config=config):
            raise SchemaError(
                f"deps.{dep_name}.module 不在 factory_allowlist 中: {module!r}"
            )


def load_scenario(path, config=None, root=None):
    """读取并校验场景文件，返回归一化对象。

    传入 config/root 时同时校验 factory allowlist；不传时按框架根目录默认配置校验。
    """
    p = Path(path)
    try:
        with p.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except json.JSONDecodeError as exc:
        raise SchemaError(f"场景 JSON 解析失败 {p.name}: {exc}") from exc
    return validate(strip_comments(raw), config=config, root=root)
