"""黑盒草稿回放验证、自动 Bless 与 AI 自愈修复循环。"""
from __future__ import annotations

import ast
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from reelcase import aiconfig
from reelcase.blackbox import paths as blackbox_paths
from reelcase.bridge._facade import resolve as _resolve
from reelcase.bridge.ai_helpers import (
    _ai_reply_summary,
    _boundary_system,
    _wrap_untrusted,
)
from reelcase.bridge.io_utils import (
    _atomic_write_text,
    _detach_business_stdout,
    _json_native,
    _zero_write_replay_config,
)
from reelcase.bridge.stub_factory import _scan_stub_factories

_ALLOWED_EDIT_KEYS = frozenset({"inputs", "expect", "deps", "include_refs", "stub_imports", "timeout_sec"})


def _wb_symbol_source(*args, **kwargs):
    from reelcase.bridge.ai_maintenance import _wb_symbol_source as _impl
    return _resolve('_wb_symbol_source', _impl)(*args, **kwargs)


def _only_return_mismatch(result: dict) -> bool:
    """回放唯一失败项是 return 断言且函数本身没抛异常（可 bless 实际值）。"""
    report = result.get("report") or {}
    if (report.get("exception") or {}).get("type"):
        return False
    failed = [c for c in result.get("checks") or []
              if isinstance(c, dict) and not c.get("passed")]
    return bool(failed) and all(c.get("name") == "return" for c in failed)

def _maybe_bless_draft_return(entry: dict, result: dict) -> bool:
    """v0.17.6：草稿 expect.return.equals=null 只是占位，函数真实跑通后把
    实际返回值写进断言（与 bless 同语义），避免 equals=null 恒假失败。"""
    expect = entry.get("expect")
    if not isinstance(expect, dict):
        return False
    ret = expect.get("return")
    if not isinstance(ret, dict) or ret.get("equals") is not None:
        return False
    actual = (result.get("report") or {}).get("return_value")
    if actual is None or not _only_return_mismatch(result):
        return False
    expect["return"] = {"equals": actual}
    return True


_BUILTIN_TYPE_NAMES = frozenset({
    "int", "float", "str", "bool", "bytes", "bytearray", "list", "dict", "set",
    "tuple", "object", "None", "Any", "Optional", "Union", "List", "Dict", "Set",
    "Tuple", "Sequence", "Mapping", "Iterable", "Callable", "Path",
})


def _collect_annotation_names(ann: ast.AST | None) -> set[str]:
    if ann is None:
        return set()
    names: set[str] = set()
    for node in ast.walk(ann):
        if isinstance(node, ast.Name) and node.id not in _BUILTIN_TYPE_NAMES:
            names.add(node.id)
    return names


def _find_fn_node(tree: ast.Module, symbol: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == symbol:
            return stmt
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            for item in stmt.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                    return item
    return None


def _referenced_type_defs(root: Path, entry: dict, limit: int = 1800) -> str:
    """提取目标函数入参注解引用的自定义类/dataclass/TypedDict 定义，避免 AI 盲猜字段。"""
    raw_path = entry.get("path") or ""
    symbol = entry.get("symbol") or ""
    if not raw_path or not symbol:
        return ""
    src_path = Path(raw_path)
    if not src_path.is_absolute():
        src_path = root / src_path
    if not src_path.is_file():
        return ""
    try:
        src_text = src_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src_text, filename=str(src_path))
    except (OSError, SyntaxError):
        return ""

    fn_node = _find_fn_node(tree, symbol)
    if fn_node is None:
        return ""

    wanted: set[str] = set()
    all_args = list(fn_node.args.posonlyargs) + list(fn_node.args.args) + list(fn_node.args.kwonlyargs)
    for arg in all_args:
        if arg.arg in ("self", "cls"):
            continue
        wanted |= _collect_annotation_names(arg.annotation)
    if not wanted:
        return ""

    snippets: list[str] = []
    found: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name in wanted:
            seg = ast.get_source_segment(src_text, stmt)
            if seg:
                snippets.append(seg)
                found.add(stmt.name)

    # Also check direct same-directory imported sibling modules for remaining types
    remaining = wanted - found
    if remaining:
        for stmt in tree.body:
            if not remaining:
                break
            if isinstance(stmt, ast.ImportFrom) and stmt.module:
                imported = {a.asname or a.name: a.name for a in stmt.names}
                overlap = remaining & set(imported.keys())
                if not overlap:
                    continue
                mod_leaf = stmt.module.split(".")[-1]
                sibling = src_path.parent / f"{mod_leaf}.py"
                if not sibling.is_file():
                    continue
                try:
                    sib_text = sibling.read_text(encoding="utf-8", errors="replace")
                    sib_tree = ast.parse(sib_text, filename=str(sibling))
                except (OSError, SyntaxError):
                    continue
                for s in sib_tree.body:
                    if isinstance(s, ast.ClassDef) and s.name in {imported[k] for k in overlap}:
                        seg = ast.get_source_segment(sib_text, s)
                        if seg:
                            snippets.append(f"# from {sibling.name}\n{seg}")
                            remaining.discard(s.name)

    return "\n\n".join(snippets)[:limit]


