"""Reelcase 可复现离线基准测试套件（v0.27.0）。

零第三方依赖，针对三类代表性 Python 业务场景实测：
1. FastAPI + Pydantic + SQLAlchemy 风格业务服务
2. CLI / 数据解析与配置归一化工具库
3. Async 异步缓存与线程锁类方法 Worker

运行方式：
    PYTHONPATH=. python3 benchmarks/run_bench.py
"""
from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reelcase.blackbox import boundary, mutate, workbench  # noqa: E402
from reelcase.bridge.blackbox_ops import cmd_blackbox_quick_onboard  # noqa: E402

SUITES = [
    {
        "id": "fastapi_service",
        "title": "FastAPI + Pydantic + SQLAlchemy Service",
        "file": "fastapi_service.py",
    },
    {
        "id": "cli_parser",
        "title": "CLI / Data Parser & Config Normalizer",
        "file": "cli_parser.py",
    },
    {
        "id": "async_worker",
        "title": "Async Cache & Lock Worker",
        "file": "async_worker.py",
    },
]


def run_suite(suite: dict, targets_dir: pathlib.Path) -> dict:
    src = targets_dir / suite["file"]
    with tempfile.TemporaryDirectory(prefix=f"reelcase-bench-{suite['id']}-") as tmp:
        ws = pathlib.Path(tmp)
        shutil.copy2(src, ws / suite["file"])

        t0 = time.perf_counter()
        onboard = cmd_blackbox_quick_onboard({"root": str(ws), "maxCases": 10})
        onboard_ms = round((time.perf_counter() - t0) * 1000, 1)

        mpath = pathlib.Path(onboard["manifestPath"])
        scanned = int(onboard.get("candidatesScanned") or 0)
        passed_names = list(onboard.get("generated") or [])
        first_pass_rate = round((len(passed_names) / scanned) * 100, 1) if scanned else 0.0

        # Baseline mutation check on generated cases
        mut_before = mutate.run_mutation_check(str(mpath), root=ws, limit=20)
        kill_before = round(float((mut_before.get("summary") or {}).get("score", 0.0)) * 100, 1)

        # Apply offline AST boundary variants to each generated case, then re-run mutation check
        added_variants = 0
        for cname in passed_names:
            try:
                # case_name 是 keyword-only；原调用把它当位置参数，TypeError 被下方
                # except 吞掉，导致所有套件的边界变体永远记 0。
                bnd = boundary.generate_boundary_variants(
                    str(mpath), case_name=cname, root=ws, apply_changes=True
                )
                # boundary 返回 {"variants": [...], "applied": bool}，不能对 bool 取 len。
                if bnd.get("applied"):
                    added_variants += len(bnd.get("variants") or [])
            except Exception:  # noqa: BLE001
                pass

        mut_after = mutate.run_mutation_check(str(mpath), root=ws, limit=20)
        kill_after = round(float((mut_after.get("summary") or {}).get("score", 0.0)) * 100, 1)

        # Measure full replay latency
        t1 = time.perf_counter()
        rc = workbench.cmd_run(str(mpath), root=str(ws), no_history=True, report_format="json")
        replay_ms = round((time.perf_counter() - t1) * 1000, 1)
        loaded = workbench.load_manifest(str(mpath))
        total_entries = len(loaded.get("entries") or [])
        avg_case_ms = round(replay_ms / total_entries, 2) if total_entries else 0.0

        return {
            "id": suite["id"],
            "title": suite["title"],
            "candidates_scanned": scanned,
            "zero_ai_passed": len(passed_names),
            "zero_ai_first_pass_pct": first_pass_rate,
            "onboard_ms": onboard_ms,
            "boundary_variants_added": added_variants,
            "total_entries_after_boundary": total_entries,
            "mutation_kill_before_pct": kill_before,
            "mutation_kill_after_pct": kill_after,
            "replay_exit_code": rc,
            "replay_total_ms": replay_ms,
            "avg_case_ms": avg_case_ms,
        }


def build_report_markdown(results: list[dict], summary: dict) -> str:
    lines = [
        "# Reelcase Reproducible Benchmark Report / 可复现基准实测报告",
        "",
        "All numbers below are measured offline with zero AI API calls (`cmd_blackbox_quick_onboard` + `boundary` + `mutate` + `workbench run`) using Python stdlib only.",
        "",
        "| Suite | Candidates | Zero-AI First Pass | Mutation Kill (Before → After Boundary) | Total Entries | Avg Replay / Case |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| {r['title']} | {r['candidates_scanned']} | "
            f"**{r['zero_ai_passed']}/{r['candidates_scanned']} ({r['zero_ai_first_pass_pct']}%)** | "
            f"{r['mutation_kill_before_pct']}% → **{r['mutation_kill_after_pct']}%** | "
            f"{r['total_entries_after_boundary']} | {r['avg_case_ms']} ms |"
        )
    lines.extend([
        "",
        "## Aggregate Summary",
        "",
        f"- **Overall Zero-AI First-Pass Rate**: **{summary['overall_first_pass_pct']}%** ({summary['total_passed']}/{summary['total_candidates']})",
        f"- **Average Mutation Kill Rate**: {summary['avg_kill_before_pct']}% → **{summary['avg_kill_after_pct']}%**",
        f"- **Average Replay Latency**: **{summary['avg_case_ms']} ms / case**",
        "",
        "Reproduce locally:",
        "",
        "```bash",
        "PYTHONPATH=. python3 benchmarks/run_bench.py",
        "```",
        "",
    ])
    return "\n".join(lines)


def main(*, write_outputs: bool = True) -> dict:
    bench_dir = pathlib.Path(__file__).resolve().parent
    targets_dir = bench_dir / "targets"
    results = [run_suite(suite, targets_dir) for suite in SUITES]

    total_cands = sum(r["candidates_scanned"] for r in results)
    total_passed = sum(r["zero_ai_passed"] for r in results)
    overall_pct = round((total_passed / total_cands) * 100, 1) if total_cands else 0.0
    avg_kill_before = round(sum(r["mutation_kill_before_pct"] for r in results) / len(results), 1)
    avg_kill_after = round(sum(r["mutation_kill_after_pct"] for r in results) / len(results), 1)
    avg_case_ms = round(sum(r["avg_case_ms"] for r in results) / len(results), 2)

    payload = {
        "schema_version": "reelcase-bench-v1",
        "summary": {
            "total_candidates": total_cands,
            "total_passed": total_passed,
            "overall_first_pass_pct": overall_pct,
            "avg_kill_before_pct": avg_kill_before,
            "avg_kill_after_pct": avg_kill_after,
            "avg_case_ms": avg_case_ms,
        },
        "suites": results,
    }
    if write_outputs:
        (bench_dir / "summary.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (bench_dir / "REPORT.md").write_text(
            build_report_markdown(results, payload["summary"]),
            encoding="utf-8",
        )
    return payload


if __name__ == "__main__":
    data = main(write_outputs=True)
    print(json.dumps(data["summary"], indent=2, ensure_ascii=False))
