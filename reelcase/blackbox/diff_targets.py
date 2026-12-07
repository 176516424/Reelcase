"""Git Diff 变更函数定位与覆盖缺口识别（v0.23.0）。

借鉴 qodo-ai/qodo-cover 的 `--diff-coverage` 思路：
  - 解析 `git diff --unified=0 <base>` 的变更文件与行号区间；
  - 用标准库 `ast` 将变更行映射到对应的顶层函数或类方法；
  - 结合 `workbench.json` 清单标出每个变更函数的覆盖状态（uncovered / covered），
    避免在大仓库中全量扫描，实现聚焦 PR 变更面的精准增量生成。
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Any

_DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(diff_text: str) -> dict[str, list[tuple[int, int]]]:
    """解析 unified=0 的 git diff 文本，返回 {相对路径: [(start_line, end_line), ...]}。"""
    changed: dict[str, list[tuple[int, int]]] = {}
    current_file: str | None = None
    for line in diff_text.splitlines():
        m_file = _DIFF_FILE_RE.match(line)
        if m_file:
            current_file = m_file.group(1).strip()
            changed.setdefault(current_file, [])
            continue
        if line.startswith("+++ /dev/null"):
            current_file = None
            continue
        if current_file is None:
            continue
        m_hunk = _HUNK_RE.match(line)
        if m_hunk:
            start = int(m_hunk.group(1))
            count = int(m_hunk.group(2)) if m_hunk.group(2) is not None else 1
            if count <= 0:
                # 纯删除块：定位到删除点附近行以便映射所在函数
                changed[current_file].append((max(1, start), max(1, start)))
            else:
                changed[current_file].append((start, start + count - 1))
    return {k: v for k, v in changed.items() if v}


def _is_test_file(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    name = Path(rel_path).name
    if any(p in ("test", "tests", "__pycache__") for p in parts):
        return True
    return name.startswith("test_") or name.endswith("_test.py")


def _ranges_overlap(a_start: int, a_end: int, ranges: list[tuple[int, int]]) -> bool:
    for r_start, r_end in ranges:
        if a_start <= r_end and r_start <= a_end:
            return True
    return False


def map_changed_functions(
    root: Path,
    changed_ranges: dict[str, list[tuple[int, int]]],
    *,
    include_private: bool = False,
    include_tests: bool = False,
) -> list[dict[str, Any]]:
    """将变更行号区间映射到具体 Python 函数与类方法。"""
    results: list[dict[str, Any]] = []
    for rel_path, ranges in sorted(changed_ranges.items()):
        if not rel_path.endswith(".py"):
            continue
        if not include_tests and _is_test_file(rel_path):
            continue
        full = (root / rel_path).resolve()
        if not full.is_file():
            continue
        try:
            tree = ast.parse(full.read_text(encoding="utf-8"), filename=str(full))
        except (OSError, SyntaxError):
            continue

        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not include_private and stmt.name.startswith("_"):
                    continue
                end_line = getattr(stmt, "end_lineno", stmt.lineno)
                if _ranges_overlap(stmt.lineno, end_line, ranges):
                    results.append({
                        "path": rel_path.replace("\\", "/"),
                        "symbol": stmt.name,
                        "class_name": None,
                        "is_async": isinstance(stmt, ast.AsyncFunctionDef),
                        "start_line": stmt.lineno,
                        "end_line": end_line,
                    })
            elif isinstance(stmt, ast.ClassDef):
                for item in stmt.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not include_private and item.name.startswith("_"):
                            continue
                        end_line = getattr(item, "end_lineno", item.lineno)
                        if _ranges_overlap(item.lineno, end_line, ranges):
                            results.append({
                                "path": rel_path.replace("\\", "/"),
                                "symbol": item.name,
                                "class_name": stmt.name,
                                "is_async": isinstance(item, ast.AsyncFunctionDef),
                                "start_line": item.lineno,
                                "end_line": end_line,
                            })
    return results


def discover_diff_targets(
    manifest_path: str | Path | None = None,
    *,
    base: str = "HEAD",
    root: str | Path | None = None,
    diff_text: str | None = None,
    include_private: bool = False,
    include_tests: bool = False,
) -> dict[str, Any]:
    """执行 git diff 并结合工作台清单识别受影响的 Python 函数与覆盖状态。"""
    from . import workbench

    with workbench._workspace_root(root):
        ws_root = workbench.ROOT
        if diff_text is None:
            proc = subprocess.run(
                ["git", "diff", "--unified=0", base],
                cwd=str(ws_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"git diff 失败（exit {proc.returncode}）: {proc.stderr.strip()}")
            diff_text = proc.stdout

        changed_ranges = parse_unified_diff(diff_text)
        targets = map_changed_functions(
            ws_root,
            changed_ranges,
            include_private=include_private,
            include_tests=include_tests,
        )

        # Load manifest coverage map if manifest exists
        covered_by_key: dict[tuple[str, str], list[str]] = {}
        try:
            manifest = workbench.load_manifest(manifest_path)
            for idx, entry in enumerate(manifest["entries"], start=1):
                raw_path = entry.get("path")
                sym = entry.get("symbol")
                if not raw_path or not sym:
                    continue
                try:
                    rel = workbench._resolve(raw_path, ws_root).resolve().relative_to(ws_root.resolve()).as_posix()
                except ValueError:
                    rel = str(raw_path).replace("\\", "/")
                name = entry.get("name") or f"entry_{idx}"
                covered_by_key.setdefault((rel, sym), []).append(name)
        except Exception:
            pass

        enriched: list[dict[str, Any]] = []
        for t in targets:
            cases = covered_by_key.get((t["path"], t["symbol"]), [])
            enriched.append({
                **t,
                "status": "covered" if cases else "uncovered",
                "cases": cases,
            })

        uncovered = [e for e in enriched if e["status"] == "uncovered"]
        return {
            "base": base,
            "targets": enriched,
            "summary": {
                "total": len(enriched),
                "covered": len(enriched) - len(uncovered),
                "uncovered": len(uncovered),
            },
        }
