"""生成 Case 时识别自定义类型参数并复用 stub factory（v0.16.0）回归测试。

覆盖：factory 扫描、注解/参数名匹配、内置类型不误匹配、
$dep 引用 + deps 声明写盘。用 unittest discover -s test -p 'test_*.py' 运行。
"""
from __future__ import annotations

import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bridge  # noqa: E402


class ScanStubFactoriesTest(unittest.TestCase):
    def test_discovers_make_factories_excluding_self(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stub_dir = root / "blackbox_stubs"
            stub_dir.mkdir()
            (stub_dir / "fake.py").write_text(
                "def make_release(args):\n    return None\n\n"
                "def make_state_fns(args):\n    return {}\n\n"
                "def make_self(args):\n    return None\n\n"
                "def helper(args):\n    return None\n",
                encoding="utf-8",
            )
            facs = bridge._scan_stub_factories(root)
            names = [f["factory"] for f in facs]
            self.assertEqual(names, ["make_release", "make_state_fns"])
            self.assertTrue(all("blackbox_stubs/" in f["module"] for f in facs))

    def test_bad_stub_is_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stub_dir = root / "blackbox_stubs"
            stub_dir.mkdir()
            (stub_dir / "broken.py").write_text("def make_(:\n", encoding="utf-8")
            (stub_dir / "good.py").write_text(
                "def make_thing(args):\n    return None\n", encoding="utf-8")
            facs = bridge._scan_stub_factories(root)
            self.assertEqual([f["factory"] for f in facs], ["make_thing"])


class MatchParamFactoryTest(unittest.TestCase):
    def setUp(self):
        self.facs = [
            {"module": "blackbox_stubs/fake.py", "factory": "make_release",
             "stem": "release", "tokens": ["release"]},
            {"module": "blackbox_stubs/fake.py", "factory": "make_state_fns",
             "stem": "state_fns", "tokens": ["state", "fns"]},
        ]

    def test_custom_type_annotation_matches(self):
        self.assertEqual(
            bridge._match_param_factory("ReleaseSpec", "release", self.facs)["factory"],
            "make_release")
        self.assertEqual(
            bridge._match_param_factory("Optional[ReleaseSpec]", "rel",
                                        self.facs)["factory"], "make_release")

    def test_param_name_fallback(self):
        self.assertEqual(
            bridge._match_param_factory("", "release", self.facs)["factory"],
            "make_release")

    def test_builtin_annotations_do_not_match(self):
        for ann in ("str", "int", "dict", "Mapping[str, Any]", "list[ReleaseSpec]"):
            self.assertIsNone(
                bridge._match_param_factory(ann, "release", self.facs),
                f"内置类型注解不应匹配 factory: {ann}")

    def test_no_match_returns_none(self):
        self.assertIsNone(
            bridge._match_param_factory("UnknownType", "mystery", self.facs))


class GenerateCaseOverwriteGuardTest(unittest.TestCase):
    """v0.17.5：覆盖已有 Case 不能把可用的 Case 换成未验证草稿。"""

    def test_preserve_existing_semantics(self):
        draft = {
            "inputs": {"release": {"$dep": "release"}, "execution_id": "fixture-value",
                       "retry": 0},
            "deps": {"self": {"module": "blackbox_stubs/self_x.py"}},
            "expect": {"return": {"equals": None}, "logs_none": ["Traceback"]},
        }
        existing = {
            "inputs": {"release": {"$dep": "release"}, "execution_id": "exec-1",
                       "retry": 3},
            "deps": {
                "state_fns": {"module": "blackbox_stubs/fake.py",
                              "factory": "make_state_fns"},
                "self": {"module": "old.py", "factory": "make_self"},
            },
            "expect": {"return": {"equals": {"status": "PROMOTED"}},
                       "logs_any": ["stage"]},
            "include_refs": True,
            "stub_imports": ["state"],
        }
        bridge._preserve_existing_case_semantics(draft, existing)
        self.assertEqual(draft["inputs"]["execution_id"], "exec-1")
        self.assertEqual(draft["inputs"]["retry"], 3)
        self.assertIn("state_fns", draft["deps"])
        self.assertEqual(draft["deps"]["self"]["module"], "blackbox_stubs/self_x.py")
        self.assertEqual(draft["expect"]["return"]["equals"], {"status": "PROMOTED"})
        self.assertIn("logs_any", draft["expect"])
        self.assertTrue(draft["include_refs"])
        self.assertEqual(draft["stub_imports"], ["state"])

    def test_overwrite_rejects_failing_draft_without_touching_manifest(self):
        from reelcase.blackbox import paths, workbench  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.py"
            src.write_text("class C:\n    def f(self, name: str):\n        return name\n",
                           encoding="utf-8")
            manifest = root / "workbench.json"
            original = {
                "schema_version": "workbench-v1",
                "name": "test-overwrite-guard",
                "refs": [],
                "entries": [{
                    "name": "auto_f", "path": str(src), "kind": "ast_function",
                    "symbol": "f", "inputs": {"name": "real-value"},
                    "expect": {"return": {"equals": "real-value"}},
                    "deps": {"state_fns": {"kind": "factory",
                                           "module": "blackbox_stubs/fake.py",
                                           "factory": "make_state_fns", "args": {}}},
                }],
            }
            manifest.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
            before = manifest.read_text(encoding="utf-8")
            old_root = paths.ROOT
            try:
                paths.set_root(root)
                with mock.patch.object(bridge, "_zero_write_replay_config",
                                       return_value=contextlib.nullcontext({})), \
                     mock.patch.object(bridge, "_replay_wb_entry",
                                       return_value={"passed": False,
                                                     "report": {"exception": {
                                                         "type": "TypeError",
                                                         "message": "bad stub"}},
                                                     "checks": []}):
                    with self.assertRaises(ValueError) as raised:
                        bridge.cmd_blackbox_generate_case({
                            "root": str(root), "manifest": str(manifest),
                            "path": str(src), "symbol": "f",
                            "duplicate_policy": "overwrite",
                        })
                self.assertIn("原清单未改动", str(raised.exception))
                self.assertEqual(manifest.read_text(encoding="utf-8"), before)
                self.assertFalse(list(root.glob("workbench.json.bak-generate-case-*")))
            finally:
                paths.set_root(old_root)
                workbench.ROOT = old_root
                workbench.REFS_FILE = old_root / "refs.json"
                workbench.DEFAULT_MANIFEST = old_root / "workbench.json"


    def test_successful_overwrite_keeps_state_fns_and_backs_up(self):
        from reelcase.blackbox import paths, workbench  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.py"
            src.write_text("class C:\n    def f(self, name: str):\n        return name\n",
                           encoding="utf-8")
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": "workbench-v1",
                "name": "test-overwrite-guard",
                "refs": [],
                "entries": [{
                    "name": "auto_f", "path": str(src), "kind": "ast_function",
                    "symbol": "f", "inputs": {"name": "real-value"},
                    "expect": {"return": {"equals": "real-value"}},
                    "deps": {"state_fns": {"kind": "factory",
                                           "module": "blackbox_stubs/fake.py",
                                           "factory": "make_state_fns", "args": {}}},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            old_root = paths.ROOT
            try:
                paths.set_root(root)
                with mock.patch.object(bridge, "_zero_write_replay_config",
                                       return_value=contextlib.nullcontext({})), \
                     mock.patch.object(bridge, "_replay_wb_entry",
                                       return_value={"passed": True}):
                    result = bridge.cmd_blackbox_generate_case({
                        "root": str(root), "manifest": str(manifest),
                        "path": str(src), "symbol": "f",
                        "duplicate_policy": "overwrite",
                    })
                self.assertTrue(result["replaced"])
                self.assertTrue(Path(result["backup"]).is_file())
                written = json.loads(manifest.read_text(encoding="utf-8"))
                entry = written["entries"][0]
                self.assertIn("state_fns", entry["deps"])
                self.assertEqual(entry["inputs"]["name"], "real-value")
                self.assertEqual(entry["expect"]["return"]["equals"], "real-value")
            finally:
                paths.set_root(old_root)
                workbench.ROOT = old_root
                workbench.REFS_FILE = old_root / "refs.json"
                workbench.DEFAULT_MANIFEST = old_root / "workbench.json"


if __name__ == "__main__":
    unittest.main()
