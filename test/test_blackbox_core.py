"""迁移后黑盒核心回归测试（零第三方依赖，python -m unittest 可跑）。

逐项复用 reelcase.blackbox.verify_compat 的检查函数，避免与自检口径分叉。
"""
from __future__ import annotations

import ast
import base64
import builtins
import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase.blackbox import assertions, cli, deps, harness, paths, recorder, scene_loader, verify_compat, workbench  # noqa: E402,F401


class BlackboxCoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paths.set_root(ROOT)

    def tearDown(self):
        paths.set_root(ROOT)
        # _bb_context 会把 workbench 模块的 ROOT/REFS_FILE 快照重绑到测试 tmp；
        # 测试结束后必须复位，避免污染同进程内的 verify 等检查。
        import bridge  # noqa: PLC0415
        workbench.ROOT = ROOT
        workbench.REFS_FILE = ROOT / "refs.json"
        workbench.DEFAULT_MANIFEST = ROOT / "workbench.json"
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

    def test_workbench_json_report_runs_against_external_workspace_root(self):
        """CI 根目录模式应解析相对 manifest/refs/源码并输出稳定 JSON。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n", encoding="utf-8"
            )
            (root / "refs.json").write_text(
                json.dumps({"schema_version": "refs-v1", "refs": []}),
                encoding="utf-8",
            )
            manifest = {
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "外部 CI 工作区",
                "refs": "refs.json",
                "entries": [
                    {
                        "name": "加法通过",
                        "path": "calc.py",
                        "kind": "ast_function",
                        "symbol": "add",
                        "inputs": {"a": 2, "b": 3},
                        "expect": {"return": {"equals": 5}},
                    },
                    {
                        "name": "断言失败",
                        "path": "calc.py",
                        "kind": "ast_function",
                        "symbol": "add",
                        "inputs": {"a": 2, "b": 3},
                        "expect": {"return": {"equals": 6}},
                    },
                    {
                        "name": "快照缺失只读",
                        "path": "calc.py",
                        "kind": "ast_function",
                        "symbol": "add",
                        "inputs": {"a": 2, "b": 3},
                        "expect": {"snapshot": True},
                    },
                ],
                "options": {},
            }
            (root / "workbench.json").write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            with contextlib.redirect_stdout(io.StringIO()):
                validate_rc = workbench.main([
                    "validate", "workbench.json", "--root", str(root)
                ])
            with contextlib.redirect_stdout(io.StringIO()) as captured:
                rc = workbench.main([
                    "run", "workbench.json", "--root", str(root), "--format", "json",
                    "--no-snapshot-write",
                ])

        payload = json.loads(captured.getvalue())
        self.assertEqual(validate_rc, 0)
        self.assertEqual(rc, 1)
        self.assertEqual(payload["schema_version"], "workbench-run-v1")
        self.assertEqual(payload["manifest"], "外部 CI 工作区")
        self.assertFalse(payload["snapshot_writes_enabled"])
        self.assertEqual(payload["summary"], {"total": 3, "passed": 1, "failed": 2})
        self.assertEqual(
            [item["status"] for item in payload["results"]],
            ["passed", "failed", "failed"],
        )
        self.assertTrue(payload["results"][0]["checks"][0]["passed"])
        self.assertFalse((root / "snapshots" / "快照缺失只读.snapshot.json").exists())
        self.assertEqual(workbench.ROOT, ROOT)
        self.assertEqual(paths.ROOT, ROOT)

    def test_workbench_junit_file_counts_entry_exceptions_as_errors(self):
        """JUnit 文件写入原子路径，异常逐例隔离并计入 errors。"""
        import xml.etree.ElementTree as ET

        manifest_data = {
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "CI XML", "refs": [],
            "entries": [
                {"name": "passed", "path": "calc.py", "kind": "ast_function", "symbol": "add"},
                {"name": "异常例", "path": "calc.py", "kind": "ast_function", "symbol": "add"},
            ],
            "options": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text("def add():\n    return 1\n", encoding="utf-8")
            (root / "workbench.json").write_text(
                json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8"
            )
            with mock.patch.object(
                harness,
                "run_scenario",
                side_effect=[
                    {"passed": True, "run_dir": "run-1", "checks": [], "report": {}},
                    RuntimeError("simulated crash\x00"),
                ],
            ), contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                rc = workbench.main([
                    "run", "workbench.json", "--root", str(root),
                    "--format", "junit", "--output", "test-results/reelcase.xml",
                ])
            report_path = root / "test-results" / "reelcase.xml"
            report = ET.parse(report_path).getroot()

        self.assertEqual(rc, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("报告已写入", stderr.getvalue())
        self.assertEqual(report.tag, "testsuite")
        self.assertEqual(report.attrib["tests"], "2")
        self.assertEqual(report.attrib["failures"], "0")
        self.assertEqual(report.attrib["errors"], "1")
        self.assertEqual(report.find("testcase[@name='passed']").findall("*"), [])
        error = report.find("testcase[@name='异常例']/error")
        self.assertIsNotNone(error)
        self.assertIn("simulated crash", error.text)
        self.assertIn("\ufffd", error.text)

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

    def test_heal_loop_fixes_failed_case_with_ai(self):
        """生成自愈：首轮回放失败后应回喂 AI 修复 inputs 并重放通过。"""
        import json

        import bridge
        from reelcase import aiconfig

        replies = [
            json.dumps({"cases": [{
                "name": "smoke_add", "file": "calc.py", "symbol": "add",
                "inputs": {"a": "not-a-number", "b": 3},
                "expect": {"logs_none": ["Traceback"]},
            }]}),
            json.dumps({"fixes": [{"name": "smoke_add", "inputs": {"a": 2, "b": 3}}],
                        "drop": []}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "calc.py"
            source.write_text("def add(a: int, b: int) -> int:\n    return a + b\n",
                              encoding="utf-8")
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model"
            )
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", side_effect=replies):
                result = bridge.cmd_blackbox_generate_workbench({"root": tmp})
            self.assertTrue(result["verified"])
            self.assertEqual(result["entries"], ["smoke_add"])
            self.assertEqual(result["heal"]["rounds_used"], 1)
            per_case = {item["name"]: item for item in result["heal"]["per_case"]}
            self.assertTrue(per_case["smoke_add"]["passed"])
            self.assertEqual(per_case["smoke_add"]["rounds"], 1)
            self.assertEqual(result["heal"]["dropped"], [])
            data = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["inputs"], {"a": 2, "b": 3})

    def test_heal_loop_drops_unfixable_case(self):
        """自愈轮数用尽仍失败、且 AI 无法给出修复时，Case 应被放弃且不写盘。"""
        import json

        import bridge
        from reelcase import aiconfig

        replies = [
            json.dumps({"cases": [{
                "name": "smoke_add", "file": "calc.py", "symbol": "add",
                "inputs": {"a": "not-a-number", "b": 3},
                "expect": {"logs_none": ["Traceback"]},
            }]}),
            json.dumps({"fixes": [], "drop": []}),
            json.dumps({"fixes": [], "drop": []}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "calc.py"
            source.write_text("def add(a: int, b: int) -> int:\n    return a + b\n",
                              encoding="utf-8")
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model"
            )
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", side_effect=replies):
                with self.assertRaises(ValueError) as ctx:
                    bridge.cmd_blackbox_generate_workbench({"root": tmp})
            self.assertIn("全部未通过", str(ctx.exception))
            self.assertFalse((Path(tmp) / "workbench.json").is_file())

    def test_generate_case_auto_includes_refs_for_module_globals(self):
        """选中方法草稿：函数引用模块级符号时应自动补 include_refs。"""
        import json

        import bridge

        source_code = (
            "PREFIX = 'reelcase-'" + chr(10)
            + "def tag(name: str) -> str:" + chr(10)
            + "    return PREFIX + name" + chr(10)
        )
        manifest_data = {
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "auto refs test",
            "refs": [],
            "entries": [{
                "name": "seed", "path": "calc.py", "kind": "ast_function",
                "symbol": "add", "inputs": {"a": 1}, "input_order": ["a"],
                "expect": {"logs_none": ["Traceback"]},
            }],
            "options": {"timeout": 30},
        }
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "calc.py").write_text(source_code, encoding="utf-8")
            manifest = Path(tmp) / "workbench.json"
            manifest.write_text(json.dumps(manifest_data), encoding="utf-8")
            result = bridge.cmd_blackbox_generate_case({
                "root": tmp, "path": str(Path(tmp) / "calc.py"),
                "symbol": "tag", "manifest": str(manifest),
            })
        self.assertTrue(result["auto_included_refs"])
        self.assertTrue(result["entry"]["include_refs"])


class CaseDriftTest(unittest.TestCase):
    """v0.7.0 Case diffing：源码 SHA 基线漂移检测与重登记。"""

    def tearDown(self):
        paths.set_root(ROOT)
        from reelcase.blackbox import workbench as wb_mod
        wb_mod.ROOT = ROOT
        wb_mod.REFS_FILE = ROOT / "refs.json"
        wb_mod.DEFAULT_MANIFEST = ROOT / "workbench.json"

    def _make_project(self, root: Path, body: str = "    return n * 2") -> Path:
        import bridge  # noqa: PLC0415

        root.mkdir(parents=True, exist_ok=True)
        (root / "lib.py").write_text(
            f"def scale(n):\n{body}\n", encoding="utf-8"
        )
        manifest = root / "workbench.json"
        manifest.write_text(json.dumps({
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "drift-wb",
            "refs": [],
            "entries": [{
                "name": "scale", "path": "lib.py", "kind": "ast_function",
                "symbol": "scale", "inputs": {"n": 4},
                "source_sha256": bridge._file_sha256(root / "lib.py"),
            }],
            "options": {"timeout": 30},
        }, ensure_ascii=False), encoding="utf-8")
        return manifest

    def test_drift_status_ok_then_drifted_then_resync(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self._make_project(root)
            result = bridge.cmd_blackbox_case_drift({"root": str(root)})
            self.assertEqual(result["entries"][0]["status"], "ok")
            self.assertEqual(result["updated"], [])

            (root / "lib.py").write_text("def scale(n):\n    return n * 3\n", encoding="utf-8")
            result = bridge.cmd_blackbox_case_drift({"root": str(root)})
            self.assertEqual(result["entries"][0]["status"], "drifted")
            self.assertEqual(result["updated"], [])
            self.assertNotEqual(
                result["entries"][0]["current"], result["entries"][0]["baseline"]
            )

            result = bridge.cmd_blackbox_case_drift({"root": str(root), "resync": True})
            self.assertEqual(result["updated"], ["scale"])
            self.assertTrue(result["backup"])
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(
                data["entries"][0]["source_sha256"],
                bridge._file_sha256(root / "lib.py"),
            )
            result = bridge.cmd_blackbox_case_drift({"root": str(root)})
            self.assertEqual(result["entries"][0]["status"], "ok")

    def test_no_baseline_and_missing_statuses(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "present.py").write_text("def a():\n    return 1\n", encoding="utf-8")
            root.mkdir(exist_ok=True)
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "drift-wb",
                "refs": [],
                "entries": [
                    {"name": "old_case", "path": "present.py", "kind": "ast_function",
                     "symbol": "a", "inputs": {}},
                    {"name": "gone_case", "path": "absent.py", "kind": "ast_function",
                     "symbol": "a", "inputs": {}},
                ],
                "options": {"timeout": 30},
            }, ensure_ascii=False), encoding="utf-8")
            result = bridge.cmd_blackbox_case_drift({"root": str(root)})
            statuses = {e["name"]: e["status"] for e in result["entries"]}
            self.assertEqual(statuses["old_case"], "no-baseline")
            self.assertEqual(statuses["gone_case"], "missing")

    def test_record_case_registered_in_handlers(self):
        """回归：blackbox_record_case 必须注册进 HANDLERS（v0.4.0 曾漏注册导致 UI 报未知命令）。"""
        import bridge  # noqa: PLC0415
        self.assertIn("blackbox_record_case", bridge.HANDLERS)
        self.assertIn("blackbox_case_drift", bridge.HANDLERS)
        self.assertIn("blackbox_coverage", bridge.HANDLERS)

    def test_ai_profile_falls_back_to_vscode_settings(self):
        """v0.10.0：配置面板无生效配置档时，reelcase.ai.* 设置兜底构造临时配置档。"""
        import bridge  # noqa: PLC0415
        from reelcase import aiconfig
        # ① 完整 ai_settings → 临时 profile（分层模型生效）
        p = bridge._profile_from_settings({
            "ai_settings": {"base_url": "http://127.0.0.1:9/v1", "model": "m1",
                            "api_key": "k", "planner_model": "m0"},
        })
        self.assertIsNotNone(p)
        self.assertEqual(p.name, "vscode-settings")
        self.assertEqual(p.model_for("planner"), "m0")
        self.assertEqual(p.model_for("generator"), "m1")
        # ② 缺 model / 缺 base_url / 没有 ai_settings → None
        self.assertIsNone(bridge._profile_from_settings(
            {"ai_settings": {"base_url": "http://x/v1"}}))
        self.assertIsNone(bridge._profile_from_settings(
            {"ai_settings": {"model": "m"}}))
        self.assertIsNone(bridge._profile_from_settings({}))
        self.assertIsNone(bridge._profile_from_settings({"ai_settings": "bad"}))
        # ③ _require_ai_profile：配置面板配置档优先，设置只兜底
        cfg = aiconfig.AIConfig(
            active="panel",
            profiles={"panel": aiconfig.AIProfile(
                name="panel", base_url="http://panel/v1", model="pm")},
        )
        got = bridge._require_ai_profile(
            cfg, {"ai_settings": {"base_url": "http://s/v1", "model": "sm"}})
        self.assertEqual(got.base_url, "http://panel/v1")
        # ④ 两边都没有 → ValueError，且报错里两种配置方式都可操作
        with self.assertRaises(ValueError) as ctx:
            bridge._require_ai_profile(aiconfig.AIConfig(), {})
        msg = str(ctx.exception)
        self.assertIn("Reelcase: 配置 AI 后端", msg)
        self.assertIn("reelcase.ai.baseUrl", msg)

    def test_heal_stub_rewrites_broken_stub(self):
        """v0.11.0 Mock 层自愈：坏桩回放失败 → AI 重写桩 → 备份原桩 → 重放通过。"""
        import json

        import bridge
        from reelcase import aiconfig

        broken_stub = (
            "class _Stub:\n"
            "    def __init__(self):\n"
            "        self.client = self\n"
            "    def fetch(self):\n"
            "        return 'oops'\n"
            "\n"
            "def make_self(args):\n"
            "    return _Stub()\n"
        )
        good_stub = (
            "class _Stub:\n"
            "    def __init__(self):\n"
            "        self.client = self\n"
            "    def fetch(self):\n"
            "        return {'name': 'ok'}\n"
            "\n"
            "def make_self(args):\n"
            "    return _Stub()\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text(
                "class Client:\n"
                "    def load_name(self):\n"
                "        return self.client.fetch()['name']\n",
                encoding="utf-8",
            )
            stub_dir = root / "blackbox_stubs"
            stub_dir.mkdir()
            stub_path = stub_dir / "self_t1.py"
            stub_path.write_text(broken_stub, encoding="utf-8")
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "heal-stub-wb",
                "refs": [],
                "entries": [{
                    "name": "t1", "path": "app.py", "kind": "ast_function",
                    "symbol": "load_name", "inputs": {},
                    "expect": {"logs_none": ["Traceback"]},
                    "deps": {"self": {
                        "kind": "factory",
                        "module": "blackbox_stubs/self_t1.py",
                        "factory": "make_self", "args": {},
                    }},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model")
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", return_value=good_stub):
                result = bridge.cmd_blackbox_heal_stub({
                    "root": tmp, "manifest": str(manifest), "name": "t1",
                })
            self.assertTrue(result["passed"], result["final_error"])
            self.assertGreaterEqual(result["rounds_used"], 1)
            self.assertTrue(stub_path.read_text(encoding="utf-8").strip().startswith("class _Stub"))
            self.assertIn("fetch", stub_path.read_text(encoding="utf-8"))
            self.assertTrue(result["backup"] and Path(result["backup"]).is_file())
            self.assertIn("'oops'", Path(result["backup"]).read_text(encoding="utf-8"))

    def test_heal_stub_requires_factory_stub(self):
        """没有 deps.self.factory 的 Case 不适用桩自愈，报错可操作。"""
        import bridge

        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "wb", "refs": [],
                "entries": [{
                    "name": "plain", "path": "calc.py", "kind": "ast_function",
                    "symbol": "add", "inputs": {"a": 1, "b": 2},
                }],
            }), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                bridge.cmd_blackbox_heal_stub({
                    "root": tmp, "manifest": str(manifest), "name": "plain",
                })
            self.assertIn("没有 self 替身桩", str(ctx.exception))

    # ---------- v0.12.0 Re-bless（采纳实际输出） ----------

    def _bless_workspace(self, tmp: str, body: str) -> Path:
        root = Path(tmp)
        (root / "calc.py").write_text(body, encoding="utf-8")
        manifest = root / "workbench.json"
        manifest.write_text(json.dumps({
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "bless-wb", "refs": [],
            "entries": [{
                "name": "t1", "path": "calc.py", "kind": "ast_function",
                "symbol": "get_value", "inputs": {},
                "expect": {"return": {"equals": None}},
            }],
        }, ensure_ascii=False), encoding="utf-8")
        return manifest

    def test_bless_adopts_actual_return(self):
        """Re-bless：断言过期（equals=None 实际返回 42）→ 采纳实际值并写盘备份。"""
        import bridge

        with tempfile.TemporaryDirectory() as tmp:
            manifest = self._bless_workspace(tmp, "def get_value():\n    return 42\n")
            result = bridge.cmd_blackbox_bless_case({
                "root": tmp, "manifest": str(manifest), "name": "t1",
            })
            self.assertTrue(result["blessed"], result.get("reason"))
            self.assertIn("expect.return.equals", " ".join(result["changes"]))
            self.assertEqual(result["actual_return"], 42)
            self.assertTrue(result["backup"] and Path(result["backup"]).is_file())
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["expect"]["return"], {"equals": 42})
            # 复跑应通过
            _, harness, wb = bridge._bb_context({"root": tmp, "manifest": str(manifest)})
            resolved = wb.validate_manifest(json.loads(manifest.read_text(encoding="utf-8")))
            entry = resolved["entries"][0]
            self.assertTrue(bridge._replay_wb_entry(wb, harness, resolved, entry)["passed"])

    def test_bless_is_noop_when_already_passing(self):
        """Re-bless：回放已通过时拒绝采纳并说明，清单不动。"""
        import bridge

        with tempfile.TemporaryDirectory() as tmp:
            manifest = self._bless_workspace(tmp, "def get_value():\n    return None\n")
            before = manifest.read_text(encoding="utf-8")
            result = bridge.cmd_blackbox_bless_case({
                "root": tmp, "manifest": str(manifest), "name": "t1",
            })
            self.assertFalse(result["blessed"])
            self.assertIn("已通过", result["reason"])
            self.assertIsNone(result["backup"])
            self.assertEqual(manifest.read_text(encoding="utf-8"), before)

    def test_bless_rejects_exception_case(self):
        """Re-bless：回放异常时无输出可采纳。"""
        import bridge

        with tempfile.TemporaryDirectory() as tmp:
            manifest = self._bless_workspace(
                tmp, "def get_value():\n    raise ValueError('boom')\n")
            result = bridge.cmd_blackbox_bless_case({
                "root": tmp, "manifest": str(manifest), "name": "t1",
            })
            self.assertFalse(result["blessed"])
            self.assertIn("异常", result["reason"])
            self.assertIsNone(result["backup"])

    def test_bless_rebuilds_snapshot_baseline(self):
        """Re-bless：快照与基线不一致 → 重建基线文件并通过（清单无需变更）。"""
        import bridge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def get_value():\n    return {'v': 2}\n", encoding="utf-8")
            snapshots = root / "snapshots"
            snapshots.mkdir()
            (snapshots / "t1.snapshot.json").write_text(
                "{'v': 1}\n", encoding="utf-8")  # 过期基线
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "bless-wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "get_value", "inputs": {},
                    "expect": {"return": {"equals": {"v": 2}},
                               "snapshot": True},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            result = bridge.cmd_blackbox_bless_case({
                "root": tmp, "manifest": str(manifest), "name": "t1",
            })
            self.assertTrue(result["blessed"], result.get("reason"))
            self.assertTrue(result["snapshot_baseline"])
            baseline_text = (snapshots / "t1.snapshot.json").read_text(encoding="utf-8")
            self.assertIn('"v": 2', baseline_text)
            self.assertNotIn("'v': 1", baseline_text)  # 过期基线已被重建
            # expect.snapshot 不应残留 refresh 标志
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["expect"]["snapshot"], True)

    # ---------- v0.12.0 自然语言改 Case ----------

    def test_edit_case_updates_inputs_with_ai(self):
        """自然语言编辑：AI 返回修改后的入口 → 写盘备份 → 回放通过。"""
        import bridge
        from reelcase import aiconfig

        ai_entry = {
            "name": "t1", "inputs": {"name": "bob"},
            "expect": {"return": {"equals": "hi bob"}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "edit-wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "greet", "inputs": {"name": "alice"},
                    "expect": {"return": {"equals": "hi alice"}},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model")
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", return_value=json.dumps({
                        "mode": "edit", "entry": ai_entry})):
                result = bridge.cmd_blackbox_edit_case({
                    "root": tmp, "manifest": str(manifest), "name": "t1",
                    "instruction": "把 name 改成 bob",
                })
            self.assertTrue(result["passed"], result["final_error"])
            self.assertEqual(result["applied"]["mode"], "edit")
            self.assertTrue(result["backup"] and Path(result["backup"]).is_file())
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["inputs"], {"name": "bob"})
            self.assertEqual(data["entries"][0]["expect"]["return"], {"equals": "hi bob"})

    def test_edit_case_variant_appends_extends_entry(self):
        """自然语言编辑：AI 返回 variant → 追加 extends 变体并回放通过。"""
        import bridge
        from reelcase import aiconfig

        variant = {
            "name": "t1_none", "extends": "t1",
            "inputs": {"name": None},
            "expect": {"return": {"equals": "hi None"}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "edit-wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "greet", "inputs": {"name": "alice"},
                    "expect": {"return": {"equals": "hi alice"}},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model")
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", return_value=json.dumps({
                        "mode": "variant", "entry": variant})):
                result = bridge.cmd_blackbox_edit_case({
                    "root": tmp, "manifest": str(manifest), "name": "t1",
                    "instruction": "加一个 name 为 None 的变体",
                })
            self.assertTrue(result["passed"], result["final_error"])
            self.assertEqual(result["applied"]["mode"], "variant")
            self.assertEqual(result["applied"]["name"], "t1_none")
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(len(data["entries"]), 2)
            self.assertEqual(data["entries"][1]["extends"], "t1")
            self.assertEqual(data["entries"][1]["name"], "t1_none")

    def test_edit_case_reverts_when_replay_fails(self):
        """自然语言编辑：AI 改坏导致回放失败 → 清单保持原样（回放先于写盘，
        失败的修改永远不会落盘）。"""
        import bridge
        from reelcase import aiconfig

        bad_entry = {
            "name": "t1", "inputs": {"name": "bob"},
            "expect": {"return": {"equals": "完全不对的期望"}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "workbench.json"
            original = json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "edit-wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "greet", "inputs": {"name": "alice"},
                    "expect": {"return": {"equals": "hi alice"}},
                }],
            }, ensure_ascii=False)
            (Path(tmp) / "calc.py").write_text(
                "def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
            manifest.write_text(original, encoding="utf-8")
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model")
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", return_value=json.dumps({
                        "mode": "edit", "entry": bad_entry})):
                result = bridge.cmd_blackbox_edit_case({
                    "root": tmp, "manifest": str(manifest), "name": "t1",
                    "instruction": "改成错误的期望",
                    "rounds": 1,
                })
            self.assertFalse(result["passed"])
            self.assertFalse(result["reverted"])  # 从未落盘，无需回滚
            self.assertIsNone(result["backup"])
            self.assertEqual(
                json.loads(manifest.read_text(encoding="utf-8")),
                json.loads(original))
            self.assertEqual(result["attempts"][0]["error"], result["final_error"])

    def test_bless_and_edit_registered_in_handlers(self):
        """回归：v0.12.0 两个新命令必须注册进 HANDLERS。"""
        import bridge  # noqa: PLC0415
        self.assertIn("blackbox_bless_case", bridge.HANDLERS)
        self.assertIn("blackbox_edit_case", bridge.HANDLERS)
        self.assertIn("blackbox_snapshot_preview", bridge.HANDLERS)

    def test_snapshot_preview_returns_baseline_and_actual(self):
        """v0.13.0 原生 diff 数据源：返回基线与清洗后实际输出文本，不改盘。"""
        import bridge

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def get_value():\n    return {'v': 2}\n", encoding="utf-8")
            snapshots = root / "snapshots"
            snapshots.mkdir()
            (snapshots / "t1.snapshot.json").write_text(
                "{\n  \"v\": 1\n}\n", encoding="utf-8")  # 过期基线
            manifest = root / "workbench.json"
            before = json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "snap-wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "get_value", "inputs": {},
                    "expect": {"return": {"equals": {"v": 2}},
                               "snapshot": True},
                }],
            }, ensure_ascii=False)
            manifest.write_text(before, encoding="utf-8")
            result = bridge.cmd_blackbox_snapshot_preview({
                "root": tmp, "manifest": str(manifest), "name": "t1",
            })
            self.assertFalse(result["matches"])
            self.assertIn('"v": 1', result["baseline_text"])
            self.assertIn('"v": 2', result["actual_text"])
            self.assertTrue(Path(result["baseline_path"]).is_file())
            # 只读对比：清单与基线均未被改动
            self.assertEqual(
                json.loads(manifest.read_text(encoding="utf-8")),
                json.loads(before))
            self.assertIn('"v": 1',
                          (snapshots / "t1.snapshot.json").read_text(encoding="utf-8"))

    def test_snapshot_preview_requires_snapshot_expect(self):
        """没有快照断言的 Case 不能做快照对比，报错可操作。"""
        import bridge

        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "add", "inputs": {"a": 1, "b": 2},
                }],
            }), encoding="utf-8")
            (Path(tmp) / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n", encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                bridge.cmd_blackbox_snapshot_preview({
                    "root": tmp, "manifest": str(manifest), "name": "t1",
                })
            self.assertIn("expect.snapshot", str(ctx.exception))

    def test_drift_analyze_returns_ai_verdicts(self):
        """v0.11.0 漂移智能分析：drifted 条目交 AI 判行为是否变更并给建议动作。"""
        import json

        import bridge
        from reelcase import aiconfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def add(a: int, b: int) -> int:\n    return a + b + 1\n",
                encoding="utf-8",
            )
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "add", "inputs": {"a": 1, "b": 2},
                    "source_sha256": "a" * 64,
                }],
            }), encoding="utf-8")
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model")
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            chat_reply = json.dumps({"analyses": [{
                "name": "t1", "verdict": "behavior-changed",
                "reason": "加法多加了 1，返回值断言会失败", "action": "regenerate",
            }]})
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", return_value=chat_reply):
                result = bridge.cmd_blackbox_drift_analyze({
                    "root": tmp, "manifest": str(manifest),
                })
            self.assertEqual(result["drifted"], ["t1"])
            self.assertEqual(result["analyses"][0]["verdict"], "behavior-changed")
            self.assertEqual(result["analyses"][0]["action"], "regenerate")
            self.assertIn("regenerate 1 条", result["summary"])

    def test_drift_analyze_no_drift_short_circuits(self):
        """没有漂移时不调 AI，直接给出无需分析的结论。"""
        import bridge
        from reelcase import aiconfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n",
                encoding="utf-8",
            )
            from reelcase.blackbox import workbench as wb
            entry_sha = wb._sha256(root / "calc.py")
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": wb.SCHEMA_VERSION,
                "name": "wb", "refs": [],
                "entries": [{
                    "name": "t1", "path": "calc.py", "kind": "ast_function",
                    "symbol": "add", "inputs": {"a": 1, "b": 2},
                    "source_sha256": entry_sha,
                }],
            }), encoding="utf-8")
            with mock.patch.object(aiconfig, "chat") as chat_mock:
                result = bridge.cmd_blackbox_drift_analyze({
                    "root": tmp, "manifest": str(manifest),
                })
            chat_mock.assert_not_called()
            self.assertEqual(result["analyses"], [])
            self.assertIn("无需分析", result["summary"])

    def test_triage_failures_returns_categorized_advice(self):
        """v0.11.0 失败一键分诊：失败明细交 AI 归类根因并给建议动作。"""
        import json

        import bridge
        from reelcase import aiconfig

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calc.py").write_text(
                "def add(a: int, b: int) -> int:\n    return a + b\n",
                encoding="utf-8",
            )
            profile = aiconfig.AIProfile(
                name="test", base_url="http://stub.invalid", model="stub-model")
            cfg = mock.Mock()
            cfg.active_profile.return_value = profile
            chat_reply = json.dumps({
                "summary": "两条失败都属替身语义问题，建议先跑桩自愈。",
                "per_case": [
                    {"name": "t1", "category": "stub", "cause": "make_self 返回类型不对",
                     "suggested_action": "用桩自愈（AI Heal Case Stub）修 make_self 后重放"},
                    {"name": "t2", "category": "input", "cause": "输入含 None 但源码不受理",
                     "suggested_action": "重生成 Case 输入"},
                ],
            })
            with mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                    mock.patch.object(aiconfig, "chat", return_value=chat_reply):
                result = bridge.cmd_blackbox_triage_failures({
                    "root": tmp,
                    "failures": [
                        {"name": "t1", "path": "calc.py", "symbol": "add",
                         "detail": "TypeError: unsupported operand"},
                        {"name": "t2", "path": "calc.py", "symbol": "add",
                         "detail": "assert 3 == 5"},
                    ],
                })
            self.assertEqual(result["count"], 2)
            self.assertEqual(result["per_case"][0]["category"], "stub")
            self.assertIn("桩自愈", result["per_case"][0]["suggested_action"])

    def test_triage_failures_requires_failure_details(self):
        """没有失败明细时报错可操作。"""
        import bridge

        with self.assertRaises(ValueError) as ctx:
            bridge.cmd_blackbox_triage_failures({"failures": []})
        self.assertIn("failures", str(ctx.exception))

    def test_ai_heal_drift_triage_registered_in_handlers(self):
        """回归：三个 v0.11.0 AI 命令必须注册进 HANDLERS。"""
        import bridge  # noqa: PLC0415
        self.assertIn("blackbox_heal_stub", bridge.HANDLERS)
        self.assertIn("blackbox_drift_analyze", bridge.HANDLERS)
        self.assertIn("blackbox_triage_failures", bridge.HANDLERS)

    def test_manifest_accepts_source_sha256_and_stub_imports(self):
        data = {
            "schema_version": workbench.SCHEMA_VERSION, "name": "wb",
            "refs": [],
            "entries": [{
                "name": "e", "path": "a.py", "kind": "ast_function", "symbol": "f",
                "inputs": {}, "expect": {},
                "source_sha256": "a" * 64, "stub_imports": ["flask"],
            }],
        }
        workbench.validate_manifest(data)
        bad = {**data, "entries": [{**data["entries"][0], "stub_imports": [1]}]}
        with self.assertRaises(workbench.ManifestError):
            workbench.validate_manifest(bad)
        scene = scene_loader.validate({
            "schema_version": "v1", "name": "s",
            "target": {"path": "a.py", "kind": "ast_function", "symbol": "f",
                       "stub_imports": ["flask"]},
        })
        self.assertEqual(scene["target"]["stub_imports"], ["flask"])
        with self.assertRaises(scene_loader.SchemaError):
            scene_loader.validate({
                "schema_version": "v1", "name": "s",
                "target": {"path": "a.py", "kind": "subprocess", "stub_imports": ["flask"]},
            })


class CoverageTest(unittest.TestCase):
    """v0.7.0 覆盖率闭环：sys.settrace 进程内统计目标函数行覆盖。"""

    def tearDown(self):
        paths.set_root(ROOT)
        from reelcase.blackbox import workbench as wb_mod
        wb_mod.ROOT = ROOT
        wb_mod.REFS_FILE = ROOT / "refs.json"
        wb_mod.DEFAULT_MANIFEST = ROOT / "workbench.json"

    def test_bridge_coverage_measures_line_coverage(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib.py").write_text(
                "def scale(n):\n"
                "    return n * 2\n"
                "\n"
                "def grade(score):\n"
                "    if score >= 90:\n"
                "        return 'A'\n"
                "    return 'B'\n",
                encoding="utf-8",
            )
            (root / "framework_config.json").write_text(json.dumps({
                "runs_dir": "runs", "redact_patterns": [], "redaction_placeholder": "<REDACTED>",
                "default_timeout": 30, "factory_allowlist": [],
                "vcr": {"py_deps_dir": "", "default_mode": "replay", "cassettes_dir": "cassettes"},
            }), encoding="utf-8")
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "cov-wb",
                "refs": [],
                "entries": [
                    {"name": "scale", "path": "lib.py", "kind": "ast_function",
                     "symbol": "scale", "inputs": {"n": 4}},
                    {"name": "grade", "path": "lib.py", "kind": "ast_function",
                     "symbol": "grade", "inputs": {"score": 50}},
                ],
                "options": {"timeout": 30},
            }, ensure_ascii=False), encoding="utf-8")
            result = bridge.cmd_blackbox_coverage({"root": str(root)})
            self.assertEqual(result["schema_version"], "coverage-v1")
            items = {e["name"]: e for e in result["entries"]}
            self.assertEqual(items["scale"]["status"], "measured")
            self.assertEqual(items["scale"]["percent"], 100)
            self.assertEqual(items["grade"]["percent"], 75, json.dumps(items["grade"]))
            self.assertEqual(items["grade"]["missing_lines"], [6])
            self.assertEqual(result["summary"]["measured"], 2)
            self.assertEqual(result["summary"]["average_percent"], 88)

    def test_coverage_skips_scenario_backend(self):
        import bridge  # noqa: PLC0415
        from reelcase.blackbox import coverage_run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "cov-skip",
                "refs": [],
                "entries": [
                    {"name": "sub", "path": "gone.py", "kind": "subprocess", "argv": []},
                ],
                "options": {"timeout": 30},
            }, ensure_ascii=False), encoding="utf-8")
            result = coverage_run.run_manifest_coverage(str(manifest), str(root))
            self.assertEqual(result["entries"][0]["status"], "skipped")
            self.assertIn("不统计", result["entries"][0]["reason"])
            self.assertIsNone(result["summary"]["average_percent"])


class TolerantRecordingTest(unittest.TestCase):
    """v0.7.0 录制去侵入：顶层 import 缺失时桩模块顶住录制，转 Case 后回放一致。"""

    def tearDown(self):
        paths.set_root(ROOT)
        from reelcase.blackbox import workbench as wb_mod
        wb_mod.ROOT = ROOT
        wb_mod.REFS_FILE = ROOT / "refs.json"
        wb_mod.DEFAULT_MANIFEST = ROOT / "workbench.json"

    def test_tolerant_record_stub_convert_and_replay(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "flaky_dep_mod.py").write_text(
                "import http_extra\n"
                "\n"
                "def width(s, pad_to=1):\n"
                "    http_extra.pad(s)\n"
                "    return len(s) + pad_to\n",
                encoding="utf-8",
            )
            out = root / "workbench.recordings.jsonl"
            record = recorder.record_once(
                str(root / "flaky_dep_mod.py"), "width",
                args=("ab",), kwargs={"pad_to": 2}, out=out, tolerant=True,
            )
            self.assertTrue(record["replayable"], record["warnings"])
            self.assertEqual(record["stubbed_imports"], ["http_extra"])
            self.assertTrue(any("桩" in w for w in record["warnings"]))
            self.assertEqual(record["return_value"], 4)
            self.assertEqual(record["inputs"], {"s": "ab", "pad_to": 2})

            (root / "framework_config.json").write_text(json.dumps({
                "runs_dir": "runs", "redact_patterns": [], "redaction_placeholder": "<REDACTED>",
                "default_timeout": 30, "factory_allowlist": [],
                "vcr": {"py_deps_dir": "", "default_mode": "replay", "cassettes_dir": "cassettes"},
            }), encoding="utf-8")
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION, "name": "stub-wb",
                "refs": [], "entries": [], "options": {"timeout": 30},
            }, ensure_ascii=False), encoding="utf-8")
            result = bridge.cmd_blackbox_record_case({"root": str(root)})
            self.assertEqual(result["added"], ["record_width"], json.dumps(result["dropped"]))
            data = json.loads(manifest.read_text(encoding="utf-8"))
            entry = data["entries"][0]
            self.assertEqual(entry["stub_imports"], ["http_extra"])
            self.assertTrue(entry.get("source_sha256"))
            # 回放侧装同一批桩，行为与录制一致 → 全绿
            with contextlib.redirect_stdout(io.StringIO()) as captured:
                rc = workbench.cmd_run(str(manifest))
            self.assertEqual(rc, 0, captured.getvalue())

    def test_tolerant_false_still_requires_importable_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "mod.py"
            module.write_text("import http_extra\ndef f():\n    return 1\n", encoding="utf-8")
            with self.assertRaises(ModuleNotFoundError):
                recorder.record_once(str(module), "f", args=(), out=Path(tmp) / "rec.jsonl")


class ClassMethodTest(unittest.TestCase):
    """v0.8.0：类体方法支持——抽取、self factory 替身自动生成与回放闭环。"""

    def tearDown(self):
        paths.set_root(ROOT)
        from reelcase.blackbox import workbench as wb_mod
        wb_mod.ROOT = ROOT
        wb_mod.REFS_FILE = ROOT / "refs.json"
        wb_mod.DEFAULT_MANIFEST = ROOT / "workbench.json"

    @staticmethod
    def _make_project(root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "service.py").write_text(
            "class Service:\n"
            "    def check(self, code):\n"
            "        if not self.enabled:\n"
            "            raise RuntimeError('disabled')\n"
            "        return code * 2\n",
            encoding="utf-8",
        )
        manifest = root / "workbench.json"
        manifest.write_text(json.dumps({
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "method-wb", "refs": [], "entries": [],
            "options": {"timeout": 30},
        }, ensure_ascii=False), encoding="utf-8")
        return manifest

    def test_generate_creates_self_stub_and_replays_green(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_project(root)
            result = bridge.cmd_blackbox_generate_case({
                "root": str(root), "manifest": str(root / "workbench.json"),
                "path": str(root / "service.py"), "symbol": "check",
            })
            entry = result["entry"]
            self.assertTrue(result["warning"])
            self.assertEqual(result["entry"]["deps"]["self"]["kind"], "factory")
            stub_rel = entry["deps"]["self"]["module"]
            self.assertTrue(stub_rel.startswith("blackbox_stubs/"))
            self.assertTrue((root / stub_rel).is_file())
            self.assertIn("source_sha256", entry)

            # 用户补全真实输入与期望后回放：Happy-Path 替身（enabled 真值）→ 返回 42
            manifest = root / "workbench.json"
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data["entries"][0]["inputs"] = {"code": 21}
            data["entries"][0]["expect"] = {"return": {"equals": 42}, "logs_none": ["Traceback"]}
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            paths.set_root(root)
            wb = bridge._bb_context({"root": str(root)})[2]
            wb.ROOT = Path(root)
            wb.DEFAULT_MANIFEST = root / "workbench.json"
            summary = bridge.cmd_blackbox_run_workbench({"root": str(root), "manifest": str(manifest)})
            self.assertEqual(summary["code"], 0, summary)
            self.assertIn("1/1", summary["stdout"])

    def test_method_with_module_level_class_gets_include_refs(self):
        """方法引用模块级异常类时自动补 include_refs（闭包含顶层 ClassDef）。"""
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.mkdir(parents=True, exist_ok=True)
            (root / "worker.py").write_text(
                "class Boom(Exception):\n"
                "    pass\n"
                "\n"
                "\n"
                "class Runner:\n"
                "    def guard(self, n):\n"
                "        if n < 0:\n"
                "            raise Boom('negative')\n"
                "        return n\n",
                encoding="utf-8",
            )
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION,
                "name": "m-wb", "refs": [], "entries": [],
                "options": {"timeout": 30},
            }, ensure_ascii=False), encoding="utf-8")
            result = bridge.cmd_blackbox_generate_case({
                "root": str(root), "manifest": str(manifest),
                "path": str(root / "worker.py"), "symbol": "guard",
            })
            self.assertTrue(result["auto_included_refs"])
            self.assertTrue(result["entry"]["include_refs"])

    def test_missing_symbol_still_raises_lookup_error(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_project(root)
            with self.assertRaises(ValueError) as ctx:
                bridge.cmd_blackbox_generate_case({
                    "root": str(root), "manifest": str(root / "workbench.json"),
                    "path": str(root / "service.py"), "symbol": "nope",
                })
            self.assertIn("nope", str(ctx.exception))

    def test_factory_allowlist_includes_blackbox_stubs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(scene_loader.factory_allowed("blackbox_stubs/self_x.py", root=root))
            self.assertFalse(scene_loader.factory_allowed("secrets/self_x.py", root=root))


class Version090Test(unittest.TestCase):
    """v0.9.0：生成 upsert 判重、DeclarativeSelf 声明式替身、extends 场景继承。"""

    def tearDown(self):
        paths.set_root(ROOT)
        from reelcase.blackbox import workbench as wb_mod
        wb_mod.ROOT = ROOT
        wb_mod.REFS_FILE = ROOT / "refs.json"
        wb_mod.DEFAULT_MANIFEST = ROOT / "workbench.json"

    @staticmethod
    def _make_project(root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "service.py").write_text(
            "class Service:\n"
            "    def check(self, code):\n"
            "        if not self.enabled:\n"
            "            raise RuntimeError('disabled')\n"
            "        return code * 2\n"
            "\n"
            "\n"
            "def plain(n):\n"
            "    return n + 1\n",
            encoding="utf-8",
        )
        manifest = root / "workbench.json"
        manifest.write_text(json.dumps({
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "v090-wb", "refs": [], "entries": [],
            "options": {"timeout": 30},
        }, ensure_ascii=False), encoding="utf-8")
        return manifest

    def test_duplicate_policy_error_reports_without_writing(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self._make_project(root)
            first = bridge.cmd_blackbox_generate_case({
                "root": str(root), "manifest": str(manifest),
                "path": str(root / "service.py"), "symbol": "check",
            })
            self.assertFalse(first["duplicate"])
            second = bridge.cmd_blackbox_generate_case({
                "root": str(root), "manifest": str(manifest),
                "path": str(root / "service.py"), "symbol": "check",
            })
            self.assertTrue(second["duplicate"])
            self.assertEqual(second["existing"]["name"], first["name"])
            self.assertTrue(second["suggested_variant"].startswith("auto_check"))
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(len(data["entries"]), 1)

    def test_duplicate_policy_variant_and_overwrite(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self._make_project(root)
            first = bridge.cmd_blackbox_generate_case({
                "root": str(root), "manifest": str(manifest),
                "path": str(root / "service.py"), "symbol": "check",
            })
            variant = bridge.cmd_blackbox_generate_case({
                "root": str(root), "manifest": str(manifest),
                "path": str(root / "service.py"), "symbol": "check",
                "duplicate_policy": "variant",
            })
            self.assertFalse(variant["duplicate"])
            self.assertNotEqual(variant["name"], first["name"])
            self.assertEqual(variant["name"], first["name"] + "_2")
            # v0.17.5：覆盖会先回放验证草稿，这里只验证覆盖机制本身，
            # 故把回放固定为通过；真实草稿不合格时会被拒绝且清单不变。
            with mock.patch.object(bridge, "_zero_write_replay_config",
                                   return_value=contextlib.nullcontext({})), \
                 mock.patch.object(bridge, "_replay_wb_entry",
                                   return_value={"passed": True}):
                overwrite = bridge.cmd_blackbox_generate_case({
                    "root": str(root), "manifest": str(manifest),
                    "path": str(root / "service.py"), "symbol": "check",
                    "duplicate_policy": "overwrite",
                })
            self.assertTrue(overwrite["replaced"])
            self.assertEqual(overwrite["name"], first["name"])
            self.assertTrue(Path(overwrite["backup"]).is_file())
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(len(data["entries"]), 2)

    def test_declarative_self_stub_channels(self):
        import importlib.util  # noqa: PLC0415
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_project(root)
            result = bridge.cmd_blackbox_generate_case({
                "root": str(root), "manifest": str(root / "workbench.json"),
                "path": str(root / "service.py"), "symbol": "check",
            })
            stub_path = Path(result["self_stub"]["path"])
            spec = importlib.util.spec_from_file_location("_v090_stub", stub_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            # attrs：点分路径设字面量 + threading.Lock 特殊值
            stub = module.make_self({"attrs": {"enabled": True, "config.deadline": 5, "lock": "threading.Lock"}})
            self.assertTrue(stub.enabled)
            self.assertEqual(stub.config.deadline, 5)
            self.assertTrue(stub.lock.acquire(blocking=False))
            stub.lock.release()

            # returns：JSON 返回值，深拷贝防共享可变状态
            stub2 = module.make_self({"returns": {"_get_service": {"a": [1]}}})
            got = stub2._get_service()
            self.assertEqual(got, {"a": [1]})
            got["a"].append(2)
            self.assertEqual(stub2._get_service(), {"a": [1]})

            # raise：内置异常类型 + 校验
            stub3 = module.make_self({"raise": {"_smoke": {"type": "ValueError", "message": "boom"}}})
            with self.assertRaises(ValueError):
                stub3._smoke()
            with self.assertRaises(ValueError):
                module.make_self({"raise": {"x": {"type": "NotAnError"}}})

            # 未声明访问回退嵌套替身（调用返回 status=200 响应对象）
            fallback = module.make_self({})
            self.assertEqual(fallback.anything().status, 200)

    def test_extends_resolution_and_replay(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self._make_project(root)
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data["entries"] = [
                {
                    "name": "base_plain", "path": "service.py", "kind": "ast_function",
                    "symbol": "plain", "inputs": {"n": 1},
                    "expect": {"return": {"equals": 2}, "logs_none": ["Traceback"]},
                },
                {
                    "name": "variant_plain", "extends": "base_plain",
                    "inputs": {"n": 41},
                    "expect": {"return": {"equals": 42}},
                },
            ]
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            paths.set_root(root)
            wb = bridge._bb_context({"root": str(root)})[2]
            wb.ROOT = Path(root)
            wb.DEFAULT_MANIFEST = manifest
            summary = bridge.cmd_blackbox_run_workbench({"root": str(root), "manifest": str(manifest)})
            self.assertEqual(summary["code"], 0, summary)
            self.assertIn("2/2", summary["stdout"])

            # 变体在解析后继承 logs_none 且标记 extends
            loaded = wb.load_manifest(manifest)
            variant = next(e for e in loaded["entries"] if e["name"] == "variant_plain")
            self.assertEqual(variant["expect"]["logs_none"], ["Traceback"])
            self.assertEqual(variant["extends"], "base_plain")

    def test_extends_validation_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self._make_project(root)
            data = json.loads(manifest.read_text(encoding="utf-8"))
            # 缺失基条目
            data["entries"] = [{"name": "orphan", "extends": "ghost", "inputs": {}}]
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(workbench.ManifestError) as ctx:
                workbench.load_manifest(manifest)
            self.assertIn("目标不存在", str(ctx.exception))
            # 循环引用
            data["entries"] = [
                {"name": "a", "extends": "b", "path": "service.py", "kind": "ast_function",
                 "symbol": "plain", "inputs": {}, "expect": {}},
                {"name": "b", "extends": "a", "inputs": {}},
            ]
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(workbench.ManifestError) as ctx:
                workbench.load_manifest(manifest)
            self.assertIn("循环引用", str(ctx.exception))

    def test_validate_keeps_variant_structure_intact(self):
        """load/validate 给消费方解析条目，但不应破坏原始 extends 声明（写盘保护）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self._make_project(root)
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data["entries"] = [
                {
                    "name": "base_plain", "path": "service.py", "kind": "ast_function",
                    "symbol": "plain", "inputs": {"n": 1}, "expect": {"return": {"equals": 2}},
                },
                {"name": "variant_plain", "extends": "base_plain", "inputs": {"n": 41}},
            ]
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            loaded = workbench.load_manifest(manifest)
            self.assertEqual(len(loaded["entries"]), 2)
            self.assertEqual(loaded["entries"][1]["path"], "service.py")
            self.assertEqual(loaded["entries"][1]["kind"], "ast_function")


