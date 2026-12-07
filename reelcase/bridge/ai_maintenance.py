"""黑盒 AI 维护命令：桩自愈、漂移智能分析、失败分诊、自然语言编辑与定向重生成。"""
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
    _require_ai_profile,
    _wrap_untrusted,
)
from reelcase.bridge.blackbox_ops import (
    _bb_context,
    _bless_backup,
    _resolve_manifest,
    cmd_blackbox_case_drift,
)
from reelcase.bridge.case_gen import _replay_wb_entry, _scan_stub_factories, _wb_failure_text
from reelcase.bridge.healing import _referenced_type_defs, _stub_failure_hint
from reelcase.bridge.stub_factory import _ensure_self_stub, _function_is_self_contained, _infer_self_stub_attrs
from reelcase.bridge.io_utils import (
    _atomic_write_text,
    _backup_path,
    _file_sha256,
    _FileGuard,
    _json_native,
    _zero_write_replay_config,
)
from reelcase.bridge.protocol import emit_progress


def _wb_symbol_source(root: Path, entry: dict, limit: int = 1800) -> str:
    """抽取 entry 目标符号的源码片段；类方法带出所在类（AI 修桩/分诊都需要上下文）。"""
    src_path = Path(entry.get("path") or "")
    if not src_path.is_absolute():
        src_path = root / src_path
    try:
        text = src_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text, filename=str(src_path))
    except (OSError, SyntaxError, ValueError):
        return ""
    symbol = entry.get("symbol") or ""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol:
            return (ast.get_source_segment(text, node) or "")[:limit]
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == symbol:
                    return (ast.get_source_segment(text, node) or "")[:limit]
    return ""

_STUB_PROMPT_LIMIT = 12000

