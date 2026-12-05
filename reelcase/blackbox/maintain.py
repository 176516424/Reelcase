"""Repo maintenance helper for the black-box replay framework.

Zero third-party dependencies: standard library only.

Usage:
    python maintain.py status   # print inventory statistics
    python maintain.py clean    # remove generated artifacts under runs/ and caches
    python maintain.py check    # verify always; pytest only when BLACKBOX_PYDEPS is set
"""
from __future__ import annotations

from . import paths

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

# The 17 core modules are intentionally kept at the repo root (see README).
# maintain.py itself is a helper, so it is excluded from this count.
CORE_PY = tuple(
    "reelcase/blackbox/" + name
    for name in (
        "cli.py", "harness.py", "scene_loader.py", "executors.py",
        "deps.py", "log_capture.py", "assertions.py", "report_builder.py",
        "net_guard.py", "verify_compat.py", "vcr_backend.py", "quickrun.py",
        "snapshot_gen.py", "workbench.py", "paths.py", "maintain.py",
        "adapters/conftest.py", "adapters/test_scenarios.py",
        "adapters/run_pytest.py",
    )
)


def _subdirs(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    return [p for p in path.iterdir() if p.is_dir() and not p.is_symlink()]


def _root() -> Path:
    """实时读取当前根；paths.set_root() 后必须清理新根而非 import 时快照。"""
    return paths.ROOT.resolve()


def clean(dry_run: bool = False) -> int:
    root = _root()
    runs = root / "runs"
    n_runs = 0
    for child in _subdirs(runs):
        if not dry_run:
            shutil.rmtree(child)
        n_runs += 1

    n_pytest = 0
    pytest_cache = root / ".pytest_cache"
    if pytest_cache.is_dir() and not pytest_cache.is_symlink():
        if not dry_run:
            shutil.rmtree(pytest_cache)
        n_pytest = 1

    n_pycache = 0
    for cache in list(root.rglob("__pycache__")):
        if cache.is_dir() and not cache.is_symlink():
            if not dry_run:
                shutil.rmtree(cache)
            n_pycache += 1

    verb = "would remove" if dry_run else "removed"
    print(
        "clean: %s %d runs/ subdir(s), %d .pytest_cache, "
        "%d __pycache__ dir(s) under %s" % (verb, n_runs, n_pytest, n_pycache, root)
    )
    return 0


def status() -> int:
    root = _root()
    core = sum(1 for name in CORE_PY if (root / name).is_file())
    scenes = sum(
        1
        for folder in ("examples", "examples_external")
        for _ in (root / folder).rglob("*.json")
    )
    cassettes = sum(
        1 for path in (root / "cassettes").rglob("*") if path.is_file()
    )
    runs = len(_subdirs(root / "runs"))
    docs = " ".join(
        "%s=%s" % (name, "OK" if (root / name).is_file() else "MISSING")
        for name in ("README.md", "BLACKBOX_MIGRATION.md", "workbench.json", "framework_config.json")
    )

    print("status:")
    print("  core .py files (top level): %d/%d" % (core, len(CORE_PY)))
    print("  scenario JSONs (examples + examples_external): %d" % scenes)
    print("  cassettes: %d" % cassettes)
    print("  runs/ subdirs: %d" % runs)
    print("  docs: %s" % docs)
    return 0


def check() -> int:
    env = os.environ.copy()
    pydeps = env.get("BLACKBOX_PYDEPS", "").strip()
    commands = [[sys.executable, "-m", "reelcase.blackbox.verify_compat"]]
    if pydeps:
        commands.append([sys.executable, "-m", "reelcase.blackbox.adapters.run_pytest", "-q"])
    else:
        print(
            "check: BLACKBOX_PYDEPS 未设置，只跑零依赖自检；"
            "pytest 需显式设置 BLACKBOX_PYDEPS=<dir>"
        )
    for cmd in commands:
        print("+ %s" % " ".join(cmd))
        rc = subprocess.call(cmd, cwd=str(_root()), env=env)
        if rc != 0:
            print("check FAILED at %s (exit %d)" % (" ".join(cmd[1:]), rc))
            return rc
    print("check PASSED (%s)" % " + ".join(" ".join(cmd[1:]) for cmd in commands))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("clean", "status", "check"))
    parser.add_argument("--dry-run", action="store_true",
                        help="clean: 只列出将要删除的目录，不实际删除")
    args = parser.parse_args()
    if args.command == "clean":
        return clean(dry_run=args.dry_run)
    return {"status": status, "check": check}[args.command]()


if __name__ == "__main__":
    sys.exit(main())
