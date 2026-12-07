"""本地回放历史与 Flaky 检测（纯标准库 sqlite3，零第三方依赖）。

每次黑盒回放完成后，将批次汇总与逐条 Case 结果写入 `<root>/.reelcase/history.sqlite3`。
Flaky 判定原则：
  - 在最近 `window` 次执行中，同一 Case 在相同 `source_sha256` 下（或无指纹记录时）
    同时出现过 PASS 与 FAIL，即判定为 Flaky。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    manifest_path TEXT NOT NULL,
    total INTEGER NOT NULL,
    passed INTEGER NOT NULL,
    failed INTEGER NOT NULL,
    duration_ms REAL NOT NULL,
    overall_category TEXT
);

CREATE TABLE IF NOT EXISTS case_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    case_name TEXT NOT NULL,
    passed INTEGER NOT NULL,
    duration_ms REAL NOT NULL,
    source_sha256 TEXT,
    error_summary TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_case_results_name_id
    ON case_results(case_name, id DESC);
"""


def default_db_path(root: Path | str) -> Path:
    return Path(root) / ".reelcase" / "history.sqlite3"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    # Windows 上连接对象未显式关闭会持有文件句柄，导致临时目录/工作区清理失败。
    # 损坏的 DB 会在下面的 PRAGMA / executescript 处抛错，必须在异常路径也关闭连接。
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.executescript(SCHEMA_SQL)
        return conn
    except BaseException:
        conn.close()
        raise


def _error_summary(rec: dict[str, Any]) -> str | None:
    if rec.get("passed"):
        return None
    err = rec.get("error")
    if isinstance(err, dict):
        return f"{err.get('type', 'Error')}: {err.get('message', '')}"[:300]
    if rec.get("exception"):
        return str(rec["exception"])[:300]
    for chk in rec.get("checks") or []:
        if not chk.get("passed"):
            return f"{chk.get('name', 'check')}: {chk.get('detail', '')}"[:300]
    return "replay failed"


def record_run(
    db_path: Path | str,
    manifest_path: str,
    records: list[dict[str, Any]],
    *,
    source_sha_by_name: dict[str, str | None] | None = None,
    overall_category: str | None = None,
) -> int:
    """记录一次工作台回放批次与逐条结果，返回 run_id。"""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    total = len(records)
    passed = sum(1 for r in records if r.get("passed"))
    failed = total - passed
    duration_ms = round(sum(float(r.get("duration_seconds", 0.0)) for r in records) * 1000.0, 2)
    sha_map = source_sha_by_name or {}

    conn = _connect(Path(db_path))
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO runs (created_at, manifest_path, total, passed, failed, duration_ms, overall_category)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now, str(manifest_path), total, passed, failed, duration_ms, overall_category),
            )
            run_id = int(cur.lastrowid)
            rows = [
                (
                    run_id,
                    str(r.get("name", "unknown")),
                    1 if r.get("passed") else 0,
                    round(float(r.get("duration_seconds", 0.0)) * 1000.0, 2),
                    sha_map.get(str(r.get("name", ""))),
                    _error_summary(r),
                    now,
                )
                for r in records
            ]
            conn.executemany(
                """
                INSERT INTO case_results (
                    run_id, case_name, passed, duration_ms, source_sha256, error_summary, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return run_id
    finally:
        conn.close()


def query_history(
    db_path: Path | str,
    *,
    case_name: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """查询最近回放记录；指定 case_name 时返回该 Case 明细，否则返回批次汇总。"""
    target = Path(db_path)
    if not target.is_file():
        return []
    lim = max(1, min(int(limit), 500))
    conn = _connect(target)
    try:
        # v0.25.0: case_name="*" 表示跨所有 Case 的最近逐条明细（供 UI 聚合通过率/均值耗时）。
        # 普通调用（case_name 为空）仍返回批次汇总，保持既有语义不变。
        if case_name == "*":
            rows = conn.execute(
                """
                SELECT id, run_id, case_name, passed, duration_ms, source_sha256, error_summary, created_at
                FROM case_results
                ORDER BY id DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "run_id": r["run_id"],
                    "case_name": r["case_name"],
                    "passed": bool(r["passed"]),
                    "duration_ms": r["duration_ms"],
                    "source_sha256": r["source_sha256"],
                    "error_summary": r["error_summary"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
        if case_name:
            rows = conn.execute(
                """
                SELECT id, run_id, case_name, passed, duration_ms, source_sha256, error_summary, created_at
                FROM case_results
                WHERE case_name = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (case_name, lim),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "run_id": r["run_id"],
                    "case_name": r["case_name"],
                    "passed": bool(r["passed"]),
                    "duration_ms": r["duration_ms"],
                    "source_sha256": r["source_sha256"],
                    "error_summary": r["error_summary"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
        rows = conn.execute(
            """
            SELECT id, created_at, manifest_path, total, passed, failed, duration_ms, overall_category
            FROM runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (lim,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def detect_flaky(
    db_path: Path | str,
    *,
    window: int = 10,
    min_runs: int = 2,
) -> list[dict[str, Any]]:
    """检测最近 window 次回放内同源码指纹下时过时挂的 Flaky Case。"""
    target = Path(db_path)
    if not target.is_file():
        return []
    win = max(2, min(int(window), 200))
    min_n = max(2, int(min_runs))
    conn = _connect(target)
    try:
        names = [
            r["case_name"]
            for r in conn.execute("SELECT DISTINCT case_name FROM case_results").fetchall()
        ]
        flaky: list[dict[str, Any]] = []
        for name in sorted(names):
            rows = conn.execute(
                """
                SELECT passed, source_sha256, error_summary, created_at
                FROM case_results
                WHERE case_name = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (name, win),
            ).fetchall()
            if len(rows) < min_n:
                continue
            # Group by source_sha256 (latest sha first); if latest sha has both pass & fail, it's flaky.
            latest_sha = rows[0]["source_sha256"]
            scoped = [r for r in rows if r["source_sha256"] == latest_sha]
            if len(scoped) < min_n:
                continue
            passed_cnt = sum(1 for r in scoped if r["passed"])
            failed_cnt = len(scoped) - passed_cnt
            if passed_cnt > 0 and failed_cnt > 0:
                last_err = next((r["error_summary"] for r in scoped if not r["passed"] and r["error_summary"]), None)
                flaky.append({
                    "name": name,
                    "total_runs": len(scoped),
                    "passed_runs": passed_cnt,
                    "failed_runs": failed_cnt,
                    "flaky_rate": round(failed_cnt / len(scoped), 4),
                    "source_sha256": latest_sha,
                    "last_error": last_err,
                    "last_seen": scoped[0]["created_at"],
                })
        return flaky
    finally:
        conn.close()
