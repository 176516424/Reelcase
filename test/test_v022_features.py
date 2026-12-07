"""v0.22.0 特性回归测试：本地回放历史、Flaky 检测、--repeat、--classify 与文档版本一致性。"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import bridge  # noqa: E402
from reelcase import __version__  # noqa: E402
from reelcase.blackbox import classify, history, workbench  # noqa: E402


class HistoryAndFlakyUnitTest(unittest.TestCase):
    def test_record_query_and_detect_flaky_same_sha(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = history.default_db_path(tmp)
            sha = "a" * 64
            history.record_run(
                db, "workbench.json",
                [
                    {"name": "stable_ok", "passed": True, "duration_seconds": 0.01, "checks": [], "error": None, "exception": None},
                    {"name": "flaky_one", "passed": True, "duration_seconds": 0.02, "checks": [], "error": None, "exception": None},
                ],
                source_sha_by_name={"stable_ok": sha, "flaky_one": sha},
                overall_category="PASS",
            )
            history.record_run(
                db, "workbench.json",
                [
                    {"name": "stable_ok", "passed": True, "duration_seconds": 0.01, "checks": [], "error": None, "exception": None},
                    {"name": "flaky_one", "passed": False, "duration_seconds": 0.03, "checks": [{"name": "return", "passed": False, "detail": "mismatch"}], "error": None, "exception": None},
                ],
                source_sha_by_name={"stable_ok": sha, "flaky_one": sha},
                overall_category="case_diff",
            )
            runs = history.query_history(db, limit=10)
            self.assertEqual(len(runs), 2)
            case_rows = history.query_history(db, case_name="flaky_one", limit=10)
            self.assertEqual(len(case_rows), 2)

            flaky = history.detect_flaky(db, window=10, min_runs=2)
            self.assertEqual([f["name"] for f in flaky], ["flaky_one"])
            self.assertEqual(flaky[0]["passed_runs"], 1)
            self.assertEqual(flaky[0]["failed_runs"], 1)
            self.assertAlmostEqual(flaky[0]["flaky_rate"], 0.5)

    def test_sha_change_not_flagged_as_flaky(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = history.default_db_path(tmp)
            history.record_run(
                db, "workbench.json",
                [{"name": "fixed_case", "passed": False, "duration_seconds": 0.01, "checks": [], "error": None, "exception": "AssertionError"}],
                source_sha_by_name={"fixed_case": "old_sha"},
            )
            history.record_run(
                db, "workbench.json",
                [{"name": "fixed_case", "passed": True, "duration_seconds": 0.01, "checks": [], "error": None, "exception": None}],
                source_sha_by_name={"fixed_case": "new_sha"},
            )
            self.assertEqual(history.detect_flaky(db), [])


class WorkbenchV022CliTest(unittest.TestCase):
    def _setup_workspace(self, tmp: Path, *, flaky: bool = False, fail: bool = False) -> Path:
        (tmp / "framework_config.json").write_text(
            json.dumps({"reports_dir": "runs", "redact_patterns": []}),
            encoding="utf-8",
        )
        if flaky:
            counter = tmp / "counter.txt"
            counter.write_text("0", encoding="utf-8")
            (tmp / "mod.py").write_text(
                "from pathlib import Path\n"
                "def ping():\n"
                f"    p = Path({str(counter)!r})\n"
                "    n = int(p.read_text(encoding='utf-8').strip()) + 1\n"
                "    p.write_text(str(n), encoding='utf-8')\n"
                "    return 'ok' if n % 2 == 1 else 'boom'\n",
                encoding="utf-8",
            )
        else:
            val = "wrong" if fail else "ok"
            (tmp / "mod.py").write_text(
                f"def ping():\n    return {val!r}\n",
                encoding="utf-8",
            )
        manifest = tmp / "workbench.json"
        manifest.write_text(
            json.dumps({
                "schema_version": "workbench-v1",
                "name": "v022-test",
                "refs": [],
                "entries": [
                    {
                        "name": "ping_case",
                        "kind": "ast_function",
                        "path": "mod.py",
                        "symbol": "ping",
                        "inputs": {},
                        "expect": {"return": {"equals": "ok"}},
                    }
                ],
            }),
            encoding="utf-8",
        )
        return manifest

    def test_repeat_detects_flaky_and_records_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            self._setup_workspace(tmp, flaky=True)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["run", "--root", str(tmp), "--format", "json", "--repeat", "3"])
            self.assertEqual(rc, 1)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["repeat_summary"]["rounds"], 3)
            self.assertEqual(payload["repeat_summary"]["flaky_cases"], ["ping_case"])

            # Bridge commands read the same SQLite DB
            self.assertIn("blackbox_history", bridge.HANDLERS)
            self.assertIn("blackbox_flaky", bridge.HANDLERS)
            hist_res = bridge.cmd_blackbox_history({"root": str(tmp), "caseName": "ping_case"})
            self.assertEqual(len(hist_res["items"]), 3)
            flaky_res = bridge.cmd_blackbox_flaky({"root": str(tmp), "window": 10})
            self.assertEqual([f["name"] for f in flaky_res["flaky"]], ["ping_case"])

    def test_no_history_flag_skips_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            self._setup_workspace(tmp, flaky=False)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["run", "--root", str(tmp), "--format", "json", "--no-history"])
            self.assertEqual(rc, 0)
            self.assertFalse(history.default_db_path(tmp).exists())

    def test_classify_flag_returns_semantic_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            self._setup_workspace(tmp, fail=True)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["run", "--root", str(tmp), "--format", "json", "--classify", "--no-history"])
            self.assertEqual(rc, classify.EXIT_CODES["case_diff"])
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["attribution"]["dominant_category"], "case_diff")
            self.assertEqual(payload["attribution"]["exit_code"], 2)


class VersionAndDocsHygieneTest(unittest.TestCase):
    def test_version_and_changelog_consistent(self) -> None:
        pkg = json.loads((REPO / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(__version__, pkg["version"])
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [0.22.0]", changelog)
        self.assertEqual(changelog.count("## [0.18.0] - 2026-12-06\n"), 1)
        roadmap = (REPO / "ROADMAP.md").read_text(encoding="utf-8")
        self.assertIn("## v0.22.0", roadmap)




class SingleCaseDebugTest(unittest.TestCase):
    def test_debug_hits_real_source_breakpoint_and_writes_nothing(self) -> None:
        """用标准库 bdb 真实打断点在源文件行号上，验证 ast_function 调试模式准确命中断点且零写盘。"""
        import bdb

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": [], "default_timeout": 0.05}),
                encoding="utf-8",
            )
            mod = tmp / "calc.py"
            mod.write_text(
                "def compute(x):\n"
                "    y = x * 2\n"
                "    z = y + 1\n"
                "    return z\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "debug-test",
                    "refs": [],
                    "entries": [
                        {
                            "name": "calc_case",
                            "kind": "ast_function",
                            "path": "calc.py",
                            "symbol": "compute",
                            "inputs": {"x": 20},
                            "expect": {"return": {"equals": 41}},
                        }
                    ],
                }),
                encoding="utf-8",
            )

            hits: list[tuple[str, int, dict]] = []

            class ProbeDebugger(bdb.Bdb):
                def user_line(self, frame):
                    if self.break_here(frame):
                        hits.append((
                            str(Path(frame.f_code.co_filename).resolve()),
                            frame.f_lineno,
                            dict(frame.f_locals),
                        ))
                    self.set_continue()

            dbg = ProbeDebugger()
            err = dbg.set_break(str(mod.resolve()), 3)  # line 3: z = y + 1
            self.assertIsNone(err)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = dbg.runcall(
                    workbench.main,
                    ["debug", "--root", str(tmp), "--case", "calc_case"],
                )
            self.assertEqual(rc, 0, buf.getvalue())
            # 1) 真实源码第 3 行断点被命中，且局部变量 y=40 可见
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0][0], str(mod.resolve()))
            self.assertEqual(hits[0][1], 3)
            self.assertEqual(hits[0][2].get("y"), 40)
            # 2) 零写盘：无 runs/ 目录，无 .reelcase/ 历史库
            self.assertFalse((tmp / "runs").exists())
            self.assertFalse(history.default_db_path(tmp).exists())

    def test_debug_disables_timeout_for_slow_stepping(self) -> None:
        """调试模式下忽略极短 default_timeout，不会在断点思考期间被强杀。"""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": [], "default_timeout": 0.05}),
                encoding="utf-8",
            )
            (tmp / "slow.py").write_text(
                "import time\n"
                "def slow_fn():\n"
                "    time.sleep(0.15)\n"
                "    return 'done'\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "debug-timeout-test",
                    "refs": [],
                    "entries": [
                        {
                            "name": "slow_case",
                            "kind": "ast_function",
                            "path": "slow.py",
                            "symbol": "slow_fn",
                            "inputs": {},
                            "expect": {"return": {"equals": "done"}},
                        }
                    ],
                }),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["debug", "--root", str(tmp), "--case", "slow_case"])
            self.assertEqual(rc, 0, buf.getvalue())




class ComprehensiveCompatibilityTest(unittest.TestCase):
    def test_debug_class_method_with_self_stub_hits_breakpoint(self) -> None:
        """类方法 + deps.self 替身在调试模式下能命中断点并访问 self 属性。"""
        import bdb

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": [], "allowed_factory_prefixes": ["blackbox_stubs/"]}),
                encoding="utf-8",
            )
            stubs_dir = tmp / "blackbox_stubs"
            stubs_dir.mkdir()
            (stubs_dir / "svc_stub.py").write_text(
                "class FakeSvc:\n"
                "    def __init__(self):\n"
                "        self.prefix = 'HI'\n"
                "def make_svc(args):\n"
                "    return FakeSvc()\n",
                encoding="utf-8",
            )
            mod = tmp / "service.py"
            mod.write_text(
                "class Greeter:\n"
                "    def greet(self, name):\n"
                "        msg = f'{self.prefix}:{name}'\n"
                "        return msg\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "cls-debug",
                    "refs": [],
                    "entries": [
                        {
                            "name": "greeter_case",
                            "kind": "ast_function",
                            "path": "service.py",
                            "symbol": "greet",
                            "inputs": {"name": "Bob"},
                            "deps": {"self": {"kind": "factory", "module": "blackbox_stubs/svc_stub.py", "factory": "make_svc", "args": {}}},
                            "expect": {"return": {"equals": "HI:Bob"}},
                        }
                    ],
                }),
                encoding="utf-8",
            )

            hits = []

            class Probe(bdb.Bdb):
                def user_line(self, frame):
                    if self.break_here(frame):
                        hits.append((frame.f_lineno, frame.f_locals.get("msg")))
                    self.set_continue()

            dbg = Probe()
            self.assertIsNone(dbg.set_break(str(mod.resolve()), 4))  # line 4: return msg
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = dbg.runcall(workbench.main, ["debug", "--root", str(tmp), "--case", "greeter_case"])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertEqual(hits, [(4, "HI:Bob")])

    def test_debug_import_call_backend_hits_breakpoint(self) -> None:
        """import_call 后端在调试模式下同样能命中断点。"""
        import bdb

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            mod = tmp / "imp_mod.py"
            mod.write_text(
                "FACTOR = 3\n"
                "def triple(n):\n"
                "    out = n * FACTOR\n"
                "    return out\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "imp-debug",
                    "refs": [],
                    "entries": [
                        {
                            "name": "triple_case",
                            "kind": "import_call",
                            "path": "imp_mod.py",
                            "symbol": "triple",
                            "inputs": {"n": 7},
                            "expect": {"return": {"equals": 21}},
                        }
                    ],
                }),
                encoding="utf-8",
            )
            hits = []

            class Probe(bdb.Bdb):
                def user_line(self, frame):
                    if self.break_here(frame):
                        hits.append((frame.f_lineno, frame.f_locals.get("out")))
                    self.set_continue()

            dbg = Probe()
            self.assertIsNone(dbg.set_break(str(mod.resolve()), 4))
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = dbg.runcall(workbench.main, ["debug", "--root", str(tmp), "--case", "triple_case"])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertEqual(hits, [(4, 21)])

    def test_debug_extends_variant_and_chinese_name(self) -> None:
        """extends 变体 + 中文 Case 名在调试模式下正确合并字段并执行。"""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            (tmp / "math_mod.py").write_text(
                "def add(a, b):\n    return a + b\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "extends-debug",
                    "refs": [],
                    "entries": [
                        {
                            "name": "base_add",
                            "kind": "ast_function",
                            "path": "math_mod.py",
                            "symbol": "add",
                            "inputs": {"a": 1, "b": 2},
                            "expect": {"return": {"equals": 3}},
                        },
                        {
                            "name": "调试_中文变体",
                            "extends": "base_add",
                            "inputs": {"b": 9},
                            "expect": {"return": {"equals": 10}},
                        },
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["debug", "--root", str(tmp), "--case", "调试_中文变体"])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn("[PASS] 调试_中文变体", buf.getvalue())

    def test_debug_net_guard_allows_loopback_blocks_external(self) -> None:
        """调试模式放行 127.0.0.1（供 debugpy），但外部域名仍被 net_guard 拦截。"""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            (tmp / "net_mod.py").write_text(
                "import socket\n"
                "def try_external():\n"
                "    s = socket.socket()\n"
                "    try:\n"
                "        s.connect(('example.com', 80))\n"
                "    finally:\n"
                "        s.close()\n"
                "    return 'connected'\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "net-debug",
                    "refs": [],
                    "entries": [
                        {
                            "name": "ext_blocked",
                            "kind": "ast_function",
                            "path": "net_mod.py",
                            "symbol": "try_external",
                            "inputs": {},
                            "expect": {"raises": "NetworkBlockedError"},
                        }
                    ],
                }),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["debug", "--root", str(tmp), "--case", "ext_blocked"])
            self.assertEqual(rc, 0, buf.getvalue())

    def test_debug_stop_on_call_triggers_breakpoint_before_target(self) -> None:
        """--stop-on-call 应在目标函数体执行之前触发 breakpoint()。"""
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            events: list[str] = []
            (tmp / "step_mod.py").write_text(
                "def target_fn():\n    return 'ran'\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "stop-on-call",
                    "refs": [],
                    "entries": [
                        {
                            "name": "step_case",
                            "kind": "ast_function",
                            "path": "step_mod.py",
                            "symbol": "target_fn",
                            "inputs": {},
                            "expect": {"return": {"equals": "ran"}},
                        }
                    ],
                }),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with mock.patch("builtins.breakpoint", side_effect=lambda: events.append("bp")):
                with redirect_stdout(buf):
                    rc = workbench.main(["debug", "--root", str(tmp), "--case", "step_case", "--stop-on-call"])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertEqual(events, ["bp"])

    def test_debug_missing_case_fails_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({"schema_version": "workbench-v1", "name": "empty", "refs": [], "entries": []}),
                encoding="utf-8",
            )
            rc = workbench.main(["debug", "--root", str(tmp), "--case", "nonexistent"])
            self.assertEqual(rc, 1)

    def test_corrupted_history_db_never_breaks_replay(self) -> None:
        """损坏的 history.sqlite3 不得导致 workbench run 崩溃。"""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            (tmp / "ok.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "corrupt-db",
                    "refs": [],
                    "entries": [
                        {
                            "name": "ok_case",
                            "kind": "ast_function",
                            "path": "ok.py",
                            "symbol": "ok",
                            "inputs": {},
                            "expect": {"return": {"equals": 1}},
                        }
                    ],
                }),
                encoding="utf-8",
            )
            db = history.default_db_path(tmp)
            db.parent.mkdir(parents=True, exist_ok=True)
            db.write_bytes(b"NOT_A_VALID_SQLITE_FILE_CORRUPTED_BYTES")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["run", "--root", str(tmp), "--format", "json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["summary"]["passed"], 1)

    def test_flaky_window_and_empty_cli_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            # Empty workspace: history & flaky CLI should return 0 and NOT create DB file
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_h = workbench.main(["history", "--root", str(tmp), "--format", "json"])
            self.assertEqual(rc_h, 0)
            self.assertEqual(json.loads(buf.getvalue())["items"], [])
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc_f = workbench.main(["flaky", "--root", str(tmp), "--format", "json"])
            self.assertEqual(rc_f, 0)
            self.assertEqual(json.loads(buf2.getvalue())["flaky"], [])
            self.assertFalse(history.default_db_path(tmp).exists())

            # Sliding window: 1 old fail followed by 3 recent passes -> window=3 should NOT flag flaky
            db = history.default_db_path(tmp)
            history.record_run(db, "wb.json", [{"name": "c1", "passed": False, "duration_seconds": 0.01, "checks": [], "error": None, "exception": "Err"}])
            for _ in range(3):
                history.record_run(db, "wb.json", [{"name": "c1", "passed": True, "duration_seconds": 0.01, "checks": [], "error": None, "exception": None}])
            self.assertEqual(history.detect_flaky(db, window=3), [])
            # With window=5 it includes the old fail -> flagged flaky (None == None sha)
            self.assertEqual([f["name"] for f in history.detect_flaky(db, window=5)], ["c1"])

    def test_classify_records_exit_codes_and_severity_precedence(self) -> None:
        env_summary = classify.classify_records([
            {"name": "e1", "passed": False, "error": {"type": "ModuleNotFoundError", "message": "No module named foo"}, "exception": None, "checks": []},
        ])
        self.assertEqual(env_summary["dominant_category"], "environment")
        self.assertEqual(env_summary["exit_code"], 3)

        tool_summary = classify.classify_records([
            {"name": "c1", "passed": False, "error": None, "exception": None, "checks": [{"name": "return", "passed": False, "detail": "mismatch"}]},
            {"name": "e1", "passed": False, "error": {"type": "ModuleNotFoundError", "message": "No module named foo"}, "exception": None, "checks": []},
            {"name": "t1", "passed": False, "error": {"type": "LookupError", "message": "符号抽取失败"}, "exception": None, "checks": []},
        ])
        # tool (4) > environment (3) > case_diff (2)
        self.assertEqual(tool_summary["dominant_category"], "tool")
        self.assertEqual(tool_summary["exit_code"], 4)


if __name__ == "__main__":
    unittest.main()
