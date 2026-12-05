"""通用 Python 黑盒回放框架 CLI。

用法：
    python blackbox.py --list
    python blackbox.py --scenario ex_ast_function
    python blackbox.py --all
    python blackbox.py --verify
    python blackbox.py --init my_scenario
    python blackbox.py --snapshot NAME

导入本模块不会执行任何场景。
"""
from . import paths
import sys

sys.dont_write_bytecode = True

import argparse
import json
from pathlib import Path

import os

ROOT = paths.ROOT
EXAMPLES = ROOT / "examples"
EXTERNAL = ROOT / "examples_external"
TEMPLATE = ROOT / "templates" / "scenario_template.json"


def _scenario_files():
    """收集自带示例、跨项目示例及 BLACKBOX_SCENARIO_DIRS 指定的外部目录。"""
    dirs = [EXAMPLES, EXTERNAL]
    for raw in os.environ.get("BLACKBOX_SCENARIO_DIRS", "").split(os.pathsep):
        raw = raw.strip()
        if raw:
            path = Path(raw)
            dirs.append(path if path.is_absolute() else ROOT / path)
    found = []
    for directory in dirs:
        if directory.is_dir():
            found.extend(directory.glob("*.json"))
    unique = {p.resolve(): p for p in found}
    return sorted(unique.values(), key=lambda p: str(p.resolve()))


def _scenario_target_path(path):
    """读取场景 target.path；读不到返回 None（私有判定失败时按本地场景处理）。"""
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    target = data.get("target") if isinstance(data, dict) else None
    value = target.get("path") if isinstance(target, dict) else None
    return value if isinstance(value, str) and value else None


def is_private_scenario(path):
    """target.path 是绝对路径且落在框架 ROOT 之外 → 私有/外部场景。

    判定只看路径形状，不检查文件是否存在：别人 checkout 后即使没有目标文件，
    也不会误把私有场景当成可分发场景跑起来。
    """
    value = _scenario_target_path(path)
    if not value:
        return False
    target = Path(value)
    if not target.is_absolute():
        return False
    try:
        target.resolve().relative_to(ROOT)
        return False
    except ValueError:
        return True


def include_private():
    """是否显式纳入私有场景（BLACKBOX_INCLUDE_PRIVATE=1）。"""
    return os.environ.get("BLACKBOX_INCLUDE_PRIVATE", "").strip() == "1"


def _example_names():
    return sorted(path.stem for path in _scenario_files())


def _resolve_scenario(name):
    candidate = Path(name)
    if candidate.is_file():
        return candidate
    for directory in (EXAMPLES, EXTERNAL):
        in_dir = directory / (name if name.endswith(".json") else f"{name}.json")
        if in_dir.is_file():
            return in_dir
    raise SystemExit(f"场景不存在: {name}")


def _print_result(name, result):
    status = "PASS" if result["passed"] else "FAIL"
    print(f"[{status}] {name}  run_dir={result['run_dir']}")
    for check in result["checks"]:
        flag = "PASS" if check["passed"] else "FAIL"
        print(f"    [{flag}] {check['name']}: {check['detail']}")
    if result["report"].get("timed_out"):
        print("    timed_out: true")


def _cmd_list():
    names = _example_names()
    print(f"可用场景 ({len(names)}):")
    for name in names:
        print(f"  - {name}")
    return 0


def _cmd_scenario(name):
    from . import harness
    path = _resolve_scenario(name)
    result = harness.run_scenario(path)
    _print_result(path.stem, result)
    return 0 if result["passed"] else 1


def _cmd_all():
    from . import harness
    paths = _scenario_files()
    if not paths:
        print("examples/ 与 examples_external/ 下没有场景文件")
        return 1
    with_private = include_private()
    results = []
    skipped = []
    for path in paths:
        name = path.stem
        if is_private_scenario(path):
            if not with_private:
                print(f"SKIP {name}: private path not included")
                skipped.append(name)
                continue
            target = _scenario_target_path(path)
            if not target or not Path(target).is_file():
                print(f"SKIP {name}: private path not found ({target})")
                skipped.append(name)
                continue
        result = harness.run_scenario(path)
        _print_result(name, result)
        results.append(result["passed"])
    passed = sum(results)
    print(f"汇总: {passed}/{len(results)} 通过" + (f"，{len(skipped)} 跳过" if skipped else ""))
    if skipped:
        print("跳过场景（SKIP 不计失败）: " + ", ".join(skipped))
    return 0 if results and all(results) else 1


def _cmd_snapshot(name):
    """跑一次场景，把 expect 初稿以合法 JSON 打到 stdout（不写回场景）。"""
    from . import harness
    from . import snapshot_gen
    path = _resolve_scenario(name)
    result = harness.run_scenario(path)
    draft = snapshot_gen.build_expect(result["report"])
    print(json.dumps(draft, ensure_ascii=False, indent=2))
    return 0


def _cmd_init(name):
    target = EXAMPLES / (name if name.endswith(".json") else f"{name}.json")
    if target.exists():
        raise SystemExit(f"场景已存在，不覆盖: {target}")
    with TEMPLATE.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    data["name"] = target.stem
    with target.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"已创建场景: {target}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="通用 Python 黑盒回放框架")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="列出 examples/ 下的场景")
    group.add_argument("--scenario", metavar="NAME", help="运行指定场景")
    group.add_argument("--all", action="store_true", help="运行全部示例场景")
    group.add_argument("--verify", action="store_true", help="运行框架自检")
    group.add_argument("--init", metavar="NAME", help="从模板创建新场景")
    group.add_argument(
        "--snapshot", metavar="NAME",
        help="跑一次场景并打印 expect 初稿 JSON（不写回场景）",
    )
    args = parser.parse_args(argv)

    if args.list:
        return _cmd_list()
    if args.scenario:
        return _cmd_scenario(args.scenario)
    if args.all:
        return _cmd_all()
    if args.init:
        return _cmd_init(args.init)
    if args.snapshot:
        return _cmd_snapshot(args.snapshot)
    if args.verify:
        from . import verify_compat
        return verify_compat.main()
    return 1


if __name__ == "__main__":
    sys.exit(main())
