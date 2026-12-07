"""工作台薄 CLI：声明式清单 + 引用登记 + 一键跑。

零第三方依赖，标准库实现。清单（workbench.json）才是源，CLI 只做四件事：
    python workbench.py init [清单]                 从模板生成清单
    python workbench.py validate [清单] [--root DIR] 只校验，不跑目标代码
    python workbench.py register-ref <path>         登记引用（计算 SHA256，不复制源码）
    python workbench.py run [清单] [--root DIR] [--format text|json|junit]
                            [--output 报告] [--no-snapshot-write]
                                                    按清单顺序跑真实目标代码

引用规则：框架内相对路径直接可用；绝对路径必须已登记（refs.json）且指纹一致，
否则默认拒绝；显式允许覆盖时继续，并在报告 ref_check 字段标记指纹失配。
"""
from __future__ import annotations

from . import paths
from .atomic_io import atomic_write_text

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

from . import scene_loader
ROOT = paths.ROOT
REFS_FILE = ROOT / "refs.json"
TEMPLATE = ROOT / "templates" / "workbench_template.json"
DEFAULT_MANIFEST = ROOT / "workbench.json"

SCHEMA_VERSION = "workbench-v1"
ALLOWED_TOP = {"schema_version", "name", "refs", "entries", "options", "presets"}
ALLOWED_ENTRY = {
    "name", "scenario", "path", "kind", "symbol", "argv", "cwd", "inputs",
    "input_order", "env", "deps", "expect", "network", "include_refs", "timeout",
    "scrubbers", "source_sha256", "stub_imports", "extends", "preset", "matrix",
}
ALLOWED_PRESET_KEYS = {
    "deps", "env", "scrubbers", "stub_imports", "timeout",
    "include_refs", "cwd", "kind", "path", "network",
}
ALLOWED_MATRIX_KEYS = {
    "id", "inputs", "expect", "deps", "env", "scrubbers", "timeout", "preset", "argv",
}
ALLOWED_OPTIONS = {"timeout", "allow_sha256_mismatch", "scrubbers"}
TARGET_KINDS = {"ast_function", "import_call", "subprocess"}


class ManifestError(ValueError):
    """工作台清单或引用登记不合法。"""


@contextmanager
def _workspace_root(root=None):
    """临时将 CLI 路径锚定到用户工作区，退出时恢复模块状态。"""
    global ROOT, REFS_FILE, TEMPLATE, DEFAULT_MANIFEST
    if root is None:
        yield ROOT
        return

    new_root = Path(root).expanduser().resolve()
    if not new_root.is_dir():
        raise ManifestError(f"工作区根目录不存在或不是目录: {new_root}")

    old_root = ROOT
    old_refs_file = REFS_FILE
    old_template = TEMPLATE
    old_manifest = DEFAULT_MANIFEST
    old_paths_root = paths.ROOT
    try:
        ROOT = new_root
        REFS_FILE = new_root / "refs.json"
        TEMPLATE = new_root / "templates" / "workbench_template.json"
        DEFAULT_MANIFEST = new_root / "workbench.json"
        paths.set_root(new_root)
        yield new_root
    finally:
        ROOT = old_root
        REFS_FILE = old_refs_file
        TEMPLATE = old_template
        DEFAULT_MANIFEST = old_manifest
        paths.set_root(old_paths_root)


def _validate_scrubbers(value, label, errors):
    """清单里的 scrubbers 与场景同构：预设名或 {pattern, replacement}。"""
    if not isinstance(value, list):
        errors.append(f"{label}(数组)")
        return
    for index, item in enumerate(value):
        if isinstance(item, str):
            if item not in scene_loader.PRESET_SCRUBBERS:
                available = ", ".join(sorted(scene_loader.PRESET_SCRUBBERS))
                errors.append(f"{label}[{index}](未知预设: {item}，可用: {available})")
        elif isinstance(item, dict):
            if not isinstance(item.get("pattern"), str) or not item["pattern"].strip():
                errors.append(f"{label}[{index}].pattern(必填正则字符串)")
            if "replacement" in item and not isinstance(item["replacement"], str):
                errors.append(f"{label}[{index}].replacement(字符串)")
        else:
            errors.append(f"{label}[{index}](预设名或 {{pattern, replacement}})")


def _deep_merge(base, override):
    """递归深合并：dict 逐键合并（override 胜），其余类型整体替换。

    v0.9 extends 变体语义：显式写空对象 `{}` 表示清空该字段（inputs/expect/
    deps 等），不再继承基条目的同名字典。
    """
    if isinstance(base, dict) and isinstance(override, dict):
        if not override:
            return {}
        merged = dict(base)
        for key, value in override.items():
            merged[key] = _deep_merge(base[key], value) if key in base else value
        return merged
    return override


def resolve_extends(entries):
    """解析 extends 继承链（v0.9.0 场景继承）。

    变体条目只写差异（inputs/expect/deps.*.args 等），其余字段从基条目继承：
    dict 递归深合并（变体键胜出），其余类型整体替换；name 不被继承。
    继承链允许变体的变体；缺失基条目或循环引用抛 ManifestError。
    返回与输入等长的有效条目列表。
    """
    by_name = {}
    for item in entries:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("name"):
            by_name[item["name"]] = item

    resolved = []
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("extends"), str) or not item.get("extends"):
            resolved.append(item)
            continue
        chain = []
        current = item
        seen = set()
        while isinstance(current, dict) and isinstance(current.get("extends"), str) and current.get("extends"):
            target = current["extends"]
            if target in seen or target == item.get("name"):
                raise ManifestError(f"extends 循环引用: {item.get('name')} -> {target}")
            base = by_name.get(target)
            if base is None:
                raise ManifestError(f"extends 目标不存在: {item.get('name')} -> {target}")
            seen.add(target)
            chain.append(base)
            current = base
        effective = {}
        for base in reversed(chain):
            effective = _deep_merge(effective, {k: v for k, v in base.items() if k not in ("name", "extends")})
        effective = _deep_merge(effective, {k: v for k, v in item.items() if k != "extends"})
        # 允许变体通过 expect.return = null 显式清除继承的返回值断言（如异常变体）
        if isinstance(effective.get("expect"), dict) and effective["expect"].get("return") is None and "return" in effective["expect"]:
            effective["expect"] = {k: v for k, v in effective["expect"].items() if k != "return"}
        # 保留继承标记（幂等：重复解析结果一致），供状态树标注变体身份。
        effective["extends"] = item.get("extends")
        resolved.append(effective)
    return resolved