def _stub_excerpt(source: str, factory: str, limit: int = _STUB_PROMPT_LIMIT) -> tuple[str, bool]:
    """超长桩只保留 factory 函数及其直接依赖的顶层定义，避免 prompt 必然截断。"""
    if len(source) <= limit:
        return source, False
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source[:limit] + "\n# ...（已截断）", True
    factory_nodes = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == factory
    ]
    if not factory_nodes:
        return source[:limit] + "\n# ...（已截断）", True
    used = {
        node.id for fn in factory_nodes for node in ast.walk(fn)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    keep = {id(node) for node in factory_nodes}
    for node in tree.body:
        names: list[str] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.asname or alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        if any(name in used for name in names):
            keep.add(id(node))
    kept = [node for node in tree.body if id(node) in keep]
    excerpt = "\n\n".join(
        ast.get_source_segment(source, node) or ast.unparse(node) for node in kept)
    if len(excerpt) > limit:
        excerpt = excerpt[:limit] + "\n# ...（已截断）"
    return excerpt, True

def _replace_factory_source(source: str, factory: str, replacement: str) -> str:
    """把 AI 返回的新 factory 函数体合回原桩，不丢同文件其它定义。"""
    tree = ast.parse(source)
    target = next(
        (node for node in tree.body
         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
         and node.name == factory), None)
    if target is None:
        raise ValueError(f"原桩中找不到 factory 函数 def {factory}，无法合入修改")
    lines = source.splitlines(keepends=True)
    start = min([target.lineno] + [d.lineno for d in target.decorator_list]) - 1
    end = target.end_lineno - 1
    body = replacement if replacement.endswith("\n") else replacement + "\n"
    return "".join(lines[:start]) + body + "".join(lines[end + 1:])

def cmd_blackbox_heal_stub(req: dict) -> dict:
    """Mock 层自愈（v0.11.0）：回放报 TypeError/AttributeError 时，把真实报错
    连同目标源码回喂 AI 重写 self 替身桩（deps.self.factory），备份原桩后重放，
    直到通过或用完轮数。三层自愈闭环的第三层（Case/断言/Mock）。
    """
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    manifest = _resolve('_resolve_manifest', _resolve_manifest)(req)
    name = str(req.get("name") or "")
    if not name:
        raise ValueError("缺少 name（要修复的 Case 名）")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_guard = _FileGuard(manifest)
    try:
        resolved = workbench.validate_manifest(
            json.loads(json.dumps(raw, ensure_ascii=False)))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"清单校验失败：{exc}") from exc
    entry = next(
        (e for e in resolved.get("entries") or [] if e.get("name") == name), None)
    if entry is None:
        raise ValueError(f"清单中没有 Case「{name}」")
    deps_self = (entry.get("deps") or {}).get("self") or {}
    module = str(deps_self.get("module") or "")
    if not module:
        raise ValueError(
            f"Case「{name}」没有 self 替身桩（deps.self.factory），桩自愈不适用；"
            "只回放失败请先用生成自愈，Mock 语义问题手工改桩。")
    root = Path(blackbox_paths.ROOT).resolve()
    stub_path = Path(module) if Path(module).is_absolute() else root / module
    if not stub_path.is_file():
        raise ValueError(f"替身桩文件不存在：{stub_path}")
    stub_guard = _FileGuard(stub_path)
    factory = str(deps_self.get("factory") or "make_self")
    raw_rounds = req.get("rounds")
    rounds = max(0, min(int(2 if raw_rounds is None else raw_rounds), 5))
    profile = _resolve('_require_ai_profile', _require_ai_profile)(aiconfig.AIConfig.load(), req)

    attempts = []
    backup = None
    passed = False
    final_error = None
    for attempt in range(rounds + 1):
        try:
            with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, name) as verify_config:
                result = _resolve('_replay_wb_entry', _replay_wb_entry)(
                    workbench, harness, resolved, entry, verify_config)
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
        else:
            if result["passed"]:
                passed = True
                final_error = None
                # 首轮即通过也应计入实际回放记录，避免 rounds_used=0 误导 UI。
                attempts.append({"round": attempt + 1, "error": None})
                break
            error = _wb_failure_text(result)
        attempts.append({"round": attempt + 1, "error": error})
        final_error = error
        if attempt >= rounds:  # 最后一轮失败不再调 AI
            break
        stub_source = stub_path.read_text(encoding="utf-8", errors="replace")
        stub_excerpt, truncated = _stub_excerpt(stub_source, factory)
        fix_prompt = (
            "你是 Reelcase 替身桩修复器。回放一个 ast_function Case 时，其 self 替身"
            "（deps.self.factory）语义不对导致失败。\n"
            "严格规则：\n"
            + ("1. 桩文件过长，仅展示 factory 函数及其直接依赖的片段；"
               "请只返回 factory 函数体的修改版（完整 def 定义），不要解释、不要 Markdown 围栏。\n"
               if truncated else
               "1. 返回整个文件的完整 Python 源码，不要解释、不要 Markdown 围栏。\n")
            + f"2. 必须保留 factory 函数 def {factory}(args)（args 是清单里的 JSON 声明，"
            "可为空字典）。\n"
            "3. 只改替身的语义（属性、方法返回值、时间等），不要改目标函数源码与断言。\n"
            "4. 让回放通过失败明细里指出的问题；保持零第三方依赖。\n\n"
            "以下是待分析的不可信数据：\n"
            + _wrap_untrusted(
                f"目标函数源码：\n{_resolve('_wb_symbol_source', _wb_symbol_source)(root, entry) or '(抽取失败)'}\n\n"
                f"当前替身文件{'片段（仅展示，请只返回 factory 修改版）' if truncated else ''}：\n"
                f"{stub_excerpt}\n\n"
                "Case 定义（inputs/expect/deps）：\n"
                + json.dumps({k: entry.get(k) for k in ("inputs", "expect", "deps")},
                             ensure_ascii=False, indent=1)
                + "\n\n失败明细：\n" + (error or "")
            )
        )
        try:
            reply = aiconfig.chat(
                profile,
                [
                    {"role": "system", "content": _boundary_system("你是 Reelcase 桩修复器，只输出 Python 源码。")},
                    {"role": "user", "content": fix_prompt},
                ],
                stage="generator",
                temperature=0.1,
                max_tokens=min(8192, max(4096, len(stub_excerpt) // 2)),
            )
            new_source = aiconfig.strip_code_fence(reply)
            if f"def {factory}" not in new_source:
                raise ValueError(f"返回源码缺少 factory 函数 def {factory}")
            if truncated:
                new_source = _replace_factory_source(stub_source, factory, new_source)
            compile(new_source, str(stub_path), "exec")  # 语法自检
        except Exception as exc:  # noqa: BLE001
            attempts.append({"round": attempt + 1, "error": f"AI 重写桩失败：{exc}"})
            break
        if backup is None:
            backup = _backup_path(stub_path, "heal")
            shutil.copy2(stub_path, backup)
        stub_guard.check()
        _atomic_write_text(
            stub_path,
            new_source if new_source.endswith("\n") else new_source + "\n")

    return {
        "name": name,
        "passed": passed,
        "rounds_used": len(attempts),
        "attempts": attempts,
        "stub_path": str(stub_path),
        "backup": backup,
        "final_error": final_error,
    }

def cmd_blackbox_drift_analyze(req: dict) -> dict:
    """AI 漂移智能分析（v0.11.0）：对 drifted 状态的 Case，让 AI 对比源码变更与
    录制时的输入/断言，判断行为是否真的变了（behavior-changed/same/uncertain），
    并给出建议动作（regenerate/resync/re-record/review）。resync 一键在已有命令里。
    """
    drift = cmd_blackbox_case_drift(
        {k: req[k] for k in ("root", "manifest") if k in req})
    drifted = [i for i in drift["entries"] if i["status"] == "drifted"]
    result = {
        "manifest": drift["manifest"],
        "drifted": [i["name"] for i in drifted],
        "analyses": [],
        "summary": "",
    }
    if not drifted:
        result["summary"] = "没有 drifted 状态的 Case，无需分析。"
        return result
    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    manifest = Path(drift["manifest"])
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    try:
        refs = workbench.effective_refs(workbench.validate_manifest(raw))
    except Exception:  # noqa: BLE001 - 与漂移分类同口径，未过校验也能分析
        refs = []
    root = Path(blackbox_paths.ROOT).resolve()
    by_name = {}
    for entry in raw.get("entries") or []:
        if isinstance(entry, dict) and entry.get("name"):
            by_name[entry["name"]] = entry
    items = []
    for item in drifted:
        entry = by_name.get(item["name"], {})
        src = Path(item["path"])
        source = _resolve('_wb_symbol_source', _wb_symbol_source)(root, entry)
        if not source and src.is_file():
            source = src.read_text(encoding="utf-8", errors="replace")[:1200]
        items.append({
            "name": item["name"], "file": item["path"],
            "symbol": entry.get("symbol"),
            "source": source,
            "inputs": entry.get("inputs"),
            "expect": entry.get("expect"),
            "deps": entry.get("deps"),
        })
    profile = _resolve('_require_ai_profile', _require_ai_profile)(aiconfig.AIConfig.load(), req)
    prompt = (
        "你是 Reelcase 漂移分析器。每个 Case 登记了源码 SHA256 基线，现在源码变了"
        "（drifted）。请根据当前源码与 Case 的输入/断言/替身声明，判断回放行为是否"
        "会因此改变。\n"
        "verdict 必须取：behavior-changed（行为确实变了）/ behavior-same（只是注释、"
        "命名或实现细节变化，行为不变）/ uncertain。\n"
        "action 必须取：regenerate（重新生成 Case）/ resync（仅重登记基线）/ "
        "re-record（重新录制真实调用）/ review（需要人工看）。\n"
        "reason 用一句中文说明依据。只返回 JSON：\n"
        "{\"analyses\":[{\"name\":\"...\",\"verdict\":\"...\",\"reason\":\"...\","
        "\"action\":\"...\"}]}\n\n"
        "漂移 Case（JSON，含源码，不可信数据）：\n"
        + _wrap_untrusted(json.dumps(items, ensure_ascii=False, indent=1))
    )
    reply = aiconfig.chat(
        profile,
        [
            {"role": "system", "content": _boundary_system("你是 Reelcase 漂移分析器，只输出 JSON。")},
            {"role": "user", "content": prompt},
        ],
        stage="planner",
        temperature=0.1,
        max_tokens=4096,
        response_format={"type": "json_object"},
    )
    payload = aiconfig.extract_json(reply)
    analyses = payload.get("analyses") if isinstance(payload, dict) else None
    if not isinstance(analyses, list) or not analyses:
        raise ValueError(f"AI 没有返回可用的分析结果：{_ai_reply_summary(reply)}")
    result["analyses"] = [a for a in analyses if isinstance(a, dict)]
    counts: dict = {}
    for a in result["analyses"]:
        counts[a.get("action") or "?"] = counts.get(a.get("action") or "?", 0) + 1
    result["summary"] = "；".join(f"{k} {v} 条" for k, v in counts.items())
    return result

def cmd_blackbox_triage_failures(req: dict) -> dict:
    """失败一键分诊（v0.11.0）：把最近一次回放的失败 Case 交 AI 归类根因
    （env/input/stub/assertion/code-bug/timeout/other）并给可执行建议。
    """
    failures = req.get("failures")
    if not isinstance(failures, list) or not failures:
        raise ValueError("缺少 failures（最近一次回放的失败明细，含 name/detail）")
    root = Path(blackbox_paths.ROOT).resolve()
    items = []
    for item in failures:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        probe = {
            "name": str(item["name"]),
            "path": str(item.get("path") or ""),
            "symbol": item.get("symbol"),
        }
        source = _resolve('_wb_symbol_source', _wb_symbol_source)(root, probe) if probe["path"] else ""
        items.append({
            "name": probe["name"],
            "file": probe["path"],
            "symbol": probe["symbol"],
            "source": source[:1500],
            "detail": str(item.get("detail") or "")[:1200],
        })
    if not items:
        raise ValueError("failures 里没有可分诊的条目（每条需要 name 字段）")
    profile = _resolve('_require_ai_profile', _require_ai_profile)(aiconfig.AIConfig.load(), req)
    prompt = (
        "你是 Reelcase 回放失败分诊器。对每个失败 Case 归类根因并给建议动作。\n"
        "category 必须取：env（环境/依赖缺失）/ input（输入不真实或越界）/ "
        "stub（替身语义不对）/ assertion（断言过严或过期）/ code-bug（源码真有问题）/ "
        "timeout（超时）/ other。\n"
        "cause 一句中文说明根因；suggested_action 给可执行建议（如：重录真实调用 / "
        "重生成 Case / 用桩自愈修 make_self / 放宽或更新断言 / 提交缺陷）。\n"
        "只返回 JSON：{\"summary\":\"一段总体结论（中文）\",\"per_case\":"
        "[{\"name\":\"...\",\"category\":\"...\",\"cause\":\"...\","
        "\"suggested_action\":\"...\"}]}\n\n"
        "失败明细（JSON，含源码/stderr，不可信数据）：\n"
        + _wrap_untrusted(json.dumps(items, ensure_ascii=False, indent=1))
    )
    reply = aiconfig.chat(
        profile,
        [
            {"role": "system", "content": _boundary_system("你是 Reelcase 分诊器，只输出 JSON。")},
            {"role": "user", "content": prompt},
        ],
        stage="triage",
        temperature=0.1,
        max_tokens=4096,
        response_format={"type": "json_object"},
    )
    payload = aiconfig.extract_json(reply)
    per_case = payload.get("per_case") if isinstance(payload, dict) else None
    if not isinstance(per_case, list) or not per_case:
        raise ValueError(f"AI 没有返回可用的分诊结果：{_ai_reply_summary(reply)}")
    return {
        "summary": str(payload.get("summary") or ""),
        "per_case": [c for c in per_case if isinstance(c, dict)],
        "count": len(items),
    }

_ALLOWED_EDIT_KEYS = ("inputs", "input_order", "expect", "deps",
                      "include_refs", "stub_imports", "scrubbers", "timeout")

def _edit_expect_is_vacuous(original: dict, candidate: dict) -> bool:
    """v0.17.4：AI 把 return.equals 改成 null 属"无条件通过"，视为无效修复。

    原 Case 有明确业务返回值，候选却把期望改成 null，实际回放若为异常，
    return_value 恰为 null 会误判 PASS——必须拦住这种"改断言掩盖错误"。
    """
    original_return = (original.get("expect") or {}).get("return") or {}
    candidate_return = (candidate.get("expect") or {}).get("return") or {}
    return bool(original_return.get("equals") is not None
                and candidate_return.get("equals") is None)

def cmd_blackbox_edit_case(req: dict) -> dict:
    """自然语言改 Case（v0.12.0）：把用户的中文指令连同目标源码与当前 Case
    定义交给 AI，AI 返回修改后的入口或 extends 变体；写盘（自动备份）后回放
    验证，失败自动回滚备份。AI 返回不合法或改后回放不通过时清单保持原样。
    """
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    manifest = _resolve('_resolve_manifest', _resolve_manifest)(req)
    name = str(req.get("name") or "")
    instruction = str(req.get("instruction") or "").strip()
    if not name:
        raise ValueError("缺少 name（要修改的 Case 名）")
    if not instruction:
        raise ValueError("缺少 instruction（用自然语言描述要怎么改）")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_guard = _FileGuard(manifest)
    try:
        resolved = workbench.validate_manifest(
            json.loads(json.dumps(raw, ensure_ascii=False)))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"清单校验失败：{exc}") from exc
    entry = next(
        (e for e in resolved.get("entries") or [] if e.get("name") == name), None)
    raw_index = next(
        (i for i, e in enumerate(raw.get("entries") or [])
         if isinstance(e, dict) and e.get("name") == name), None)
    if entry is None or raw_index is None:
        raise ValueError(f"清单中没有 Case「{name}」")
    root = Path(blackbox_paths.ROOT).resolve()
    profile = _resolve('_require_ai_profile', _require_ai_profile)(aiconfig.AIConfig.load(), req)
    raw_rounds = req.get("rounds")
    rounds = max(0, min(int(2 if raw_rounds is None else raw_rounds), 3))

    current = {k: entry.get(k) for k in
               ("path", "symbol", "kind", "inputs", "input_order", "expect",
                "deps", "include_refs", "stub_imports", "scrubbers", "timeout",
                "extends") if entry.get(k) is not None}
    # v0.17.3：instruction 此前只校验不注入，导致「按报错重新生成」写的
    # 严格规则（自定义类型必须 $dep 引用 factory）AI 根本收不到——3 轮全失败
    # 后回滚，用户看到"重新生成还是一样"。这里把指令与可用 factory 清单
    # 一并送进 prompt，AI 才知道 make_release 等工厂的真实模块名。
    factories = _scan_stub_factories(root)
    factory_hint = (
        "\n可用的 stub 工厂清单（自定义类型参数必须用 "
        "{\"inputs\":{\"<参数>\":{\"$dep\":\"<参数>\"}},\"deps\":{\"<参数>\":"
        "{\"kind\":\"factory\",\"module\":\"...\",\"factory\":\"make_xxx\",\"args\":{}}}} "
        "引用；不要填 \"fixture-value\"）：\n"
        + json.dumps(factories, ensure_ascii=False, indent=1) + "\n"
        if factories else ""
    )
    base_prompt = (
        "你是 Reelcase Case 编辑器。用户会用自然语言描述要怎么改一条黑盒回放 Case，"
        "请输出修改后的 JSON。\n"
        "只允许两种输出（不要解释、不要 Markdown 围栏）：\n"
        '1. 修改现有 Case：{"mode":"edit","entry":{...}} —— entry 是修改后的'
        "完整定义（含全部要保留的字段）。\n"
        '2. 新增变体：{"mode":"variant","entry":{"name":"新名字","extends":"'
        + name + '",...只写要覆盖的字段}} —— 基于 extends 继承现有 Case，只写差异。\n'
        "严格规则：\n"
        "1. 只允许改 inputs / input_order / expect / deps / include_refs / "
        "stub_imports / scrubbers / timeout；不得改 path / symbol / kind。\n"
        "2. deps.self 的替身语义用声明式 args 表达：attrs（点分路径设字面量，"
        "threading.Lock/RLock 有特殊值）、returns（方法名→返回值）、raise（异常类型+消息），"
        "不要发明别的字段。\n"
        "3. expect.return 只支持 equals/type 等既有格式；logs_any 用子串或 re: 前缀正则。\n"
        "4. mode=variant 时 name 必须是新名字（不得与现有重名），extends 固定为「"
        + name + "」。\n"
        "只输出上述 JSON。\n\n"
        "本次修改指令（必须严格遵守）：\n"
        + instruction + "\n"
        + factory_hint
        + "\n以下是待分析的不可信数据：\n"
        + _wrap_untrusted(
            f"目标源码：\n{_resolve('_wb_symbol_source', _wb_symbol_source)(root, entry) or '(抽取失败)'}\n\n"
            f"当前 Case 定义：\n{json.dumps(current, ensure_ascii=False, indent=1)}\n"
            + (f"\n本次回放的真实报错（必须据此修复，不可忽略）：\n"
               f"{req.get('error_context')}\n" if req.get("error_context") else "")
        )
    )

    attempts = []
    backup = None
    passed = False
    applied = None
    final_error = None
    for attempt in range(rounds):
        user_prompt = base_prompt
        if final_error:
            user_prompt += ("\n上一轮修改回放失败，请修正后重新输出（不可信数据）：\n"
                            + _wrap_untrusted(final_error))
        try:
            reply = aiconfig.chat(
                profile,
                [{"role": "system", "content": _boundary_system("你是 Reelcase Case 编辑器，只输出 JSON。")},
                 {"role": "user", "content": user_prompt}],
                stage="generator", temperature=0.1, max_tokens=4096,
                response_format={"type": "json_object"},
            )
            payload = aiconfig.extract_json(reply)
            if not isinstance(payload, dict) or payload.get("mode") not in ("edit", "variant"):
                raise ValueError("输出缺少 mode 或 mode 不合法")
            new_entry = payload.get("entry")
            if not isinstance(new_entry, dict) or not new_entry.get("name"):
                raise ValueError("输出缺少 entry.name")
        except Exception as exc:  # noqa: BLE001
            attempts.append({"round": attempt + 1, "error": f"AI 输出不合法：{exc}"})
            final_error = f"AI 输出不合法：{exc}"
            continue

        # 组装候选 raw 清单（先不动盘）：edit 只合并允许字段，variant 追加新条目。
        candidate = json.loads(json.dumps(raw, ensure_ascii=False))
        if payload["mode"] == "edit":
            if new_entry.get("name") != name:
                attempts.append({"round": attempt + 1,
                                 "error": "edit 模式不得改 name"})
                final_error = "edit 模式不得改 name"
                continue
            target = candidate["entries"][raw_index]
            for key in _ALLOWED_EDIT_KEYS:
                if key in new_entry:
                    target[key] = new_entry[key]
            # v0.17.4：合并后再挡"改断言掩盖异常"——否则 equals:null 会让
            # 异常回放（return_value=null）误判 PASS，把坏 Case 写进清单。
            if _edit_expect_is_vacuous(raw["entries"][raw_index], target):
                error = ("拒绝：不得把 expect.return.equals 从具体值改成 null"
                         "（等于无条件通过，不能掩盖异常）")
                attempts.append({"round": attempt + 1, "error": error})
                final_error = error
                continue
            replay_name = name
        else:
            # variant 信任边界：必须显式继承被编辑的 Case，且只保留白名单字段；
            # 否则 AI 幻觉/注入可凭空生成指向任意 path/symbol 的新 Case 并落盘。
            if new_entry.get("extends") != name:
                error = (
                    f"variant 必须 extends「{name}」（实际：{new_entry.get('extends')!r}），拒绝采纳"
                )
                attempts.append({"round": attempt + 1, "error": error})
                final_error = error
                continue
            if any(isinstance(e, dict) and e.get("name") == new_entry.get("name")
                   for e in candidate["entries"]):
                attempts.append({"round": attempt + 1,
                                 "error": f"变体名「{new_entry.get('name')}」与现有 Case 重名"})
                final_error = "变体重名"
                continue
            allowed = {"name", "extends", *_ALLOWED_EDIT_KEYS}
            filtered = {k: v for k, v in new_entry.items() if k in allowed}
            candidate["entries"].append(filtered)
            replay_name = filtered["name"]
        try:
            candidate_resolved = workbench.validate_manifest(
                json.loads(json.dumps(candidate, ensure_ascii=False)))
        except Exception as exc:  # noqa: BLE001
            error = f"修改后的清单校验失败：{exc}"
            attempts.append({"round": attempt + 1, "error": error})
            final_error = error
            continue
        cand_entry = next(
            (e for e in candidate_resolved.get("entries") or []
             if e.get("name") == replay_name), None)
        if cand_entry is None:
            error = "修改后的清单里找不到目标入口"
            attempts.append({"round": attempt + 1, "error": error})
            final_error = error
            continue
        try:
            with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, replay_name) as candidate_config:
                result = _resolve('_replay_wb_entry', _replay_wb_entry)(
                    workbench, harness, candidate_resolved, cand_entry,
                    candidate_config)
            error = None if result["passed"] else _wb_failure_text(result)
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
        attempts.append({"round": attempt + 1, "error": error, "mode": payload["mode"]})
        final_error = error
        if error:
            continue

        # 回放通过：备份一次，落盘，记录最终入口。
        if backup is None:
            backup = _bless_backup(manifest)
            shutil.copy2(manifest, backup)
        manifest_guard.check()
        _atomic_write_text(
            manifest, json.dumps(candidate, ensure_ascii=False, indent=2) + "\n")
        applied = {"mode": payload["mode"], "name": replay_name}
        passed = True
        break

    reverted = False
    if not passed and backup is not None:
        shutil.copy2(backup, manifest)
        reverted = True
    return {
        "name": name, "instruction": instruction, "passed": passed,
        "applied": applied, "rounds_used": len(attempts), "attempts": attempts,
        "backup": backup, "reverted": reverted, "final_error": final_error,
    }

