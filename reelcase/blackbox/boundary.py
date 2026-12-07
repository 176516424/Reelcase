"""AST 边界输入变体生成器（离线零依赖，v0.23.0）。

借鉴 HypothesisWorks/hypothesis 的边界输入思维：
  - 解析目标函数的参数类型注解（int/float/str/bool/list/dict/Optional/Union）与默认值；
  - 确定性生成单参边界扰动组合（0 / -1 / "" / "中文🚀" / [] / {} / None / False）；
  - 基于已有基准 Case 构造 `extends` 变体草稿并在内存中实跑捕获真实返回值或异常；
  - 仅保留产生新返回值或新异常分支的有效变体，可选一键写入 `workbench.json`。
"""
from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_text

_BOUNDARY_VALUES: dict[str, list[Any]] = {
    "int": [0, -1],
    "float": [0.0, -1.5],
    "str": ["", "中文🚀"],
    "bool": [False, True],
    "list": [[]],
    "dict": [{}],
    "tuple": [[]],
    "set": [[]],
}


def _annotation_candidates(ann: ast.AST | None) -> list[Any]:
    """根据 AST 类型注解推导确定性边界候选值（JSON 原生安全）。"""
    if ann is None:
        return []
    if isinstance(ann, ast.Name):
        return list(_BOUNDARY_VALUES.get(ann.id, []))
    if isinstance(ann, ast.Constant) and ann.value is None:
        return [None]
    # PEP 604: T | None
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        vals: list[Any] = []
        for side in (ann.left, ann.right):
            for v in _annotation_candidates(side):
                if v not in vals:
                    vals.append(v)
        return vals
    # typing.Optional[T], typing.Union[...], list[T], dict[K, V]
    if isinstance(ann, ast.Subscript) and isinstance(ann.value, ast.Name):
        base = ann.value.id
        if base in ("Optional",):
            vals = [None]
            for v in _annotation_candidates(ann.slice):
                if v not in vals:
                    vals.append(v)
            return vals
        if base == "Union":
            elts = ann.slice.elts if isinstance(ann.slice, ast.Tuple) else [ann.slice]
            vals = []
            for e in elts:
                for v in _annotation_candidates(e):
                    if v not in vals:
                        vals.append(v)
            return vals
        if base in ("list", "List", "Sequence"):
            return [[]]
        if base in ("dict", "Dict", "Mapping"):
            return [{}]
    return []


def _extract_param_candidates(source_text: str, symbol: str) -> dict[str, list[Any]]:
    tree = ast.parse(source_text)
    fn_node = None
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == symbol:
            fn_node = stmt
            break
    if fn_node is None:
        for stmt in tree.body:
            if isinstance(stmt, ast.ClassDef):
                for item in stmt.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                        fn_node = item
                        break
            if fn_node is not None:
                break
    if fn_node is None:
        return {}

    result: dict[str, list[Any]] = {}
    all_args = list(fn_node.args.posonlyargs) + list(fn_node.args.args) + list(fn_node.args.kwonlyargs)
    for arg in all_args:
        if arg.arg in ("self", "cls"):
            continue
        cands = _annotation_candidates(arg.annotation)
        if cands:
            result[arg.arg] = cands
    return result


def _is_json_native(value: Any) -> bool:
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


def _slug_value(value: Any) -> str:
    if value is None:
        return "none"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value == "":
        return "empty_str"
    if value == []:
        return "empty_list"
    if value == {}:
        return "empty_dict"
    if isinstance(value, (int, float)):
        return f"neg_{abs(value)}" if value < 0 else str(value).replace(".", "_")
    return "unicode" if any(ord(c) > 127 for c in str(value)) else "val"