def resolve_presets_and_matrix(entries, presets=None):
    """解析顶层 presets 继承、extends 链及条目级 matrix 参数化矩阵（v0.25.0）。"""
    preset_map = presets if isinstance(presets, dict) else {}

    def _apply_preset(item, label):
        if not isinstance(item, dict):
            return item
        pname = item.get("preset")
        if not pname:
            return item
        if pname not in preset_map:
            raise ManifestError(f"{label}.preset 引用的预设不存在: {pname}")
        return _deep_merge(dict(preset_map[pname]), {k: v for k, v in item.items() if k != "preset"})

    with_presets = [
        _apply_preset(item, f"entries[{idx}]")
        for idx, item in enumerate(entries)
    ]
    extended = resolve_extends(with_presets)

    expanded = []
    for idx, item in enumerate(extended):
        if not isinstance(item, dict) or "matrix" not in item or item.get("matrix") is None:
            expanded.append(item)
            continue
        rows = item.get("matrix")
        if not isinstance(rows, list) or not rows:
            raise ManifestError(f"entries[{idx}].matrix 必须是非空数组")
        base_name = item.get("name") or item.get("scenario") or item.get("path") or f"entry_{idx}"
        base_body = {k: v for k, v in item.items() if k != "matrix"}
        for r_idx, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ManifestError(f"entries[{idx}].matrix[{r_idx}] 必须是 object")
            extra_keys = sorted(set(row) - ALLOWED_MATRIX_KEYS)
            if extra_keys:
                raise ManifestError(
                    f"entries[{idx}].matrix[{r_idx}] 未知字段: " + ", ".join(extra_keys)
                )
            row_id = row.get("id")
            if row_id is not None and (not isinstance(row_id, str) or not row_id.strip()):
                raise ManifestError(f"entries[{idx}].matrix[{r_idx}].id 必须是非空字符串")
            suffix = row_id.strip() if isinstance(row_id, str) else str(r_idx)
            child = dict(base_body)
            if row.get("preset"):
                child = _apply_preset({**child, "preset": row["preset"]}, f"entries[{idx}].matrix[{r_idx}]")
            override = {k: v for k, v in row.items() if k not in ("id", "preset")}
            child = _deep_merge(child, override)
            if isinstance(child.get("expect"), dict) and child["expect"].get("return") is None and "return" in child["expect"]:
                child["expect"] = {k: v for k, v in child["expect"].items() if k != "return"}
            child["name"] = f"{base_name}[{suffix}]"
            expanded.append(child)
    return expanded


def _validate_entry(entry, where, errors):
    """单条有效条目的完整校验（变体在 extends 解析后同样走这里）。"""
    extra = sorted(set(entry) - ALLOWED_ENTRY)
    if extra:
        errors.append(f"{where} 未知字段: " + ", ".join(extra))
    has_scenario = "scenario" in entry
    has_path = "path" in entry
    if has_scenario == has_path:
        errors.append(f"{where}(必须二选一: scenario 或 path)")
    if has_scenario and (not isinstance(entry["scenario"], str) or not entry["scenario"].strip()):
        errors.append(f"{where}.scenario(非空字符串)")
    if has_path:
        if not isinstance(entry["path"], str) or not entry["path"].strip():
            errors.append(f"{where}.path(非空字符串)")
        kind = entry.get("kind")
        if kind not in TARGET_KINDS:
            errors.append(f"{where}.kind(必须是 ast_function/import_call/subprocess)")
        if kind in ("ast_function", "import_call"):
            symbol = entry.get("symbol")
            if not isinstance(symbol, str) or not symbol.strip():
                errors.append(f"{where}.symbol(进程内后端必填)")
    for key in ("name", "symbol", "cwd"):
        if key in entry and entry[key] is not None and not isinstance(entry[key], str):
            errors.append(f"{where}.{key}(字符串)")
    for key in ("inputs", "env", "deps", "expect"):
        if key in entry and entry[key] is not None and not isinstance(entry[key], dict):
            errors.append(f"{where}.{key}(object)")
    if "include_refs" in entry and not isinstance(entry["include_refs"], bool):
        errors.append(f"{where}.include_refs(布尔)")
    if "source_sha256" in entry and entry["source_sha256"] is not None and (
        not isinstance(entry["source_sha256"], str) or not entry["source_sha256"].strip()
    ):
        errors.append(f"{where}.source_sha256(字符串，Case 创建时的源码 SHA256 基线)")
    if "stub_imports" in entry and entry["stub_imports"] is not None and (
        not isinstance(entry["stub_imports"], list)
        or any(not isinstance(x, str) for x in entry["stub_imports"])
    ):
        errors.append(f"{where}.stub_imports(字符串数组，录制时预装的桩模块名单)")
    if "scrubbers" in entry:
        _validate_scrubbers(entry["scrubbers"], f"{where}.scrubbers", errors)
    if "timeout" in entry and (
        isinstance(entry["timeout"], bool)
        or not isinstance(entry["timeout"], (int, float))
        or entry["timeout"] <= 0
    ):
        errors.append(f"{where}.timeout(正数)")


def _resolve(path, base=None):
    """清单/模板路径相对框架根目录解析（可显式指定本次运行根）。"""
    candidate = Path(path)
    return candidate if candidate.is_absolute() else (base or ROOT) / candidate


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------- refs.json
def load_refs(path=None):
    """读取引用登记；文件不存在时返回空登记（不是错误）。"""
    target = Path(path) if path else REFS_FILE
    if not target.is_file():
        return {"schema_version": "refs-v1", "refs": []}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ManifestError(f"refs 文件 JSON 解析失败 {target}: {exc}") from exc
    refs = raw.get("refs") if isinstance(raw, dict) else None
    if not isinstance(refs, list):
        raise ManifestError("refs.refs 必须是数组")
    return {"schema_version": raw.get("schema_version", "refs-v1"), "refs": refs}


def save_refs(data, path=None):
    target = Path(path) if path else REFS_FILE
    atomic_write_text(
        target, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )


def _norm_abs(path):
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = ROOT / candidate
    return candidate.resolve()


def find_ref(path, refs):
    """按绝对路径查登记记录。"""
    wanted = str(_norm_abs(path))
    for ref in refs or []:
        if isinstance(ref, dict) and str(_norm_abs(ref.get("path", ""))) == wanted:
            return ref
    return None


def register_ref(path, refs_path=None):
    """计算当前 SHA256 并写入/更新登记；不复制、不修改目标文件。"""
    target = _norm_abs(path)
    if not target.is_file():
        raise ManifestError(f"引用文件不存在: {target}")
    digest = _sha256(target)
    data = load_refs(refs_path)
    remaining = [
        ref for ref in data["refs"]
        if not (isinstance(ref, dict) and str(_norm_abs(ref.get("path", ""))) == str(target))
    ]
    record = {
        "id": f"{target.stem}-{digest[:8]}",
        "path": str(target),
        "sha256": digest,
    }
    remaining.append(record)
    data["refs"] = remaining
    save_refs(data, refs_path)
    return record


