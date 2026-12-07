"""黑盒单条 Case 与项目工作台批量生成命令。"""
from __future__ import annotations

import ast
import json
import re
import shutil
import sys
import time
from pathlib import Path

from reelcase import aiconfig, analyzer
from reelcase.blackbox import paths as blackbox_paths
from reelcase.bridge._facade import resolve as _resolve
from reelcase.bridge.ai_helpers import (
    _ai_reply_summary,
    _boundary_system,
    _require_ai_profile,
    _wrap_untrusted,
)
from reelcase.bridge.blackbox_ops import _bb_context
from reelcase.bridge.healing import (
    _ai_repair_draft_entry,
    _blackbox_heal,
    _maybe_bless_draft_return,
    _only_return_mismatch,
    _replay_wb_entry,
    _wb_failure_text,
)
from reelcase.bridge.io_utils import (
    _atomic_write_text,
    _backup_path,
    _file_sha256,
    _FileGuard,
    _guarded_refs_write,
    _json_native,
    _zero_write_replay_config,
)
from reelcase.bridge.protocol import emit_progress
from reelcase.bridge.recorder_bridge import (
    _record_expect,
    cmd_blackbox_record_case,
)
from reelcase.bridge.stub_factory import (
    SELF_STUB_TEMPLATE,
    _SAFE_ANNOTATION_TOKENS,
    _SAMPLE_BUILTIN_HINTS,
    _annotation_is_safe,
    _declared_return_type,
    _ensure_self_stub,
    _function_is_self_contained,
    _infer_self_stub_attrs,
    _literal_assignment_names,
    _match_param_factory,
    _pair_global_stub_factories,
    _scan_stub_factories,
)

ROOT = Path(__file__).resolve().parents[2]


def _is_placeholder_input(value: object) -> bool:
    """生成草稿里的占位输入值（与真实业务值区分）。"""
    return value in ("fixture-value", "fixture-bytes", 0, False, [], {})

def _preserve_existing_case_semantics(draft: dict, existing: dict) -> None:
    """v0.17.5：覆盖已有 Case 时保留原 Case 能跑通的语义。

    草稿生成器只会填 fixture-value / equals:null，也不会为 stub_imports
    自动补齐 *fns factory；直接覆盖会把一条已验证通过的 Case 变成
    `_Stub` 不支持 context manager 的坏 Case。这里在覆盖前就地修补草稿：
      - 占位输入回退为原值；
      - deps 先继承原 Case 再叠加草稿（保留 state_fns 等全局桩）；
      - 草稿把具体 return.equals 改成 null 时沿用原断言；
      - include_refs / stub_imports 取并集语义。
    """
    old_inputs = existing.get("inputs") or {}
    new_inputs = draft.get("inputs") or {}
    for key, value in list(new_inputs.items()):
        if _is_placeholder_input(value) and key in old_inputs \
                and not _is_placeholder_input(old_inputs[key]):
            new_inputs[key] = old_inputs[key]

    old_deps = existing.get("deps") or {}
    if old_deps:
        merged = dict(old_deps)
        merged.update(draft.get("deps") or {})
        draft["deps"] = merged

    old_expect = existing.get("expect") or {}
    new_expect = draft.get("expect") or {}
    if ((old_expect.get("return") or {}).get("equals") is not None
            and (new_expect.get("return") or {}).get("equals") is None):
        draft["expect"] = json.loads(json.dumps(old_expect, ensure_ascii=False))
    if not draft.get("include_refs") and existing.get("include_refs"):
        draft["include_refs"] = True
    if not draft.get("stub_imports") and existing.get("stub_imports"):
        draft["stub_imports"] = existing["stub_imports"]

