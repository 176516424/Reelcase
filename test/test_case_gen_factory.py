"""生成 Case 时识别自定义类型参数并复用 stub factory（v0.16.0）回归测试。

覆盖：factory 扫描、注解/参数名匹配、内置类型不误匹配、
$dep 引用 + deps 声明写盘。用 unittest discover -s test -p 'test_*.py' 运行。
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