def _check_target_ref(raw_path, refs, allow_override, root=None):
    """校对目标源码引用，返回 ref_check 字典（无需登记时返回 None）。

    绝对路径与 `../../` 逃出根的相对路径统一按框架外引用处理：必须已登记
    （refs.json）且指纹一致，否则拒绝；显式允许覆盖才放行指纹失配。
    根内相对路径不需要登记。
    """
    base_root = (root or ROOT).resolve()
    candidate = Path(raw_path)
    absolute = candidate.resolve() if candidate.is_absolute() else (base_root / candidate).resolve()
    try:
        absolute.relative_to(base_root)
        return None  # 框架内路径（含相对路径）与绝对路径同等对待
    except ValueError:
        pass

    ref = find_ref(raw_path, refs)
    if ref is None:
        raise ManifestError(
            f"未登记的框架外路径: {raw_path} -> {absolute}；"
            "请先执行 python workbench.py register-ref <绝对路径>"
        )
    registered = ref.get("sha256")
    current = _sha256(absolute) if absolute.is_file() else None
    record = {
        "id": ref.get("id"),
        "path": ref.get("path"),
        "registered_sha256": registered,
        "current_sha256": current,
        "mismatch": registered != current,
        "override": False,
    }
    if record["mismatch"] and not allow_override:
        raise ManifestError(
            f"引用指纹失配: id={record['id']} path={record['path']} "
            f"登记 sha256={registered} 当前 sha256={current}；"
            "默认拒绝运行，确认源码变更后可加 --allow-sha256-mismatch 覆盖"
        )
    if record["mismatch"]:
        record["override"] = True
    return record


# ------------------------------------------------------------ workbench.json
def validate_manifest(data):
    """严格校验清单：未知字段 reject；返回归一化后的新对象。"""
    if not isinstance(data, dict):
        raise ManifestError("工作台清单根节点必须是 JSON object")
    data = scene_loader.strip_comments(data)
    errors = []

    unknown = sorted(set(data) - ALLOWED_TOP)
    if unknown:
        errors.append("未知字段: " + ", ".join(unknown))
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version(必须是 {SCHEMA_VERSION})")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("name(必填非空字符串)")

    refs = data.get("refs")
    if isinstance(refs, str):
        if not refs.strip():
            errors.append("refs(路径字符串不能为空)")
    elif isinstance(refs, list):
        for index, ref in enumerate(refs):
            if not isinstance(ref, dict) or not {"id", "path", "sha256"} <= set(ref):
                errors.append(f"refs[{index}](至少含 id/path/sha256 的 object)")
    else:
        errors.append("refs(引用数组或指向 refs.json 的路径字符串)")

    presets = data.get("presets")
    if presets is not None:
        if not isinstance(presets, dict):
            errors.append("presets(object，映射预设名到共享字段)")
        else:
            for pname, pval in presets.items():
                if not isinstance(pname, str) or not pname.strip():
                    errors.append("presets 键必须是非空字符串")
                    continue
                if not isinstance(pval, dict):
                    errors.append(f"presets.{pname}(object)")
                    continue
                extra_p = sorted(set(pval) - ALLOWED_PRESET_KEYS)
                if extra_p:
                    errors.append(f"presets.{pname} 未知字段: " + ", ".join(extra_p))
                if "scrubbers" in pval:
                    _validate_scrubbers(pval["scrubbers"], f"presets.{pname}.scrubbers", errors)

    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        errors.append("entries(必填非空数组)")
    else:
        needs_resolve = False
        for index, entry in enumerate(entries):
            where = f"entries[{index}]"
            if not isinstance(entry, dict):
                errors.append(f"{where}(object)")
                continue
            if "preset" in entry and (not isinstance(entry["preset"], str) or not entry["preset"].strip()):
                errors.append(f"{where}.preset(非空字符串)")
            if "extends" in entry:
                if not isinstance(entry["extends"], str) or not entry["extends"].strip():
                    errors.append(f"{where}.extends(非空字符串，指向基条目 name)")
                if not isinstance(entry.get("name"), str) or not entry.get("name", "").strip():
                    errors.append(f"{where}.name(extends 变体必须提供 name)")
                extra = sorted(set(entry) - ALLOWED_ENTRY)
                if extra:
                    errors.append(f"{where} 未知字段: " + ", ".join(extra))
                needs_resolve = True
                continue
            if "preset" in entry or "matrix" in entry:
                extra = sorted(set(entry) - ALLOWED_ENTRY)
                if extra:
                    errors.append(f"{where} 未知字段: " + ", ".join(extra))
                needs_resolve = True
                continue
            _validate_entry(entry, where, errors)
        if needs_resolve and not errors:
            try:
                entries = resolve_presets_and_matrix(entries, presets=presets)
                for index, resolved_entry in enumerate(entries):
                    _validate_entry(resolved_entry, f"entries[{index}]", errors)
            except ManifestError as exc:
                errors.append(str(exc))
    options = data.get("options", {})
    if not isinstance(options, dict):
        errors.append("options(object)")
    else:
        extra = sorted(set(options) - ALLOWED_OPTIONS)
        if extra:
            errors.append("options 未知字段: " + ", ".join(extra))
        timeout = options.get("timeout")
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout <= 0
        ):
            errors.append("options.timeout(正数)")
        allow = options.get("allow_sha256_mismatch", False)
        if not isinstance(allow, bool):
            errors.append("options.allow_sha256_mismatch(布尔)")
        if "scrubbers" in options:
            _validate_scrubbers(options["scrubbers"], "options.scrubbers", errors)

    if errors:
        raise ManifestError("工作台清单校验失败: " + "; ".join(errors))
    out = {
        "schema_version": SCHEMA_VERSION,
        "name": name,
        "refs": refs,
        "entries": [dict(entry) for entry in entries],
        "options": dict(options),
    }
    if presets is not None:
        out["presets"] = dict(presets)
    return out


def resolve_default_manifest(root=None):
    base = Path(root).resolve() if root else ROOT
    root_manifest = base / "workbench.json"
    if root_manifest.is_file():
        return root_manifest
    hidden_manifest = base / ".reelcase" / "workbench.json"
    if hidden_manifest.is_file():
        return hidden_manifest
    return root_manifest


def load_manifest(path=None):
    target = _resolve(path) if path else resolve_default_manifest()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ManifestError(f"清单文件不存在: {target}") from exc
    except ValueError as exc:
        raise ManifestError(f"清单 JSON 解析失败 {target}: {exc}") from exc
    return validate_manifest(raw)


def effective_refs(manifest):
    """清单 refs 既可是内联数组，也可是指向 refs.json 的路径字符串。"""
    refs = manifest.get("refs")
    if isinstance(refs, str):
        target = _resolve(refs)
        if not target.is_file():
            raise ManifestError(f"refs 文件不存在: {target}")
        return load_refs(target)["refs"]
    return refs or []


# ------------------------------------------------------------------- commands
def cmd_init(path=None):
    target = _resolve(path) if path else DEFAULT_MANIFEST
    if target.exists():
        raise ManifestError(f"清单已存在，不覆盖: {target}")
    if not TEMPLATE.is_file():
        raise ManifestError(f"模板不存在: {TEMPLATE}")
    shutil.copyfile(TEMPLATE, target)
    print(f"已生成工作台清单: {target}")
    return 0