if __name__ == "__main__":
    unittest.main()


class RecorderTest(unittest.TestCase):
    """v0.4.0：真实调用录制 + golden master 快照断言 + 噪声掩码。"""

    def tearDown(self):
        paths.set_root(ROOT)
        from reelcase.blackbox import workbench as wb_mod
        wb_mod.ROOT = ROOT
        wb_mod.REFS_FILE = ROOT / "refs.json"
        wb_mod.DEFAULT_MANIFEST = ROOT / "workbench.json"

    def test_record_once_captures_inputs_and_return(self):
        with tempfile.TemporaryDirectory() as tmp:
            module_path = Path(tmp) / "calc.py"
            module_path.write_text(
                "def scale(n, factor=2, *, label=None):\n    return {'n': n * factor, 'label': label}\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "recordings.jsonl"
            record = recorder.record_once(str(module_path), "scale", args=(3,), kwargs={"label": "x"}, out=out)
            self.assertTrue(record["replayable"], record["warnings"])
            self.assertEqual(record["inputs"], {"n": 3, "factor": 2, "label": "x"})
            self.assertEqual(record["input_order"], ["n", "factor"])
            self.assertEqual(record["return_value"], {"n": 6, "label": "x"})
            self.assertIsNone(record["exception"])
            # out 文件有 1 行 JSONL
            self.assertEqual(len(recorder.load_recordings(out)), 1)

    def test_capture_marks_unserializable_args(self):
        class Thing:
            pass
        record = recorder.capture_call(lambda obj: 1, args=(Thing(),))
        self.assertFalse(record["replayable"])
        self.assertTrue(any("$repr" in str(w) or "不可 JSON 序列化" in w for w in record["warnings"]))
        self.assertEqual(record["inputs"]["obj"]["$repr"].startswith("<"), True)

    def test_bytes_args_survive_roundtrip(self):
        record = recorder.capture_call(lambda data: len(data), args=(b"\x89PNG",))
        self.assertTrue(record["replayable"], record["warnings"])
        self.assertEqual(record["inputs"]["data"], {"$bytes": base64.b64encode(b"\x89PNG").decode()})

    def test_decorator_records_real_call_only_once(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "recordings.jsonl"
            @recorder.record(out=out)
            def handle(payload):
                calls.append(payload)
                return payload.upper()
            self.assertEqual(handle("abc"), "ABC")
            self.assertEqual(calls, ["abc"])  # 装饰器不二次调用
            records = recorder.load_recordings(out)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["inputs"]["payload"], "abc")
            self.assertEqual(records[0]["return_value"], "ABC")

    def test_scrubbers_presets_and_custom(self):
        resolved, skipped = assertions.resolve_scrubbers(["timestamps", "uuids", {"pattern": r"secret-\d+", "replacement": "[X]"}])
        self.assertEqual(skipped, [])
        value = {
            "at": "2026-12-05T12:00:00Z",
            "id": "123e4567-e89b-12d3-a456-426614174000",
            "note": "secret-42",
            "deep": ["2026-12-05", "keep"],
        }
        scrubbed = assertions.apply_scrubbers(value, resolved)
        self.assertEqual(scrubbed["at"], "[TIMESTAMP]")
        self.assertEqual(scrubbed["id"], "[UUID]")
        self.assertEqual(scrubbed["note"], "[X]")
        self.assertEqual(scrubbed["deep"], ["[DATE]", "keep"])
        self.assertEqual(value["at"], "2026-12-05T12:00:00Z")  # 原值不变

    def test_snapshot_assertion_baseline_then_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp) / "snapshots"
            context = {"return_value": {"a": 1, "ts": "2026-12-05T00:00:00Z"}, "exception": None,
                       "snapshot": {"dir": snap_dir, "case": "demo_case", "scrubbers": assertions.resolve_scrubbers(["timestamps"])[0]}}
            checks = assertions.evaluate({"snapshot": True}, context)
            self.assertTrue(checks[0]["passed"], checks[0]["detail"])
            self.assertIn("基线已创建", checks[0]["detail"])
            baseline = snap_dir / "demo_case.snapshot.json"
            self.assertTrue(baseline.is_file())
            self.assertIn("[TIMESTAMP]", baseline.read_text(encoding="utf-8"))
            # 相同值 → PASS
            checks = assertions.evaluate({"snapshot": True}, context)
            self.assertTrue(checks[0]["passed"], checks[0]["detail"])
            # 值变化 → FAIL，diff 里含差异
            context2 = dict(context)
            context2["return_value"] = {"a": 2, "ts": "2026-12-05T00:00:00Z"}
            checks = assertions.evaluate({"snapshot": True}, context2)
            self.assertFalse(checks[0]["passed"])
            self.assertIn("不一致", checks[0]["detail"])
            # refresh=True → 重建基线并放行
            context3 = dict(context)
            context3["return_value"] = {"a": 2, "ts": "2026-12-05T00:00:00Z"}
            context3["snapshot"] = dict(context["snapshot"], refresh=True)
            checks = assertions.evaluate({"snapshot": True}, context3)
            self.assertTrue(checks[0]["passed"])
            self.assertIn("基线已重建", checks[0]["detail"])

    def test_snapshot_write_disabled_prevents_create_and_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp) / "snapshots"
            baseline = snap_dir / "ci_case.snapshot.json"
            context = {
                "return_value": {"value": 1},
                "exception": None,
                "snapshot": {
                    "dir": snap_dir,
                    "case": "ci_case",
                    "write_enabled": False,
                },
            }
            checks = assertions.evaluate({"snapshot": True}, context)
            self.assertFalse(checks[0]["passed"])
            self.assertIn("未创建", checks[0]["detail"])
            self.assertFalse(baseline.exists())

            snap_dir.mkdir()
            baseline.write_text('{"value": 0}\n', encoding="utf-8")
            original = baseline.read_text(encoding="utf-8")
            refresh_context = dict(context)
            refresh_context["return_value"] = {"value": 1}
            refresh_context["snapshot"] = dict(context["snapshot"], refresh=True)
            checks = assertions.evaluate({"snapshot": True}, refresh_context)
            self.assertFalse(checks[0]["passed"])
            self.assertIn("禁止刷新", checks[0]["detail"])
            self.assertEqual(baseline.read_text(encoding="utf-8"), original)

    def test_schema_accepts_snapshot_and_scrubbers(self):
        scene = scene_loader.validate({
            "schema_version": "v1", "name": "s", "target": {"path": "a.py", "kind": "ast_function", "symbol": "f"},
            "inputs": {"x": 1}, "input_order": ["x"],
            "expect": {"snapshot": {"refresh": False}, "logs_none": ["Traceback"]},
            "scrubbers": ["timestamps", {"pattern": "foo", "replacement": "[F]"}],
        })
        self.assertEqual(len(scene["scrubbers"]), 2)
        with self.assertRaises(scene_loader.SchemaError):
            scene_loader.validate({
                "schema_version": "v1", "name": "s", "target": {"path": "a.py", "kind": "ast_function", "symbol": "f"},
                "expect": {"snapshot": 3},
            })
        with self.assertRaises(scene_loader.SchemaError):
            scene_loader.validate({
                "schema_version": "v1", "name": "s", "target": {"path": "a.py", "kind": "ast_function", "symbol": "f"},
                "scrubbers": ["nope"],
            })

    def test_manifest_accepts_entry_and_options_scrubbers(self):
        data = {
            "schema_version": workbench.SCHEMA_VERSION, "name": "wb",
            "refs": [], "options": {"scrubbers": ["uuids"]},
            "entries": [{"name": "e", "path": "a.py", "kind": "ast_function", "symbol": "f",
                          "inputs": {}, "expect": {"snapshot": True}, "scrubbers": ["timestamps"]}],
        }
        workbench.validate_manifest(data)
        with self.assertRaises(workbench.ManifestError):
            workbench.validate_manifest({**data, "entries": [{**data["entries"][0], "scrubbers": ["bogus"]}]})

    def test_bridge_record_case_end_to_end(self):
        import bridge  # noqa: PLC0415
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app_mod.py").write_text(
                "def price(items):\n"
                "    total = sum(items)\n"
                "    return {'total': total, 'count': len(items)}\n",
                encoding="utf-8",
            )
            manifest_path = root / "workbench.json"
            manifest_path.write_text(json.dumps({
                "schema_version": workbench.SCHEMA_VERSION, "name": "wb", "refs": [], "entries": [],
                "options": {"timeout": 30},
            }, ensure_ascii=False), encoding="utf-8")
            (root / "framework_config.json").write_text(json.dumps({
                "runs_dir": "runs", "redact_patterns": [], "redaction_placeholder": "<REDACTED>",
                "default_timeout": 30, "factory_allowlist": [], "vcr": {"py_deps_dir": "", "default_mode": "replay", "cassettes_dir": "cassettes"},
            }), encoding="utf-8")
            recordings = root / "workbench.recordings.jsonl"
            recorder.record_once(str(root / "app_mod.py"), "price", args=([10, 20, 30],), out=recordings)
            result = bridge.cmd_blackbox_record_case({"root": str(root)})
            self.assertEqual(result["added"], ["record_price"], json.dumps(result["dropped"]))
            self.assertEqual(result["skipped"], [])
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["name"], "record_price")
            self.assertEqual(data["entries"][0]["inputs"], {"items": [10, 20, 30]})
            # dict 返回值 → snapshot 断言（标量才会 equals）
            self.assertEqual(data["entries"][0]["expect"]["snapshot"], True)
            # 复杂返回值走 snapshot 断言
            recorder.record_once(str(root / "app_mod.py"), "price", args=([1, 2],), out=recordings)
            result2 = bridge.cmd_blackbox_record_case({"root": str(root)})
            self.assertEqual(result2["added"], ["record_price_2"])
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][1]["expect"]["snapshot"], True)
            # 不可回放的录制被跳过
            recorder.capture_call(lambda: None)  # no-op，确保 capture_call 不写文件
            recordings.open("a", encoding="utf-8").write(json.dumps({"symbol": "bad", "replayable": False, "warnings": ["x"]}) + "\n")
            result3 = bridge.cmd_blackbox_record_case({"root": str(root)})
            self.assertEqual(result3["added"], [])
            self.assertEqual(len(result3["skipped"]), 1)


