"""清单回放覆盖率（v0.7.0 覆盖率闭环）。零第三方依赖，sys.settrace 进程内采集。

边界（诚实声明）：
  * 只统计 ast_function / import_call 后端的目标文件行覆盖；scenario 与
    subprocess 后端在独立场景/子进程内执行，进程内 tracing 够不着，跳过并标注；
  * 统计口径是「本次回放实际执行的行」占「目标函数可执行行」的比例，不是
    全项目测试覆盖率，也不含分支覆盖；
  * 可执行行取 AST 语句起始行（docstring 除外），多行语句的续行不计；
  * 目标调用的超时守护线程通过 threading.settrace 一并覆盖。
"""
from __future__ import annotations

import ast
import shutil
import sys
import threading
from pathlib import Path

SCHEMA_VERSION = "coverage-v1"


def _trace_run(fn, target_file, counts: dict) -> None:
    """在 sys.settrace 下执行 fn()，只累计目标文件触发的行事件。

    harness 的目标调用跑在超时守护线程里，线程不继承 sys.settrace，
    必须同时设置 threading.settrace，否则函数体行全部漏采。
    """
    watched = str(Path(target_file).resolve())

    def tracer(frame, event, arg):
        if event == "line" and frame.f_code.co_filename == watched:
            counts[frame.f_lineno] = counts.get(frame.f_lineno, 0) + 1
        return tracer

    previous_thread_trace = threading.gettrace()
    previous_sys_trace = sys.gettrace()
    sys.settrace(tracer)
    threading.settrace(tracer)
    try:
        fn()
    finally:
        # 必须恢复调用方已有的 tracer（pytest-cov / coverage.py / 调试器）；
        # 直接置 None 会永久移除它们的 hook，属于跨功能状态泄漏。
        sys.settrace(previous_sys_trace)
        threading.settrace(previous_thread_trace)


def _executable_lines(node) -> set:
    """函数节点的可执行行集合：语句起始行 + except 处理器行，docstring 除外。"""
    lines = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Expr) and isinstance(sub.value, ast.Constant) \
                and isinstance(sub.value.value, str):
            continue  # docstring / 纯字符串表达式
        if isinstance(sub, ast.stmt):
            lines.add(sub.lineno)
        elif isinstance(sub, ast.ExceptHandler):
            lines.add(sub.lineno)
    return lines


def _find_symbol(tree: ast.Module, symbol: str):
    """顶层函数优先，找不到时递归类体查找 v0.8.0 的类方法。"""
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and statement.name == symbol:
            return statement
    for statement in tree.body:
        if isinstance(statement, ast.ClassDef):
            found = _find_symbol(statement, symbol)
            if found is not None:
                return found
    return None


def _symbol_coverage(source_text: str, symbol: str, counts: dict) -> dict:
    empty = {"covered": 0, "total": 0, "percent": None, "missing_lines": []}
    if not symbol or not source_text:
        return empty
    try:
        tree = ast.parse(source_text)
    except (SyntaxError, ValueError):
        return empty
    node = _find_symbol(tree, symbol)
    if node is None:
        return empty
    lines = _executable_lines(node)
    if not lines:
        return empty
    hit = {line for line in lines if counts.get(line)}
    missing = sorted(lines - hit)
    return {
        "covered": len(hit),
        "total": len(lines),
        "percent": round(100 * len(hit) / len(lines)),
        "missing_lines": missing[:40],
    }


def run_manifest_coverage(manifest_path: str, root: str) -> dict:
    """逐条在 trace 下回放清单，返回每条 Case 的目标函数行覆盖。"""
    from . import executors, harness, workbench  # noqa: PLC0415

    root_path = Path(root).resolve()
    manifest = workbench.load_manifest(manifest_path)
    refs = workbench.effective_refs(manifest)
    allow = bool(manifest["options"].get("allow_sha256_mismatch", False))
    options = manifest["options"]

    results = []
    for index, entry in enumerate(manifest["entries"]):
        name = entry.get("name") or f"entry_{index + 1}"
        base = {
            "index": index,
            "name": name,
            "symbol": entry.get("symbol"),
            "path": entry.get("path"),
            "kind": entry.get("kind"),
        }
        if "scenario" in entry or entry.get("kind") == "subprocess":
            results.append({
                **base,
                "status": "skipped",
                "reason": "场景/子进程后端在隔离上下文执行，进程内 tracing 够不着，不统计",
            })
            continue
        try:
            scene_path, ref_check, tmp_dir = workbench._scene_for_entry(
                entry, index + 1, options, refs, allow
            )
        except workbench.ManifestError as exc:
            results.append({**base, "status": "blocked", "reason": str(exc)})
            continue
        try:
            target_abs = executors.resolve_path(entry["path"], root_path)
            counts: dict = {}
            _trace_run(
                lambda: harness.run_scenario(
                    str(scene_path), root=str(root_path), ref_check=ref_check
                ),
                target_abs,
                counts,
            )
            text = ""
            if target_abs.is_file():
                text = target_abs.read_text(encoding="utf-8", errors="replace")
            cov = _symbol_coverage(text, entry.get("symbol") or "", counts)
            if cov["percent"] is None:
                results.append({
                    **base, "status": "skipped",
                    "reason": f"目标文件中未找到目标函数 {entry.get('symbol')}",
                })
            else:
                results.append({**base, "status": "measured", **cov})
        except workbench.ManifestError as exc:
            results.append({**base, "status": "blocked", "reason": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其余统计
            results.append({
                **base, "status": "error",
                "reason": f"{type(exc).__name__}: {exc}",
            })
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    measured = [r for r in results if r.get("status") == "measured"]
    summary = {
        "entries": len(results),
        "measured": len(measured),
        "average_percent": (
            round(sum(r["percent"] for r in measured) / len(measured))
            if measured else None
        ),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "manifest": str(Path(manifest_path).resolve()),
        "root": str(root_path),
        "entries": results,
        "summary": summary,
    }
