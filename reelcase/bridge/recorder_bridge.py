"""真实调用录制记录转黑盒 Case 的桥接命令。"""
from __future__ import annotations

import ast
import json
import os
import shutil
import sys
from pathlib import Path

from reelcase.blackbox import paths as blackbox_paths
from reelcase.blackbox import recorder as blackbox_recorder
from reelcase.bridge._facade import resolve as _resolve
from reelcase.bridge.blackbox_ops import _bb_context
from reelcase.bridge.healing import _blackbox_heal
from reelcase.bridge.stub_factory import _function_is_self_contained
from reelcase.bridge.io_utils import (
    _atomic_write_text,
    _backup_path,
    _guarded_refs_write,
    _file_sha256,
    _FileGuard,
    _unique_stamp,
)


def _record_expect(record: dict) -> dict:
    """根据录制结果构造断言：异常→raises；标量→equals；复杂对象→snapshot。"""
    expect = {"logs_none": ["Traceback"]}
    if record.get("exception"):
        expect["raises"] = record["exception"].get("type") or "Exception"
        return expect
    value = record.get("return_value")
    if value is None or isinstance(value, (bool, int, float, str)):
        expect["return"] = {"equals": value}
    else:
        expect["snapshot"] = True
    return expect

def cmd_blackbox_record_case(req: dict) -> dict:
    """把录制文件（JSONL）转成清单 Case：登记引用 → 回放验证 → 合并写盘。

    录制来源：reelcase.blackbox.recorder 的 record_once / @record 装饰器。
    录制输入是真实数据，不做 AI 修复（healRounds 固定 0，只验证不回喂）。
    """
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    root = blackbox_paths.ROOT.resolve()
    recordings_path = Path(req.get("recordings") or "workbench.recordings.jsonl")
    if not recordings_path.is_absolute():
        recordings_path = root / recordings_path
    records = blackbox_recorder.load_recordings(recordings_path)
    if not records:
        raise ValueError(
            f"没有可用录制：{recordings_path} 不存在或为空。"
            "先跑一次真实调用（record_once 或 @record）生成录制文件。"
        )

    manifest = Path(req.get("manifest") or (root / "workbench.json"))
    if not manifest.is_absolute():
        manifest = root / manifest
    if not manifest.is_file():
        raise ValueError(f"工作台清单不存在：{manifest}")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_guard = _FileGuard(manifest)
    existing_names = {e.get("name") for e in (data.get("entries") or []) if isinstance(e, dict)}

    skipped = []
    new_entries = []
    converted_records = []       # (最终 Case 名, 原始录制)，被放弃时要写回而非删除
    skipped_records = []
    ref_records = []
    for record in records:
        symbol = record.get("symbol") or "?"
        label = f"record_{symbol}"
        if not record.get("replayable"):
            skipped.append({"symbol": symbol, "reason": "; ".join(record.get("warnings") or ["未知原因"])})
            skipped_records.append(record)
            continue
        src = Path(record.get("path") or "")
        if not src.is_file():
            skipped.append({"symbol": symbol, "reason": f"源码文件不存在: {src}"})
            skipped_records.append(record)
            continue
        entry = {
            "name": label,
            "path": src.as_posix(),
            "kind": "ast_function",
            "symbol": symbol,
            "inputs": record.get("inputs") or {},
            "input_order": record.get("input_order") or [],
            "expect": _record_expect(record),
            "source_sha256": _file_sha256(src),
        }
        # v0.7.0 录制去侵入：录制时用桩模块顶住的顶层 import，回放侧装同一批桩。
        stubs = record.get("stubbed_imports") or []
        if stubs:
            entry["stub_imports"] = [s for s in stubs if isinstance(s, str) and s.strip()]
        # 与 generate_case 同款静态检测：引用模块级符号时自动补 include_refs。
        try:
            src_tree = ast.parse(src.read_text(encoding="utf-8", errors="replace"))
            top_level = {
                node.name: node for node in src_tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            fn_node = top_level.get(symbol)
            if fn_node is not None and not _function_is_self_contained(fn_node, set()):
                entry["include_refs"] = True
        except (OSError, SyntaxError, ValueError):
            pass
        suffix = 2
        while entry["name"] in existing_names:
            entry["name"] = f"{label}_{suffix}"
            suffix += 1
        existing_names.add(entry["name"])
        try:
            src.relative_to(root)
        except ValueError:
            with _guarded_refs_write(workbench):
                ref_records.append(workbench.register_ref(str(src)))
        new_entries.append(entry)
        converted_records.append((entry["name"], record))

    warnings = []
    if not new_entries:
        return {
            "manifest": str(manifest),
            "added": [],
            "skipped": skipped,
            "dropped": [],
            "backup": None,
            "recordings": str(recordings_path),
            "warnings": ["所有录制均不可回放，未写入任何 Case"],
        }

    # 引用登记写盘后，若清单用的是 refs 数组，同步补进 data 供回放校验命中。
    refs_val = data.get("refs")
    if isinstance(refs_val, list):
        for record_ref in ref_records:
            if not any(r.get("path") == record_ref["path"] for r in refs_val):
                refs_val.append(record_ref)

    heal = _blackbox_heal(
        workbench, harness, root, data, new_entries, None, 0, {}, warnings
    )
    kept = [entry for entry in new_entries if any(
        item["name"] == entry["name"] and item["passed"] for item in heal["per_case"]
    )]
    dropped = [item for item in heal["per_case"] if not item["passed"]]

    backup = None
    if kept:
        backup = _backup_path(manifest, "record")
        shutil.copy2(manifest, backup)
        data.setdefault("entries", []).extend(kept)
        raw_entries = list(data["entries"])
        workbench.validate_manifest(data)
        data["entries"] = raw_entries
        # 先原子写清单成功，再动原始录制；失败时录制文件原样保留。
        manifest_guard.check()
        _atomic_write_text(
            manifest, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    consumed = False
    consumed_path = None
    dropped_names = {item["name"] for item in dropped}
    retry_records = skipped_records + [
        record for name, record in converted_records if name in dropped_names
    ]
    if not retry_records or req.get("consume"):
        # 无 dropped、无 skipped 或显式 consume：录制已消费，改名保留而非删除。
        consumed_path = recordings_path.with_name(
            f"{recordings_path.name}.consumed-{_unique_stamp()}")
        os.replace(recordings_path, consumed_path)
        consumed = True
    else:
        # 保留不可回放/源码缺失以及回放失败被放弃的原始输入，便于重试或人工补救；
        # 已成功转换的不再重复转换。
        _atomic_write_text(
            recordings_path,
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in retry_records),
        )

    return {
        "manifest": str(manifest),
        "added": [entry["name"] for entry in kept],
        "entries": [entry["name"] for entry in kept],
        "cases": kept,
        "skipped": skipped,
        "dropped": dropped,
        "backup": backup,
        "recordings": str(recordings_path),
        "consumed": consumed,
        "consumed_path": str(consumed_path) if consumed_path else None,
        "ref_registered": len(ref_records),
        "warnings": warnings,
    }