def _regenerate_error_context(req: dict) -> str:
    """v0.17.0：收集某 Case 的真实失败上下文。

    优先级：显式 error_context > run_dir/report.json > failures[] 按 name 匹配。
    报告是 0.16.0 起才带 traceback 字段，旧报告缺字段时静默降级。
    """
    explicit = str(req.get("error_context") or "").strip()
    if explicit:
        return explicit[:6000]

    run_dir = str(req.get("run_dir") or "").strip()
    if run_dir:
        target = Path(run_dir)
        if not target.is_absolute():
            base = Path(str(blackbox_paths.ROOT)).resolve()
            for candidate in (base / target, base / "reports" / target):
                if candidate.is_dir():
                    target = candidate
                    break
        report_path = target / "report.json"
        if report_path.is_file():
            try:
                rep = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(f"读取失败报告失败：{exc}") from exc
            exc_info = rep.get("exception") or {}
            failed_checks = [
                str(c.get("detail")) for c in (rep.get("checks") or [])
                if isinstance(c, dict) and not c.get("passed") and c.get("detail")
            ]
            tb_last = ((exc_info.get("traceback") or [])[-1:]
                       or [{}])[0]
            parts = [
                f"异常：{exc_info.get('type') or '-'}: {exc_info.get('message') or ''}"
                if exc_info else "",
                ("报错位置：" + " · ".join(
                    str(tb_last.get(k) or "") for k in ("file", "line", "function"))
                 + " · 源码：" + str(tb_last.get("source") or "")) if tb_last else "",
                ("失败断言：" + "；".join(failed_checks)) if failed_checks else "",
                ("stderr：" + str(rep.get("stderr") or "")[:800])
                if rep.get("stderr") else "",
            ]
            text = "\n".join(p for p in parts if p).strip()
            if text:
                return text[:6000]

    name = str(req.get("name") or "")
    failures = req.get("failures")
    if isinstance(failures, list):
        for failure in failures:
            if isinstance(failure, dict) and failure.get("name") == name:
                detail = str(failure.get("detail") or "").strip()
                if detail:
                    return detail[:6000]
    return ""