class DiffReplayTest(unittest.TestCase):
    """v0.5.0：新旧代码对比回放。"""

    def tearDown(self):
        paths.set_root(ROOT)
        from reelcase.blackbox import workbench as wb_mod
        wb_mod.ROOT = ROOT
        wb_mod.REFS_FILE = ROOT / "refs.json"
        wb_mod.DEFAULT_MANIFEST = ROOT / "workbench.json"

    @staticmethod
    def _make_project(root: Path, factor: int) -> None:
        root.mkdir(parents=True, exist_ok=True)
        (root / "lib.py").write_text(
            f"def scale(n):\n    return n * {factor}\n", encoding="utf-8"
        )
        (root / "workbench.json").write_text(json.dumps({
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "diff-wb",
            "refs": [],
            "entries": [{
                "name": "scale", "path": "lib.py", "kind": "ast_function",
                "symbol": "scale", "inputs": {"n": 5},
            }],
            "options": {"timeout": 30},
        }, ensure_ascii=False), encoding="utf-8")

    def test_replay_diff_reports_behavior_change(self):
        import os
        os.environ.setdefault("PYTHONUTF8", "1")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old_dir, new_dir = base / "old", base / "new"
            self._make_project(old_dir, 2)
            self._make_project(new_dir, 3)
            from reelcase.blackbox import diff_replay
            summary = diff_replay.replay_diff(
                str(old_dir / "workbench.json"), str(old_dir), str(new_dir)
            )
            self.assertEqual(summary["total"], 1)
            self.assertEqual(summary["counts"]["changed"], 1)
            self.assertEqual(summary["counts"]["unchanged"], 0)
            item = summary["items"][0]
            self.assertEqual(item["status"], "changed")
            self.assertIn("10", item["detail"])
            self.assertIn("15", item["detail"])
            # 行为差异 → 非零退出语义
            rc = diff_replay.cmd_diff(str(old_dir / "workbench.json"), str(old_dir), str(new_dir))
            self.assertEqual(rc, 1)

    def test_replay_diff_unchanged_when_same_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old_dir, new_dir = base / "old", base / "new"
            self._make_project(old_dir, 2)
            self._make_project(new_dir, 2)
            from reelcase.blackbox import diff_replay
            summary = diff_replay.replay_diff(
                str(old_dir / "workbench.json"), str(old_dir), str(new_dir)
            )
            self.assertEqual(summary["counts"]["unchanged"], 1)
            self.assertEqual(summary["counts"]["changed"], 0)
            rc = diff_replay.cmd_diff(str(old_dir / "workbench.json"), str(old_dir), str(new_dir))
            self.assertEqual(rc, 0)


