"""W2 稳定性修复（核心运行时/数据底座）回归测试。

覆盖 FIX-stab-core.md 验收标准的 6 个必测场景，并补充 factory 软超时、
原子写失败回滚等防御性检查。零第三方依赖，unittest discover 可跑。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase.blackbox import (  # noqa: E402
    assertions,
    atomic_io,
    deps,
    executors,
    harness,
    log_capture,
    paths,
    report_builder,
)


def _config(**overrides):
    """复用随包配置，按测试需要覆盖（不写任何文件）。"""
    with (ROOT / "framework_config.json").open("r", encoding="utf-8") as handle:
        config = json.load(handle)
    config["redact_patterns"] = []
    config.update(overrides)
    return config


class StabCoreTest(unittest.TestCase):
    def setUp(self):
        paths.set_root(ROOT)

    def tearDown(self):
        paths.set_root(ROOT)

    # ---------------------------------------------------------------- S-Data-1
    def test_snapshot_missing_baseline_read_only(self):
        """create_if_missing=False 且基线缺失：不创建文件、check=False。"""
        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp) / "snapshots"
            context = {
                "return_value": {"a": 1},
                "exception": None,
                "snapshot": {
                    "dir": snap_dir,
                    "case": "readonly_case",
                    "create_if_missing": False,
                },
            }
            checks = assertions.evaluate({"snapshot": True}, context)
            self.assertFalse(checks[0]["passed"])
            self.assertIn("基线不存在，未创建（只读回放）", checks[0]["detail"])
            self.assertFalse(snap_dir.exists(), "只读回放不得创建快照目录/文件")

            # 向后兼容：默认 True 仍能建基线；显式 refresh 也能重建。
            context["snapshot"] = dict(context["snapshot"])
            context["snapshot"].pop("create_if_missing")
            checks = assertions.evaluate({"snapshot": True}, context)
            self.assertTrue(checks[0]["passed"])
            baseline = snap_dir / "readonly_case.snapshot.json"
            self.assertTrue(baseline.is_file())

    # ---------------------------------------------------------------- S-Data-3
    def test_atomic_write_failure_keeps_original_bytes(self):
        """写入失败（os.replace 抛错）时原文件字节不变，且无临时文件残留。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "data.json"
            original = b'{"keep": 1}\n'
            target.write_bytes(original)

            with mock.patch.object(atomic_io.os, "replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    atomic_io.atomic_write_text(target, '{"keep": 2}\n')

            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(Path(tmp).iterdir()), [target])

    # ----------------------------------------------------------------- S-Run-3
    def test_systemexit_in_top_level_exec_is_structured(self):
        """目标顶层 exec 抛 SystemExit：返回结构化错误，进程不退出。"""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "boom.py"
            # 默认参数在 exec 函数定义时求值，exit() 抛 SystemExit(None)。
            source.write_text("def boom(x=exit()):\n    return x\n", encoding="utf-8")
            scenario = {
                "target": {
                    "path": str(source), "kind": "ast_function", "symbol": "boom",
                },
                "inputs": {},
            }
            dep_stub = SimpleNamespace(substitutes=lambda: {})
            result = executors.run(scenario, dep_stub, _config(default_timeout=5), tmp)

            self.assertIsNotNone(result["exception"])
            self.assertEqual(result["exception"]["type"], "SystemExit")
            self.assertIsNone(result["return_value"])
            self.assertTrue(
                any("结构化错误" in warning for warning in result["warnings"])
            )

    # ----------------------------------------------------------------- S-Run-2
    def test_timeout_degrades_isolation_reporting(self):
        """超时后 network_isolated / env_isolated 必须为 False，不再报绿。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "slow.py").write_text(
                "import time\n\ndef slow():\n    time.sleep(0.3)\n    return 'late'\n",
                encoding="utf-8",
            )
            scene = {
                "schema_version": "v1",
                "name": "slow_case",
                "target": {
                    "path": "slow.py", "kind": "ast_function",
                    "symbol": "slow", "timeout": 0.05,
                },
                "inputs": {},
                "network": {"mode": "block", "allow_hosts": []},
                "expect": {},
            }
            scene_path = root / "scene.json"
            scene_path.write_text(json.dumps(scene), encoding="utf-8")

            result = harness.run_scenario(
                str(scene_path), config=_config(), root=root, write_report=False
            )
            report = result["report"]
            self.assertTrue(report["timed_out"])
            self.assertIs(report["isolation"]["network_isolated"], False)
            self.assertIs(report["isolation"]["env_isolated"], False)
            self.assertTrue(report["isolation"]["degraded"])
            self.assertTrue(report["stdout_detached"])
            self.assertFalse(result["passed"])
            self.assertTrue(
                any("隔离已解除" in warning for warning in report["warnings"])
            )

    # ----------------------------------------------------------------- S-Run-1
    def test_detach_forever_keeps_capture_stream(self):
        """detach_forever 后 __exit__ 不恢复真实 stdout，后台输出留回 capture。"""
        real_out, real_err = sys.stdout, sys.stderr
        capture = log_capture.LogCapture(log_capture.Redactor([]))
        try:
            with capture:
                capture.detach_forever()
                print("background-output")
            self.assertIs(sys.stdout, capture._out)
            self.assertIs(sys.stderr, capture._err)
            self.assertIn("background-output", capture.stdout)
        finally:
            sys.stdout, sys.stderr = real_out, real_err

    def test_timeout_output_bytes_decode_with_replacement(self):
        """TimeoutExpired 的 bytes 输出转成文本，非法 UTF-8 安全替换。"""
        self.assertEqual(
            executors._decode_timeout_output(b"started\xff\n"), "started\ufffd\n"
        )
        self.assertEqual(executors._decode_timeout_output("already text"), "already text")
        self.assertEqual(executors._decode_timeout_output(None), "")

    # ----------------------------------------------------------------- S-Run-4
    def test_subprocess_timeout_uses_process_group(self):
        """子进程超时走 Popen + 新进程组：到点即返回并生成文本报告。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sleep.py").write_text(
                "import os, time\nos.write(1, b'started\\xff\\n')\ntime.sleep(5)\n",
                encoding="utf-8",
            )
            scene = {
                "schema_version": "v1",
                "name": "subprocess_timeout",
                "target": {
                    "path": "sleep.py", "kind": "subprocess",
                    "argv": [], "timeout": 0.1,
                },
                "inputs": {},
                "expect": {},
            }
            scene_path = root / "scene.json"
            scene_path.write_text(json.dumps(scene), encoding="utf-8")

            started = time.monotonic()
            result = harness.run_scenario(
                str(scene_path), config=_config(), root=root, write_report=False
            )
            elapsed = time.monotonic() - started
            self.assertTrue(result["report"]["timed_out"])
            self.assertLess(elapsed, 3.0, "子进程超时未按进程组及时终止")
            self.assertIsInstance(result["report"]["stdout"], str)
            self.assertIsInstance(result["report"]["stderr"], str)
            self.assertTrue(
                any("进程组整体终止" in warning for warning in result["report"]["warnings"])
            )

    # ----------------------------------------------------------------- S-Run-6
    def test_surrogate_return_writes_report_without_residue(self):
        """surrogate 返回值：报告正常落盘，无残留空目录/临时文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "weird.py").write_text(
                "def f():\n    return chr(0xD800) + 'hello'\n", encoding="utf-8"
            )
            scene = {
                "schema_version": "v1",
                "name": "surrogate_case",
                "target": {"path": "weird.py", "kind": "ast_function", "symbol": "f"},
                "inputs": {},
                "expect": {},
            }
            scene_path = root / "scene.json"
            scene_path.write_text(json.dumps(scene), encoding="utf-8")

            result = harness.run_scenario(
                str(scene_path), config=_config(), root=root
            )
            run_dir = Path(result["run_dir"])
            self.assertTrue(run_dir.is_dir())
            files = sorted(path.name for path in run_dir.iterdir())
            self.assertEqual(
                files,
                ["console.log", "report.html", "report.json", "structured_log.jsonl"],
            )
            report_text = (run_dir / "report.json").read_text(encoding="utf-8")
            self.assertIn("\\ud800", report_text)
            self.assertEqual(list(run_dir.glob("*.tmp")), [])

    def test_write_artifacts_failure_removes_run_dir(self):
        """写产物失败时回滚刚创建的 run_dir，不留空目录/半截文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "runs" / "one"
            run_dir.mkdir(parents=True)
            report = {
                "schema_version": "v1",
                "scenario": {"name": "x", "target": {"kind": "ast_function", "path": "x.py"}},
                "target_sha256": {},
                "generated_at": "2026-12-05T000000_000000",
                "input_snapshot": {},
                "passed": True,
                "checks": [],
                "logs": [],
                "stdout": "",
                "stderr": "",
                "warnings": [],
                "deps_calls": [],
            }
            redactor = log_capture.Redactor([])
            with mock.patch.object(report_builder, "atomic_write_text", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    report_builder.write_artifacts(run_dir, report, redactor)
            self.assertFalse(run_dir.exists())

    # ----------------------------------------------------------------- S-Run-7
    def test_factory_modules_not_left_in_sys_modules(self):
        """连续构造含 factory 的 DepRegistry：sys.modules 无残留工厂模块。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fakes.py").write_text(
                "def make(args):\n    return 'ok'\n", encoding="utf-8"
            )
            for key in list(sys.modules):
                if key.startswith("_blackbox_factory_"):
                    sys.modules.pop(key, None)

            specs = {
                "svc": {
                    "kind": "factory", "module": "fakes.py",
                    "factory": "make", "args": {},
                }
            }
            config = _config(factory_allowlist=["fakes.py"])
            for _ in range(3):
                registry = deps.DepRegistry(specs, root=root, config=config)
                self.assertEqual(registry.substitutes()["svc"], "ok")
            self.assertFalse(
                [key for key in sys.modules if key.startswith("_blackbox_factory_")]
            )

    def test_factory_soft_timeout_raises(self):
        """factory 卡死时软超时抛明确异常，不让单进程永久挂死。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "spin.py").write_text(
                "import time\n\ndef spin(args):\n    time.sleep(60)\n    return 'late'\n",
                encoding="utf-8",
            )
            specs = {
                "svc": {
                    "kind": "factory", "module": "spin.py",
                    "factory": "spin", "args": {},
                }
            }
            config = _config(factory_timeout=0.05, factory_allowlist=["spin.py"])
            with self.assertRaises(TimeoutError) as ctx:
                deps.DepRegistry(specs, root=root, config=config)
            self.assertIn("factory_timeout", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
