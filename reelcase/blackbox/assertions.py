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
    # 修复 R1/P2-5：单行可能极长（大字符串 / 大 payload），逐行限制字符数
    diff = [line[:300] + "…" if len(line) > 300 else line for line in diff]
    return "\n".join(diff)


def _match_pattern(message, pattern):
    """logs_any / logs_none 支持子串或 re: 前缀正则。"""
    if pattern.startswith("re:"):
        try:
            return re.search(pattern[3:], message) is not None
        except re.error:
            return False
    return pattern in message


def _brief(value, limit=300):
    """失败详情里的值摘要：限制长度，避免大 payload 膨胀日志/泄露过多内容。"""
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "…(已截断)"


def _json_normalize(value):
    """归一化为 JSON 安全、键序无关、可稳定序列化的中间结构。

    - 数值统一为十进制字符串：1 与 1.0 同值、大整数不丢精度、超大整数不溢出
    - bool / None / str 各带类型标签，避免 True == 1、数值与字符串混淆
    - NaN / ±inf 用显式 token，保证自等
    - dict 键序无关；list / tuple 统一为数组
    """
    if value is None:
        return {"t": "none"}
    if isinstance(value, bool):
        return {"t": "bool", "v": value}
    if isinstance(value, int):
        return {"t": "num", "v": str(value)}
    if isinstance(value, float):
        if value != value:
            return {"t": "num", "v": "nan"}
        if value == float("inf"):
            return {"t": "num", "v": "inf"}
        if value == float("-inf"):
            return {"t": "num", "v": "-inf"}
        if value.is_integer():
            return {"t": "num", "v": str(int(value))}
        return {"t": "num", "v": repr(value)}
    if isinstance(value, str):
        return {"t": "str", "v": value}
    if isinstance(value, dict):
        return {
            "t": "dict",
            "v": sorted(
                ((str(k), _json_normalize(v)) for k, v in value.items()),
                key=lambda kv: kv[0],
            ),
        }
    if isinstance(value, (list, tuple)):
        return {"t": "array", "v": [_json_normalize(v) for v in value]}
    return {"t": "repr", "v": repr(value)}


