"""L0 静态契约测试：验证 package.json / build_vsix.py / schemas / 默认数据清单自洽。

只用标准库 + pytest 作为运行器，不引入任何第三方依赖。
ROOT 由本文件位置推导，与 cwd 无关。
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_json(rel: str):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def _pkg() -> dict:
    return _load_json("package.json")


def _commands(pkg: dict) -> list[str]:
    return [c["command"] for c in pkg["contributes"]["commands"]]


def _activation_events(pkg: dict) -> list[str]:
    return list(pkg["activationEvents"])


# ---------- 最小 JSON Schema 校验器（required + 类型 + 常用关键字，无 jsonschema 依赖） ----------

_TYPE_MAP = {
    "object": dict,
    "array": list,
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def _type_ok(value, expected: str) -> bool:
    if expected not in _TYPE_MAP:
        raise AssertionError(f"unsupported schema type: {expected}")
    if expected in ("number", "integer"):
        if isinstance(value, bool):
            return False
        return isinstance(value, _TYPE_MAP[expected])
    return isinstance(value, _TYPE_MAP[expected])


def _resolve_ref(root: dict, ref: str) -> dict:
    assert ref.startswith("#/"), f"unsupported $ref: {ref}"
    node = root
    for token in ref[2:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        node = node[token]
    return node


def validate(instance, schema: dict, root: dict) -> bool:
    """Validate a JSON instance against a draft-07 subset. Returns bool, never raises for bad data."""
    if "$ref" in schema:
        return validate(instance, _resolve_ref(root, schema["$ref"]), root)

    if "const" in schema and instance != schema["const"]:
        return False
    if "enum" in schema and instance not in schema["enum"]:
        return False
    if "type" in schema and not _type_ok(instance, schema["type"]):
        return False
    if "not" in schema and validate(instance, schema["not"], root):
        return False

    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                return False
        props = schema.get("properties", {})
        for key, value in instance.items():
            if key in props:
                if not validate(value, props[key], root):
                    return False
            elif schema.get("additionalProperties") is False:
                return False

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            return False
        if "items" in schema:
            if not all(validate(item, schema["items"], root) for item in instance):
                return False

    if isinstance(instance, str) and "minLength" in schema:
        if len(instance) < schema["minLength"]:
            return False

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "exclusiveMinimum" in schema and not instance > schema["exclusiveMinimum"]:
            return False
        if "minimum" in schema and instance < schema["minimum"]:
            return False

    if "oneOf" in schema:
        if sum(1 for sub in schema["oneOf"] if validate(instance, sub, root)) != 1:
            return False
    if "anyOf" in schema:
        if not any(validate(instance, sub, root) for sub in schema["anyOf"]):
            return False
    if "allOf" in schema:
        if not all(validate(instance, sub, root) for sub in schema["allOf"]):
            return False
    if "if" in schema:
        branch = schema["then"] if validate(instance, schema["if"], root) else schema.get("else")
        if branch is not None and not validate(instance, branch, root):
            return False

    return True


# ---------- 用例 1：命令 -> activationEvents（正向，无悬挂命令） ----------

def test_01_contributed_commands_have_activation_events():
    pkg = _pkg()
    events = set(_activation_events(pkg))
    exported = {e[len("onCommand:"):] for e in events if e.startswith("onCommand:")}
    # workspaceContains: 类事件不产生 onCommand 条目，按规格排除
    dangling = [cmd for cmd in _commands(pkg) if cmd not in exported]
    assert not dangling, f"commands without onCommand activation: {dangling}"


# ---------- 用例 2：activationEvents -> 命令（反向，无幽灵事件） ----------

def test_02_oncommand_events_have_contributed_command():
    pkg = _pkg()
    declared = set(_commands(pkg))
    on_commands = [e[len("onCommand:"):] for e in _activation_events(pkg) if e.startswith("onCommand:")]
    ghosts = [name for name in on_commands if name not in declared]
    assert not ghosts, f"onCommand activation events without contributed command: {ghosts}"


# ---------- 用例 3：menus 引用的 command 全部已声明 ----------

def test_03_menus_reference_declared_commands():
    pkg = _pkg()
    declared = set(_commands(pkg))
    expected_groups = {
        "editor/context", "explorer/context", "commandPalette", "editor/title",
        "view/title", "view/item/context", "testing/item/context",
    }
    menus = pkg["contributes"]["menus"]
    assert expected_groups.issubset(menus.keys()), f"missing menu groups: {expected_groups - set(menus)}"
    for group, items in menus.items():
        for item in items:
            cmd = item.get("command")
            assert cmd, f"menu item without command in {group}: {item}"
            assert cmd in declared, f"undeclared command {cmd!r} in menu {group}"


# ---------- 用例 4：view == xxx / viewsWelcome 的 view id 必须已声明 ----------

def test_04_view_clauses_reference_declared_view_ids():
    pkg = _pkg()
    contributes = pkg["contributes"]

    declared = set()
    for container_list in contributes.get("viewsContainers", {}).values():
        declared.update(entry["id"] for entry in container_list)
    for view_list in contributes.get("views", {}).values():
        declared.update(entry["id"] for entry in view_list)

    referenced = set()
    for items in contributes.get("menus", {}).values():
        for item in items:
            when = item.get("when", "")
            referenced.update(re.findall(r"\bview\s*==\s*([\w.\-]+)", when))
    for item in contributes.get("viewsWelcome", []):
        referenced.add(item["view"])

    assert referenced, "no view references found (test would be vacuous)"
    unknown = {view for view in referenced if view not in declared}
    assert not unknown, f"unknown view ids: {sorted(unknown)}; declared: {sorted(declared)}"


# ---------- 用例 5：json.schemas / jsonValidation 的 url + fileMatch 指向存在文件且 schema 合法 ----------

def test_05_schema_registry_points_to_valid_schema_files():
    pkg = _pkg()
    contributes = pkg["contributes"]
    entries = contributes.get("json.schemas", []) + contributes.get("jsonValidation", [])
    assert entries, "no schema registry entries"

    seen_urls = set()
    for entry in entries:
        for pattern in entry.get("fileMatch", []):
            basename = pattern.split("/")[-1]
            matches = [p for p in ROOT.rglob(basename) if p.is_file()]
            assert matches, f"fileMatch has no matching file: {pattern}"

        url = entry["url"]
        assert url.startswith("./"), f"expected ROOT-relative url, got {url!r}"
        rel = url[2:]
        path = ROOT / rel
        assert path.is_file(), f"schema url does not exist: {rel}"
        schema = json.loads(path.read_text(encoding="utf-8"))
        assert schema.get("type") == "object", f"schema {rel} must declare type: object"
        seen_urls.add(rel)

    assert seen_urls >= {"schemas/workbench.schema.json", "schemas/refs.schema.json"}


# ---------- 用例 6：build_vsix.py 的 FILES 全部存在 ----------

def test_06_build_vsix_files_all_exist():
    source = (ROOT / "build_vsix.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("FILES", "DATA_TREES"):
                values[name] = ast.literal_eval(node.value)
    assert "FILES" in values, "FILES not found in build_vsix.py"
    files = values["FILES"]
    assert len(files) > 0
    missing = [rel for rel in files if not (ROOT / rel).is_file()]
    assert not missing, f"FILES missing in ROOT: {missing}"


# ---------- 用例 7：DATA_TREES 目录存在且非空 ----------

def test_07_data_trees_exist_and_nonempty():
    source = (ROOT / "build_vsix.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    trees = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "DATA_TREES":
                trees = ast.literal_eval(node.value)
    assert trees, "DATA_TREES not found or empty"
    for tree_name in trees:
        path = ROOT / tree_name
        assert path.is_dir(), f"data tree is not a directory: {tree_name}"
        entries = [p for p in path.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        assert entries, f"data tree is empty: {tree_name}"


# ---------- 用例 8：默认数据清单按各自 schema 校验通过 ----------

def test_08_default_manifests_validate_against_schemas():
    cases = [
        ("workbench.json", "schemas/workbench.schema.json"),
        ("cross_project/workbench.json", "schemas/workbench.schema.json"),
        ("refs.json", "schemas/refs.schema.json"),
        ("cross_project/refs.json", "schemas/refs.schema.json"),
    ]
    for data_rel, schema_rel in cases:
        data = _load_json(data_rel)
        schema = _load_json(schema_rel)
        ok = validate(data, schema, schema)
        assert ok, f"{data_rel} does not validate against {schema_rel}"


# ---------- 用例 9：核心 __version__ 与 package.json 版本一致（防止 bridge ping 漂移） ----------

def test_09_core_version_matches_package_json():
    """真实 bug 回归：v0.14.0 时 reelcase/__init__.py 仍是 0.13.1，
    导致 bridge ping 返回旧版本、升级后排障被误导。"""
    pkg_version = _pkg()["version"]
    init_source = (ROOT / "reelcase" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init_source, re.M)
    assert match, "__version__ not found in reelcase/__init__.py"
    assert match.group(1) == pkg_version, (
        f"version drift: core __version__={match.group(1)} but package.json version={pkg_version}"
    )