class PytestPluginTest(unittest.TestCase):
    """v0.5.0：pytest 插件把清单 Case 暴露为 pytest item（子进程跑 pytest）。"""

    def setUp(self):
        try:
            import pytest  # noqa: F401
        except ImportError:
            self.skipTest("pytest 未安装")

    @staticmethod
    def _make_project(root: Path, factor: int) -> None:
        root.mkdir(parents=True, exist_ok=True)
        (root / "lib.py").write_text(
            f"def scale(n):\n    return n * {factor}\n", encoding="utf-8"
        )
        (root / "workbench.json").write_text(json.dumps({
            "schema_version": workbench.SCHEMA_VERSION,
            "name": "pytest-wb",
            "refs": [],
            "entries": [{
                "name": "scale", "path": "lib.py", "kind": "ast_function",
                "symbol": "scale", "inputs": {"n": 5},
                "expect": {"return": {"equals": 5 * factor}},
            }],
            "options": {"timeout": 30},
        }, ensure_ascii=False), encoding="utf-8")

    def _run_pytest(self, cwd: Path):
        import os
        import subprocess
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONUTF8"] = "1"
        env.pop("PYTEST_CURRENT_TEST", None)
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "reelcase.pytest_plugin",
             "--reelcase-manifest=workbench.json", "-v"],
            cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, timeout=180,
        )

    def test_manifest_cases_are_collected_and_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self._make_project(project, 2)
            proc = self._run_pytest(project)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("reelcase::scale", proc.stdout)

    def test_behavior_change_fails_pytest_with_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self._make_project(project, 2)
            (project / "lib.py").write_text(
                "def scale(n):\n    return n * 99\n", encoding="utf-8"
            )
            proc = self._run_pytest(project)
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
            self.assertIn("reelcase::scale", proc.stdout)
            self.assertIn("回放未通过", proc.stdout + proc.stderr)


