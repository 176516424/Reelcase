"""迁移后黑盒核心回归测试（零第三方依赖，python -m unittest 可跑）。

逐项复用 reelcase.blackbox.verify_compat 的检查函数，避免与自检口径分叉。
"""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase.blackbox import cli, deps, harness, paths, verify_compat, workbench  # noqa: E402,F401


class BlackboxCoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paths.set_root(ROOT)

    def tearDown(self):
        paths.set_root(ROOT)

    def test_core(self):
        for check in verify_compat.CHECKS:
            with self.subTest(check=check.__name__):
                check()

    def test_cli_verify(self):
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            rc = cli.main(["--verify"])
        self.assertEqual(rc, 0)
        self.assertIn("VERIFY PASSED", captured.getvalue())

    def test_config_falls_back_to_packaged_when_workspace_lacks_it(self):
        from reelcase.blackbox import deps as dep_module
        with tempfile.TemporaryDirectory() as tmp:
            paths.set_root(tmp)
            config = harness.load_config()
            self.assertIn("redact_patterns", config)
            registry = dep_module.DepRegistry({})
            self.assertIn("redact_patterns", registry.config)

    def test_ai_generates_project_workbench(self):
        """AI 桥接命令应在项目根生成可校验的 workbench.json。"""
        import json

        import bridge
        from reelcase import aiconfig

        original_chat = aiconfig.chat
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "calc.py"
            source.write_text(
                "def add(a: int, b: int) -> int:" + chr(10)
                + "    return a + b" + chr(10),
                encoding="utf-8",
            )
            aiconfig.chat = lambda *a, **k: json.dumps({"cases": [{
                "name": "smoke_add", "file": "calc.py", "symbol": "add",
                "inputs": {"a": 2, "b": 3},
                "expect": {"logs_none": ["Traceback"]},
            }]})
            try:
                result = bridge.cmd_blackbox_generate_workbench({"root": tmp})
            finally:
                aiconfig.chat = original_chat
            self.assertEqual(result["entries"], ["smoke_add"])
            data = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["inputs"], {"a": 2, "b": 3})
            self.assertEqual(data["entries"][0]["input_order"], ["a", "b"])
            self.assertTrue((Path(tmp) / "framework_config.json").is_file())

    def test_cli_all_with_every_scenario_skipped_fails(self):
        original = (cli._scenario_files, cli.is_private_scenario, cli.include_private)
        try:
            cli._scenario_files = lambda: [ROOT / "examples" / "ex_ast_function.json"]
            cli.is_private_scenario = lambda path: True
            cli.include_private = lambda: False
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli.main(["--all"])
            self.assertEqual(rc, 1)
        finally:
            cli._scenario_files, cli.is_private_scenario, cli.include_private = original


if __name__ == "__main__":
    unittest.main()
