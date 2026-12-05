"""按报错重新生成 Case（v0.17.0）回归测试。

覆盖：失败上下文的三种来源与优先级、缺参/无失败记录时拒绝、
编排层把报错与修复指令注入 editCase、editCase 的 prompt 真正携带报错。
用 unittest discover -s test -p 'test_*.py' 运行。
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


class RegenerateCaseTest(unittest.TestCase):
    def tearDown(self):
        paths.set_root(ROOT)
        workbench.ROOT = ROOT
        workbench.REFS_FILE = ROOT / "refs.json"
        workbench.DEFAULT_MANIFEST = ROOT / "workbench.json"

    def test_explicit_context_takes_priority(self):
        ctx = bridge._regenerate_error_context({
            "name": "x", "error_context": "显式报错", "run_dir": "/not/exist",
        })
        self.assertEqual(ctx, "显式报错")

    def test_context_from_report_with_traceback(self):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run_x"
            run.mkdir()
            (run / "report.json").write_text(json.dumps({
                "exception": {
                    "type": "AttributeError",
                    "message": "'str' object has no attribute 'desired_digest'",
                    "traceback": [{
                        "file": "upgrader.py", "line": 426,
                        "function": "execute_upgrade",
                        "source": "short_digest16(release.desired_digest)",
                    }],
                },
                "checks": [
                    {"name": "return", "passed": False, "detail": "未获得返回值"},
                    {"name": "isolation", "passed": True, "detail": "通过的项不应出现"},
                ],
                "stderr": "Traceback (most recent call last)",
            }, ensure_ascii=False), encoding="utf-8")
            ctx = bridge._regenerate_error_context({"name": "x", "run_dir": str(run)})
            self.assertIn("AttributeError", ctx)
            self.assertIn("upgrader.py", ctx)
            self.assertIn("426", ctx)
            self.assertIn("desired_digest", ctx)
            self.assertIn("未获得返回值", ctx)
            self.assertNotIn("通过的项不应出现", ctx)

    def test_context_from_failures_by_name(self):
        ctx = bridge._regenerate_error_context({
            "name": "target",
            "failures": [
                {"name": "other", "detail": "别的 Case"},
                {"name": "target", "detail": "目标失败明细"},
            ],
        })
        self.assertEqual(ctx, "目标失败明细")

    def test_no_failure_record_returns_empty(self):
        self.assertEqual(bridge._regenerate_error_context({"name": "x"}), "")

    def test_missing_name_rejected(self):
        with self.assertRaises(ValueError):
            bridge.cmd_blackbox_regenerate_case({})

    def test_no_failure_record_rejected(self):
        with self.assertRaises(ValueError) as raised:
            bridge.cmd_blackbox_regenerate_case({"name": "x"})
        self.assertIn("没有找到", str(raised.exception))

    def test_delegates_to_edit_case_with_instruction_and_context(self):
        captured = {}

        def fake_edit(req):
            captured.update(req)
            return {
                "name": req["name"], "passed": True,
                "applied": {"mode": "edit", "name": req["name"]},
                "rounds_used": 1, "attempts": [], "backup": "b", "reverted": False,
            }

        with mock.patch.object(bridge, "cmd_blackbox_edit_case", side_effect=fake_edit):
            result = bridge.cmd_blackbox_regenerate_case({
                "name": "x", "error_context": "AttributeError: boom",
                "manifest": "m",
            })
        self.assertTrue(result["regenerated"])
        self.assertIn("AttributeError", captured["error_context"])
        self.assertIn("inputs", captured["instruction"])
        self.assertIn("$dep", captured["instruction"])
        self.assertEqual(captured["rounds"], 3)

    def test_edit_case_prompt_carries_error_context(self):
        """让 editCase 的 AI 调用停在解析阶段，捕获真实 user prompt。

        v0.17.3 回归：instruction 与 stub factory 清单必须真正注入 prompt，
        否则「按报错重新生成」的规则 AI 收不到，3 轮失败后回滚，用户看到"还是一样"。
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stub_dir = root / "blackbox_stubs"
            stub_dir.mkdir()
            (stub_dir / "self_x.py").write_text(
                "def make_release(args):\n    return object()\n", encoding="utf-8")
            paths.set_root(root)  # _scan_stub_factories 读的是全局 blackbox root
            manifest = root / "workbench.json"
            manifest.write_text(json.dumps({
                "entries": [{"name": "x", "path": "x.py", "kind": "ast_function",
                             "symbol": "f", "inputs": {}, "expect": {}}],
            }, ensure_ascii=False), encoding="utf-8")
            cfg = mock.Mock()
            captured = {}

            def fake_chat(profile, messages, **kwargs):
                captured["messages"] = messages
                return "not json"

            with mock.patch.object(bridge, "_bb_context",
                                   return_value=(cfg, mock.Mock(), workbench)), \
                 mock.patch.object(bridge, "_resolve_manifest", return_value=manifest), \
                 mock.patch.object(workbench, "validate_manifest", side_effect=lambda d: d), \
                 mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                 mock.patch.object(bridge, "_require_ai_profile", return_value=mock.Mock()), \
                 mock.patch.object(bridge, "_wb_symbol_source", return_value="def f(): pass"), \
                 mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
                result = bridge.cmd_blackbox_edit_case({
                    "root": str(root), "manifest": str(manifest), "name": "x",
                    "instruction": "按报错重新生成",
                    "error_context": "AttributeError: 'str' object has no attribute 'desired_digest'",
                    "rounds": 1,
                })

            self.assertFalse(result["passed"])
            user_prompt = captured["messages"][1]["content"]
            self.assertIn("desired_digest", user_prompt)
            self.assertIn("本次回放的真实报错", user_prompt)
            # v0.17.3：这两条是上次"重生成还是一样"的直接根因，必须锁死。
            self.assertIn("本次修改指令（必须严格遵守）", user_prompt)
            self.assertIn("按报错重新生成", user_prompt)
            self.assertIn("make_release", user_prompt)
            self.assertIn("blackbox_stubs/self_x.py", user_prompt)
            self.assertIn("$dep", user_prompt)

    def test_vacuous_expect_rejected(self):
        """v0.17.4：AI 把 return.equals 改成 null 掩盖异常，必须拒绝落盘。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = root / "workbench.json"
            original = {
                "name": "x", "path": "x.py", "kind": "ast_function",
                "symbol": "f", "inputs": {},
                "expect": {"return": {"equals": {"status": "PROMOTED"}}},
            }
            manifest.write_text(json.dumps({"entries": [original]},
                                           ensure_ascii=False), encoding="utf-8")
            vacuous = dict(original)
            vacuous["expect"] = {"return": {"equals": None}}
            cfg = mock.Mock()

            def fake_chat(profile, messages, **kwargs):
                return json.dumps({"mode": "edit", "entry": vacuous})

            harness = mock.Mock()
            harness.load_config.return_value = {"snapshots_dir": "snapshots"}
            with mock.patch.object(bridge, "_bb_context",
                                   return_value=(cfg, harness, workbench)), \
                 mock.patch.object(bridge, "_resolve_manifest", return_value=manifest), \
                 mock.patch.object(workbench, "validate_manifest", side_effect=lambda d: d), \
                 mock.patch.object(aiconfig.AIConfig, "load", return_value=cfg), \
                 mock.patch.object(bridge, "_require_ai_profile", return_value=mock.Mock()), \
                 mock.patch.object(bridge, "_wb_symbol_source", return_value="def f(): pass"), \
                 mock.patch.object(bridge, "_zero_write_replay_config",
                                   return_value=mock.MagicMock().__enter__()), \
                 mock.patch.object(bridge, "_replay_wb_entry",
                                   return_value={"passed": True}), \
                 mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
                result = bridge.cmd_blackbox_edit_case({
                    "root": str(root), "manifest": str(manifest), "name": "x",
                    "instruction": "修复", "rounds": 1,
                })

            self.assertFalse(result["passed"])
            self.assertIn("无条件通过", result["final_error"])
            # 清单必须原封不动，绝不能把 null 断言写进去
            after = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(after["entries"][0]["expect"]["return"]["equals"],
                             {"status": "PROMOTED"})


if __name__ == "__main__":
    unittest.main()