class ReviewFixTest(unittest.TestCase):
    """FIX-core：P0/P1 修复的针对性回归（每个修复至少一条非 happy-only 验证）。"""

    def tearDown(self):
        paths.set_root(ROOT)
        workbench.ROOT = ROOT
        workbench.REFS_FILE = ROOT / "refs.json"
        workbench.DEFAULT_MANIFEST = ROOT / "workbench.json"

    # ---------- P0：VCR 重录不再先删旧 cassette ----------

    def test_version_matches_product(self):
        from reelcase import __version__
        pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(__version__, pkg["version"])

    @staticmethod
    def _fake_vcr(fail=False, payload=None):
        class FakeTape:
            play_count = 0
            play_counts = []

        class FakeVcr:
            def __init__(self):
                self.paths = []

            def use_cassette(self, path, record_mode=None):
                self.paths.append(Path(path))

                @contextlib.contextmanager
                def cm():
                    if fail:
                        raise RuntimeError("模拟录制失败")
                    yield FakeTape()
                    if payload is not None:
                        Path(path).write_text(payload, encoding="utf-8")

                return cm()

        return FakeVcr()

    def test_vcr_record_failure_preserves_old_cassette(self):
        from reelcase.blackbox import vcr_backend
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "cassettes" / "smoke.yaml"
            cassette.parent.mkdir()
            cassette.write_text("OLD CASSETTE\n", encoding="utf-8")
            fake = self._fake_vcr(fail=True)
            with mock.patch.object(vcr_backend, "_load_vcr", return_value=fake):
                ctx = vcr_backend.cassette_context("smoke", mode="record", root=tmp)
                with self.assertRaises(RuntimeError):
                    with ctx:
                        pass
            self.assertEqual(cassette.read_text(encoding="utf-8"), "OLD CASSETTE\n")
            # 录制目标必须是同目录临时文件，而不是原 cassette 本身。
            self.assertNotEqual(fake.paths[0], cassette)
            self.assertEqual(fake.paths[0].parent, cassette.parent)
            self.assertEqual(fake.paths[0].suffix, cassette.suffix)
            self.assertEqual(list(cassette.parent.glob("*.yaml")), [cassette])

    def test_vcr_record_success_replaces_atomically(self):
        from reelcase.blackbox import vcr_backend
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "cassettes" / "smoke.yaml"
            cassette.parent.mkdir()
            cassette.write_text("OLD CASSETTE\n", encoding="utf-8")
            fake = self._fake_vcr(payload="NEW CASSETTE\n")
            with mock.patch.object(vcr_backend, "_load_vcr", return_value=fake):
                with vcr_backend.cassette_context("smoke", mode="record", root=tmp):
                    pass
            self.assertEqual(cassette.read_text(encoding="utf-8"), "NEW CASSETTE\n")
            self.assertEqual(list(cassette.parent.iterdir()), [cassette])

    # ---------- P1：覆盖率 ----------

    def test_trace_run_restores_existing_sys_trace(self):
        from reelcase.blackbox import coverage_run

        def tracer(frame, event, arg):
            return tracer

        original = sys.gettrace()
        sys.settrace(tracer)
        try:
            coverage_run._trace_run(lambda: None, __file__, {})
            self.assertIs(sys.gettrace(), tracer)
            self.assertIs(threading.gettrace(), None)
        finally:
            sys.settrace(original)
            threading.settrace(None)

    def test_symbol_coverage_finds_class_method(self):
        from reelcase.blackbox import coverage_run
        source = (
            "class Service:\n"
            "    def check(self, n):\n"
            "        if n > 0:\n"
            "            return n\n"
            "        return 0\n"
        )
        cov = coverage_run._symbol_coverage(source, "check", {2: 1, 3: 1, 4: 1})
        self.assertEqual(cov["total"], 4)
        self.assertEqual(cov["covered"], 3)
        self.assertEqual(cov["percent"], 75)
        self.assertEqual(cov["missing_lines"], [5])

    # ---------- P1：workbench 路径 / extends / scenario ----------

    def test_check_target_ref_rejects_escaping_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            outside = Path(tmp) / "outside.py"
            outside.write_text("x = 1\n", encoding="utf-8")
            workbench.ROOT = root
            with self.assertRaises(workbench.ManifestError) as ctx:
                workbench._check_target_ref("../outside.py", [], False)
            self.assertIn("未登记", str(ctx.exception))
            refs = [{"id": "out", "path": str(outside),
                     "sha256": workbench._sha256(outside)}]
            record = workbench._check_target_ref("../outside.py", refs, False)
            self.assertFalse(record["mismatch"])
            (root / "inside.py").write_text("x = 2\n", encoding="utf-8")
            self.assertIsNone(workbench._check_target_ref("inside.py", [], False))

    def test_extends_empty_dict_clears_inherited_fields(self):
        base = {
            "name": "base", "path": "lib.py", "kind": "ast_function", "symbol": "f",
            "inputs": {"a": 1, "b": 2},
            "expect": {"logs_none": ["Traceback"], "return": {"equals": 1}},
            "deps": {"fake": {"kind": "return", "value": 1}},
        }
        variant = {
            "name": "variant", "extends": "base",
            "inputs": {}, "expect": {}, "deps": {},
        }
        resolved = workbench.resolve_extends([base, variant])
        self.assertEqual(resolved[1]["inputs"], {})
        self.assertEqual(resolved[1]["expect"], {})
        self.assertEqual(resolved[1]["deps"], {})
        self.assertEqual(resolved[1]["path"], "lib.py")
        self.assertEqual(resolved[0]["inputs"], {"a": 1, "b": 2})

    def test_scenario_entry_scrubbers_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib.py").write_text("def f():\n    return 1\n", encoding="utf-8")
            scene = {
                "schema_version": "v1", "name": "s",
                "target": {"path": "lib.py", "kind": "ast_function", "symbol": "f"},
            }
            (root / "scene.json").write_text(json.dumps(scene), encoding="utf-8")
            scene_path, _, tmp_dir = workbench._scene_for_entry(
                {"name": "sc", "scenario": "scene.json", "scrubbers": ["timestamps"]},
                1, {}, [], False, root=root,
            )
            try:
                data = json.loads(scene_path.read_text(encoding="utf-8"))
                self.assertEqual(data["scrubbers"], ["timestamps"])
                self.assertEqual(data["name"], "sc")
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            (root / "dirty.json").write_text(
                json.dumps({**scene, "bogus_field": 1}), encoding="utf-8"
            )
            with self.assertRaises(workbench.ManifestError) as ctx:
                workbench._scene_for_entry(
                    {"name": "d", "scenario": "dirty.json"}, 2, {}, [], False, root=root
                )
            self.assertIn("生成的场景校验失败", str(ctx.exception))

    # ---------- P1：executors 白名单 / 超时 ----------

    def test_inject_top_level_whitelists_only_known_calls(self):
        from reelcase.blackbox import executors
        calls = []

        def make_app(value):
            calls.append(("make_app", value))
            return ("app", value)

        def fake_import(name):
            calls.append(("__import__", name))
            return SimpleNamespace(system=lambda cmd: calls.append(("system", cmd)))

        source = (
            "SAFE = make_app(1)\n"
            "EVIL = __import__('os').system('echo pwned')\n"
            "PLAIN = 1 + 2\n"
            "MOD = mod.build(3)\n"
        )
        namespace = {
            "__builtins__": dict(builtins.__dict__, __import__=fake_import),
            "make_app": make_app,
            "mod": SimpleNamespace(build=lambda value: ("m", value)),
        }
        result = {"warnings": []}
        executors._inject_top_level(
            ast.parse(source), namespace, Path("t.py"), result,
            allowed_names={"make_app", "mod"},
        )
        self.assertEqual(namespace["SAFE"], ("app", 1))
        self.assertEqual(namespace["MOD"], ("m", 3))
        self.assertNotIn("EVIL", namespace)
        self.assertNotIn("PLAIN", namespace)
        self.assertEqual(calls, [("make_app", 1)])
        self.assertTrue(any("未放行" in warning for warning in result["warnings"]))

    def test_timeout_does_not_read_background_result(self):
        from reelcase.blackbox import executors
        finished = threading.Event()

        def slow():
            time.sleep(0.15)
            finished.set()
            return "late"

        result = executors.base_result()
        executors._invoke_with_timeout(slow, {}, result, None, 0.01)
        self.assertTrue(result["timed_out"])
        self.assertIsNone(result["return_value"])
        self.assertTrue(finished.wait(2))
        self.assertIsNone(result["return_value"])
        self.assertTrue(any("不再读取" in warning for warning in result["warnings"]))

    # ---------- P1：diff 不写盘 / 跨根快照 ----------

    def test_diff_replay_does_not_create_runs_dirs(self):
        from reelcase.blackbox import diff_replay
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old_dir, new_dir = base / "old", base / "new"
            DiffReplayTest._make_project(old_dir, 2)
            DiffReplayTest._make_project(new_dir, 3)
            summary = diff_replay.replay_diff(
                str(old_dir / "workbench.json"), str(old_dir), str(new_dir)
            )
            self.assertEqual(summary["counts"]["changed"], 1)
            self.assertFalse((old_dir / "runs").exists())
            self.assertFalse((new_dir / "runs").exists())

    def test_scene_loader_factory_allowlist_follows_live_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a", Path(tmp) / "b"
            for folder, allow in ((first, []), (second, ["examples/*"])):
                (folder / "examples").mkdir(parents=True)
                (folder / "examples" / "fakes.py").write_text("x = 1\n", encoding="utf-8")
                (folder / "framework_config.json").write_text(
                    json.dumps({"factory_allowlist": allow}), encoding="utf-8"
                )
            paths.set_root(first)
            self.assertFalse(scene_loader.factory_allowed("examples/fakes.py"))
            paths.set_root(second)
            self.assertTrue(scene_loader.factory_allowed("examples/fakes.py"))

    def test_run_scenario_uses_explicit_root_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a", Path(tmp) / "b"
            for folder, runs_dir in ((first, "runs_A"), (second, "runs_B")):
                folder.mkdir()
                (folder / "framework_config.json").write_text(json.dumps({
                    "runs_dir": runs_dir, "redact_patterns": [], "redaction_placeholder": "<R>",
                    "default_timeout": 5, "factory_allowlist": [],
                }), encoding="utf-8")
                (folder / "lib.py").write_text("def f():\n    return 1\n", encoding="utf-8")
            (second / "scene.json").write_text(json.dumps({
                "schema_version": "v1", "name": "cross-root",
                "target": {"path": "lib.py", "kind": "ast_function", "symbol": "f"},
                "expect": {"return": {"equals": 1}},
            }), encoding="utf-8")
            paths.set_root(first)
            result = harness.run_scenario(str(second / "scene.json"), root=second)
            self.assertTrue(result["passed"], result["checks"])
            self.assertTrue(str(result["run_dir"]).startswith(str(second / "runs_B")))
            self.assertFalse((first / "runs_A").exists())

    def test_dep_registry_uses_explicit_root_config(self):
        from reelcase.blackbox import deps as dep_module
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a", Path(tmp) / "b"
            for folder, tag in ((first, "A"), (second, "B")):
                folder.mkdir()
                (folder / "framework_config.json").write_text(
                    json.dumps({"tag": tag, "factory_allowlist": []}), encoding="utf-8"
                )
            paths.set_root(first)
            registry = dep_module.DepRegistry({}, root=second)
            self.assertEqual(registry.config.get("tag"), "B")

    def test_maintain_clean_uses_live_root_and_dry_run(self):
        from reelcase.blackbox import maintain
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a", Path(tmp) / "b"
            for folder in (first, second):
                child = folder / "runs" / "child"
                child.mkdir(parents=True)
                (child / "report.json").write_text("x", encoding="utf-8")
            paths.set_root(second)
            with contextlib.redirect_stdout(io.StringIO()):
                maintain.clean(dry_run=True)
            self.assertTrue((second / "runs" / "child").is_dir())
            with contextlib.redirect_stdout(io.StringIO()):
                maintain.clean()
            self.assertFalse((second / "runs" / "child").exists())
            self.assertTrue((first / "runs" / "child").is_dir())

    def test_pytest_item_holds_root_snapshot(self):
        from reelcase import pytest_plugin
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a", Path(tmp) / "b"
            for folder, factor in ((first, 2), (second, 3)):
                folder.mkdir()
                (folder / "lib.py").write_text(
                    f"def f():\n    return {factor}\n", encoding="utf-8"
                )
                (folder / "workbench.json").write_text(json.dumps({
                    "schema_version": workbench.SCHEMA_VERSION,
                    "name": "snap-wb", "refs": [],
                    "entries": [{"name": "f", "path": "lib.py", "kind": "ast_function",
                                 "symbol": "f", "inputs": {}}],
                    "options": {},
                }), encoding="utf-8")
            _, _, root_a = pytest_plugin._bind_root(first / "workbench.json")
            _, manifest_b, root_b = pytest_plugin._bind_root(second / "workbench.json")
            self.assertEqual(root_a, first.resolve())
            self.assertEqual(root_b, second.resolve())
            self.assertEqual(paths.ROOT, ROOT)  # 收集期不得改全局根
            self.assertEqual(workbench.ROOT, ROOT)

            item = object.__new__(pytest_plugin.WorkbenchItem)
            item._workbench = workbench
            item._entry = manifest_b["entries"][0]
            item._index = 1
            item._options = manifest_b["options"]
            item._refs = ()
            item._root = root_b
            with mock.patch.object(
                    harness, "run_scenario",
                    return_value={"passed": True, "checks": []}) as run:
                item.runtest()
            self.assertEqual(run.call_args.kwargs["root"], root_b)

    # ---------- P1：aiconfig / engine / cli / validator ----------

    def test_aiconfig_preset_key_is_preserved(self):
        from reelcase import aiconfig
        cfg = aiconfig.AIConfig()
        self.assertEqual(cfg.add("local", preset="strata").api_key, "strata")
        self.assertEqual(cfg.add("oll", preset="ollama").api_key, "ollama")
        self.assertEqual(
            cfg.add("custom", preset="strata", api_key="my-key").api_key, "my-key"
        )

    def test_aiconfig_load_bad_profiles_falls_back(self):
        from reelcase import aiconfig
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "config.json"
            target.write_text(json.dumps({"profiles": []}), encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                loaded = aiconfig.AIConfig.load(target)
            self.assertEqual(loaded.profiles, {})
            target.write_text(json.dumps({
                "active": "good",
                "profiles": {
                    "good": {"name": "good", "base_url": "http://x/v1", "model": "m"},
                    "bad": [1, 2],
                },
            }), encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                loaded = aiconfig.AIConfig.load(target)
            self.assertEqual(list(loaded.profiles), ["good"])
            self.assertEqual(loaded.active, "good")

    def test_aiconfig_save_creates_with_owner_permissions(self):
        from reelcase import aiconfig
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "config.json"
            cfg = aiconfig.AIConfig(profiles={
                "x": aiconfig.AIProfile(name="x", base_url="http://x/v1",
                                        model="m", api_key="secret")
            })
            cfg.save(target)
            self.assertEqual(
                json.loads(target.read_text(encoding="utf-8"))["profiles"]["x"]["api_key"],
                "secret",
            )
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_engine_reports_actual_rounds_on_success(self):
        from reelcase import aiconfig, engine, validator
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "mod.py"
            source.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            profile = aiconfig.AIProfile(name="t", base_url="http://x/v1", model="m")
            with mock.patch.object(
                    aiconfig, "chat", return_value="def test_add():\n    assert 2 == 2\n"
            ), mock.patch.object(validator, "validate", return_value=[]), mock.patch.object(
                    engine.Reelcase, "_run_pytest",
                    return_value=engine.RunResult(passed=1, returncode=0),
            ):
                result = engine.Reelcase(profile, rounds=3, verbose=False).generate(source)
            self.assertTrue(result["ok"])
            self.assertEqual(result["rounds"], 1)

    def test_cli_gen_rejects_non_integer_rounds(self):
        from reelcase import cli as reelcase_cli
        with contextlib.redirect_stderr(io.StringIO()) as err, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = reelcase_cli.main(["gen", "x.py", "--rounds", "abc"])
        self.assertEqual(rc, 2)
        self.assertIn("--rounds", err.getvalue())

    def test_validator_detects_constant_asserts_via_ast(self):
        from reelcase import validator
        for expression in ("True", "(True)", "1==1", "1 == 1", "bool(1)"):
            with self.subTest(expression=expression):
                issues = validator.validate(f"def test_x():\n    assert {expression}\n")
                self.assertTrue(
                    any(i.category == "assertion" and i.severity == "error"
                        and "恒真" in i.message for i in issues),
                    issues,
                )
        issues = validator.validate("def test_x():\n    assert value == 1\n")
        self.assertFalse(any(i.category == "assertion" for i in issues))
