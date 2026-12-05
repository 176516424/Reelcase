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
from unittest import mock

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

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "calc.py"
            source.write_text(
                "def add(a: int, b: int) -> int:" + chr(10)
                + "    return a + b" + chr(10),
                encoding="utf-8",
            )
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model"
            )
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            chat_reply = json.dumps({"cases": [{
                "name": "smoke_add", "file": "calc.py", "symbol": "add",
                "inputs": {"a": 2, "b": 3},
                "expect": {"logs_none": ["Traceback"]},
            }]})
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", return_value=chat_reply):
                result = bridge.cmd_blackbox_generate_workbench({"root": tmp})
            self.assertEqual(result["entries"], ["smoke_add"])
            data = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["inputs"], {"a": 2, "b": 3})
            self.assertEqual(data["entries"][0]["input_order"], ["a", "b"])
            self.assertTrue((Path(tmp) / "framework_config.json").is_file())
            cfg.active_profile.assert_called_once_with()

    def test_ai_workbench_preview_does_not_require_profile(self):
        """preview 可在没有 active AI profile 时完成候选扫描。"""
        import bridge
        from reelcase import aiconfig

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "calc.py"
            source.write_text("def add(a: int, b: int) -> int:\n    return a + b\n",
                              encoding="utf-8")
            cfg = mock.Mock()
            cfg.active_profile.return_value = None
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg):
                result = bridge.cmd_blackbox_generate_workbench({"root": tmp, "preview": True})
            self.assertTrue(result["preview"])
            self.assertEqual([item["symbol"] for item in result["candidates"]], ["add"])
            cfg.active_profile.assert_not_called()

    def test_workbench_run_continues_after_entry_exception_and_summarizes(self):
        """单入口运行异常应标记失败，并继续后续入口且打印完整汇总。"""
        import json

        entries = [
            {"name": "first", "path": "dummy.py", "kind": "ast_function", "symbol": "target"},
            {"name": "second", "path": "dummy.py", "kind": "ast_function", "symbol": "target"},
        ]
        manifest_data = {
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "exception regression",
            "refs": [],
            "entries": entries,
            "options": {},
        }
        passing_result = {
            "passed": True,
            "run_dir": "stub-run-dir",
            "checks": [],
            "report": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "workbench.json"
            manifest.write_text(json.dumps(manifest_data), encoding="utf-8")
            with mock.patch.object(
                    harness, "run_scenario",
                    side_effect=[RuntimeError("simulated boom"), passing_result],
            ) as run_scenario, contextlib.redirect_stdout(io.StringIO()) as captured:
                rc = workbench.cmd_run(str(manifest))

        output = captured.getvalue()
        self.assertEqual(rc, 1)
        self.assertEqual(run_scenario.call_count, 2)
        self.assertIn("[FAIL] first: RuntimeError: simulated boom", output)
        self.assertIn("[PASS] second", output)
        self.assertIn("汇总: 1/2 通过", output)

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
