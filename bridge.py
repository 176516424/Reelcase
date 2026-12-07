"""Reelcase VS Code 扩展桥接层入口。

Node 扩展通过 stdin 发送 JSON 命令，本脚本通过 stdout 返回 JSON 结果。
具体实现按职责拆分至 reelcase/bridge/ 子包，本文件仅保留协议分发与兼容导出。

协议：
  请求 {"cmd": "...", ...字段}
  响应 {"ok": bool, "data": ..., "error": "..."}
generate 命令的进度日志走 stderr，最终 JSON 走 stdout。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reelcase import __version__, aiconfig, analyzer, demo, engine  # noqa: E402, F401
from reelcase.blackbox import paths as blackbox_paths  # noqa: E402, F401
from reelcase.blackbox import recorder as blackbox_recorder  # noqa: E402, F401
from reelcase.bridge import (  # noqa: E402, F401
    SELF_STUB_TEMPLATE,
    _ALLOWED_EDIT_KEYS,
    _BOUNDARY_RULE,
    _PROGRESS_LINE_RE,
    _SAFE_ANNOTATION_TOKENS,
    _SAMPLE_BUILTIN_HINTS,
    _SELF_WRITE_TOKENS,
    _STUB_PROMPT_LIMIT,
    _UNTRUSTED_BEGIN,
    _UNTRUSTED_END,
    _FileConflictError,
    _FileGuard,
    _ProgressWriter,
    _ai_repair_draft_entry,
    _ai_reply_summary,
    _annotation_is_safe,
    _atomic_commit,
    _atomic_write_core,
    _atomic_write_text,
    _backup_path,
    _bb_context,
    _blackbox_heal,
    _bless_backup,
    _boundary_system,
    _capture,
    _declared_return_type,
    _detach_business_stdout,
    _edit_expect_is_vacuous,
    _emit_response,
    _ensure_self_stub,
    _file_sha256,
    _function_is_self_contained,
    _guarded_refs_write,
    _is_placeholder_input,
    _json_native,
    _literal_assignment_names,
    _match_param_factory,
    _maybe_bless_draft_return,
    _only_return_mismatch,
    _pair_global_stub_factories,
    _preserve_existing_case_semantics,
    _presets,
    _profile_from_settings,
    _profiles,
    _record_expect,
    _regenerate_error_context,
    _replace_factory_source,
    _replay_wb_entry,
    _require_ai_profile,
    _resolve_manifest,
    _save_config_guarded,
    _scan_stub_factories,
    _set_snapshot_refresh,
    _snapshot_baseline_path,
    _stage_text,
    _stub_excerpt,
    _unique_stamp,
    _validate_generated_output,
    _wb_failure_text,
    _wb_symbol_source,
    _wrap_untrusted,
    _zero_write_replay_config,
    cmd_analyze,
    cmd_blackbox_bless_case,
    cmd_blackbox_case_drift,
    cmd_blackbox_clear_all_cases,
    cmd_blackbox_coverage,
    cmd_blackbox_flaky,
    cmd_blackbox_boundary_variants,
    cmd_blackbox_affected_entries,
    cmd_blackbox_quick_onboard,
    cmd_blackbox_diff_targets,
    cmd_blackbox_history,
    cmd_blackbox_mutate,
    cmd_blackbox_drift_analyze,
    cmd_blackbox_edit_case,
    cmd_blackbox_generate_case,
    cmd_blackbox_generate_workbench,
    cmd_blackbox_heal_stub,
    cmd_blackbox_list,
    cmd_blackbox_record_case,
    cmd_blackbox_refs_status,
    cmd_blackbox_regenerate_case,
    cmd_blackbox_register_ref,
    cmd_blackbox_replay_diff,
    cmd_blackbox_run,
    cmd_blackbox_run_workbench,
    cmd_blackbox_snapshot,
    cmd_blackbox_snapshot_preview,
    cmd_blackbox_ai_create_case,
    cmd_blackbox_refine_case,
    cmd_blackbox_triage_failures,
    cmd_blackbox_validate,
    cmd_config_add,
    cmd_config_get,
    cmd_config_remove,
    cmd_config_test,
    cmd_config_use,
    cmd_demo,
    cmd_license_activate,
    cmd_license_deactivate,
    cmd_license_status,
    cmd_generate,
    cmd_ping,
    emit_progress,
)

HANDLERS = {
    "ping": cmd_ping,
    "config_get": cmd_config_get,
    "config_add": cmd_config_add,
    "config_use": cmd_config_use,
    "config_remove": cmd_config_remove,
    "config_test": cmd_config_test,
    "analyze": cmd_analyze,
    "generate": cmd_generate,
    "demo": cmd_demo,
    "license_status": cmd_license_status,
    "license_activate": cmd_license_activate,
    "license_deactivate": cmd_license_deactivate,
    "blackbox_list": cmd_blackbox_list,
    "blackbox_run": cmd_blackbox_run,
    "blackbox_validate": cmd_blackbox_validate,
    "blackbox_refs_status": cmd_blackbox_refs_status,
    "blackbox_register_ref": cmd_blackbox_register_ref,
    "blackbox_generate_case": cmd_blackbox_generate_case,
    "blackbox_generate_workbench": cmd_blackbox_generate_workbench,
    "blackbox_run_workbench": cmd_blackbox_run_workbench,
    "blackbox_replay_diff": cmd_blackbox_replay_diff,
    "blackbox_record_case": cmd_blackbox_record_case,
    "blackbox_case_drift": cmd_blackbox_case_drift,
    "blackbox_coverage": cmd_blackbox_coverage,
    "blackbox_heal_stub": cmd_blackbox_heal_stub,
    "blackbox_drift_analyze": cmd_blackbox_drift_analyze,
    "blackbox_triage_failures": cmd_blackbox_triage_failures,
    "blackbox_bless_case": cmd_blackbox_bless_case,
    "blackbox_clear_all_cases": cmd_blackbox_clear_all_cases,
    "blackbox_edit_case": cmd_blackbox_edit_case,
    "blackbox_regenerate_case": cmd_blackbox_regenerate_case,
    "blackbox_snapshot_preview": cmd_blackbox_snapshot_preview,
    "blackbox_snapshot": cmd_blackbox_snapshot,
    "blackbox_history": cmd_blackbox_history,
    "blackbox_flaky": cmd_blackbox_flaky,
    "blackbox_mutate": cmd_blackbox_mutate,
    "blackbox_affected_entries": cmd_blackbox_affected_entries,
    "blackbox_quick_onboard": cmd_blackbox_quick_onboard,
    "blackbox_diff_targets": cmd_blackbox_diff_targets,
    "blackbox_boundary_variants": cmd_blackbox_boundary_variants,
    "blackbox_ai_create_case": cmd_blackbox_ai_create_case,
    "blackbox_refine_case": cmd_blackbox_refine_case,
}


def main() -> int:
    try:
        raw = sys.stdin.read()
        req = json.loads(raw) if raw.strip() else {}
        cmd = req.get("cmd", "ping")
        handler = HANDLERS.get(cmd)
        if handler is None:
            resp = {"ok": False, "error": f"未知命令：{cmd}"}
        else:
            try:
                resp = {"ok": True, "data": handler(req)}
            except Exception as exc:  # noqa: BLE001
                resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    except json.JSONDecodeError as exc:
        resp = {"ok": False, "error": f"请求 JSON 解析失败：{exc}"}
    except BaseException as exc:  # noqa: BLE001 - SystemExit 等也必须回结构化响应
        resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    _emit_response(resp)
    return 0 if resp.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
