"""黑盒工作台核心命令：清单查询、回放、校验、漂移检测、覆盖率、快照与 Bless。"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from reelcase.blackbox import paths as blackbox_paths
from reelcase.bridge._facade import resolve as _resolve
from reelcase.bridge.io_utils import (
    _atomic_commit,
    _atomic_write_text,
    _backup_path,
    _detach_business_stdout,
    _file_sha256,
    _FileGuard,
    _guarded_refs_write,
    _json_native,
    _stage_text,
    _zero_write_replay_config,
)
from reelcase.bridge.protocol import _capture, emit_progress


def _replay_wb_entry(*args, **kwargs):
    from reelcase.bridge.case_gen import _replay_wb_entry as _impl
    return _impl(*args, **kwargs)


def _wb_failure_text(*args, **kwargs):
    from reelcase.bridge.case_gen import _wb_failure_text as _impl
    return _impl(*args, **kwargs)


# ------------------------------------------------------------------ blackbox
def _bb_context(req: dict):
    """按请求设置黑盒根路径与可选第三方依赖，再惰性导入核心模块。

    bridge 每次请求都是独立进程，因此 set_root 不会影响其它调用。
    """
    blackbox_paths.set_root(req.get("root"))
    py_deps = req.get("pyDeps") or ""
    if py_deps:
        path = Path(py_deps)
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))
    from reelcase.blackbox import cli, harness, workbench  # noqa: PLC0415

    # workbench 模块把 ROOT/REFS_FILE 绑定为 import 时的快照；同一进程内多次
    # set_root（单元测试）会拿到过期路径，这里按当前根重新对齐。
    workbench.ROOT = blackbox_paths.ROOT
    workbench.REFS_FILE = blackbox_paths.ROOT / "refs.json"
    workbench.DEFAULT_MANIFEST = blackbox_paths.ROOT / "workbench.json"

    return cli, harness, workbench

def _resolve_manifest(req: dict) -> Path:
    manifest = Path(req.get("manifest") or "workbench.json")
    if not manifest.is_absolute():
        manifest = blackbox_paths.ROOT / manifest
    if not manifest.is_file():
        raise ValueError(f"工作台清单不存在：{manifest}")
    return manifest

def cmd_blackbox_list(req: dict) -> dict:
    cli, _, _ = _resolve('_bb_context', _bb_context)(req)
    return {"root": str(blackbox_paths.ROOT), "scenarios": cli._example_names()}

def cmd_blackbox_run(req: dict) -> dict:
    """直接跑单个场景（不经过工作台清单），返回结构化结果。"""
    _, harness, _ = _resolve('_bb_context', _bb_context)(req)
    name = req.get("scenario", "")
    if not name:
        raise ValueError("缺少 scenario")
    path = Path(name)
    if not path.is_file():
        root = blackbox_paths.ROOT
        candidates = []
        for folder in ("examples", "examples_external"):
            candidates.append(root / folder / (name if name.endswith(".json") else name + ".json"))
        path = next((c for c in candidates if c.is_file()), path)
    if not path.is_file():
        raise ValueError(f"场景不存在：{name}")
    result = harness.run_scenario(str(path), root=str(blackbox_paths.ROOT))
    report = result["report"]
    return {
        "passed": result["passed"],
        "run_dir": result["run_dir"],
        "scenario": report["scenario"]["name"],
        "checks": [
            {"name": c["name"], "passed": c["passed"], "detail": c["detail"]}
            for c in result["checks"]
        ],
        "return_value": report.get("return_value"),
        "timed_out": report.get("timed_out", False),
        "artifacts": result["artifacts"],
    }

def cmd_blackbox_validate(req: dict) -> dict:
    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    return _capture(workbench.cmd_validate, req.get("manifest"))

def cmd_blackbox_refs_status(req: dict) -> dict:
    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    return _capture(workbench.cmd_refs_status, req.get("manifest"))

def cmd_blackbox_register_ref(req: dict) -> dict:
    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    target = req.get("path", "")
    if not target:
        raise ValueError("缺少 path")
    with _guarded_refs_write(workbench):
        return _capture(workbench.cmd_register_ref, target)

def cmd_blackbox_run_workbench(req: dict) -> dict:
    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    # P1-1：进度分母取自清单 entries 数，而不是硬编码 0。读不到清单时保持
    # None，Node 侧不会显示分母。注意不改变交给 cmd_run 的原始 manifest 实参。
    manifest_arg = req.get("manifest") or workbench.DEFAULT_MANIFEST
    total = None
    try:
        manifest_path = Path(manifest_arg)
        if not manifest_path.is_absolute():
            manifest_path = blackbox_paths.ROOT / manifest_path
        entries = json.loads(manifest_path.read_text(encoding="utf-8")).get("entries")
        if isinstance(entries, list):
            total = len(entries)
    except (OSError, ValueError, TypeError, AttributeError):
        total = None
    return _capture(
        workbench.cmd_run,
        req.get("manifest"),
        bool(req.get("allowOverride")),
        _progress_total=total,
    )

def cmd_blackbox_snapshot(req: dict) -> dict:
    cli, harness, _ = _resolve('_bb_context', _bb_context)(req)
    from reelcase.blackbox import snapshot_gen  # noqa: PLC0415

    name = req.get("scenario", "")
    try:
        path = cli._resolve_scenario(name)
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    result = harness.run_scenario(str(path), root=str(blackbox_paths.ROOT))
    return {"scenario": name, "expect": snapshot_gen.build_expect(result["report"])}

def cmd_blackbox_replay_diff(req: dict) -> dict:
    """同一清单分别对 old/new 根回放，逐 Case 报告行为差异（playback 式重构保护）。

    指纹失配显式放行（两个代码版本 SHA 必然不同）；比较的是清洗后的
    真实返回值与异常类型，不依据 expect 断言。
    """
    old_root = req.get("oldRoot") or req.get("old_root")
    new_root = req.get("newRoot") or req.get("new_root")
    if not old_root or not new_root:
        raise ValueError("需要 oldRoot 与 newRoot 两个项目根目录")
    manifest_arg = req.get("manifest") or (Path(blackbox_paths.ROOT) / "workbench.json")
    manifest_path = Path(manifest_arg)
    if not manifest_path.is_absolute():
        manifest_path = Path(blackbox_paths.ROOT) / manifest_path
    from reelcase.blackbox import diff_replay  # noqa: PLC0415

    return diff_replay.replay_diff(str(manifest_path), old_root, new_root)

def cmd_blackbox_case_drift(req: dict) -> dict:
    """Case diffing（v0.7.0）：清单 Case 与源码的漂移检测。

    逐条对比 Case 的源码基线（entry.source_sha256；旧清单回退登记 refs）与
    磁盘现状，标出 ok / drifted / no-baseline / missing；resync=true 时把漂移
    条目的基线重登记为当前 SHA（自动备份清单，重登记只改基线不判对错）。
    """
    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    manifest_arg = req.get("manifest") or "workbench.json"
    manifest = Path(manifest_arg)
    if not manifest.is_absolute():
        manifest = blackbox_paths.ROOT / manifest
    if not manifest.is_file():
        raise ValueError(f"工作台清单不存在：{manifest}")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_guard = _FileGuard(manifest)
    root = blackbox_paths.ROOT.resolve()
    try:
        refs = workbench.effective_refs(workbench.validate_manifest(raw))
    except Exception:  # noqa: BLE001 - 清单尚未通过校验时也允许只读漂移检查
        try:
            refs = workbench.load_refs()["refs"]
        except workbench.ManifestError:
            refs = []

    items = []
    updated = []
    for index, entry in enumerate(raw.get("entries") or []):
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        src = Path(entry["path"])
        if not src.is_absolute():
            src = root / src
        src = src.resolve()
        baseline = entry.get("source_sha256")
        if not baseline and src.is_absolute():
            ref = workbench.find_ref(str(src), refs)
            if ref:
                baseline = ref.get("sha256")
        current = _file_sha256(src) if src.is_file() else None
        if current is None:
            status = "missing"
        elif not baseline:
            status = "no-baseline"
        elif current != baseline:
            status = "drifted"
        else:
            status = "ok"
        item = {
            "index": index,
            "name": entry.get("name") or f"entry_{index + 1}",
            "path": str(src),
            "symbol": entry.get("symbol"),
            "status": status,
            "baseline": baseline,
            "current": current,
        }
        if req.get("resync") and status in ("drifted", "no-baseline") and current:
            entry["source_sha256"] = current
            item["status"] = "ok"
            item["resynced"] = True
            updated.append(item["name"])
        items.append(item)

    backup = None
    if updated:
        workbench.validate_manifest(raw)
        backup = _backup_path(manifest, "drift")
        shutil.copy2(manifest, backup)
        manifest_guard.check()
        _atomic_write_text(
            manifest, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
    return {
        "manifest": str(manifest),
        "entries": items,
        "updated": updated,
        "backup": backup,
    }

def cmd_blackbox_coverage(req: dict) -> dict:
    """覆盖率闭环（v0.7.0）：sys.settrace 进程内统计每条 Case 的目标函数行覆盖。"""
    _, _, _workbench = _resolve('_bb_context', _bb_context)(req)
    manifest_arg = req.get("manifest") or "workbench.json"
    manifest = Path(manifest_arg)
    if not manifest.is_absolute():
        manifest = blackbox_paths.ROOT / manifest
    if not manifest.is_file():
        raise ValueError(f"工作台清单不存在：{manifest}")
    from reelcase.blackbox import coverage_run  # noqa: PLC0415

    return coverage_run.run_manifest_coverage(
        str(manifest), str(blackbox_paths.ROOT)
    )

def _bless_backup(manifest: Path) -> str:
    """bless 回滚点：同秒并发也不撞名。"""
    return str(_backup_path(manifest, "bless"))

def cmd_blackbox_clear_all_cases(req: dict) -> dict:
    """一键清空所有 Case（v0.15.0）：只清 workbench.json 的 entries 数组。

    清空前把原清单整份备份到同目录（.bak-clear-<stamp>），走原子写 + 文件
    守卫，避免并发覆盖。refs / options / 场景文件 / 快照 / 运行记录一律保留，
    因此可用备份文件完整回滚；UI 侧必须先弹二次确认再调本命令。
    """
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    manifest = _resolve('_resolve_manifest', _resolve_manifest)(req)
    guard = _FileGuard(manifest)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"清单格式不是 JSON 对象：{manifest}")
    entries = raw.get("entries")
    if not isinstance(entries, list):
        raise ValueError(f"清单缺少 entries 数组：{manifest}")
    removed = len(entries)
    if removed == 0:
        return {"cleared": 0, "backup": None, "manifest": str(manifest),
                "already_empty": True}

    # 先校验清单本身可解析，避免把坏清单清空后留下无效的回滚点。
    try:
        workbench.validate_manifest(
            json.loads(json.dumps(raw, ensure_ascii=False)))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"清单校验失败，拒绝清空：{exc}") from exc

    backup = str(_backup_path(manifest, "clear"))
    shutil.copy2(manifest, backup)
    try:
        guard.check()
        cleared = dict(raw)
        cleared["entries"] = []
        _atomic_write_text(
            manifest, json.dumps(cleared, ensure_ascii=False, indent=2) + "\n")
    except BaseException:
        # 只在清单仍是我们读入时的原样（写失败未落盘）才回滚；若并发冲突
        # 已让外部修改落盘，绝不覆盖别人的更新，只清掉孤儿备份。
        try:
            if guard._token(manifest) == guard.token:
                shutil.copy2(backup, manifest)
        finally:
            Path(backup).unlink(missing_ok=True)
        raise
    return {"cleared": removed, "backup": backup, "manifest": str(manifest),
            "already_empty": False}

def _snapshot_baseline_path(harness, entry: dict) -> Path:
    """按 harness 同口径算出 Case 的快照基线真实路径。"""
    config = harness.load_config()
    directory = Path(config.get("snapshots_dir", "snapshots"))
    if not directory.is_absolute():
        directory = blackbox_paths.ROOT / directory
    case = harness._safe_name(entry.get("name") or "snapshot")
    return directory / f"{case}.snapshot.json"

def _set_snapshot_refresh(entry: dict, refresh: bool) -> None:
    """在 resolved 入口上挂/摘 refresh 标志（不改 raw 清单）。"""
    spec = entry["expect"]["snapshot"]
    if refresh:
        if isinstance(spec, dict):
            spec["refresh"] = True
        else:
            entry["expect"]["snapshot"] = {"refresh": True}
    elif isinstance(spec, dict):
        spec.pop("refresh", None)
        if not spec:
            entry["expect"]["snapshot"] = True

def cmd_blackbox_bless_case(req: dict) -> dict:
    """Re-bless（v0.12.0）：把某条 Case 本次回放的实际输出采纳为新期望。

    只适用于断言过期（return equals / snapshot 基线）而行为本身正确的场景：
    回放异常、超时或仅 logs 类断言失败时拒绝采纳并说明原因。改盘前自动备份清单。
    """
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    manifest = _resolve('_resolve_manifest', _resolve_manifest)(req)
    name = str(req.get("name") or "")
    if not name:
        raise ValueError("缺少 name（要采纳输出的 Case 名）")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_guard = _FileGuard(manifest)
    try:
        resolved = workbench.validate_manifest(
            json.loads(json.dumps(raw, ensure_ascii=False)))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"清单校验失败：{exc}") from exc
    entry = next(
        (e for e in resolved.get("entries") or [] if e.get("name") == name), None)
    raw_entry = next(
        (e for e in raw.get("entries") or []
         if isinstance(e, dict) and e.get("name") == name), None)
    if entry is None or raw_entry is None:
        raise ValueError(f"清单中没有 Case「{name}」")

    with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, name) as baseline_config:
        result = _resolve('_replay_wb_entry', _replay_wb_entry)(
            workbench, harness, resolved, entry, baseline_config)
    report = result.get("report") or {}
    exc_info = report.get("exception") or {}
    if exc_info.get("type"):
        return {"name": name, "blessed": False, "backup": None,
                "reason": f"回放抛异常（{exc_info.get('type')}），无输出可采纳；"
                          "请先修代码或用桩自愈。"}
    if result.get("timed_out"):
        return {"name": name, "blessed": False, "backup": None,
                "reason": "回放超时，无输出可采纳。"}
    if result["passed"]:
        return {"name": name, "blessed": False, "backup": None,
                "reason": "回放已通过，期望无需更新。"}

    failed_checks = {c.get("name") for c in result.get("checks") or []
                     if not c.get("passed")}
    actual = report.get("return_value")
    expect = entry.get("expect") or {}
    bless_return = ("return" in failed_checks and "return" in expect
                    and actual is not None)
    bless_snapshot = ("snapshot" in failed_checks and expect.get("snapshot"))
    if not bless_return and not bless_snapshot:
        return {
            "name": name, "blessed": False, "backup": None,
            "reason": "失败项不在可采纳范围（" + ", ".join(sorted(failed_checks))
                      + "）；只有 return / snapshot 断言可一键采纳，"
                        "logs 类失败请人工判断。",
        }

    # 活对象先预检/稳定转换：不可序列化时直接拒绝，绝不在盘上留下孤儿备份。
    actual_json = None
    if bless_return:
        try:
            actual_json = _json_native(actual)
        except (TypeError, ValueError) as exc:
            return {
                "name": name, "blessed": False, "backup": None,
                "reason": f"本次返回值无法写成 JSON，拒绝采纳：{exc}",
            }

    # 场景文件是 JSON：tuple/set 的等值期望会被序列化成 list，与回放时的
    # 活对象类型不同，无法做值比对。这类值写盘用稳定转换后的 JSON 列表，
    # 复跑阶段只核对类型；snapshot 则全程用临时目录承载基线。
    changes = []
    warnings = []
    if bless_return:
        non_native = isinstance(actual, (tuple, set, frozenset))
        entry["expect"]["return"] = (
            {"type": type(actual).__name__} if non_native
            else {"equals": actual}
        )
        changes.append("expect.return.equals ← 本次实际返回值")
        if non_native:
            warnings.append(
                f"返回值 {type(actual).__name__} 已稳定转换为 JSON 列表；"
                "场景 JSON 无法保真该类型，复跑仅按类型核对"
            )

    baseline_path = _snapshot_baseline_path(harness, entry) if bless_snapshot else None

    def reject(reason: str) -> dict:
        # 验证阶段从未写真实基线/清单，也无需回滚备份。
        return {"name": name, "blessed": False, "backup": None, "reason": reason}

    new_baseline_text = None
    with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, name) as verify_config:
        if bless_snapshot:
            _set_snapshot_refresh(entry, True)
        # ① refresh 在临时目录重建基线；② 摘掉 refresh 再回放，与临时基线做
        # 真实比对——避免 refresh 下断言恒真、真实基线被无条件覆写。
        verify = _resolve('_replay_wb_entry', _replay_wb_entry)(
            workbench, harness, resolved, entry, verify_config)
        if verify["passed"] and bless_snapshot:
            _set_snapshot_refresh(entry, False)
            verify = _resolve('_replay_wb_entry', _replay_wb_entry)(
                workbench, harness, resolved, entry, verify_config)
        if not verify["passed"]:
            return reject("采纳后复跑仍未通过：\n" + _wb_failure_text(verify))
        if bless_snapshot:
            tmp_baseline = (
                Path(verify_config["snapshots_dir"])
                / f"{harness._safe_name(name)}.snapshot.json")
            if not tmp_baseline.is_file():
                return reject("快照基线未在临时目录生成，拒绝采纳（真实基线未改动）。")
            new_baseline_text = tmp_baseline.read_text(encoding="utf-8")

    # 通过后才提交真实基线/清单：先全部暂存+fsync，再逐个 replace；失败回滚。
    plan: list[tuple[Path, str, Path | None]] = []
    snapshot_backup = None
    manifest_backup = None
    if bless_snapshot:
        if baseline_path.is_file():
            snapshot_backup = _backup_path(baseline_path, "bless")
            shutil.copy2(baseline_path, snapshot_backup)
        plan.append((baseline_path, new_baseline_text, snapshot_backup))
        changes.append("snapshot 基线已重建为本次实际输出")
    if bless_return:
        manifest_backup = Path(_bless_backup(manifest))
        shutil.copy2(manifest, manifest_backup)
        raw_entry["expect"] = dict(raw_entry.get("expect") or {})
        raw_entry["expect"]["return"] = {"equals": actual_json}
        manifest_guard.check()
        plan.append((manifest,
                     json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                     manifest_backup))
    _atomic_commit(plan)
    return {
        "name": name, "blessed": True,
        "backup": str(snapshot_backup) if snapshot_backup else manifest_backup,
        "manifest_backup": str(manifest_backup) if manifest_backup else None,
        "changes": changes, "actual_return": actual_json,
        "snapshot_baseline": bool(bless_snapshot), "warnings": warnings,
    }

def cmd_blackbox_snapshot_preview(req: dict) -> dict:
    """原生 diff 视图数据源（v0.13.0）：回放单条 Case，返回清洗后的实际输出
    文本与快照基线文本，供 UI 用 vscode.diff 左右分栏对比。不落盘、不改基线。
    """
    _, harness, workbench = _resolve('_bb_context', _bb_context)(req)
    manifest = _resolve('_resolve_manifest', _resolve_manifest)(req)
    name = str(req.get("name") or "")
    if not name:
        raise ValueError("缺少 name（要对比的 Case 名）")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    resolved = workbench.validate_manifest(
        json.loads(json.dumps(raw, ensure_ascii=False)))
    entry = next(
        (e for e in resolved.get("entries") or [] if e.get("name") == name), None)
    if entry is None:
        raise ValueError(f"清单中没有 Case「{name}」")
    if not (entry.get("expect") or {}).get("snapshot"):
        raise ValueError(f"Case「{name}」没有快照断言（expect.snapshot），无基线可对比")
    from reelcase.blackbox import assertions  # noqa: PLC0415

    with _resolve('_zero_write_replay_config', _zero_write_replay_config)(harness, name) as preview_config:
        result = _resolve('_replay_wb_entry', _replay_wb_entry)(
            workbench, harness, resolved, entry, preview_config)
    report = result.get("report") or {}
    exc_info = report.get("exception") or {}
    options = resolved.get("options") or {}
    snapshots_dir = Path(options.get("snapshots_dir", "snapshots"))
    if not snapshots_dir.is_absolute():
        snapshots_dir = Path(blackbox_paths.ROOT) / snapshots_dir
    baseline_path = snapshots_dir / f"{harness._safe_name(name)}.snapshot.json"
    baseline_text = (
        baseline_path.read_text(encoding="utf-8")
        if baseline_path.is_file() else "")
    scrubbed = assertions.apply_scrubbers(
        report.get("return_value"),
        assertions.resolve_scrubbers(entry.get("scrubbers") or [])[0])
    actual_text = assertions._pretty_text(scrubbed)
    return {
        "name": name,
        "baseline_path": str(baseline_path),
        "baseline_text": baseline_text,
        "actual_text": actual_text,
        "exception": exc_info.get("type"),
        "matches": bool(baseline_text) and baseline_text.rstrip("\n") == actual_text,
    }


def cmd_blackbox_history(req: dict) -> dict:
    from reelcase.blackbox.history import default_db_path, query_history

    root = Path(req.get("root") or blackbox_paths.ROOT).resolve()
    case_name = req.get("caseName") or req.get("case") or None
    limit = int(req.get("limit") or 20)
    db = default_db_path(root)
    return {
        "dbPath": str(db),
        "items": query_history(db, case_name=case_name, limit=limit),
    }


def cmd_blackbox_flaky(req: dict) -> dict:
    from reelcase.blackbox.history import default_db_path, detect_flaky

    root = Path(req.get("root") or blackbox_paths.ROOT).resolve()
    window = int(req.get("window") or 10)
    min_runs = int(req.get("minRuns") or req.get("min_runs") or 2)
    db = default_db_path(root)
    items = detect_flaky(db, window=window, min_runs=min_runs)
    return {
        "dbPath": str(db),
        "window": window,
        "flaky": items,
    }


def cmd_blackbox_mutate(req: dict) -> dict:
    from reelcase.blackbox.mutate import run_mutation_check

    root = Path(req.get("root") or blackbox_paths.ROOT).resolve()
    manifest = req.get("manifest") or None
    case_name = req.get("caseName") or req.get("case") or None
    limit = int(req.get("limit") or 30)
    return run_mutation_check(manifest, case_name=case_name, root=root, limit=limit)


def cmd_blackbox_diff_targets(req: dict) -> dict:
    from reelcase.blackbox.diff_targets import discover_diff_targets

    root = Path(req.get("root") or blackbox_paths.ROOT).resolve()
    manifest = req.get("manifest") or None
    base = str(req.get("base") or "HEAD")
    diff_text = req.get("diffText")
    return discover_diff_targets(
        manifest,
        base=base,
        root=root,
        diff_text=diff_text,
        include_private=bool(req.get("includePrivate", False)),
    )


def cmd_blackbox_boundary_variants(req: dict) -> dict:
    from reelcase.blackbox.boundary import generate_boundary_variants

    root = Path(req.get("root") or blackbox_paths.ROOT).resolve()
    manifest = req.get("manifest") or None
    case_name = str(req.get("caseName") or req.get("case") or "")
    return generate_boundary_variants(
        manifest,
        case_name=case_name,
        root=root,
        apply_changes=bool(req.get("apply", False)),
    )


def cmd_blackbox_affected_entries(req: dict) -> dict:
    """基于 git diff 反查受影响的已有工作台 Case（v0.25.0 增量回放）。"""
    from reelcase.blackbox.diff_targets import select_affected_entries

    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    root = req.get("root") or None
    manifest_arg = req.get("manifest") or None
    base = str(req.get("base") or "HEAD")
    with workbench._workspace_root(root):
        manifest = workbench.load_manifest(manifest_arg)
        info = select_affected_entries(manifest, workbench.ROOT, base=base)
    return {"ok": True, **info}


def cmd_blackbox_quick_onboard(req: dict) -> dict:
    """30 秒零配置体检：无需 AI Key，扫描公开函数并生成已回放验证的初始工作台清单（v0.26.0）。"""
    from pathlib import Path
    from reelcase import analyzer
    from reelcase.blackbox.atomic_io import atomic_write_text
    from reelcase.bridge.case_gen import cmd_blackbox_generate_case
    _, _, workbench = _resolve('_bb_context', _bb_context)(req)
    root = req.get('root') or str(Path.cwd())
    ws_root = Path(root).resolve()
    max_cases = max(1, min(10, int(req.get("maxCases") or 5)))

    # 优先复用已有清单；无清单时默认写入隐藏目录 .reelcase/workbench.json，避免污染项目根目录
    manifest_path = workbench.resolve_default_manifest(ws_root)
    if not manifest_path.exists():
        manifest_path = ws_root / ".reelcase" / "workbench.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            manifest_path,
            json.dumps(
                {
                    "schema_version": workbench.SCHEMA_VERSION,
                    "name": ws_root.name or "reelcase-project",
                    "refs": [],
                    "entries": [],
                    "options": {"timeout": 10},
                },
                indent=2,
                ensure_ascii=False,
            ) + "\n",
        )

    skip_dirs = {
        ".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache",
        ".venv", "venv", "env", "node_modules", "site-packages", "dist",
        "build", "runs", ".idea", ".vscode", ".reelcase",
    }
    candidates = []
    for src in sorted(ws_root.rglob("*.py")):
        rel = src.relative_to(ws_root)
        if any(part in skip_dirs for part in rel.parts[:-1]):
            continue
        if rel.name.startswith("test_") or rel.name.endswith("_test.py") or rel.name == "conftest.py":
            continue
        try:
            if src.stat().st_size > 200_000:
                continue
            info = analyzer.analyze_file(str(src)).to_dict()
        except Exception:
            continue
        for fn in info.get("functions", []):
            sym = fn.get("name") or ""
            if not sym or sym.startswith("_"):
                continue
            params = [p for p in (fn.get("params") or []) if p.get("name") not in ("self", "cls")]
            candidates.append({
                "file": rel.as_posix(),
                "symbol": sym,
                "is_method": bool(fn.get("class_name")),
                "params": params,
            })
    # 优先选参数少、无 self 的公开函数，确保零配置首跑命中率
    candidates.sort(key=lambda c: (0 if not c.get("is_method") else 1, len(c.get("params") or [])))
    picked = candidates[:max_cases]

    generated = []
    failed = []
    for cand in picked:
        file_path = str((ws_root / cand["file"]).resolve())
        try:
            res = cmd_blackbox_generate_case(
                {
                    "root": str(ws_root),
                    "manifest": str(manifest_path),
                    "path": file_path,
                    "symbol": cand["symbol"],
                    "onDuplicate": "skip",
                    "verifyReplay": True,
                }
            )
            replay_info = res.get("replay") or {}
            if replay_info.get("passed"):
                generated.append(res.get("name") or cand["symbol"])
            elif res.get("duplicate"):
                continue
            else:
                failed.append({"symbol": cand["symbol"], "error": replay_info.get("error") or res.get("warning") or "failed"})
        except Exception as exc:  # noqa: BLE001
            failed.append({"symbol": cand["symbol"], "error": str(exc)})

    return {
        "ok": True,
        "manifestPath": str(manifest_path),
        "candidatesScanned": len(candidates),
        "generated": generated,
        "passed": len(generated),
        "failed": failed,
    }