def cmd_validate(path=None, root=None):
    with _workspace_root(root):
        manifest = load_manifest(path)
        refs = effective_refs(manifest)
        print(
            f"清单校验通过: {manifest['name']} "
            f"({len(manifest['entries'])} 个入口, {len(refs)} 条引用登记)"
        )
        return 0


def cmd_register_ref(path):
    record = register_ref(path)
    print(
        f"已登记引用: id={record['id']} path={record['path']} sha256={record['sha256']}"
    )
    return 0


def _config_for_root(root):
    """读取给定根的 framework_config.json（缺失时走 paths 回退）。"""
    with paths.config_path_for(root).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _scene_for_entry(entry, index, options, refs, allow_override, root=None):
    """把清单入口变成临时场景文件；返回 (路径, ref_check, 临时目录)。

    root 显式指定时用于场景路径解析、引用越界判定与场景校验，避免依赖
    workbench 模块级 ROOT（pytest 插件多清单收集时需要每个 Case 自带快照）。
    """
    base_root = (root or ROOT).resolve()
    ref_check = None
    if "scenario" in entry:
        scenario_path = _resolve(entry["scenario"], base_root)
        if not scenario_path.is_file():
            raise ManifestError(f"场景文件不存在: {scenario_path}")
        try:
            scene = json.loads(scenario_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ManifestError(f"场景 JSON 解析失败 {scenario_path}: {exc}") from exc
        if not isinstance(scene, dict):
            raise ManifestError(f"场景根节点必须是 object: {scenario_path}")
        # 入口/options 级 scrubbers 对 scenario 入口同样生效（v0.13 契约）。
        scrubbers = entry.get("scrubbers") or options.get("scrubbers")
        if scrubbers:
            scene["scrubbers"] = list(scrubbers)
        target_path = (scene.get("target") or {}).get("path")
        if isinstance(target_path, str):
            ref_check = _check_target_ref(target_path, refs, allow_override, root=base_root)
    else:
        target = {
            "path": entry["path"],
            "kind": entry["kind"],
            "argv": list(entry.get("argv") or []),
            "cwd": entry.get("cwd"),
        }
        if entry.get("symbol") is not None:
            target["symbol"] = entry["symbol"]
        if "include_refs" in entry:
            target["include_refs"] = entry["include_refs"]
        if entry.get("stub_imports"):
            target["stub_imports"] = list(entry["stub_imports"])
        scene = {
            "schema_version": "v1",
            "name": entry.get("name") or f"wb_{index}",
            "description": "工作台清单入口（path + kind + symbol）",
            "target": target,
            "inputs": dict(entry.get("inputs") or {}),
            "input_order": list(entry.get("input_order") or []),
            "env": dict(entry.get("env") or {}),
            "deps": dict(entry.get("deps") or {}),
            "expect": dict(entry.get("expect") or {}),
        }
        if "network" in entry:
            scene["network"] = entry["network"]
        scrubbers = entry.get("scrubbers") or options.get("scrubbers")
        if scrubbers:
            scene["scrubbers"] = list(scrubbers)
        ref_check = _check_target_ref(entry["path"], refs, allow_override, root=base_root)

    # options.timeout 作为缺省超时，入口可覆盖；只在场景未自带 timeout 时写入。
    timeout = options.get("timeout")
    if timeout is not None and (scene.get("target") or {}).get("timeout") is None:
        scene.setdefault("target", {})["timeout"] = timeout
    if entry.get("name"):
        scene["name"] = entry["name"]

    # 生成的临时场景必须先过 schema 校验，脏字段不能绕过清单层在 harness 才报错。
    try:
        scene = scene_loader.validate(
            scene_loader.strip_comments(scene),
            config=_config_for_root(base_root), root=base_root,
        )
    except scene_loader.SchemaError as exc:
        raise ManifestError(f"生成的场景校验失败: {exc}") from exc

    tmp_dir = Path(tempfile.mkdtemp(prefix="blackbox_wb_"))
    scene_path = tmp_dir / "scene.json"
    scene_path.write_text(json.dumps(scene, ensure_ascii=False), encoding="utf-8")
    return scene_path, ref_check, tmp_dir


def _print_result(name, result):
    status = "PASS" if result["passed"] else "FAIL"
    print(f"[{status}] {name}  run_dir={result['run_dir']}")
    for check in result["checks"]:
        flag = "PASS" if check["passed"] else "FAIL"
        print(f"    [{flag}] {check['name']}: {check['detail']}")
    ref_check = (result["report"] or {}).get("ref_check")
    if ref_check:
        print(
            f"    ref_check: id={ref_check.get('id')} mismatch={ref_check.get('mismatch')} "
            f"override={ref_check.get('override')}"
        )


RUN_REPORT_SCHEMA = "workbench-run-v1"


def _run_record(name, result=None, error=None, duration_seconds=0.0):
    """将单入口执行结果归一化为稳定、JSON 可序列化的契约。"""
    result = result or {}
    report = result.get("report")
    report = report if isinstance(report, dict) else {}
    checks = []
    for check in result.get("checks") or []:
        checks.append({
            "name": str(check.get("name", "check")),
            "passed": bool(check.get("passed", False)),
            "detail": str(check.get("detail", "")),
        })
    passed = bool(result.get("passed", False)) and error is None
    normalized_error = None
    if error is not None:
        normalized_error = {
            "type": type(error).__name__,
            "message": str(error),
        }
    run_dir = result.get("run_dir")
    return {
        "name": str(name),
        "status": "passed" if passed else "failed",
        "passed": passed,
        "duration_seconds": round(float(duration_seconds), 3),
        "run_dir": str(run_dir) if run_dir is not None else None,
        "checks": checks,
        "ref_check": report.get("ref_check"),
        "exception": str(report["exception"]) if report.get("exception") is not None else None,
        "error": normalized_error,
    }


def _run_report(manifest, records, snapshot_writes_enabled=True):
    total = len(records)
    passed = sum(1 for record in records if record["passed"])
    return {
        "schema_version": RUN_REPORT_SCHEMA,
        "manifest": manifest["name"],
        "snapshot_writes_enabled": bool(snapshot_writes_enabled),
        "summary": {
            "total": total,
            "passed": passed,
            "failed": total - passed,
        },
        "duration_seconds": round(
            sum(record["duration_seconds"] for record in records), 3
        ),
        "results": records,
    }


def _xml_safe(value):
    """替换 XML 1.0 不允许的码点，避免异常文本破坏整个 JUnit 文件。"""
    def valid(codepoint):
        return (
            codepoint in (0x9, 0xA, 0xD)
            or 0x20 <= codepoint <= 0xD7FF
            or 0xE000 <= codepoint <= 0xFFFD
            or 0x10000 <= codepoint <= 0x10FFFF
        )

    return "".join(char if valid(ord(char)) else "\uFFFD" for char in str(value))


def _junit_report(payload):
    records = payload["results"]
    failures = sum(1 for record in records if not record["passed"] and record["error"] is None)
    errors = sum(1 for record in records if record["error"] is not None)
    suite = ET.Element("testsuite", {
        "name": _xml_safe(payload["manifest"]),
        "tests": str(len(records)),
        "failures": str(failures),
        "errors": str(errors),
        "skipped": "0",
        "time": f"{payload['duration_seconds']:.3f}",
    })
    for record in records:
        case = ET.SubElement(suite, "testcase", {
            "classname": _xml_safe(payload["manifest"]),
            "name": _xml_safe(record["name"]),
            "time": f"{record['duration_seconds']:.3f}",
        })
        if record["passed"]:
            continue
        details = []
        if record["error"] is not None:
            details.append(_xml_safe(
                f"{record['error']['type']}: {record['error']['message']}"
            ))
        if record["exception"]:
            details.append(_xml_safe(f"exception: {record['exception']}"))
        details.extend(
            _xml_safe(f"{check['name']}: {check['detail']}")
            for check in record["checks"] if not check["passed"]
        )
        message = details[0] if details else "replay failed"
        tag = "error" if record["error"] is not None else "failure"
        element = ET.SubElement(case, tag, {"message": message})
        element.text = "\n".join(details) or message
    # ASCII output keeps stdout portable on Windows consoles; XML character
    # references preserve non-ASCII case names for parsers.
    body = ET.tostring(suite, encoding="us-ascii").decode("ascii")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"


def _serialize_run_report(payload, report_format):
    if report_format == "json":
        return json.dumps(payload, ensure_ascii=True, indent=2) + "\n"
    if report_format == "junit":
        return _junit_report(payload)
    raise ManifestError(f"不支持的报告格式: {report_format}")


def _entry_source_sha(entry):
    if isinstance(entry.get("source_sha256"), str) and entry["source_sha256"]:
        return entry["source_sha256"]
    raw = entry.get("path")
    if isinstance(raw, str) and raw.strip():
        try:
            target = _resolve(raw, ROOT)
            if target.is_file():
                return _sha256(target)
        except OSError:
            return None
    return None


def cmd_run(
    path=None,
    allow_override=False,
    report_format="text",
    output=None,
    root=None,
    no_snapshot_write=False,
    repeat=1,
    no_history=False,
    classify=False,
    changed_since=None,
    pr_summary=None,
):
    from . import harness

    if report_format not in {"text", "json", "junit"}:
        raise ManifestError(f"不支持的报告格式: {report_format}")
    if output and report_format == "text":
        raise ManifestError("--output 仅适用于 --format json 或 --format junit")

    with _workspace_root(root):
        manifest = load_manifest(path)
        if output:
            report_target = _resolve(output, ROOT).resolve()
            manifest_target = (
                _resolve(path, ROOT) if path else DEFAULT_MANIFEST
            ).resolve()
            if report_target == manifest_target:
                raise ManifestError("报告输出文件不能覆盖工作台清单")

        diff_info = None
        if changed_since:
            from .diff_targets import select_affected_entries
            diff_info = select_affected_entries(manifest, ROOT, base=changed_since)
            affected_set = set(diff_info["affected_names"])
            filtered = []
            for idx, entry in enumerate(manifest["entries"], start=1):
                cname = entry.get("name") or entry.get("scenario") or entry.get("path") or f"entry_{idx}"
                if cname in affected_set:
                    filtered.append(entry)
            manifest = {**manifest, "entries": filtered}
            if not filtered and report_format == "text":
                print(f"[增量回放] 相对 {changed_since} 无受影响的已有 Case（跳过回放）。")

        rounds = max(1, int(repeat or 1))
        refs = effective_refs(manifest)
        default_override = bool(manifest["options"].get("allow_sha256_mismatch", False))
        allow = default_override or allow_override
        manifest_target = (_resolve(path, ROOT) if path else DEFAULT_MANIFEST).resolve()
        source_sha_by_name = {}
        for index, entry in enumerate(manifest["entries"], start=1):
            cname = entry.get("name") or entry.get("scenario") or entry.get("path") or f"entry_{index}"
            source_sha_by_name[cname] = _entry_source_sha(entry)

        per_case_outcomes: dict[str, list[bool]] = {}
        records = []
        attribution = None

        for round_idx in range(1, rounds + 1):
            if rounds > 1 and report_format == "text":
                print(f"--- 第 {round_idx}/{rounds} 轮回放 ---")
            round_records = []
            for index, entry in enumerate(manifest["entries"], start=1):
                name = entry.get("name") or entry.get("scenario") or entry.get("path") or f"entry_{index}"
                tmp_dir = None
                started = time.perf_counter()
                result = None
                error = None
                try:
                    scene_path, ref_check, tmp_dir = _scene_for_entry(
                        entry, index, manifest["options"], refs, allow
                    )
                    result = harness.run_scenario(
                        str(scene_path),
                        root=ROOT,
                        ref_check=ref_check,
                        snapshot_write_enabled=not no_snapshot_write,
                    )
                    if report_format == "text":
                        _print_result(name, result)
                except Exception as exc:  # noqa: BLE001 - isolate failures to this entry
                    error = exc
                    if report_format == "text":
                        if isinstance(exc, ManifestError):
                            print(f"[FAIL] {name}: {exc}")
                        else:
                            print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")
                finally:
                    if tmp_dir is not None:
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                rec = _run_record(
                    name,
                    result=result,
                    error=error,
                    duration_seconds=time.perf_counter() - started,
                )
                round_records.append(rec)
                per_case_outcomes.setdefault(name, []).append(bool(rec["passed"]))

            records = round_records
            if classify:
                from .classify import classify_records
                attribution = classify_records(round_records)

            if not no_history and not no_snapshot_write:
                try:
                    import sqlite3
                    from .history import default_db_path, record_run
                    record_run(
                        default_db_path(ROOT),
                        str(manifest_target),
                        round_records,
                        source_sha_by_name=source_sha_by_name,
                        overall_category=(attribution["dominant_category"] if attribution else None),
                    )
                except (OSError, sqlite3.Error):
                    pass

        payload = _run_report(
            manifest, records, snapshot_writes_enabled=not no_snapshot_write
        )
        if rounds > 1:
            flaky_names = sorted(
                n for n, seq in per_case_outcomes.items() if any(seq) and not all(seq)
            )
            stable_pass = sorted(n for n, seq in per_case_outcomes.items() if all(seq))
            stable_fail = sorted(n for n, seq in per_case_outcomes.items() if not any(seq))
            payload["repeat_summary"] = {
                "rounds": rounds,
                "flaky_cases": flaky_names,
                "stable_pass": stable_pass,
                "stable_fail": stable_fail,
            }
        if attribution is not None:
            payload["attribution"] = attribution

        if report_format == "text":
            print(f"汇总: {payload['summary']['passed']}/{payload['summary']['total']} 通过")
            if rounds > 1:
                flaky_names = payload["repeat_summary"]["flaky_cases"]
                print(
                    f"重复回放 ({rounds} 轮): "
                    f"稳定通过={len(payload['repeat_summary']['stable_pass'])} "
                    f"稳定失败={len(payload['repeat_summary']['stable_fail'])} "
                    f"Flaky={len(flaky_names)}"
                    + (f" ({', '.join(flaky_names)})" if flaky_names else "")
                )
            if attribution is not None:
                print(
                    f"归因: overall={attribution['overall']} "
                    f"dominant={attribution['dominant_category']} "
                    f"exit_code={attribution['exit_code']}"
                )
        else:
            serialized = _serialize_run_report(payload, report_format)
            if output:
                target = _resolve(output, ROOT)
                try:
                    atomic_write_text(target, serialized)
                except OSError as exc:
                    print(f"ERROR: 报告写入失败 {target}: {exc}", file=sys.stderr)
                    return 1
                print(f"报告已写入: {target}", file=sys.stderr)
            else:
                print(serialized, end="")

        if pr_summary:
            from .diff_targets import format_pr_summary_markdown
            pr_target = _resolve(pr_summary, ROOT)
            atomic_write_text(pr_target, format_pr_summary_markdown(payload, diff_info=diff_info))
            if report_format == "text":
                print(f"PR 摘要已写入: {pr_target}")

        if attribution is not None:
            return int(attribution["exit_code"])
        if rounds > 1 and payload["repeat_summary"]["flaky_cases"]:
            return 1
        return 0 if payload["summary"]["failed"] == 0 else 1


# ------------------------------------------------------------- refs-status
REFS_STATUS_SCHEMA = "refs-status-v1"


def _refs_status_sha(path):
    """返回文件当前 SHA256；文件不存在或不可读时返回 None。"""
    try:
        return _sha256(path)
    except OSError:
        return None


def _refs_status_target(entry):
    """返回入口目标绝对路径与是否场景入口。

    scenario 入口读取场景 JSON 的 target.path；无法读取时 target 为 None。
    """
    if "scenario" in entry:
        scenario_path = _resolve(entry["scenario"])
        if not scenario_path.is_file():
            return None, True
        try:
            scene = json.loads(scenario_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, True
        target = scene.get("target") if isinstance(scene, dict) else None
        raw = target.get("path") if isinstance(target, dict) else None
        return (raw if isinstance(raw, str) and raw.strip() else None), True
    raw = entry.get("path")
    return (raw if isinstance(raw, str) and raw.strip() else None), False


def _refs_status_classify(raw_path):
    """分类路径：返回 (path_type, 绝对路径, 是否框架内)。"""
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        return "in-framework", _resolve(raw_path).resolve(), True
    absolute = candidate.resolve()
    try:
        absolute.relative_to(ROOT)
        return "in-framework", absolute, True
    except ValueError:
        return None, absolute, False


def _refs_status_runnable(raw_path, refs):
    """按与 run 一致的规则判定入口可运行性，返回 (path_type, runnable, reason)。"""
    if raw_path is None:
        return "scenario", False, "文件缺失"
    path_type, absolute, in_framework = _refs_status_classify(raw_path)
    if in_framework:
        return (path_type or "in-framework"), absolute.is_file(), (
            None if absolute.is_file() else "文件缺失"
        )
    ref = find_ref(raw_path, refs)
    if ref is None:
        return "absolute-unregistered", False, "未登记"
    if not absolute.is_file():
        return "absolute-registered", False, "文件缺失"
    current = _refs_status_sha(absolute)
    if current != ref.get("sha256"):
        return "absolute-registered", False, "指纹失配"
    return "absolute-registered", True, None


def _refs_status_refs(manifest, refs):
    """登记项状态 + 清单入口中出现的未登记绝对路径。"""
    records = []
    registered = set()
    for ref in refs or []:
        if not isinstance(ref, dict) or not isinstance(ref.get("path"), str):
            continue
        target = _norm_abs(ref["path"])
        key = str(target)
        registered.add(key)
        digest = _refs_status_sha(target)
        if digest is None:
            status = "missing"
        elif digest == ref.get("sha256"):
            status = "ok"
        else:
            status = "mismatch"
        records.append({
            "id": ref.get("id"),
            "path": key,
            "registered_sha256": ref.get("sha256"),
            "current_sha256": digest,
            "status": status,
        })

    raw_entries = manifest.get("entries") if manifest else []
    for entry in raw_entries if isinstance(raw_entries, list) else []:
        if not isinstance(entry, dict):
            continue
        raw_path, is_scenario = _refs_status_target(entry)
        if raw_path is None:
            continue
        path_type, absolute, in_framework = _refs_status_classify(raw_path)
        if in_framework:
            continue
        key = str(absolute)
        if key in registered:
            continue
        registered.add(key)
        records.append({
            "id": None,
            "path": key,
            "registered_sha256": None,
            "current_sha256": _refs_status_sha(absolute),
            "status": "unregistered",
        })
    return records


def cmd_refs_status(path=None):
    """只读输出清单入口与引用登记状态；不写任何文件。"""
    manifest_target = _resolve(path) if path else DEFAULT_MANIFEST
    manifest = None
    refs = []
    manifest_ok = True
    error = None
    try:
        manifest = load_manifest(path)
        refs = effective_refs(manifest)
    except ManifestError as exc:
        manifest_ok = False
        error = str(exc)
        manifest = None
        try:
            refs = load_refs()["refs"]
        except ManifestError:
            refs = []

    entries = []
    if manifest is not None:
        for index, entry in enumerate(manifest["entries"]):
            raw_path, is_scenario = _refs_status_target(entry)
            path_type, runnable, reason = _refs_status_runnable(raw_path, refs)
            if is_scenario:
                path_type = "scenario"
                if raw_path is None:
                    runnable, reason = False, "文件缺失"
            entries.append({
                "index": index,
                "name": entry.get("name") or entry.get("scenario")
                        or entry.get("path") or f"entry_{index + 1}",
                "kind": entry.get("kind"),
                "symbol": entry.get("symbol"),
                "path": entry.get("path"),
                "scenario": entry.get("scenario"),
                "extends": entry.get("extends"),
                "path_type": path_type,
                "runnable": runnable,
                "reason": reason,
            })

    payload = {
        "schema_version": REFS_STATUS_SCHEMA,
        "manifest": str(manifest_target.resolve()),
        "manifest_ok": manifest_ok,
        "refs": _refs_status_refs(manifest, refs),
        "entries": entries,
    }
    print(json.dumps(payload, ensure_ascii=False))
    if not manifest_ok:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0




def cmd_debug(path=None, case_name=None, allow_override=False, root=None, stop_on_call=False):
    """单点调试入口：零写盘、禁超时、放行回环，在主线程执行目标 Case 供 debugpy 命中断点。"""
    from . import harness

    if not case_name:
        raise ManifestError("调试模式必须通过 --case 指定要调试的 Case 名称")

    with _workspace_root(root):
        manifest = load_manifest(path)
        refs = effective_refs(manifest)
        default_override = bool(manifest["options"].get("allow_sha256_mismatch", False))
        allow = default_override or allow_override

        matched_index = None
        matched_entry = None
        for index, entry in enumerate(manifest["entries"], start=1):
            name = entry.get("name") or entry.get("scenario") or entry.get("path") or f"entry_{index}"
            if name == case_name:
                matched_index = index
                matched_entry = entry
                break
        if matched_entry is None:
            raise ManifestError(f"清单中未找到名为 {case_name!r} 的 Case")

        target_desc = matched_entry.get("scenario") or f"{matched_entry.get('path')}::{matched_entry.get('symbol')}"
        print(f"[Reelcase Debug] Case: {case_name}")
        print(f"[Reelcase Debug] Target: {target_desc}")
        if matched_entry.get("inputs") is not None:
            print(f"[Reelcase Debug] Inputs: {json.dumps(matched_entry.get('inputs'), ensure_ascii=False)}")
        if matched_entry.get("deps"):
            print(f"[Reelcase Debug] Deps: {', '.join(sorted(matched_entry['deps'].keys()))}")
        if matched_entry.get("stub_imports"):
            print(f"[Reelcase Debug] Stub Imports: {', '.join(matched_entry['stub_imports'])}")

        tmp_dir = None
        try:
            scene_path, ref_check, tmp_dir = _scene_for_entry(
                matched_entry, matched_index, manifest["options"], refs, allow
            )
            result = harness.run_scenario(
                str(scene_path),
                root=ROOT,
                ref_check=ref_check,
                write_report=False,
                snapshot_write_enabled=False,
                debug_mode=True,
                stop_on_call=stop_on_call,
            )
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        _print_result(case_name, result)
        return 0 if result["passed"] else 1


def cmd_history(case_name=None, limit=20, report_format="text", root=None):
    from .history import default_db_path, query_history

    with _workspace_root(root):
        rows = query_history(default_db_path(ROOT), case_name=case_name, limit=limit)
        if report_format == "json":
            print(json.dumps({"items": rows}, ensure_ascii=False, indent=2))
            return 0
        if not rows:
            print("暂无回放历史记录。")
            return 0
        if case_name:
            for r in rows:
                tag = "PASS" if r["passed"] else "FAIL"
                err = f" | {r['error_summary']}" if r.get("error_summary") else ""
                print(f"[{tag}] #{r['run_id']} {r['created_at']} {r['case_name']} ({r['duration_ms']}ms){err}")
        else:
            for r in rows:
                cat = f" [{r['overall_category']}]" if r.get("overall_category") else ""
                print(f"#{r['id']} {r['created_at']} {r['passed']}/{r['total']} 通过 ({r['duration_ms']}ms){cat}")
        return 0


def cmd_flaky(window=10, min_runs=2, report_format="text", root=None):
    from .history import default_db_path, detect_flaky

    with _workspace_root(root):
        items = detect_flaky(default_db_path(ROOT), window=window, min_runs=min_runs)
        if report_format == "json":
            print(json.dumps({"flaky": items, "window": window}, ensure_ascii=False, indent=2))
            return 0 if not items else 1
        if not items:
            print(f"最近 {window} 次回放内未检出 Flaky Case。")
            return 0
        for item in items:
            rate = int(round(item["flaky_rate"] * 100))
            err = f" | 最近报错: {item['last_error']}" if item.get("last_error") else ""
            print(f"[FLAKY] {item['name']}: {item['passed_runs']}过/{item['failed_runs']}挂 (失败率 {rate}%){err}")
        return 1



def cmd_mutate(path=None, case_name=None, limit=30, report_format="text", root=None):
    from .mutate import run_mutation_check

    report = run_mutation_check(path, case_name=case_name, root=root, limit=limit)
    if report_format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["summary"]["survived"] == 0 else 1
    s = report["summary"]
    pct = int(round(s["score"] * 100))
    print(f"变异自检汇总: 击杀 {s['killed']}/{s['total']} ({pct}%)，存活 {s['survived']}")
    for t in report["targets"]:
        if not t["baseline_passed"]:
            print(f"  [SKIP] {t['symbol']}: 基线未通过，跳过变异")
            continue
        for sv in t["survivors"]:
            print(f"  [SURVIVED] {t['symbol']}:{sv['line']} ({sv['kind']}) {sv['original']} -> {sv['mutated']}")
    return 0 if s["survived"] == 0 else 1


def cmd_diff_targets(path=None, base="HEAD", report_format="text", root=None, include_private=False):
    from .diff_targets import discover_diff_targets

    report = discover_diff_targets(
        path, base=base, root=root, include_private=include_private
    )
    if report_format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    s = report["summary"]
    print(f"Git Diff 变更函数 ({base}): 共 {s['total']} 个（已覆盖 {s['covered']}，未覆盖 {s['uncovered']}）")
    for t in report["targets"]:
        prefix = f"{t['class_name']}." if t["class_name"] else ""
        print(f"  [{t['status'].upper()}] {t['path']}:{t['start_line']} {prefix}{t['symbol']}")
    return 0


def cmd_boundary(path=None, case_name=None, apply_changes=False, report_format="text", root=None):
    from .boundary import generate_boundary_variants

    report = generate_boundary_variants(
        path, case_name=case_name, root=root, apply_changes=apply_changes
    )
    if report_format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(f"边界变体推导 ({report['base_case']}): 新增 {len(report['variants'])} 个有效变体，跳过 {len(report['skipped'])} 个")
    for v in report["variants"]:
        print(f"  [VARIANT] {v['name']}: inputs={json.dumps(v['inputs'], ensure_ascii=False)} expect={json.dumps(v['expect'], ensure_ascii=False)}")
    if report["applied"]:
        print("已将上述变体写入工作台清单。")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="从模板生成清单").add_argument(
        "manifest", nargs="?", default=None
    )
    validate_parser = sub.add_parser("validate", help="只校验，不跑目标代码")
    validate_parser.add_argument("manifest", nargs="?", default=None)
    validate_parser.add_argument(
        "--root", help="用户工作区根目录；清单、refs 和目标路径相对此目录解析"
    )
    sub.add_parser("refs-status", help="只读输出清单入口与引用登记状态").add_argument(
        "manifest", nargs="?", default=None
    )
    sub.add_parser("register-ref", help="登记绝对路径引用").add_argument("path")
    run_parser = sub.add_parser("run", help="按清单顺序跑真实目标代码")
    run_parser.add_argument("manifest", nargs="?", default=None)
    run_parser.add_argument(
        "--allow-sha256-mismatch", action="store_true",
        help="显式允许指纹失配覆盖（报告仍标记 mismatch）",
    )
    run_parser.add_argument(
        "--root", help="用户工作区根目录；清单、refs 和目标路径相对此目录解析"
    )
    run_parser.add_argument(
        "--format", choices=("text", "json", "junit"), default="text",
        help="结果格式；默认 text，CI 常用 junit",
    )
    run_parser.add_argument(
        "--output", help="报告文件；相对路径基于 --root，且仅适用于 json/junit"
    )
    run_parser.add_argument(
        "--no-snapshot-write", action="store_true",
        help="CI 安全模式：缺失快照或 refresh 时失败，不创建/覆盖基线",
    )
    run_parser.add_argument(
        "--repeat", type=int, default=1,
        help="连续重复回放 N 轮以检测 Flaky Case（默认 1）",
    )
    run_parser.add_argument(
        "--no-history", action="store_true",
        help="本次回放不写入本地 SQLite 历史库",
    )
    run_parser.add_argument(
        "--classify", action="store_true",
        help="启用 CI 失败归因（environment/tool/case_diff）并使用语义退出码",
    )
    run_parser.add_argument(
        "--changed-since", dest="changed_since", default=None,
        help="仅回放相对指定 git ref 受影响的 Case（如 HEAD~1 / origin/main）",
    )
    run_parser.add_argument(
        "--pr-summary", dest="pr_summary", default=None,
        help="原子写出可直接贴入 PR Comment 的 Markdown 质量摘要文件",
    )
    diff_parser = sub.add_parser(
        "diff", help="同一清单分别对 old/new 根回放，报告行为差异"
    )
    diff_parser.add_argument("manifest", nargs="?", default=None)
    diff_parser.add_argument("old_root")
    diff_parser.add_argument("new_root")
    hist_parser = sub.add_parser("history", help="查看本地回放历史记录")
    hist_parser.add_argument("--case", dest="case_name", default=None, help="按 Case 名称查看明细")
    hist_parser.add_argument("--limit", type=int, default=20, help="最多返回条数（默认 20）")
    hist_parser.add_argument("--format", choices=("text", "json"), default="text")
    hist_parser.add_argument("--root", help="工作区根目录")
    flaky_parser = sub.add_parser("flaky", help="基于本地回放历史检测 Flaky Case")
    flaky_parser.add_argument("--window", type=int, default=10, help="滑窗回放次数（默认 10）")
    flaky_parser.add_argument("--min-runs", type=int, default=2, help="最少历史次数（默认 2）")
    flaky_parser.add_argument("--format", choices=("text", "json"), default="text")
    flaky_parser.add_argument("--root", help="工作区根目录")
    debug_parser = sub.add_parser("debug", help="单点调试指定 Case（零写盘、禁超时，供 debugpy 命中断点）")
    debug_parser.add_argument("manifest", nargs="?", default=None)
    debug_parser.add_argument("--case", dest="case_name", required=True, help="要调试的 Case 名称")
    debug_parser.add_argument("--root", help="工作区根目录")
    debug_parser.add_argument(
        "--allow-sha256-mismatch", action="store_true",
        help="允许指纹失配时继续调试",
    )
    debug_parser.add_argument(
        "--stop-on-call", action="store_true",
        help="在调用目标函数前触发 breakpoint() 暂停",
    )
    mut_parser = sub.add_parser("mutate", help="零依赖内存 AST 变异自检（验证断言判别力）")
    mut_parser.add_argument("manifest", nargs="?", default=None)
    mut_parser.add_argument("--case", dest="case_name", default=None, help="仅对指定 Case 做变异自检")
    mut_parser.add_argument("--limit", type=int, default=30, help="单函数最大变异体数量（默认 30）")
    mut_parser.add_argument("--format", choices=("text", "json"), default="text")
    mut_parser.add_argument("--root", help="工作区根目录")
    dt_parser = sub.add_parser("diff-targets", help="基于 git diff 定位受影响的 Python 函数与覆盖缺口")
    dt_parser.add_argument("manifest", nargs="?", default=None)
    dt_parser.add_argument("--base", default="HEAD", help="git diff 基准引用（默认 HEAD）")
    dt_parser.add_argument("--include-private", action="store_true", help="包含下划线私有函数")
    dt_parser.add_argument("--format", choices=("text", "json"), default="text")
    dt_parser.add_argument("--root", help="工作区根目录")
    bnd_parser = sub.add_parser("boundary", help="按 AST 类型注解自动推导边界 extends 变体")
    bnd_parser.add_argument("manifest", nargs="?", default=None)
    bnd_parser.add_argument("--case", dest="case_name", required=True, help="基准 Case 名称")
    bnd_parser.add_argument("--apply", action="store_true", help="将有效边界变体直接写入清单")
    bnd_parser.add_argument("--format", choices=("text", "json"), default="text")
    bnd_parser.add_argument("--root", help="工作区根目录")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            return cmd_init(args.manifest)
        if args.command == "validate":
            return cmd_validate(args.manifest, root=args.root)
        if args.command == "refs-status":
            return cmd_refs_status(args.manifest)
        if args.command == "register-ref":
            return cmd_register_ref(args.path)
        if args.command == "run":
            return cmd_run(
                args.manifest,
                args.allow_sha256_mismatch,
                report_format=args.format,
                output=args.output,
                root=args.root,
                no_snapshot_write=args.no_snapshot_write,
                repeat=args.repeat,
                no_history=args.no_history,
                classify=args.classify,
                changed_since=args.changed_since,
                pr_summary=args.pr_summary,
            )
        if args.command == "diff":
            from .diff_replay import cmd_diff
            return cmd_diff(args.manifest, args.old_root, args.new_root)
        if args.command == "history":
            return cmd_history(
                case_name=args.case_name,
                limit=args.limit,
                report_format=args.format,
                root=args.root,
            )
        if args.command == "flaky":
            return cmd_flaky(
                window=args.window,
                min_runs=args.min_runs,
                report_format=args.format,
                root=args.root,
            )
        if args.command == "debug":
            return cmd_debug(
                args.manifest,
                case_name=args.case_name,
                allow_override=args.allow_sha256_mismatch,
                root=args.root,
                stop_on_call=args.stop_on_call,
            )
        if args.command == "mutate":
            return cmd_mutate(
                args.manifest,
                case_name=args.case_name,
                limit=args.limit,
                report_format=args.format,
                root=args.root,
            )
        if args.command == "diff-targets":
            return cmd_diff_targets(
                args.manifest,
                base=args.base,
                report_format=args.format,
                root=args.root,
                include_private=args.include_private,
            )
        if args.command == "boundary":
            return cmd_boundary(
                args.manifest,
                case_name=args.case_name,
                apply_changes=args.apply,
                report_format=args.format,
                root=args.root,
            )
    except ManifestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