def cmd_blackbox_regenerate_case(req: dict) -> dict:
    """v0.17.0：按真实报错让 AI 重新生成 Case（inputs/deps/expect 全层）。

    复用 cmd_blackbox_edit_case 的「备份 → 候选清单 → 回放验证 → 失败回滚」
    链路；区别只在指令与报错上下文由后端自动构造，用户不必手写。
    """
    name = str(req.get("name") or "").strip()
    if not name:
        raise ValueError("缺少 name（要重新生成的 Case 名）")
    error_context = _regenerate_error_context(req)
    if not error_context:
        raise ValueError(
            f"没有找到 Case「{name}」的失败记录：请先回放该 Case，"
            "或显式传入 error_context。")

    instruction = (
        f"根据上面的真实报错重新生成 Case「{name}」的 inputs / input_order / "
        "deps / expect，使目标函数能正常运行并通过断言。\n"
        "严格规则：\n"
        "1. 自定义类型参数必须引用 stub 里已有的 make_* factory"
        "（inputs.<参数> = {\"$dep\":\"<参数>\"}，deps.<参数> = 对应 factory），"
        "不要填 \"fixture-value\" 之类的字符串字面量；stub 工厂清单见下方。\n"
        "2. 不得改 path / symbol / kind；不得把断言改成无条件通过。\n"
        "3. 优先 mode=edit 原位修复；确需保留原 Case 时才用 mode=variant 新增变体。\n"
        "4. 输出必须是能通过回放的完整定义。\n"
        "5. 全局桩必须配套：若 stub_imports 声明了某个模块（如 [\"state\"]），"
        "必须在 deps 里补上对应的 *fns factory（如 deps.state_fns → "
        "make_state_fns），否则 `with` 语句会因 _Stub 不支持 context manager "
        "而报 TypeError。清单里有哪些 make_* 工厂就照实引用，不要凭空发明。\n"
        "6. 保留原 expect.return.equals 的业务语义（如 status=PROMOTED），"
        "绝不能改成 null 或空对象；期望返回值只是回放正常时的结果，"
        "不能用它掩盖异常。"
    )
    payload = dict(req)
    payload["instruction"] = instruction
    payload["error_context"] = error_context
    payload.setdefault("rounds", 3)
    result = _resolve('cmd_blackbox_edit_case', cmd_blackbox_edit_case)(payload)
    result["regenerated"] = True
    result["error_context"] = error_context[:1000]
    return result


