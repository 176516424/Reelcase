"""新旧代码对比回放（v0.5.0）。

同一份清单分别对 old / new 两个项目根目录回放，逐 Case 比较
清洗后的返回值与异常类型，输出 CHANGED / UNCHANGED / FAILED 汇总——
playback 式重构保护：行为差异即重构引入的回归。

与 run 的差异：
- 指纹校验显式放行（代码版本不同 SHA256 必然漂移）；
- 断言不作为判定依据，比较的是真实返回值（快照断言的 scrubbers 同样适用）；
- 不写盘、不改清单、不登记引用。
"""
from __future__ import annotations

import difflib
import json
import shutil
from pathlib import Path

from . import assertions, harness


def _canonical(value, scrubbers):
    """清洗并序列化为可比对文本（键排序、不可序列化降级 repr）。"""
    if scrubbers:
        value = assertions.apply_scrubbers(value, scrubbers)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=repr, indent=1)


def _exception_key(exception):
    if not exception:
        return None
    if isinstance(exception, dict):
        return exception.get("type") or repr(exception)
    return str(exception)


def _run_side(root, manifest, side_label):
    """把 workbench 全局根临时切到 root，逐条回放；返回逐条结果。

    root 需含清单引用的目标代码；入口路径按该根相对解析。
    """
    from . import workbench as wb

    root = Path(root)
    if not root.is_dir():
        raise wb.ManifestError(f"{side_label} 根目录不存在: {root}")

    previous = (wb.ROOT, wb.REFS_FILE, wb.DEFAULT_MANIFEST)
    wb.ROOT = root.resolve()
    wb.REFS_FILE = wb.ROOT / "refs.json"
    wb.DEFAULT_MANIFEST = wb.ROOT / "workbench.json"
    results = []
    try:
        entries = manifest["entries"]
        options = manifest.get("options") or {}
        for index, entry in enumerate(entries, start=1):
            name = entry.get("name") or entry.get("scenario") or entry.get("path") or f"entry_{index}"
            tmp_dir = None
            try:
                scene_path, ref_check, tmp_dir = wb._scene_for_entry(
                    entry, index, options, manifest.get("refs") or [], True
                )
                # 内存模式：对比回放承诺不写盘，不能让 old/new 根生成 runs/ 产物。
                result = harness.run_scenario(
                    str(scene_path), root=wb.ROOT, ref_check=ref_check, write_report=False
                )
                report = result["report"]
                scrubbers = assertions.resolve_scrubbers(
                    entry.get("scrubbers") or options.get("scrubbers") or []
                )[0]
                results.append({
                    "name": name,
                    "ok": True,
                    "passed": bool(result["passed"]),
                    "return_value": report.get("return_value"),
                    "exception": _exception_key(report.get("exception")),
                    "run_dir": result["run_dir"],
                    "scrubbed_text": _canonical(report.get("return_value"), scrubbers),
                })
            except Exception as exc:  # noqa: BLE001 - 隔离单条失败，继续跑完
                results.append({
                    "name": name,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                })
            finally:
                if tmp_dir is not None:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
        return results
    finally:
        wb.ROOT, wb.REFS_FILE, wb.DEFAULT_MANIFEST = previous


def _compare(old_item, new_item):
    """返回 (status, detail)。status ∈ unchanged / changed / failed。"""
    name = old_item["name"]
    if not old_item["ok"] or not new_item["ok"]:
        reasons = []
        if not old_item["ok"]:
            reasons.append(f"old 失败: {old_item.get('error')}")
        if not new_item["ok"]:
            reasons.append(f"new 失败: {new_item.get('error')}")
        return "failed", name + "（" + "; ".join(reasons) + "）"
    same_return = old_item["scrubbed_text"] == new_item["scrubbed_text"]
    same_exception = old_item["exception"] == new_item["exception"]
    if same_return and same_exception:
        return "unchanged", name
    parts = [name]
    if not same_exception:
        parts.append(f"异常 {old_item['exception']!r} → {new_item['exception']!r}")
    if not same_return:
        diff_lines = list(difflib.unified_diff(
            old_item["scrubbed_text"].splitlines(),
            new_item["scrubbed_text"].splitlines(),
            fromfile="old", tofile="new", lineterm="", n=1,
        ))
        body = "\n".join(diff_lines[2:24])  # 去掉 ---/+++ 头，截断展示
        parts.append(f"返回值差异:\n{body}")
    return "changed", "\n".join(parts)


def replay_diff(manifest_path=None, old_root=None, new_root=None):
    """对同一清单跑新旧两个根，返回汇总字典（含逐条 status）。"""
    from . import workbench as wb

    manifest = wb.load_manifest(manifest_path)
    old_results = _run_side(old_root, manifest, "old")
    new_results = _run_side(new_root, manifest, "new")

    items = []
    for old_item, new_item in zip(old_results, new_results):
        status, detail = _compare(old_item, new_item)
        items.append({
            "name": old_item["name"],
            "status": status,
            "detail": detail,
            "old_passed": old_item.get("passed"),
            "new_passed": new_item.get("passed"),
        })

    counts = {key: sum(1 for item in items if item["status"] == key)
              for key in ("changed", "unchanged", "failed")}
    return {
        "manifest": manifest_path or "workbench.json",
        "old_root": str(Path(old_root).resolve()),
        "new_root": str(Path(new_root).resolve()),
        "total": len(items),
        "counts": counts,
        "changed": [item["name"] for item in items if item["status"] == "changed"],
        "items": items,
    }


def cmd_diff(manifest, old_root, new_root):
    summary = replay_diff(manifest, old_root, new_root)
    print(
        f"对比回放: {summary['manifest']}\n"
        f"  old: {summary['old_root']}\n"
        f"  new: {summary['new_root']}"
    )
    for item in summary["items"]:
        print(f"[{item['status'].upper()}] {item['detail']}")
    counts = summary["counts"]
    print(f"汇总: changed={counts['changed']} unchanged={counts['unchanged']} failed={counts['failed']}")
    # 行为有差异或执行失败都算未通过——重构保护的语义。
    return 0 if counts["changed"] == 0 and counts["failed"] == 0 else 1
