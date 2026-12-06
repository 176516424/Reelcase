"""声明式断言引擎：只读取执行结果，不执行任何场景字符串。"""
from __future__ import annotations

from . import paths
from .atomic_io import atomic_write_text
from .scene_loader import PRESET_SCRUBBERS

import builtins
import difflib
import json
import re
from pathlib import Path


# ---------------------------------------------------------------- scrubbers
def resolve_scrubbers(items):
    """把 scrubber 配置解析成 [(compiled_regex, replacement)]；坏正则跳过并记录。

    items 里的字符串按预设名展开（scene_loader.PRESET_SCRUBBERS），
    dict 按 {"pattern", "replacement"} 处理，replacement 缺省 "[SCRUBBED]"。
    """
    resolved = []
    skipped = []
    for item in items or []:
        if isinstance(item, str):
            for pattern, replacement in PRESET_SCRUBBERS.get(item, []):
                resolved.append(_compile_scrubber(pattern, replacement, skipped))
        elif isinstance(item, dict):
            pattern = item.get("pattern")
            if isinstance(pattern, str):
                resolved.append(
                    _compile_scrubber(pattern, item.get("replacement", "[SCRUBBED]"), skipped)
                )
    return [pair for pair in resolved if pair], skipped


def _compile_scrubber(pattern, replacement, skipped):
    try:
        return re.compile(pattern), str(replacement)
    except re.error as exc:
        skipped.append(f"scrubber 正则编译失败 {pattern!r}: {exc}")
        return None


def apply_scrubbers(value, scrubbers):
    """递归清洗字符串叶子节点（不处理 dict 键名）；返回新对象，原值不变。"""
    if not scrubbers:
        return value
    if isinstance(value, str):
        for regex, replacement in scrubbers:
            value = regex.sub(replacement, value)
        return value
    if isinstance(value, dict):
        return {key: apply_scrubbers(item, scrubbers) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [apply_scrubbers(item, scrubbers) for item in value]
    return value


def _check(name, passed, detail):
    return {"name": name, "passed": bool(passed), "detail": detail}


def _pretty_text(value):
    """把期望/实际值转成可读多行文本，供 diff 使用。"""
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, default=repr)
    except (TypeError, ValueError):
        return repr(value)


def _diff_block(expected, actual, max_lines=40):
    """生成「期望 vs 实际」的 unified diff；无差异返回空串。"""
    diff = list(
        difflib.unified_diff(
            _pretty_text(expected).splitlines(),
            _pretty_text(actual).splitlines(),
            fromfile="期望",
            tofile="实际",
            lineterm="",
        )
    )
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f"...（diff 截断，共 {len(diff)} 行）"]
    return "\n".join(diff)


def _match_pattern(message, pattern):
    """logs_any / logs_none 支持子串或 re: 前缀正则。"""
    if pattern.startswith("re:"):
        try:
            return re.search(pattern[3:], message) is not None
        except re.error:
            return False
    return pattern in message