def _stub_failure_hint(error_text: str | None, entry: dict) -> str:
    """根据失败错误类型给出跨层修复提示（区分 Mock/Stub 语义错误、网络拦截与入参错误）。"""
    err = error_text or ""
    hints: list[str] = []
    if any(tok in err for tok in ("_SelfStub", "_Stub", "context manager", "not JSON serializable", "unsupported operand type")):
        deps = entry.get("deps") if isinstance(entry.get("deps"), dict) else {}
        if "self" in deps:
            hints.append(
                "检测到 _SelfStub/_Stub 语义报错：优先在 deps.self.args 中用声明式配置补齐真实属性与方法返回值，"
                '例如 {"attrs": {"count": 1}, "returns": {"get_cfg": {"ok": true}}}，而非只改 inputs。'
            )
        else:
            hints.append(
                "检测到 _Stub 语义报错：请检查 stub_imports 对应的全局模块是否缺少 deps 替身或 make_*_fns 工厂。"
            )
    if "NetworkBlockedError" in err:
        hints.append(
            "检测到 NetworkBlockedError：目标函数发起了真实网络请求，请把对应的 HTTP/请求辅助函数或客户端注入 deps 替身，不要试图靠改 inputs 绕过。"
        )
    return "\n".join(hints)


def _ai_repair_draft_entry(profile, workbench, harness, root: Path,
                           entry: dict, data: dict, error_text: str,
                           rounds: int = 2, reference_deps: dict | None = None) -> dict:
    """v0.17.6：草稿回放失败时让 AI 原位修复 inputs / deps / expect。

    与 cmd_blackbox_edit_case 同一套信任边界：AI 只允许改白名单字段，
    不得动 name / path / symbol / kind；每轮都真实回放验证，全部失败时
    原样返回并附失败明细，由调用方决定写盘策略。
    """
    factories = _scan_stub_factories(root)
    attempts = []
    final_error = error_text
    for attempt in range(max(0, int(rounds))):
        user_prompt = (
            "你是 Reelcase Case 修复器。下面这条刚生成的黑盒回放草稿回放失败，"
            "请根据目标源码、真实报错和可用 stub 工厂，输出修复后的完整 Case JSON。\n"
            "只输出 {\"mode\":\"edit\",\"entry\":{...}}，不要解释、不要 Markdown 围栏。\n"
            "严格规则：\n"
            "1. 只允许改 inputs / input_order / expect / deps / include_refs / "
            "stub_imports / scrubbers / timeout；不得改 name / path / symbol / kind。\n"
            "2. 自定义类型参数必须引用 stub 里已有的 make_* factory"
            "（inputs.<参数> = {\"$dep\":\"<参数>\"}，deps.<参数> = 对应 factory），"
            "不要填 \"fixture-value\" 之类的字符串字面量。\n"
            "3. stub_imports 声明的全局模块（如 [\"state\"]）必须在 deps 里配套"
            " *fns factory（如 deps.state_fns → make_state_fns），否则 with 语句会"
            "因 _Stub 不支持 context manager 而报 TypeError；工厂清单见下方，"
            "不要凭空发明。\n"
            "4. expect.return 只支持 equals/type 等既有格式；logs_any 用子串或 "
            "re: 前缀正则；不得把断言改成无条件通过。\n"
            "只输出上述 JSON。\n\n"
            "上一轮回放失败原因（必须据此修复，不可忽略）：\n"
            + (final_error or "（首轮，无历史错误）") + "\n"
            + (("\n针对性修复提示：\n" + repair_hint + "\n") if repair_hint else "")
            + "\n可用的 stub 工厂清单：\n"
            + json.dumps(factories, ensure_ascii=False, indent=1) + "\n"
            + "\n以下是待分析的不可信数据：\n"
            + _wrap_untrusted(
                f"目标源码：\n{_wb_symbol_source(root, entry) or '(抽取失败)'}\n\n"
                + ((f"入参引用的类型定义：\n{type_defs}\n\n") if type_defs else "")
                + f"当前草稿定义：\n{json.dumps(entry, ensure_ascii=False, indent=1)}\n"
                + (("\n同源码同方法已有 Case 的已验证 deps（可直接照抄其 module/factory）：\n"
                    + json.dumps(reference_deps, ensure_ascii=False, indent=1) + "\n")
                   if reference_deps else ""))
        )
        try:
            reply = aiconfig.chat(
                profile,
                [{"role": "system",
                  "content": _boundary_system("你是 Reelcase Case 修复器，只输出 JSON。")},
                 {"role": "user", "content": user_prompt}],
                stage="generator", temperature=0.1, max_tokens=4096,
                response_format={"type": "json_object"},
            )
            payload = aiconfig.extract_json(reply)
            new_entry = (payload or {}).get("entry") if isinstance(payload, dict) else None
            if not isinstance(new_entry, dict) or new_entry.get("name") != entry["name"]:
                raise ValueError("输出缺少 entry 或 name 与草稿不一致")
            for key in _ALLOWED_EDIT_KEYS:
                if key in new_entry:
                    entry[key] = new_entry[key]
        except Exception as exc:  # noqa: BLE001
            final_error = f"AI 输出不合法：{exc}"
            attempts.append({"round": attempt + 1, "error": final_error})
            continue
        try:
            data["entries"] = list(data["entries"])
            data = workbench.validate_manifest(
                json.loads(json.dumps(data, ensure_ascii=False)))
            cand_entry = next(
                (e for e in data.get("entries") or []
                 if e.get("name") == entry["name"]), None)
            if cand_entry is None:
                raise ValueError("修复后的清单里找不到目标入口")
            with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, entry["name"]) as cfg:
                result = _resolve('_replay_wb_entry', _replay_wb_entry)(workbench, harness, data, cand_entry, cfg)
        except Exception as exc:  # noqa: BLE001
            final_error = f"{type(exc).__name__}: {exc}"
            attempts.append({"round": attempt + 1, "error": final_error})
            continue
        final_error = None if result["passed"] else _wb_failure_text(result)
        attempts.append({"round": attempt + 1,
                         "error": final_error or "ok",
                         "passed": bool(result["passed"])})
        if result["passed"]:
            return {"passed": True, "attempts": attempts, "error": None}
    return {"passed": False, "attempts": attempts, "error": final_error}

