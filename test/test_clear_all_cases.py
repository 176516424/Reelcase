"""一键清空所有 Case（v0.15.0）回归测试。

覆盖：清空 entries + 整份备份、空清单幂等、refs/options/场景保留、
并发写守卫拒绝。用 unittest discover -s test -p 'test_*.py' 运行。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bridge  # noqa: E402
from reelcase import aiconfig  # noqa: E402
from reelcase.blackbox import paths, workbench  # noqa: E402


class ClearAllCasesTest(unittest.TestCase):
    def tearDown(self):
        paths.set_root(ROOT)
        workbench.ROOT = ROOT
        workbench.REFS_FILE = ROOT / "refs.json"
        workbench.DEFAULT_MANIFEST = ROOT / "workbench.json"

    @staticmethod
    def _write_manifest(root: Path, entries: list) -> Path:
        manifest = root / "workbench.json"
        manifest.write_text(json.dumps({
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "clear-test",
            "refs": "refs.json",
            "entries": entries,
            "options": {"timeout": 30, "allow_sha256_mismatch": False},
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest

    @staticmethod
    def _cfg():
        cfg = mock.Mock()
        cfg.active_profile.return_value = aiconfig.AIProfile(
            name="stub", base_url="http://stub.invalid", model="stub-model")
        return cfg

    def _call(self, root: Path, manifest: Path):
        with mock.patch.object(bridge, "_bb_context",
                               return_value=(self._cfg(), mock.Mock(), workbench)):
            return bridge.cmd_blackbox_clear_all_cases({
                "root": str(root), "manifest": str(manifest),
            })

    def test_clear_all_with_backup_and_preserve_fields(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = self._write_manifest(root, [
                {"name": "case_a", "scenario": "examples/a.json"},
                {"name": "case_b", "scenario": "examples/b.json"},
            ])
            (root / "scenarios").mkdir()
            (root / "scenarios" / "a.json").write_text("{}", encoding="utf-8")

            result = self._call(root, manifest)
            self.assertEqual(result["cleared"], 2)
            self.assertFalse(result["already_empty"])
            self.assertTrue(Path(result["backup"]).is_file())

            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["entries"], [])
            # refs/options 原样保留
            self.assertEqual(data["refs"], "refs.json")
            self.assertEqual(data["options"]["timeout"], 30)
            # 备份里仍是原来的两条 Case
            backup = json.loads(Path(result["backup"]).read_text(encoding="utf-8"))
            self.assertEqual(len(backup["entries"]), 2)
            # 场景文件未动
            self.assertTrue((root / "scenarios" / "a.json").is_file())

    def test_empty_manifest_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = self._write_manifest(root, [])
            result = self._call(root, manifest)
            self.assertEqual(result["cleared"], 0)
            self.assertTrue(result["already_empty"])
            self.assertIsNone(result["backup"])
            self.assertEqual(list(Path(td).glob("workbench.json.bak-clear-*")), [])

    def test_concurrent_modification_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = self._write_manifest(root, [
                {"name": "case_a", "scenario": "examples/a.json"},
            ])
            original = manifest.read_text(encoding="utf-8")

            # 读入后、写前被外部改动：守卫应拒绝，并原样恢复清单、清掉孤儿备份。
            # 时序：_FileGuard 构造记录 token → check 前外部改动 → check 检测到差异。
            real_check = bridge._FileGuard.check

            def mutate_before_check(guard_self):
                manifest.write_text(original + "\n// external edit\n", encoding="utf-8")
                return real_check(guard_self)

            with mock.patch.object(bridge._FileGuard, "check", mutate_before_check):
                with self.assertRaises(bridge._FileConflictError):
                    self._call(root, manifest)

            self.assertIn("external edit", manifest.read_text(encoding="utf-8"))
            self.assertEqual(list(Path(td).glob("workbench.json.bak-clear-*")), [])


if __name__ == "__main__":
    unittest.main()
