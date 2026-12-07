"""零依赖内存 AST 变异自检（断言判别力验证，v0.23.0）。

借鉴 boxed/mutmut 的变异测试思想，但充分利用 Reelcase `ast_function` 按单函数在内存
compile 的架构优势：
  - 纯 Python 标准库 `ast` + `copy.deepcopy`，零第三方依赖（无需 libcst / Rust）；
  - 全程零磁盘写盘，不污染用户源码与 git 工作区；
  - Windows / Linux / macOS 均毫秒级运行（无需 fork）；
  - 仅回放覆盖目标符号的黑盒 Case，遇首条失败即短路判为 KILLED。
"""
from __future__ import annotations

import ast
import copy
import shutil
from pathlib import Path
from typing import Any

_CMP_FLIPS = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}

_BINOP_FLIPS = {
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.FloorDiv,
}

_BOOLOP_FLIPS = {
    ast.And: ast.Or,
    ast.Or: ast.And,
}


def _find_target_node(source_text: str, symbol: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    tree = ast.parse(source_text)
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == symbol:
            return stmt
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            for item in stmt.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                    return item
    return None


def _safe_unparse(node: ast.AST) -> str:
    try:
        return ast.unparse(node).strip().splitlines()[0][:100]
    except Exception:
        return type(node).__name__


def generate_mutants(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """为单个函数 AST 在内存中生成单点变异体列表。"""
    mutants: list[dict[str, Any]] = []
    max_items = max(1, min(int(limit), 200))

    # Index candidate AST sites in deterministic walk order
    sites: list[tuple[int, str, ast.AST]] = []
    for idx, node in enumerate(ast.walk(fn_node)):
        if isinstance(node, ast.Compare) and node.ops and type(node.ops[0]) in _CMP_FLIPS:
            sites.append((idx, "compare_op", node))
        elif isinstance(node, ast.BoolOp) and type(node.op) in _BOOLOP_FLIPS:
            sites.append((idx, "bool_op", node))
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINOP_FLIPS:
            sites.append((idx, "bin_op", node))
        elif isinstance(node, ast.Return) and node.value is not None:
            if not (isinstance(node.value, ast.Constant) and node.value.value is None):
                sites.append((idx, "return_none", node))
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                sites.append((idx, "bool_const", node))
            elif isinstance(node.value, int) and not isinstance(node.value, bool):
                sites.append((idx, "int_const", node))

    for site_idx, kind, orig_node in sites:
        if len(mutants) >= max_items:
            break
        cloned_fn = copy.deepcopy(fn_node)
        target_node = None
        for idx, node in enumerate(ast.walk(cloned_fn)):
            if idx == site_idx:
                target_node = node
                break
        if target_node is None:
            continue

        orig_repr = _safe_unparse(orig_node)
        if kind == "compare_op" and isinstance(target_node, ast.Compare):
            target_node.ops[0] = _CMP_FLIPS[type(target_node.ops[0])]()
        elif kind == "bool_op" and isinstance(target_node, ast.BoolOp):
            target_node.op = _BOOLOP_FLIPS[type(target_node.op)]()
        elif kind == "bin_op" and isinstance(target_node, ast.BinOp):
            target_node.op = _BINOP_FLIPS[type(target_node.op)]()
        elif kind == "return_none" and isinstance(target_node, ast.Return):
            target_node.value = ast.Constant(value=None)
        elif kind == "bool_const" and isinstance(target_node, ast.Constant):
            target_node.value = not target_node.value
        elif kind == "int_const" and isinstance(target_node, ast.Constant):
            target_node.value = 1 if target_node.value == 0 else target_node.value + 1
        else:
            continue

        ast.fix_missing_locations(cloned_fn)
        mutated_repr = _safe_unparse(target_node)
        mutants.append({
            "id": f"M{len(mutants) + 1}",
            "line": getattr(orig_node, "lineno", getattr(fn_node, "lineno", 0)),
            "kind": kind,
            "original": orig_repr,
            "mutated": mutated_repr,
            "node": cloned_fn,
        })

    return mutants


def run_mutation_check(
    manifest_path: str | Path | None = None,
    *,
    case_name: str | None = None,
    root: str | Path | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """对清单中的 ast_function Case 执行内存 AST 变异测试，返回击杀率与存活变异体。"""
    from . import harness, workbench

    with workbench._workspace_root(root):
        manifest = workbench.load_manifest(manifest_path)
        refs = workbench.effective_refs(manifest)
        allow = bool(manifest["options"].get("allow_sha256_mismatch", False))

        # Group ast_function entries by (resolved_path, symbol)
        groups: dict[tuple[Path, str], list[tuple[int, dict[str, Any]]]] = {}
        for idx, entry in enumerate(manifest["entries"], start=1):
            name = entry.get("name") or entry.get("scenario") or entry.get("path") or f"entry_{idx}"
            if case_name and name != case_name:
                continue
            if entry.get("kind") != "ast_function":
                continue
            raw_path = entry.get("path")
            symbol = entry.get("symbol")
            if not raw_path or not symbol:
                continue
            resolved = workbench._resolve(raw_path, workbench.ROOT).resolve()
            if not resolved.is_file():
                continue
            groups.setdefault((resolved, symbol), []).append((idx, entry))

        if not groups:
            return {
                "targets": [],
                "summary": {"total": 0, "killed": 0, "survived": 0, "score": 0.0},
            }

        target_reports: list[dict[str, Any]] = []
        total_mutants = 0
        total_killed = 0

        for (src_path, symbol), group_entries in groups.items():
            fn_node = _find_target_node(src_path.read_text(encoding="utf-8"), symbol)
            if fn_node is None:
                continue

            # Pre-build temporary scenario files for this symbol's cases
            prepared: list[tuple[str, Path, dict | None, Path]] = []
            try:
                for idx, entry in group_entries:
                    name = entry.get("name") or f"entry_{idx}"
                    scene_path, ref_check, tmp_dir = workbench._scene_for_entry(
                        entry, idx, manifest["options"], refs, allow
                    )
                    prepared.append((name, scene_path, ref_check, tmp_dir))

                # Baseline check: skip mutation if baseline doesn't pass
                baseline_ok = True
                for name, scene_path, ref_check, _ in prepared:
                    base_res = harness.run_scenario(
                        str(scene_path),
                        root=workbench.ROOT,
                        ref_check=ref_check,
                        write_report=False,
                        snapshot_write_enabled=False,
                    )
                    if not base_res["passed"]:
                        baseline_ok = False
                        break

                if not baseline_ok:
                    target_reports.append({
                        "path": str(src_path),
                        "symbol": symbol,
                        "cases": [p[0] for p in prepared],
                        "baseline_passed": False,
                        "total": 0,
                        "killed": 0,
                        "survived": 0,
                        "score": 0.0,
                        "survivors": [],
                    })
                    continue

                mutants = generate_mutants(fn_node, limit=limit)
                killed = 0
                survivors: list[dict[str, Any]] = []
                for m in mutants:
                    was_killed = False
                    for name, scene_path, ref_check, _ in prepared:
                        res = harness.run_scenario(
                            str(scene_path),
                            root=workbench.ROOT,
                            ref_check=ref_check,
                            write_report=False,
                            snapshot_write_enabled=False,
                            ast_override_node=m["node"],
                        )
                        if not res["passed"]:
                            was_killed = True
                            break
                    if was_killed:
                        killed += 1
                    else:
                        survivors.append({
                            "id": m["id"],
                            "line": m["line"],
                            "kind": m["kind"],
                            "original": m["original"],
                            "mutated": m["mutated"],
                        })

                count = len(mutants)
                total_mutants += count
                total_killed += killed
                target_reports.append({
                    "path": str(src_path),
                    "symbol": symbol,
                    "cases": [p[0] for p in prepared],
                    "baseline_passed": True,
                    "total": count,
                    "killed": killed,
                    "survived": count - killed,
                    "score": round(killed / count, 4) if count else 1.0,
                    "survivors": survivors,
                })
            finally:
                for _, _, _, tmp_dir in prepared:
                    if tmp_dir is not None:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

        return {
            "targets": target_reports,
            "summary": {
                "total": total_mutants,
                "killed": total_killed,
                "survived": total_mutants - total_killed,
                "score": round(total_killed / total_mutants, 4) if total_mutants else 1.0,
            },
        }