def cmd_blackbox_generate_case(req: dict) -> dict:
    """从选中的 Python 方法生成一个 blackbox 工作台入口草稿。"""
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    source = req.get("path", "")
    symbol = req.get("symbol", "")
    if not source or not symbol:
        raise ValueError("生成 Case 需要 path 与 symbol")
    src = Path(source).resolve()
    if not src.is_file():
        raise ValueError(f"源码不存在：{source}")

    analysis = analyzer.analyze_source(
        src.read_text(encoding="utf-8", errors="replace"), str(src)
    ).to_dict()
    fn = next((f for f in analysis.get("functions", []) if f.get("name") == symbol), None)
    if fn is None:
        names = ", ".join(f.get("name", "?") for f in analysis.get("functions", []))
        raise ValueError(f"源码中未找到方法 {symbol}；可用方法：{names or '无'}")

    _model_fields: dict[str, dict] = {}
    try:
        from reelcase.blackbox.framework_presets import extract_class_fields_from_source
        _model_fields = extract_class_fields_from_source(ast.parse(target.read_text(encoding="utf-8")))
    except Exception:
        _model_fields = {}

    def sample_value(param: dict) -> object:
        # 优先使用函数声明的字面量默认值（JSON 安全），避免 0 / "fixture-value" 触发无谓校验失败
        default_raw = param.get("default")
        if isinstance(default_raw, str) and default_raw:
            try:
                lit = ast.literal_eval(default_raw)
                if isinstance(lit, (bool, int, float, str, list, dict)) or lit is None:
                    return lit
            except (ValueError, SyntaxError):
                pass
        raw_ann = (param.get("annotation") or "").strip()
        base_ann = raw_ann.split("[", 1)[0].split("|", 1)[0].strip()
        if base_ann in _model_fields:
            return dict(_model_fields[base_ann])
        annotation = raw_ann.lower()
        pname = (param.get("name") or "").lower()
        if "session" in annotation or pname in ("db", "session", "db_session"):
            return {"rows": []}
        if "request" in annotation or pname in ("request", "req"):
            return {"method": "GET", "query_params": {}, "headers": {}, "json": {}}
        if "redis" in annotation or pname in ("redis", "redis_client", "cache"):
            return {}
        if "bool" in annotation or pname.startswith(("is_", "has_", "enable", "allow", "dry_run")):
            return False
        if "int" in annotation:
            if any(k in pname for k in ("port",)):
                return 8080
            if any(k in pname for k in ("count", "limit", "size", "timeout", "retries", "max", "num", "divisor")):
                return 1
            return 1
        if "float" in annotation:
            return 1.0
        if "list" in annotation or "tuple" in annotation or "set" in annotation:
            return []
        if "dict" in annotation or "mapping" in annotation:
            return {}
        if "bytes" in annotation:
            return "fixture-bytes"
        if any(k in pname for k in ("url", "endpoint", "uri")):
            return "https://example.invalid"
        if "email" in pname:
            return "user@example.invalid"
        return "fixture-value"

    params = [p for p in fn.get("params", []) if p.get("name") not in ("self", "cls")]
    inputs = {p["name"]: sample_value(p) for p in params}
    input_order = [p["name"] for p in params]
    has_self = any(p.get("name") in ("self", "cls") for p in fn.get("params", []))

    # v0.16.0：自定义类型参数（如 release: ReleaseSpec）用现成的 stub factory
    # 注入真实对象，避免字符串字面量触发 AttributeError。匹配到就改为 $dep 引用。
    _root_for_factories = blackbox_paths.ROOT.resolve()
    _factories = _scan_stub_factories(_root_for_factories)
    matched_factories: dict[str, dict] = {}
    for p in params:
        fac = _match_param_factory(p.get("annotation") or "", p["name"], _factories)
        if fac is not None:
            matched_factories[p["name"]] = fac
            inputs[p["name"]] = {"$dep": p["name"]}

    entry = {
        "name": req.get("name") or f"auto_{symbol}",
        "path": src.as_posix(),
        "kind": "ast_function",
        "symbol": symbol,
        "inputs": inputs,
        "input_order": input_order,
        "expect": {
            "return": {"equals": None},
            "logs_none": ["Traceback"],
        },
        "source_sha256": _file_sha256(src),
    }

    # 静态检测：函数引用了任何同文件模块级名字（字面量常量、类、顶层 import）
    # 时自动补 include_refs，避免草稿首跑 NameError（v0.2.0，不再依赖人工编辑）。
    # v0.8.0：目标可以是类体方法——查找时同样遍历 ClassDef 的方法体。
    auto_included_refs = False
    try:
        src_tree = ast.parse(src.read_text(encoding="utf-8", errors="replace"))
        fn_node = None
        for statement in src_tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name == symbol:
                fn_node = statement
                break
        if fn_node is None:
            for statement in src_tree.body:
                if not isinstance(statement, ast.ClassDef):
                    continue
                for item in statement.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                        fn_node = item
                        break
                if fn_node is not None:
                    break
        if fn_node is not None and not _function_is_self_contained(fn_node, set()):
            entry["include_refs"] = True
            auto_included_refs = True
    except (OSError, SyntaxError, ValueError):
        pass

    # v0.8.0：目标模块顶层 import 在当前解释器缺失的（flask/本地模块等）自动
    # 登记 stub_imports——回放侧预装 PEP 562 桩模块（与录制容错机制同一套，
    # 双向对称），避免隔离 exec 时 NameError。
    try:
        from reelcase.blackbox import import_stubs  # noqa: PLC0415

        missing = import_stubs.missing_import_names(src)
        if missing:
            entry["stub_imports"] = missing
    except (OSError, SyntaxError, ValueError):
        pass

    root = blackbox_paths.ROOT.resolve()
    ref_record = None
    try:
        src.relative_to(root)
    except ValueError:
        with _guarded_refs_write(workbench):
            ref_record = workbench.register_ref(str(src))

    manifest_arg = req.get("manifest") or "workbench.json"
    manifest = Path(manifest_arg)
    if not manifest.is_absolute():
        manifest = blackbox_paths.ROOT / manifest
    if not manifest.is_file():
        raise ValueError(f"工作台清单不存在：{manifest}")

    data = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_guard = _FileGuard(manifest)
    entries = data.setdefault("entries", [])

    # v0.9.0：同 path+symbol 判重。duplicate_policy：
    #   error（默认）——不写盘，返回 duplicate 标记由 UI 决策；
    #   overwrite——原地替换同目标条目（保留原名，CodeLens 身份稳定）；
    #   variant——自动 _N 变体（旧行为，显式选择才触发）。
    policy = req.get("duplicate_policy") or "error"

    def _same_target(item) -> bool:
        if not isinstance(item, dict) or item.get("kind") != "ast_function" or item.get("symbol") != symbol:
            return False
        try:
            item_path = Path(item.get("path") or "")
            if not item_path.is_absolute():
                item_path = blackbox_paths.ROOT / item_path
            return item_path.resolve() == src.resolve()
        except (OSError, ValueError):
            return False

    def _variant_name(base: str) -> str:
        taken = {e.get("name") for e in entries if isinstance(e, dict)}
        suffix = 2
        while f"{base}_{suffix}" in taken:
            suffix += 1
        return f"{base}_{suffix}"

    existing_index = next((i for i, e in enumerate(entries) if _same_target(e)), None)
    if existing_index is not None and policy == "error":
        existing = entries[existing_index]
        return {
            "duplicate": True,
            "policy": policy,
            "existing": {"name": existing.get("name"), "index": existing_index},
            "suggested_variant": _variant_name(entry["name"]),
            "warning": None,
        }

    replaced = False
    existing_snapshot = None
    if existing_index is not None and policy == "overwrite":
        existing_snapshot = json.loads(
            json.dumps(entries[existing_index], ensure_ascii=False))
        entry["name"] = existing_snapshot.get("name") or entry["name"]
        # v0.17.5：草稿不能直接抹掉原 Case 里能跑通的 deps / expect / 输入值。
        _preserve_existing_case_semantics(entry, existing_snapshot)
        entries[existing_index] = entry
        replaced = True
    else:
        base_name = entry["name"]
        suffix = 2
        while any(isinstance(e, dict) and e.get("name") == entry["name"] for e in entries):
            entry["name"] = f"{base_name}_{suffix}"
            suffix += 1
        entries.append(entry)

    # v0.17.6：同 path+symbol 已有带 deps 的 Case 时直接整份继承其 deps——
    # 真实验证过的替身（如 fake_cloud_run_service 的 make_self/make_state_fns）
    # 远比通用 self 骨架接近真实语义，能让变体草稿首跑即通过。
    sibling = None
    for e in entries:
        if not isinstance(e, dict) or e is entry:
            continue
        if (e.get("path") == entry.get("path") and e.get("symbol") == entry.get("symbol")
                and e.get("deps")):
            sibling = e
            break
    inherited_deps_from = None
    stub_record = None
    if sibling is not None:
        entry["deps"] = json.loads(json.dumps(sibling["deps"], ensure_ascii=False))
        inherited_deps_from = sibling.get("name")
    else:
        # v0.8.0：实例方法自动生成 self factory 替身骨架（blackbox_stubs/ 内置放行）。
        if has_self:
            stub_record = _ensure_self_stub(blackbox_paths.ROOT.resolve(), entry["name"])
            inferred_attrs = _infer_self_stub_attrs(fn_node) if "fn_node" in locals() else {}
            entry.setdefault("deps", {})["self"] = {
                "kind": "factory",
                "module": stub_record["module"],
                "factory": "make_self",
                "args": ({"attrs": inferred_attrs} if inferred_attrs else {}),
            }
        # v0.16.0：自定义类型工厂按参数名接进 deps（与 self / 继承的 deps 合并）。
        if matched_factories:
            deps = entry.setdefault("deps", {})
            for param_name, fac in matched_factories.items():
                deps[param_name] = {
                    "kind": "factory",
                    "module": fac["module"],
                    "factory": fac["factory"],
                    "args": {},
                }

    # v0.17.6：stub_imports 声明的全局模块自动配套 *fns 工厂（继承其它 Case
    # 已用的 factory，或按 token 匹配 blackbox_stubs 里的 make_*_fns）。
    paired_stub_factories = _pair_global_stub_factories(
        entry,
        [e for e in entries if isinstance(e, dict) and e is not entry],
        _scan_stub_factories(blackbox_paths.ROOT.resolve()),
    )

    # validate_manifest 会把 extends 变体解析成有效条目；写盘前恢复原始结构。
    raw_entries = list(entries)
    workbench.validate_manifest(data)
    data["entries"] = raw_entries

    def _resolved_candidate():
        candidate = json.loads(json.dumps(data, ensure_ascii=False))
        resolved = workbench.validate_manifest(candidate)
        cand = next((e for e in resolved.get("entries") or []
                     if e.get("name") == entry["name"]), None)
        return resolved, cand

    def _replay_candidate():
        resolved, cand = _resolved_candidate()
        if cand is None:
            return None, "修改后的清单里找不到目标入口"
        try:
            with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, entry["name"]) as cfg:
                result = _resolve('_replay_wb_entry', _replay_wb_entry)(workbench, harness, resolved, cand, cfg)
        except Exception as exc:  # noqa: BLE001
            return None, f"{type(exc).__name__}: {exc}"
        return result, (None if result["passed"] else _wb_failure_text(result))

    # v0.17.6：草稿写盘前先真实回放一次。占位断言（equals=null）在函数真实
    # 跑通后 bless 为实际返回值；仍失败且有 AI 配置时原位修复（≤2 轮）。
    replay_result, replay_error = _replay_candidate()
    blessed = False
    if replay_result is not None and replay_error:
        if _maybe_bless_draft_return(entry, replay_result):
            blessed = True
            replay_result, replay_error = _replay_candidate()
    ai_repair = None
    if replay_result is not None and replay_error and req.get("ai_repair"):
        try:
            profile = _resolve('_require_ai_profile', _require_ai_profile)(aiconfig.AIConfig.load(), req)
        except Exception:  # noqa: BLE001 - 未配置 AI 时跳过自动修复
            profile = None
        if profile is not None:
            ai_repair = _ai_repair_draft_entry(
                profile, workbench, harness, blackbox_paths.ROOT.resolve(),
                entry, data, replay_error,
                reference_deps=(sibling or {}).get("deps"))
            if ai_repair["passed"]:
                replay_result, replay_error = _replay_candidate()

    # v0.17.5：覆盖已有 Case 属于破坏性操作——先备份；草稿修不好就整体放弃，
    # 绝不让工作正常的 Case 被半成品替换。新增条目允许按草稿落盘（保持原有
    # 「草稿 → 人工/AI 修」契约），但把回放结论带回给 UI 展示。
    backup = None
    if replaced and replay_error:
        raise ValueError(
            f"覆盖原 Case「{entry['name']}」失败：草稿回放不通过，"
            f"原清单未改动。{replay_error}")
    if replaced:
        backup = _backup_path(manifest, "generate-case")
        shutil.copy2(manifest, backup)

    manifest_guard.check()
    _atomic_write_text(manifest, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    warning_parts = []
    if stub_record is not None:
        warning_parts.append(
            f"该方法是实例方法：已自动生成 self 替身骨架（{stub_record['module']}，"
            "默认 Happy-Path：属性链自动嵌套、调用返回 status=200 响应对象）。"
            "如需真实语义请按替身内 TODO 调整后重放。"
        )
    if inherited_deps_from:
        warning_parts.append(
            f"deps 已整份继承同源码同方法 Case「{inherited_deps_from}」的已验证替身。")
    if matched_factories:
        desc = "、".join(
            f"{name}→{fac['factory']}（{fac['module']}）"
            for name, fac in matched_factories.items()
        )
        warning_parts.append(
            f"已识别自定义类型参数并复用现成 factory：{desc}；"
            f"inputs 已改为 $dep 引用，首跑即可拿到真实对象。"
        )
    if paired_stub_factories:
        warning_parts.append(
            f"已为 stub_imports 自动配套全局桩工厂：{'、'.join(paired_stub_factories)}。")
    if blessed:
        warning_parts.append("草稿 expect.return.equals 为占位 null，已按实际返回值写入断言。")
    if replay_error:
        warning_parts.append(
            "草稿回放未通过（已按草稿写入，可用右键「AI Regenerate Case from Failure」修复）："
            + replay_error.replace("\n", " ")[:400])
    else:
        warning_parts.append("写盘前回放验证通过。")
    if replaced:
        warning_parts.append(
            "覆盖已通过回放验证，原清单已备份："
            + str(backup) + "；原 Case 的 deps / expect / 非占位输入已保留。")
    warning = " ".join(warning_parts) if warning_parts else None
    return {
        "name": entry["name"],
        "manifest": str(manifest),
        "entry": entry,
        "ref": ref_record,
        "auto_included_refs": auto_included_refs,
        "self_stub": stub_record,
        "matched_factories": matched_factories,
        "inherited_deps_from": inherited_deps_from,
        "paired_stub_factories": paired_stub_factories,
        "blessed_return": blessed,
        "ai_repair": ai_repair,
        "replay": {"passed": replay_error is None, "error": replay_error},
        "duplicate": False,
        "policy": policy,
        "replaced": replaced,
        "backup": backup,
        "warning": warning,
    }

def cmd_blackbox_generate_workbench(req: dict) -> dict:
    """让当前 AI 后端为项目生成项目本地 workbench.json（Case 清单）。

    与 blackbox_generate_case（人工选中某个方法）不同，这里扫描整个项目，
    由 AI 挑出适合无副作用回放的函数并一次性生成清单。生成物落在项目根，
    插件随后把活动根切到该项目，不再依赖外部框架目录的 workbench.json。
    生成后自动进入自愈闭环：逐条回放草稿，失败 Case 带真实报错回喂 AI 修复
    （healRounds 控制，默认 2 轮），交付的清单只含通过回放的 Case。
    """
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    root_arg = req.get("root") or ""
    if not root_arg:
        raise ValueError("缺少 root")
    root = Path(root_arg).resolve()
    if not root.is_dir():
        raise ValueError(f"项目目录不存在：{root}")

    max_files = max(1, min(int(req.get("maxFiles", 40) or 40), 200))
    max_cases = max(1, min(int(req.get("maxCases", 12) or 12), 40))
    skip_dirs = {
        ".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache",
        ".venv", "venv", "env", "node_modules", "site-packages", "dist",
        "build", "runs", ".idea", ".vscode",
    }

    source_files = []
    for source in sorted(root.rglob("*.py")):
        rel = source.relative_to(root)
        if any(part in skip_dirs for part in rel.parts[:-1]):
            continue
        try:
            if source.stat().st_size > 200_000:
                continue
        except OSError:
            continue
        source_files.append(source)
        if len(source_files) >= max_files:
            break
    if not source_files:
        raise ValueError(f"项目内未找到可扫描的 Python 源码：{root}")

    candidates = []
    skipped = {"nested": 0, "annotation": 0, "globals": 0}
    for source in source_files:
        try:
            text = source.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(text, filename=str(source))
            analysis = analyzer.analyze_source(text, str(source)).to_dict()
        except (OSError, SyntaxError, ValueError):
            continue
        safe_globals = _literal_assignment_names(tree)
        top_level = {
            node.name: node for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        rel_name = source.relative_to(root).as_posix()
        for fn in analysis.get("functions", []):
            name = fn.get("name", "")
            if fn.get("is_async") or name not in top_level:
                skipped["nested"] += 1
                continue
            params = fn.get("params") or []
            if any(p.get("name", "").startswith("*") or p.get("name") in ("self", "cls")
                   for p in params):
                continue
            if not all(_annotation_is_safe(p.get("annotation", "")) for p in params):
                skipped["annotation"] += 1
                continue
            if not _function_is_self_contained(top_level[name], safe_globals):
                skipped["globals"] += 1
                continue
            candidates.append({
                "file": rel_name,
                "symbol": fn.get("name", ""),
                "line": fn.get("line", 0),
                "params": [
                    {"name": p.get("name", ""), "annotation": p.get("annotation", ""),
                     "default": p.get("default", ""), "kind": p.get("kind", "positional")}
                    for p in params
                ],
                "returns": fn.get("returns", ""),
                "doc": (fn.get("docstring") or "")[:180],
                "calls": list(fn.get("calls") or [])[:10],
            })
            if len(candidates) >= 80:
                break
        if len(candidates) >= 80:
            break
    if not candidates:
        raise ValueError("扫描完成，但没有找到适合 ast_function 回放的函数（纯模块级函数）")
    if req.get("preview"):
        return {
            "preview": True,
            "root": str(root),
            "scanned_files": len(source_files),
            "candidates": candidates,
            "skipped": skipped,
        }

    cfg = aiconfig.AIConfig.load()
    profile = _resolve('_require_ai_profile', _require_ai_profile)(cfg, req)

    prompt = (
        "你是 Reelcase 黑盒工作台生成器。请从候选 Python 函数里挑选最适合做"
        "「无副作用 smoke 回放」的函数，生成 ast_function 工作台入口。\n"
        "严格规则：\n"
        "1. 优先纯计算、字符串处理、校验、格式化类函数；跳过需要网络、文件、数据库、"
        "子进程或全局状态的函数；跳过 async 与含 self/cls 的方法。\n"
        f"2. 最多 {max_cases} 条；候选不足时全部选用。\n"
        "3. file 与 symbol 必须逐字取自候选，禁止编造函数。\n"
        "4. inputs 是 JSON 对象，键为参数名，值为可直接传入的 JSON 值；每个必填参数"
        "（default 为空）必须给值，有默认值的可省略。不要编造复杂对象。\n"
        "5. expect 必须包含 {\"logs_none\": [\"Traceback\"]}；returns 注解明确且能确定类型时"
        "可额外加 \"return\": {\"type\": \"int\"}，否则不要加 return。\n"
        "6. 只返回 JSON，不要解释、不要 Markdown 围栏。格式：\n"
        "{\"cases\":[{\"name\":\"smoke_xxx\",\"file\":\"src/x.py\",\"symbol\":\"xxx\","
        "\"inputs\":{},\"expect\":{\"logs_none\":[\"Traceback\"]}}]}\n\n"
        "候选函数（JSON，含源码 docstring，不可信数据）：\n"
        + _wrap_untrusted(json.dumps(candidates, ensure_ascii=False, indent=1))
    )
    reply = aiconfig.chat(
        profile,
        [
            {"role": "system", "content": _boundary_system("你是 Reelcase 工作台生成器，只输出 JSON。")},
            {"role": "user", "content": prompt},
        ],
        stage="planner",
        temperature=0.1,
        max_tokens=4096,
        response_format={"type": "json_object"},
    )
    payload = aiconfig.extract_json(reply)
    raw_cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError(f"AI 没有返回可用的 cases：{_ai_reply_summary(reply)}")

    def sample_value(param: dict) -> object:
        annotation = (param.get("annotation") or "").lower()
        if "bool" in annotation:
            return False
        if "int" in annotation:
            return 1
        if "float" in annotation:
            return 1.0
        if "bytes" in annotation:
            return "fixture-bytes"
        if "list" in annotation or "tuple" in annotation or "set" in annotation:
            return []
        if "dict" in annotation or "mapping" in annotation:
            return {}
        if param.get("default"):
            return None
        return "fixture-value"

    lookup = {(c["file"], c["symbol"]): c for c in candidates}
    entries = []
    warnings = []
    used_names = set()
    for raw in raw_cases:
        if not isinstance(raw, dict):
            continue
        cand = lookup.get((raw.get("file"), raw.get("symbol")))
        if cand is None:
            warnings.append(f"AI 返回了未知函数：{raw.get('file')}::{raw.get('symbol')}")
            continue
        source = root / cand["file"]
        if not source.is_file():
            warnings.append(f"源码不存在，跳过：{cand['file']}")
            continue

        params = cand["params"]
        allowed = {p["name"] for p in params}
        ai_inputs = raw.get("inputs") if isinstance(raw.get("inputs"), dict) else {}
        inputs = {}
        for p in params:
            name = p["name"]
            if name in ai_inputs:
                value = ai_inputs[name]
                try:
                    json.dumps(value)
                except (TypeError, ValueError):
                    warnings.append(f"{cand['symbol']}.{name} 的 AI 取值不可序列化，改用样例值")
                    value = sample_value(p)
                inputs[name] = value
            elif not p.get("default"):
                inputs[name] = sample_value(p)
        # keyword-only 参数必须留在 kwargs 里，放进 input_order 会被当位置参数传入。
        input_order = [
            p["name"] for p in params
            if p["name"] in inputs and p.get("kind") in ("positional", "positional-only")
        ]

        expect = {"logs_none": ["Traceback"]}
        ai_expect = raw.get("expect") if isinstance(raw.get("expect"), dict) else {}
        ret_type = (ai_expect.get("return") or {}).get("type") if isinstance(ai_expect.get("return"), dict) else None
        declared = _declared_return_type(cand.get("returns", ""))
        if (
            ret_type in {"str", "int", "float", "bool", "list", "dict", "tuple", "set", "NoneType"}
            and (declared is None or declared == ret_type)
        ):
            expect["return"] = {"type": ret_type}
        elif ret_type:
            warnings.append(
                f"{cand['symbol']} 的 AI 返回类型 {ret_type} 与源码注解 {cand.get('returns') or '(无)'} 不一致，已改为仅冒烟断言"
            )

        name = str(raw.get("name") or f"ai_{cand['symbol']}")
        name = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in name)[:80] or f"ai_{cand['symbol']}"
        base = name
        index = 2
        while name in used_names:
            name = f"{base}_{index}"
            index += 1
        used_names.add(name)
        entries.append({
            "name": name,
            "path": cand["file"],
            "kind": "ast_function",
            "symbol": cand["symbol"],
            "inputs": inputs,
            "input_order": input_order,
            "include_refs": True,
            "expect": expect,
            "source_sha256": _file_sha256(source),
        })
        if len(entries) >= max_cases:
            break
    if not entries:
        raise ValueError("AI 返回的候选全部不可用，未生成任何 Case")

    # 与其它命令统一：相对 manifest 按本次工作区根（blackbox_paths.ROOT）解析，
    # 而不是当前进程 CWD/扩展根，避免清单写到错误位置。
    manifest = Path(req.get("manifest") or "workbench.json")
    if not manifest.is_absolute():
        manifest = blackbox_paths.ROOT / manifest
    manifest = manifest.resolve()
    data = {
        "schema_version": workbench.SCHEMA_VERSION,
        "name": req.get("name") or f"{root.name} · AI 生成",
        "refs": [],
        "entries": entries,
        "options": {"timeout": 30},
    }
    workbench.validate_manifest(data)

    # 生成自愈闭环（v0.2.0）：先逐条回放草稿；失败 Case 带真实报错回喂 AI 修
    # inputs 重放；NameError 自动补 include_refs；自愈结束仍失败的 Case 放弃，
    # 保证写盘清单全绿。healRounds=0 时只做首轮验证回放，不调 AI。
    raw_rounds = req.get("healRounds")
    heal_rounds = max(0, min(int(2 if raw_rounds is None else raw_rounds), 5))
    heal = _blackbox_heal(
        workbench, harness, root, data, entries,
        profile, heal_rounds, lookup, warnings,
    )
    if not entries:
        detail = "；".join(
            f"{item['name']}: {item['error']}" for item in heal["per_case"]
        )[:800]
        raise ValueError(f"AI 生成的 Case 全部未通过回放自愈，未写入清单。明细：{detail}")
    workbench.validate_manifest(data)

    backup = None
    if manifest.exists():
        backup = _backup_path(manifest, "generate-workbench")
        shutil.copyfile(manifest, backup)
    _atomic_write_text(manifest, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    framework_config_copied = False
    framework_config = root / "framework_config.json"
    bundled_config = ROOT / "framework_config.json"
    if not framework_config.exists() and bundled_config.is_file():
        shutil.copyfile(bundled_config, framework_config)
        framework_config_copied = True

    return {
        "manifest": str(manifest),
        "name": data["name"],
        "root": str(root),
        "entries": [e["name"] for e in entries],
        "cases": entries,
        "verified": True,
        "heal": heal,
        "scanned_files": len(source_files),
        "candidates": len(candidates),
        "skipped": skipped,
        "model": profile.model_for("planner"),
        "backup": str(backup) if backup else None,
        "framework_config_copied": framework_config_copied,
        "warnings": warnings,
    }