def _canonical_key(value):
    """稳定全序键：返回 (tag, json_str)，任意类型之间都可比较。

    修复 R1/P0-1：旧实现 dict/list 返回嵌套 tuple、标量返回 ("tag", value)，
    异构 list 排序时 tuple 与 str 比较抛 TypeError；改用统一的 str 序列化键后
    异构元素之间永远可比较。修复 R1/P1-1：不再用 float() 归一数值。
    """
    return (
        "key",
        json.dumps(
            _json_normalize(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ),
    )


def _parse_path(path):
    """点号路径拆成段；'*' 段保留为通配标记。空段会被忽略但计数上限，防恶意超长输入。"""
    if not isinstance(path, str) or not path or len(path) > 4096:
        return None
    return tuple(seg for seg in path.split(".") if seg != "")


def _as_paths(value):
    """规则配置规范化为路径列表：字符串视为单个路径，数字等非法类型直接忽略。

    修复 R1/P2-2：旧实现直接 for p in ignore，传字符串 'ts' 会按字符拆成 't'/'s'，
    传整数会 TypeError；这里统一规范化。
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [p for p in value if isinstance(p, str)]
    return []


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
    # list：数字下标或通配。修复 R1/P1-2：真正剔除元素（原实现置 None，
    # 数组长度不变导致「忽略一个元素」后两边仍不相等，提示却写「剔除」）。
    result = list(value)
    if head == "*":
        indices = list(range(len(value)))
    elif head.isdigit() and len(head) <= 9:  # 防超长数字 int() 崩溃（R1/P2-3）
        indices = [int(head)]
    else:
        return value
    if rest:
        for idx in indices:
            if 0 <= idx < len(value):
                result[idx] = _drop_path(value[idx], rest)
        return result
    # 无剩余路径：降序删除，避免索引前移错删
    for idx in sorted(set(indices), reverse=True):
        if 0 <= idx < len(result):
            del result[idx]
    return result


def _sort_unordered(value, rules):
    """对规则命中的 list 路径排序（稳定 canonical JSON 键），返回新对象+说明。

    修复 R1/P1-3：旧实现 walk 把遇到的每个 (list, tuple) 都重建为 list，
    即使该路径未命中 unordered 规则，导致 exact 模式下 tuple/list 差异被抹平。
    这里改为「按需重建」——只有子树中存在命中规则的路径时才重建容器，
    否则原样返回节点对象（保持 tuple/list 类型不变）。
    """
    notes = []
    segments_list = [s for s in (_parse_path(p) for p in _as_paths(rules)) if s]
    if not segments_list:
        return value, notes

    def subtree_hit(node, path):
        """子树内（含自身）是否存在命中任一规则的路径。"""
        for p, _ in _walk_paths(node, path):
            if any(_path_matches(rule, p, "*" in rule) for rule in segments_list):
                return True
        return False

    def walk(node, path):
        if not isinstance(node, (dict, list, tuple)):
            return node
        if not subtree_hit(node, path):
            return node  # 无命中：原样返回，保持类型（含 tuple）
        if isinstance(node, dict):
            return {k: walk(v, path + (str(k),)) for k, v in node.items()}
        # list / tuple：子树有命中
        item = [walk(v, path + (str(i),)) for i, v in enumerate(node)]
        hit = any(_path_matches(rule, path, "*" in rule) for rule in segments_list)
        if hit:
            before = [repr(v) for v in item]
            try:
                item.sort(key=_canonical_key)
            except (TypeError, ValueError):
                return node  # 兜底：无法排序则原样返回，绝不崩溃
            if before != [repr(v) for v in item]:
                notes.append(f"字段 {'.'.join(path) or '$'} 已按稳定键重排（保留重复）")
        return tuple(item) if isinstance(node, tuple) else item

    return walk(value, ()), notes


def _apply_compare_rules(actual, expected, spec):
    """应用字段级比对规则；返回 (norm_actual, norm_expected, notes)。"""
    notes = []
    a, e = actual, expected
    ignore = _as_paths(spec.get("ignore_fields"))
    if ignore:
        rules = [r for r in (_parse_path(p) for p in ignore) if r]
        for parsed in rules:
            wildcard = "*" in parsed
            for path, _ in list(_walk_paths(a)):
                if _path_matches(parsed, path, wildcard):
                    a = _drop_path(a, path)
                    notes.append(f"已从实际剔除字段 {'.'.join(path) or '$'}")
            for path, _ in list(_walk_paths(e)):
                if _path_matches(parsed, path, wildcard):
                    e = _drop_path(e, path)
                    notes.append(f"已从期望剔除字段 {'.'.join(path) or '$'}")
    unordered = _as_paths(spec.get("unordered"))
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
            return True, f"按比对规则通过（{rule_note}）；实际 {_brief(actual)}"
        # 修复 R1/P2-5：不重复输出原始值 + 归一化值 + diff 三份大 payload；
        # 只给一份截断后的归一化 diff + 规则说明，成功详情保留实际值摘要。
        detail = (
            f"归一化后 期望 {_brief(e)}，实际 {_brief(a)}"
            f"\n比对规则：{rule_note}"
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
    仍允许创建/覆盖基线。运行时 write_enabled=False 时，缺失基线和 refresh
    都只报错、不落盘。其余情况按 JSON 文本逐行 diff。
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
    write_enabled = cfg.get("write_enabled", True)
    actual_text = _pretty_text(apply_scrubbers(context.get("return_value"), scrubbers))
    baseline = Path(directory) / f"{case}.snapshot.json"
    if refresh or not baseline.is_file():
        if not write_enabled:
            reason = "只读回放禁止刷新快照" if refresh else "基线不存在，未创建（只读回放）"
            return _check("snapshot", False, f"{reason}: {baseline}")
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