def generate_boundary_variants(
    manifest_path: str | Path | None = None,
    *,
    case_name: str,
    root: str | Path | None = None,
    apply_changes: bool = False,
) -> dict[str, Any]:
    """为指定基准 Case 自动推导、实跑验证并筛选边界 `extends` 变体。"""
    from . import harness, workbench

    with workbench._workspace_root(root):
        manifest_file = (
            workbench._resolve(manifest_path, workbench.ROOT)
            if manifest_path else workbench.DEFAULT_MANIFEST
        ).resolve()
        manifest = workbench.load_manifest(manifest_path)
        refs = workbench.effective_refs(manifest)
        allow = bool(manifest["options"].get("allow_sha256_mismatch", False))

        base_entry = None
        base_index = None
        existing_names: set[str] = set()
        for idx, entry in enumerate(manifest["entries"], start=1):
            name = entry.get("name") or f"entry_{idx}"
            existing_names.add(name)
            if name == case_name:
                base_entry = entry
                base_index = idx
        if base_entry is None:
            raise workbench.ManifestError(f"清单中未找到基准 Case: {case_name!r}")
        if base_entry.get("kind") not in ("ast_function", "import_call"):
            raise workbench.ManifestError("边界变体生成仅支持 ast_function / import_call 类型 Case")

        src_path = workbench._resolve(base_entry["path"], workbench.ROOT).resolve()
        param_cands = _extract_param_candidates(src_path.read_text(encoding="utf-8"), base_entry["symbol"])
        base_inputs = dict(base_entry.get("inputs") or {})

        # Capture base outcome signature to filter out redundant variants
        seen_signatures: set[str] = set()
        base_scene, base_ref, base_tmp = workbench._scene_for_entry(
            base_entry, base_index, manifest["options"], refs, allow
        )
        try:
            base_res = harness.run_scenario(
                str(base_scene),
                root=workbench.ROOT,
                ref_check=base_ref,
                write_report=False,
                snapshot_write_enabled=False,
            )
            base_sig = json.dumps({
                "exc": (base_res["report"].get("exception") or {}).get("type"),
                "ret": base_res["report"].get("return_value")
                if _is_json_native(base_res["report"].get("return_value")) else "<non-json>",
            }, sort_keys=True)
            seen_signatures.add(base_sig)
        finally:
            if base_tmp is not None:
                shutil.rmtree(base_tmp, ignore_errors=True)

        accepted: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        for param, values in param_cands.items():
            # Skip $dep object inputs
            if isinstance(base_inputs.get(param), dict) and "$dep" in base_inputs[param]:
                continue
            for val in values:
                if base_inputs.get(param) == val and type(base_inputs.get(param)) is type(val):
                    continue
                variant_name = f"{case_name}__{param}_{_slug_value(val)}"
                if variant_name in existing_names:
                    skipped.append({"name": variant_name, "reason": "already_exists"})
                    continue

                probe_entry = dict(base_entry)
                probe_entry["name"] = variant_name
                probe_entry["inputs"] = {**base_inputs, param: val}
                # Neutralize base expect for probing
                probe_entry["expect"] = {}

                scene_path, ref_check, tmp_dir = workbench._scene_for_entry(
                    probe_entry, base_index, manifest["options"], refs, allow
                )
                try:
                    res = harness.run_scenario(
                        str(scene_path),
                        root=workbench.ROOT,
                        ref_check=ref_check,
                        write_report=False,
                        snapshot_write_enabled=False,
                    )
                finally:
                    if tmp_dir is not None:
                        shutil.rmtree(tmp_dir, ignore_errors=True)

                report = res["report"]
                exc = report.get("exception")
                ret = report.get("return_value")
                if exc and exc.get("framework_error"):
                    skipped.append({"name": variant_name, "reason": "framework_error"})
                    continue

                base_expect = base_entry.get("expect") or {}
                if exc:
                    expect = {"raises": exc["type"]}
                    if "return" in base_expect:
                        expect["return"] = None
                    sig = json.dumps({"exc": exc["type"], "ret": None}, sort_keys=True)
                elif _is_json_native(ret):
                    expect = {"return": {"equals": ret}}
                    if "raises" in base_expect:
                        expect["raises"] = None
                    sig = json.dumps({"exc": None, "ret": ret}, sort_keys=True)
                else:
                    skipped.append({"name": variant_name, "reason": "non_json_return"})
                    continue

                if sig in seen_signatures:
                    skipped.append({"name": variant_name, "reason": "duplicate_behavior"})
                    continue

                seen_signatures.add(sig)
                existing_names.add(variant_name)
                accepted.append({
                    "name": variant_name,
                    "extends": case_name,
                    "inputs": {param: val},
                    "expect": expect,
                })

        applied = False
        if apply_changes and accepted:
            raw_doc = json.loads(manifest_file.read_text(encoding="utf-8"))
            raw_doc.setdefault("entries", []).extend(accepted)
            atomic_write_text(manifest_file, json.dumps(raw_doc, ensure_ascii=False, indent=2) + "\n")
            applied = True

        return {
            "base_case": case_name,
            "variants": accepted,
            "skipped": skipped,
            "applied": applied,
        }