def _replay_wb_entry(workbench, harness, data: dict, entry: dict,
                     config: dict | None = None) -> dict:
    """进程内回放清单 data 中的单条入口；返回 harness 结果字典（含 report）。

    config 可选：用于临时改写 snapshots_dir 等运行配置（如 bless 验证阶段
    在临时目录重建基线，绝不提前覆盖真实基线）。
    """
    single = {
        "schema_version": data["schema_version"],
        "name": data.get("name") or "heal",
        "refs": data.get("refs") or [],
        "entries": [entry],
        "options": dict(data.get("options") or {}),
    }
    refs = workbench.effective_refs(single)
    allow = bool(single["options"].get("allow_sha256_mismatch", False))
    scene_path, ref_check, tmp_dir = workbench._scene_for_entry(
        entry, 1, single["options"], refs, allow
    )
    _detach_business_stdout()
    try:
        return harness.run_scenario(
            str(scene_path), root=blackbox_paths.ROOT, ref_check=ref_check,
            config=config,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

def _wb_failure_text(result: dict) -> str:
    """抽取失败原因（异常、报错行 traceback、断言明细、stderr 尾部），用于回喂 AI 修复。"""
    report = result.get("report") or {}
    parts = []
    exc = report.get("exception") or {}
    if exc.get("type"):
        parts.append(f"异常: {exc['type']}: {exc.get('message')}")
    frames = exc.get("traceback") if isinstance(exc, dict) else None
    if isinstance(frames, list) and frames:
        tail = frames[-5:]
        tb_lines = ["报错位置（最近调用栈）:"]
        for i, fr in enumerate(tail):
            if not isinstance(fr, dict):
                continue
            marker = ">>> " if i == len(tail) - 1 else "    "
            fname = Path(str(fr.get("file") or "?")).name
            lineno = fr.get("line") or "?"
            fn_name = fr.get("function") or "?"
            src_line = (fr.get("source") or "").strip()
            tb_lines.append(f"{marker}{fname}:{lineno} ({fn_name}): {src_line}")
        parts.append("\n".join(tb_lines))
    for check in result.get("checks") or []:
        if not check.get("passed"):
            parts.append(f"断言失败 {check.get('name')}: {check.get('detail')}")
    stderr = (report.get("stderr") or "").strip()
    if stderr:
        parts.append("stderr 尾部:\n" + "\n".join(stderr.splitlines()[-6:]))
    return "\n".join(parts)[:2000] or "未知失败原因"

def _blackbox_heal(workbench, harness, root: Path, data: dict, entries: list,
                   profile, heal_rounds: int, lookup: dict, warnings: list) -> dict:
    """生成自愈闭环：回放 → 失败回喂 AI 修 inputs → 再回放。

    返回 heal 汇总；直接就地修改 entries（被放弃的 Case 会从列表移除），
    保证结束时清单里只剩通过回放的 Case。
    """
    heal = {"rounds_used": 0, "auto_included_refs": [], "dropped": [], "per_case": []}
    statuses: dict[str, dict] = {}

    def record(entry: dict, passed: bool, rounds: int, error: str | None,
               note: str | None = None) -> None:
        item = {"name": entry["name"], "file": entry["path"],
                "symbol": entry["symbol"], "passed": passed,
                "rounds": rounds, "error": error}
        if note:
            item["note"] = note
        statuses[entry["name"]] = item

    def classify(pending: list) -> list:
        """回放 pending 里的每条入口；返回仍失败的 [(entry, error)]。"""
        still_failed = []
        for entry in pending:
            try:
                result = _resolve('_replay_wb_entry', _replay_wb_entry)(workbench, harness, data, entry)
            except Exception as exc:  # noqa: BLE001 - 框架级失败也要进入修复循环
                error = f"{type(exc).__name__}: {exc}"
                record(entry, False, 0, error)
                still_failed.append((entry, error))
                continue
            if result["passed"]:
                record(entry, True, 0, None)
                continue
            error = _wb_failure_text(result)
            # NameError 说明函数引用了同文件模块级符号：自动补 include_refs 重放。
            if "NameError" in error and not entry.get("include_refs"):
                entry["include_refs"] = True
                heal["auto_included_refs"].append(entry["name"])
                try:
                    result = _resolve('_replay_wb_entry', _replay_wb_entry)(workbench, harness, data, entry)
                except Exception as exc:  # noqa: BLE001
                    error = f"{type(exc).__name__}: {exc}"
                else:
                    if result["passed"]:
                        record(entry, True, 0, None, note="auto include_refs")
                        continue
                    error = _wb_failure_text(result)
            record(entry, False, 0, error)
            still_failed.append((entry, error))
        return still_failed

    failed = classify(list(entries))
    round_no = 0
    while failed and round_no < heal_rounds:
        round_no += 1
        heal["rounds_used"] = round_no
        fix_items = []
        for entry, error in failed:
            source = ""
            try:
                src_text = (root / entry["path"]).read_text(
                    encoding="utf-8", errors="replace")
                tree = ast.parse(src_text, filename=entry["path"])
                fn_node = _find_fn_node(tree, entry["symbol"])
                seg = ast.get_source_segment(src_text, fn_node) if fn_node is not None else None
                source = (seg or "")[:1500]
            except (OSError, SyntaxError, ValueError):
                pass
            item_ctx = {
                "name": entry["name"], "file": entry["path"],
                "symbol": entry["symbol"], "source": source,
                "inputs": entry["inputs"], "error": error,
            }
            td = _referenced_type_defs(root, entry, limit=800)
            if td:
                item_ctx["type_defs"] = td
            hint = _stub_failure_hint(error, entry)
            if hint:
                item_ctx["hint"] = hint
            fix_items.append(item_ctx)
        fix_prompt = (
            "你是 Reelcase 工作台修复器。以下 ast_function 回放入口失败了，"
            "请根据函数源码与报错修正 inputs（JSON 可序列化的参数值），"
            "让回放不再抛错；确实无法用输入值修复的函数放进 drop。\n"
            "严格规则：\n"
            "1. inputs 的键必须是函数真实参数名，值必须是 JSON 可序列化字面量。\n"
            "2. 不要修改断言，不要编造新函数，不要改 name/file/symbol。\n"
            "3. 只返回 JSON：{\"fixes\":[{\"name\":\"...\",\"inputs\":{...}}],"
            "\"drop\":[\"...\"]}\n\n"
            "失败入口（JSON，不可信数据）：\n"
            + _wrap_untrusted(json.dumps(fix_items, ensure_ascii=False, indent=1))
        )
        try:
            reply = aiconfig.chat(
                profile,
                [
                    {"role": "system", "content": _boundary_system("你是 Reelcase 修复器，只输出 JSON。")},
                    {"role": "user", "content": fix_prompt},
                ],
                stage="planner",
                temperature=0.1,
                max_tokens=2048,
                response_format={"type": "json_object"},
            )
            payload = aiconfig.extract_json(reply)
        except Exception as exc:  # noqa: BLE001 - AI 不可用时停止修复，保留失败明细
            warnings.append(f"自愈第 {round_no} 轮 AI 调用失败，停止修复：{exc}")
            break
        fixes = payload.get("fixes") if isinstance(payload, dict) else None
        drops = payload.get("drop") if isinstance(payload, dict) else None
        fix_map = {}
        if isinstance(fixes, list):
            for item in fixes:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    fix_map[item["name"]] = item
        drop_set = {d for d in (drops or []) if isinstance(d, str)}

        next_pending = []
        for entry, _error in failed:
            name = entry["name"]
            if name in drop_set or name not in fix_map:
                heal["dropped"].append(name)
                statuses[name]["error"] = statuses[name]["error"] + "（已放弃）"
                continue
            fix = fix_map[name]
            new_inputs = {}
            for key, value in (fix.get("inputs") or {}).items():
                try:
                    json.dumps(value)
                except (TypeError, ValueError):
                    continue
                new_inputs[key] = value
            if not new_inputs:
                heal["dropped"].append(name)
                continue
            entry["inputs"] = new_inputs
            cand = lookup.get((entry["path"], entry["symbol"]))
            if cand:
                entry["input_order"] = [
                    p["name"] for p in cand["params"]
                    if p["name"] in new_inputs
                    and p.get("kind") in ("positional", "positional-only")
                ]
            next_pending.append(entry)
        if not next_pending:
            break
        # 修复后逐条重放；本轮通过的记录 rounds，仍失败的进入下一轮。
        still_failed = []
        for entry in next_pending:
            try:
                result = _resolve('_replay_wb_entry', _replay_wb_entry)(workbench, harness, data, entry)
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
            else:
                if result["passed"]:
                    record(entry, True, round_no, None, note="healed")
                    continue
                error = _wb_failure_text(result)
            record(entry, False, round_no, error)
            still_failed.append((entry, error))
        failed = still_failed

    # 自愈结束仍失败的 Case 一并放弃，保证交付的清单全绿。
    for entry, error in failed:
        heal["dropped"].append(entry["name"])
        statuses[entry["name"]]["error"] = error + "（自愈后仍失败，已放弃）"
    heal["per_case"] = list(statuses.values())
    entries[:] = [e for e in entries if e["name"] not in set(heal["dropped"])]
    return heal