def _canonical_key(value):
    """把任意值转成稳定可比键：dict 键序无关，1 与 1.0 视为同一数值。"""
    if isinstance(value, dict):
        return tuple(sorted((str(k), _canonical_key(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_canonical_key(v) for v in value)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return ("num", float(value))
    if isinstance(value, str):
        return ("str", value)
    if value is None:
        return ("none",)
    return ("repr", repr(value))


def _parse_path(path):
    """点号路径拆成段；'*' 段保留为通配标记。"""
    if not isinstance(path, str) or not path:
        return None
    return tuple(seg for seg in path.split(".") if seg != "")


def _path_matches(segments, target, wildcard):
    """target 路径是否命中规则 segments；'*' 匹配任意一段。"""
    if len(segments) != len(target):
        return False
    for seg, node in zip(segments, target):
        if seg == "*":
            if wildcard:
                continue
            return False
        if seg != str(node):
            return False
    return True


def _walk_paths(value, prefix=()):
    """产出 (路径元组, 值) 的所有叶子与容器节点（含根）。"""
    yield prefix, value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _walk_paths(child, prefix + (str(key),))
    elif isinstance(value, (list, tuple)):
        for idx, child in enumerate(value):
            yield from _walk_paths(child, prefix + (str(idx),))


def _drop_path(value, segments):
    """从容器里剔除路径 segments 指向的字段；返回新对象。"""
    if not segments or not isinstance(value, (dict, list)):
        return value
    head = segments[0]
    rest = segments[1:]
    if isinstance(value, dict):
        if head not in value:
            return value
        if not rest:
            result = dict(value)
            del result[head]
            return result
        result = dict(value)
        result[head] = _drop_path(value[head], rest)
        return result
    # list：数字下标或通配
    result = list(value)
    indices = range(len(value)) if head == "*" else [int(head)] if head.isdigit() else []
    for idx in indices:
        if 0 <= idx < len(value):
            result[idx] = _drop_path(value[idx], rest) if rest else None
            if not rest:
                result[idx] = None
    return result


def _sort_unordered(value, rules):
    """对规则命中的 list 路径排序（稳定 canonical JSON 键），返回新对象+说明。"""
    notes = []
    segments_list = [_parse_path(p) for p in (rules or [])]
    segments_list = [s for s in segments_list if s]

    def walk(node, path):
        if isinstance(node, dict):
            return {k: walk(v, path + (str(k),)) for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            item = [walk(v, path + (str(i),)) for i, v in enumerate(node)]
            hit = any(
                _path_matches(rule, path, "*" in rule)
                for rule in segments_list
            )
            if hit:
                before = [repr(v) for v in item]
                item.sort(key=_canonical_key)
                after = [repr(v) for v in item]
                if before != after:
                    notes.append(f"字段 {'.'.join(path)} 已按集合语义重排")
            return item
        return node

    return walk(value, ()), notes


def _apply_compare_rules(actual, expected, spec):
    """应用字段级比对规则；返回 (norm_actual, norm_expected, notes)。"""
    notes = []
    a, e = actual, expected
    ignore = spec.get("ignore_fields") or []
    if ignore:
        rules = [_parse_path(p) for p in ignore]
        rules = [r for r in rules if r]
        for parsed in rules:
            wildcard = "*" in parsed
            for path, _ in list(_walk_paths(a)):
                if _path_matches(parsed, path, wildcard):
                    a = _drop_path(a, path)
                    notes.append(f"实际剔除字段 {'.'.join(path)}")
            for path, _ in list(_walk_paths(e)):
                if _path_matches(parsed, path, wildcard):
                    e = _drop_path(e, path)
                    notes.append(f"期望剔除字段 {'.'.join(path)}")
    unordered = spec.get("unordered") or []
    if unordered:
        a, na = _sort_unordered(a, unordered)
        e, ne = _sort_unordered(e, unordered)
        notes.extend(na)
        notes.extend(ne)
    return a, e, notes


def _values_equal(actual, expected, comparator):
    if comparator == "semantic_json":
        return _canonical_key(actual) == _canonical_key(expected)
    return actual == expected


def _match_return(actual, spec):
    if not isinstance(spec, dict):
        if actual == spec:
            return True, f"实际 {actual!r}"
        detail = f"期望 {spec!r}，实际 {actual!r}\n{_diff_block(spec, actual)}"
        return False, detail
    if "equals" in spec:
        expected = spec["equals"]
        rules_active = bool(
            spec.get("ignore_fields") or spec.get("unordered") or spec.get("comparator")
        )
        if not rules_active:
            if actual == expected:
                return True, f"实际 {actual!r}"
            detail = (
                f"期望 equals {expected!r}，实际 {actual!r}\n{_diff_block(expected, actual)}"
            )
            return False, detail
        comparator = spec.get("comparator", "exact")
        a, e, notes = _apply_compare_rules(actual, expected, spec)
        passed = _values_equal(a, e, comparator)
        rule_note = "；".join(notes) if notes else "（规则未触发字段变化）"
        if passed:
            return True, f"按比对规则通过（{rule_note}）"
        detail = (
            f"期望 equals {expected!r}，实际 {actual!r}"
            f"\n比对规则：{rule_note}"
            f"\n归一化后 期望 {e!r}，实际 {a!r}"
            f"\n{_diff_block(e, a)}"
        )
        return False, detail
    if "contains" in spec:
        needle = spec["contains"]
        if isinstance(actual, (str, list, tuple, dict, set)):
            hit = needle in actual
        else:
            hit = needle in str(actual)
        if hit:
            return True, f"已包含 {needle!r}"
        detail = (
            f"期望包含 {needle!r}，实际 {actual!r}\n{_diff_block(needle, actual)}"
        )
        return False, detail
    if "type" in spec:
        expected = spec["type"]
        actual_type = type(actual).__name__
        if actual_type == expected:
            return True, f"实际类型 {actual_type}"
        return False, (
            f"期望类型 {expected}，实际 {actual_type}\n"
            f"{_diff_block(expected, actual_type)}"
        )
    return False, "expect.return 缺少 equals/contains/type"


def _exception_matches(exception, expected_name):
    if exception.get("framework_error"):
        return False
    actual_type = exception.get("type", "")
    if actual_type == expected_name:
        return True
    actual_cls = getattr(builtins, actual_type, None)
    expected_cls = getattr(builtins, expected_name, None)
    if (
        isinstance(actual_cls, type)
        and isinstance(expected_cls, type)
        and issubclass(actual_cls, BaseException)
        and issubclass(expected_cls, BaseException)
    ):
        return issubclass(actual_cls, expected_cls)
    return False


def _evaluate_snapshot(spec, context, exception):
    """golden master 快照断言：清洗后与基线文本对比。

    基线缺失时默认创建并放行（detail 注明需人工核对），保持向后兼容；
    snapshot.create_if_missing=False 时改为 check=False 且绝不写盘（只读
    回放/预览/自愈验证走这条）；refresh=true 是显式的 bless/init 重建信号，
    仍允许创建/覆盖基线。其余情况按 JSON 文本逐行 diff。
    """
    cfg = context.get("snapshot") or {}
    directory = cfg.get("dir")
    case = cfg.get("case") or "snapshot"
    if exception is not None:
        return _check("snapshot", False, f"未获得返回值（捕获异常 {exception.get('type')}）")
    if not directory:
        return _check("snapshot", False, "缺少快照目录配置（snapshot.dir）")
    scrubbers = cfg.get("scrubbers") or []
    refresh = bool(
        (isinstance(spec, dict) and spec.get("refresh")) or cfg.get("refresh")
    )
    create_if_missing = cfg.get("create_if_missing", True)
    actual_text = _pretty_text(apply_scrubbers(context.get("return_value"), scrubbers))
    baseline = Path(directory) / f"{case}.snapshot.json"
    if refresh or not baseline.is_file():
        if not refresh and not create_if_missing:
            return _check(
                "snapshot", False, f"基线不存在，未创建（只读回放）: {baseline}"
            )
        baseline.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(baseline, actual_text + "\n")
        note = "基线已重建" if refresh else "基线已创建（请人工核对基线内容）"
        return _check("snapshot", True, f"{note}: {baseline}")
    expected_text = baseline.read_text(encoding="utf-8").rstrip("\n")
    if expected_text == actual_text:
        return _check("snapshot", True, f"与基线一致: {baseline}")
    detail = f"快照与基线不一致: {baseline}\n{_diff_block(expected_text, actual_text)}"
    return _check("snapshot", False, detail)


def evaluate(expect, context):
    """返回检查列表；每项 {name, passed, detail}。"""
    checks = []
    exception = context.get("exception")
    stdout = context.get("stdout") or ""
    logs = context.get("logs") or []
    messages = [str(item.get("message", "")) for item in logs]

    if "return" in expect:
        if exception is not None:
            checks.append(_check("return", False, f"未获得返回值（捕获异常 {exception.get('type')}）"))
        else:
            passed, detail = _match_return(context.get("return_value"), expect["return"])
            checks.append(_check("return", passed, detail))

    if "snapshot" in expect and expect["snapshot"]:
        checks.append(_evaluate_snapshot(expect["snapshot"], context, exception))

    if "raises" in expect and expect["raises"] is not None:
        expected = expect["raises"]
        if exception is None:
            checks.append(_check("raises", False, f"期望抛出 {expected}，但未抛出"))
        else:
            passed = _exception_matches(exception, expected)
            detail = (
                f"捕获 {exception.get('type')}: {exception.get('message')}"
                if passed
                else f"期望 {expected}，实际 {exception.get('type')}: {exception.get('message')}"
            )
            checks.append(_check("raises", passed, detail))
    elif exception is not None:
        checks.append(
            _check("exception", False, f"未预期的异常 {exception.get('type')}: {exception.get('message')}")
        )

    for needle in expect.get("stdout_contains") or []:
        hit = needle in stdout
        checks.append(
            _check(f"stdout_contains:{needle}", hit, f"stdout 中{'命中' if hit else '未命中'} {needle!r}")
        )

    for pattern in expect.get("logs_any") or []:
        hit = any(_match_pattern(message, pattern) for message in messages)
        checks.append(_check(f"logs_any:{pattern}", hit, f"日志中{'命中' if hit else '未命中'} {pattern!r}"))

    for pattern in expect.get("logs_none") or []:
        hit = any(_match_pattern(message, pattern) for message in messages)
        checks.append(
            _check(f"logs_none:{pattern}", not hit, f"日志中{'不应出现' if hit else '未出现'} {pattern!r}")
        )

    calls = context.get("deps_calls") or []
    for dep_name, constraints in (expect.get("deps_called") or {}).items():
        matched = [call for call in calls if call.name == dep_name]
        count = len(matched)
        low = constraints.get("min")
        high = constraints.get("max")
        if low is not None and count < low:
            checks.append(_check(f"deps_called:{dep_name}:min", False, f"调用 {count} 次，少于 {low}"))
        elif high is not None and count > high:
            checks.append(_check(f"deps_called:{dep_name}:max", False, f"调用 {count} 次，多于 {high}"))
        else:
            checks.append(_check(f"deps_called:{dep_name}:count", True, f"调用 {count} 次，满足区间"))
        for needle in constraints.get("args_contain") or []:
            try:
                serialized = json.dumps([c.args for c in matched], ensure_ascii=False)
            except (TypeError, ValueError):
                serialized = repr([c.args for c in matched])
            hit = needle in serialized
            checks.append(
                _check(
                    f"deps_called:{dep_name}:args_contain:{needle}",
                    hit,
                    f"参数中{'命中' if hit else '未命中'} {needle!r}",
                )
            )

    return checks