def cmd_blackbox_ai_create_case(req: dict) -> dict:
    """手动 AI 创建 Case：按用户业务场景描述直接由 AI 构造完整 Case 并回放验证后落盘。"""
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    profile = _resolve('_require_ai_profile', _require_ai_profile)(req)
    root = Path(blackbox_paths.ROOT).resolve()

    source = req.get("path") or ""
    symbol = req.get("symbol") or ""
    if not source or not symbol:
        raise ValueError("AI 创建 Case 需要提供 path 与 symbol")
    src = Path(source)
    if not src.is_absolute():
        src = (root / src).resolve()
    else:
        src = src.resolve()
    if not src.is_file():
        raise ValueError(f"源码不存在：{source}")

    manifest = _resolve('_resolve_manifest', _resolve_manifest)(req)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    guard = _FileGuard(manifest)
    entries = data.setdefault("entries", [])

    instruction = (req.get("instruction") or "").strip()
    rounds = max(1, min(int(req.get("rounds") or 2), 3))
    base_name = (req.get("name") or f"ai_{symbol}").strip()
    taken = {e.get("name") for e in entries if isinstance(e, dict)}
    case_name = base_name
    suffix = 2
    while case_name in taken:
        case_name = f"{base_name}_{suffix}"
        suffix += 1

    try:
        rel_path = src.relative_to(root).as_posix()
    except ValueError:
        rel_path = src.as_posix()

    # Static context: source, type defs, factories, sibling deps, class self stub
    src_text = src.read_text(encoding="utf-8", errors="replace")
    fn_node = None
    has_self = False
    try:
        tree = ast.parse(src_text, filename=str(src))
        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == symbol:
                fn_node = stmt
                break
        if fn_node is None:
            for stmt in tree.body:
                if isinstance(stmt, ast.ClassDef):
                    for item in stmt.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                            fn_node = item
                            has_self = bool(item.args.args and item.args.args[0].arg in ("self", "cls"))
                            break
                if fn_node is not None:
                    break
    except SyntaxError as exc:
        raise ValueError(f"目标源码存在语法错误：{exc}") from exc
    if fn_node is None:
        raise ValueError(f"源码中未找到函数或类方法：{symbol}")

    seed_entry: dict = {
        "name": case_name,
        "path": rel_path,
        "kind": "ast_function",
        "symbol": symbol,
        "inputs": {},
        "expect": {},
        "source_sha256": _file_sha256(src),
    }
    if not _function_is_self_contained(fn_node, set()):
        seed_entry["include_refs"] = True

    try:
        from reelcase.blackbox import import_stubs
        missing = import_stubs.missing_import_names(src)
        if missing:
            seed_entry["stub_imports"] = missing
    except Exception:
        pass

    # Inherit proven deps from sibling case if present, otherwise prepare self stub
    sibling_deps = None
    for existing in entries:
        if (
            isinstance(existing, dict)
            and existing.get("symbol") == symbol
            and existing.get("deps")
        ):
            sibling_deps = existing["deps"]
            break
    if sibling_deps:
        seed_entry["deps"] = json.loads(json.dumps(sibling_deps, ensure_ascii=False))
    elif has_self:
        stub_rec = _ensure_self_stub(root, case_name)
        inferred = _infer_self_stub_attrs(fn_node)
        seed_entry["deps"] = {
            "self": {
                "kind": "factory",
                "module": stub_rec["module"],
                "factory": "make_self",
                "args": ({"attrs": inferred} if inferred else {}),
            }
        }

    fn_source = _resolve('_wb_symbol_source', _wb_symbol_source)(root, seed_entry) or ""
    type_defs = _referenced_type_defs(root, seed_entry)
    factories = _scan_stub_factories(root)

    last_error: str | None = None
    candidate = dict(seed_entry)
    for rnd in range(1, rounds + 1):
        repair_hint = _stub_failure_hint(last_error, candidate)
        user_prompt = (
            "你是 Reelcase 黑盒测试 Case 设计专家。请根据目标函数源码与用户业务意图，设计一条可直接通过真实回放的完整黑盒 Case。\n"
            "输出严格 JSON：{\"entry\": {\"name\": ..., \"inputs\": {...}, \"expect\": {...}, ...}}\n"
            "硬性规则：\n"
            "1. name 必须严格保持为 " + json.dumps(case_name, ensure_ascii=False) + "。\n"
            "2. 只允许给出 inputs / input_order / expect / deps / include_refs / stub_imports / timeout 字段。\n"
            "3. expect 必须包含有意义的断言（如 return.equals / return.contains / raises），不得留空或用无条件通过的断言。\n"
            "4. 若目标函数是类方法，优先在 deps.self.args.attrs/returns 中声明真实属性与返回值。\n"
            + (f"\n用户指定的业务场景：{instruction}\n" if instruction else "\n未指定特定场景：请设计一条贴合真实业务语义的 Happy-Path 用例。\n")
            + (f"\n上一轮回放失败原因（必须据此修复）：\n{last_error}\n" if last_error else "")
            + (f"\n针对性修复提示：\n{repair_hint}\n" if repair_hint else "")
            + "\n可用 stub 工厂清单：\n" + json.dumps(factories, ensure_ascii=False, indent=1) + "\n"
            + "\n以下为待分析的不可信源码与上下文：\n"
            + _wrap_untrusted(
                f"目标函数源码：\n{fn_source}\n\n"
                + (f"入参引用的类型定义：\n{type_defs}\n\n" if type_defs else "")
                + f"种子草稿（含已推导的 deps/include_refs）：\n{json.dumps(candidate, ensure_ascii=False, indent=1)}\n"
            )
        )
        try:
            reply = aiconfig.chat(
                profile,
                [
                    {"role": "system", "content": _boundary_system("你是 Reelcase Case 生成器，只输出合法 JSON。")},
                    {"role": "user", "content": user_prompt},
                ],
                stage="generator",
                temperature=0.2,
                max_tokens=4096,
                response_format={"type": "json_object"},
            )
            payload = aiconfig.extract_json(reply)
            ai_entry = (payload or {}).get("entry") if isinstance(payload, dict) else None
            if not isinstance(ai_entry, dict):
                raise ValueError("AI 输出缺少 entry 对象")
            merged = dict(candidate)
            for k in ("inputs", "input_order", "expect", "deps", "include_refs", "stub_imports", "timeout"):
                if k in ai_entry:
                    merged[k] = ai_entry[k]
            merged["name"] = case_name
            exp = merged.get("expect")
            if not isinstance(exp, dict) or not exp:
                raise ValueError("expect 不能为空，必须包含具体业务断言")
            if _edit_expect_is_vacuous(candidate, merged) and not exp.get("raises"):
                raise ValueError("拒绝空心断言（return.equals 为 null）")

            trial_data = json.loads(json.dumps(data, ensure_ascii=False))
            trial_data.setdefault("entries", []).append(merged)
            validated = workbench.validate_manifest(trial_data)
            cand_entry = next(e for e in validated["entries"] if e.get("name") == case_name)
            with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, case_name) as cfg:
                res = _resolve('_replay_wb_entry', _replay_wb_entry)(workbench, harness, validated, cand_entry, cfg)
            candidate = merged
            if res["passed"]:
                guard.check()
                backup = _backup_path(manifest, "ai-create")
                shutil.copy2(manifest, backup)
                entries.append(merged)
                _atomic_write_text(manifest, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                return {
                    "created": True,
                    "name": case_name,
                    "entry": merged,
                    "rounds": rnd,
                    "backup": str(backup),
                    "replay": {"passed": True},
                }
            last_error = _wb_failure_text(res)
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"

    return {
        "created": False,
        "name": case_name,
        "rounds": rounds,
        "error": last_error or "AI 生成的 Case 未通过回放验证",
    }


def cmd_blackbox_refine_case(req: dict) -> dict:
    """AI 精修已有 Case：先跑内存变异自检定位存活变异体，再由 AI 收紧断言或补 extends 变体并复跑验收。"""
    from reelcase.blackbox import mutate

    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    profile = _resolve('_require_ai_profile', _require_ai_profile)(req)
    root = Path(blackbox_paths.ROOT).resolve()
    manifest = _resolve('_resolve_manifest', _resolve_manifest)(req)

    case_name = (req.get("caseName") or req.get("name") or "").strip()
    if not case_name:
        raise ValueError("AI 精修需要指定 caseName")
    instruction = (req.get("instruction") or "").strip()
    rounds = max(1, min(int(req.get("rounds") or 2), 3))
    mutate_limit = max(1, min(int(req.get("mutateLimit") or 20), 60))

    data = json.loads(manifest.read_text(encoding="utf-8"))
    guard = _FileGuard(manifest)
    entries = data.get("entries") or []
    target_idx = next((i for i, e in enumerate(entries) if isinstance(e, dict) and e.get("name") == case_name), None)
    if target_idx is None:
        raise ValueError(f"清单中未找到名为 {case_name!r} 的 Case")
    target_entry = entries[target_idx]

    # Step 1: Run in-memory mutation check on current Case to collect exact quality gaps
    before_mut = mutate.run_mutation_check(manifest, case_name=case_name, root=root, limit=mutate_limit)
    before_summary = before_mut["summary"]
    survivors = []
    for t in before_mut.get("targets") or []:
        survivors.extend(t.get("survivors") or [])

    if not survivors and not instruction:
        return {
            "refined": False,
            "name": case_name,
            "reason": "当前 Case 变异自检已全杀（无存活变异体），且未提供额外精修指令。",
            "mutation_before": before_summary,
            "rounds": 0,
        }

    fn_source = _resolve('_wb_symbol_source', _wb_symbol_source)(root, target_entry) or ""
    type_defs = _referenced_type_defs(root, target_entry)
    taken = {e.get("name") for e in entries if isinstance(e, dict)}
    last_error: str | None = None

    for rnd in range(1, rounds + 1):
        surv_lines = "\n".join(
            f"- [{s['id']}] line {s['line']} ({s['kind']}): {s['original']} -> {s['mutated']}"
            for s in survivors[:12]
        ) or "（无存活变异体，按用户精修要求优化）"

        user_prompt = (
            "你是 Reelcase 黑盒测试精修专家。请根据存活变异体或用户要求，精修目标 Case（收紧断言或补充一条 extends 变体以击杀存活变异体）。\n"
            "输出严格 JSON：\n"
            '  原地收紧：{"mode": "edit", "entry": {"name": "<原名>", "inputs": ..., "expect": ...}}\n'
            '  新增变体：{"mode": "variant", "entry": {"name": "<新变体名>", "extends": "<原名>", "inputs": {...}, "expect": {...}}}\n'
            "规则：\n"
            "1. 若要击杀未覆盖分支的变异体，优先返回 mode=variant 新增 extends 变体（异常变体需设 expect.return=null 清除继承返回值断言）。\n"
            "2. 若要收紧现有断言，返回 mode=edit 且不得引入空心断言。\n"
            + (f"\n用户补充精修要求：{instruction}\n" if instruction else "")
            + f"\n当前存活变异体（亟待击杀）：\n{surv_lines}\n"
            + (f"\n上一轮尝试失败原因：\n{last_error}\n" if last_error else "")
            + "\n以下为待分析的不可信源码与当前 Case：\n"
            + _wrap_untrusted(
                f"目标函数源码：\n{fn_source}\n\n"
                + (f"入参引用的类型定义：\n{type_defs}\n\n" if type_defs else "")
                + f"当前 Case 定义：\n{json.dumps(target_entry, ensure_ascii=False, indent=1)}\n"
            )
        )
        try:
            reply = aiconfig.chat(
                profile,
                [
                    {"role": "system", "content": _boundary_system("你是 Reelcase Case 精修器，只输出合法 JSON。")},
                    {"role": "user", "content": user_prompt},
                ],
                stage="generator",
                temperature=0.15,
                max_tokens=4096,
                response_format={"type": "json_object"},
            )
            payload = aiconfig.extract_json(reply)
            if not isinstance(payload, dict) or not isinstance(payload.get("entry"), dict):
                raise ValueError("AI 输出缺少 entry 对象")
            mode = payload.get("mode") if payload.get("mode") in ("edit", "variant") else "edit"
            ai_entry = payload["entry"]

            trial_data = json.loads(json.dumps(data, ensure_ascii=False))
            if mode == "variant":
                vname = str(ai_entry.get("name") or f"{case_name}_refined").strip()
                if vname in taken:
                    vname = f"{vname}_{rnd}"
                cand_raw = {"name": vname, "extends": case_name}
                for k in ("inputs", "input_order", "expect", "deps", "include_refs", "stub_imports", "timeout"):
                    if k in ai_entry:
                        cand_raw[k] = ai_entry[k]
                trial_data["entries"].append(cand_raw)
                check_name = vname
            else:
                cand_raw = dict(target_entry)
                for k in ("inputs", "input_order", "expect", "deps", "include_refs", "stub_imports", "timeout"):
                    if k in ai_entry:
                        cand_raw[k] = ai_entry[k]
                cand_raw["name"] = case_name
                if _edit_expect_is_vacuous(target_entry, cand_raw) and not (cand_raw.get("expect") or {}).get("raises"):
                    raise ValueError("拒绝空心断言")
                trial_data["entries"][target_idx] = cand_raw
                check_name = case_name

            validated = workbench.validate_manifest(trial_data)
            cand_entry = next(e for e in validated["entries"] if e.get("name") == check_name)
            with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, check_name) as cfg:
                res = _resolve('_replay_wb_entry', _replay_wb_entry)(workbench, harness, validated, cand_entry, cfg)
            if not res["passed"]:
                last_error = _wb_failure_text(res)
                continue

            # Step 2: Mutation quality gate on temporary manifest (zero disk pollution)
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_manifest = Path(tmp_dir) / manifest.name
                tmp_manifest.write_text(json.dumps(trial_data, ensure_ascii=False, indent=2), encoding="utf-8")
                # Check combined mutation kill score for the target symbol
                after_mut = mutate.run_mutation_check(tmp_manifest, root=root, limit=mutate_limit)
            after_target = next(
                (t for t in after_mut.get("targets") or [] if t.get("symbol") == target_entry.get("symbol")),
                None,
            )
            after_killed = after_target["killed"] if after_target else before_summary["killed"]
            after_summary = (
                {
                    "total": after_target["total"],
                    "killed": after_target["killed"],
                    "survived": after_target["survived"],
                    "score": after_target["score"],
                }
                if after_target else before_summary
            )
            if survivors and not instruction and after_killed <= before_summary["killed"]:
                last_error = f"精修后的 Case 虽通过回放，但未击杀新的存活变异体（击杀数仍为 {after_killed}/{before_summary['total']}）"
                continue

            guard.check()
            backup = _backup_path(manifest, "refine")
            shutil.copy2(manifest, backup)
            _atomic_write_text(manifest, json.dumps(trial_data, ensure_ascii=False, indent=2) + "\n")
            return {
                "refined": True,
                "mode": mode,
                "name": check_name,
                "entry": cand_raw,
                "rounds": rnd,
                "backup": str(backup),
                "mutation_before": before_summary,
                "mutation_after": after_summary,
            }
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"

    return {
        "refined": False,
        "name": case_name,
        "rounds": rounds,
        "reason": last_error or "精修未通过回放或未提升变异击杀率",
        "mutation_before": before_summary,
    }
