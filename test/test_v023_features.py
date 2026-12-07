"""v0.23.0 特性回归测试：内存 AST 变异自检、Git Diff 增量定位、async def 录制回放、AST 边界变体生成。"""
from __future__ import annotations

import asyncio
import bdb
import io
import json
import subprocess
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
from reelcase.blackbox import boundary, diff_targets, mutate, recorder, workbench  # noqa: E402


class MutationCheckTest(unittest.TestCase):
    def _make_workspace(self, tmp: Path, *, strong_expect: bool = True) -> Path:
        (tmp / "framework_config.json").write_text(
            json.dumps({"reports_dir": "runs", "redact_patterns": []}),
            encoding="utf-8",
        )
        mod = tmp / "pricing.py"
        mod.write_text(
            "def price(qty, unit):\n"
            "    if qty > 0:\n"
            "        return qty + unit\n"
            "    return 0\n",
            encoding="utf-8",
        )
        expect = {"return": {"equals": 15}} if strong_expect else {}
        (tmp / "workbench.json").write_text(
            json.dumps({
                "schema_version": "workbench-v1",
                "name": "mut-test",
                "refs": [],
                "entries": [
                    {
                        "name": "price_pos",
                        "kind": "ast_function",
                        "path": "pricing.py",
                        "symbol": "price",
                        "inputs": {"qty": 10, "unit": 5},
                        "expect": expect,
                    },
                    {
                        "name": "price_zero",
                        "kind": "ast_function",
                        "path": "pricing.py",
                        "symbol": "price",
                        "inputs": {"qty": 0, "unit": 5},
                        "expect": {"return": {"equals": 0}} if strong_expect else {},
                    },
                ],
            }),
            encoding="utf-8",
        )
        return mod

    def test_strong_assertion_kills_mutants_zero_disk_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            mod = self._make_workspace(tmp, strong_expect=True)
            before_bytes = mod.read_bytes()

            report = mutate.run_mutation_check(root=tmp)
            self.assertEqual(mod.read_bytes(), before_bytes)
            self.assertFalse((tmp / "runs").exists())
            self.assertGreater(report["summary"]["total"], 0)
            self.assertGreater(report["summary"]["killed"], 0)
            self.assertGreater(report["summary"]["score"], 0.5)

            # Bridge handler works identically
            self.assertIn("blackbox_mutate", bridge.HANDLERS)
            b_res = bridge.cmd_blackbox_mutate({"root": str(tmp)})
            self.assertEqual(b_res["summary"]["killed"], report["summary"]["killed"])

    def test_hollow_assertion_exposes_surviving_mutants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            self._make_workspace(tmp, strong_expect=False)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["mutate", "--root", str(tmp), "--format", "json"])
            self.assertEqual(rc, 1)  # has surviving mutants
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["summary"]["killed"], 0)
            self.assertGreater(payload["summary"]["survived"], 0)


class DiffTargetsTest(unittest.TestCase):
    def test_parse_and_map_real_git_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            subprocess.run(["git", "init", "-q"], cwd=str(tmp), check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp), check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(tmp), check=True)

            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            app = tmp / "app.py"
            app.write_text(
                "def covered_fn(x):\n"
                "    return x + 1\n\n"
                "def uncovered_fn(x):\n"
                "    return x * 2\n\n"
                "def _private_helper(x):\n"
                "    return x\n\n"
                "class Svc:\n"
                "    async def fetch(self):\n"
                "        return 'v1'\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "diff-test",
                    "refs": [],
                    "entries": [
                        {
                            "name": "cov_case",
                            "kind": "ast_function",
                            "path": "app.py",
                            "symbol": "covered_fn",
                            "inputs": {"x": 1},
                            "expect": {"return": {"equals": 2}},
                        }
                    ],
                }),
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=str(tmp), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(tmp), check=True)

            # Modify covered_fn, uncovered_fn, _private_helper, and Svc.fetch
            app.write_text(
                "def covered_fn(x):\n"
                "    return x + 2\n\n"
                "def uncovered_fn(x):\n"
                "    return x * 3\n\n"
                "def _private_helper(x):\n"
                "    return x + 9\n\n"
                "class Svc:\n"
                "    async def fetch(self):\n"
                "        return 'v2'\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["diff-targets", "--root", str(tmp), "--base", "HEAD", "--format", "json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            by_sym = {t["symbol"]: t for t in payload["targets"]}
            self.assertEqual(set(by_sym.keys()), {"covered_fn", "uncovered_fn", "fetch"})
            self.assertEqual(by_sym["covered_fn"]["status"], "covered")
            self.assertEqual(by_sym["uncovered_fn"]["status"], "uncovered")
            self.assertEqual(by_sym["fetch"]["class_name"], "Svc")
            self.assertTrue(by_sym["fetch"]["is_async"])

            # Bridge command
            self.assertIn("blackbox_diff_targets", bridge.HANDLERS)
            b_res = bridge.cmd_blackbox_diff_targets({"root": str(tmp), "base": "HEAD"})
            self.assertEqual(b_res["summary"]["uncovered"], 2)


class AsyncSupportTest(unittest.TestCase):
    def test_async_class_method_replay_and_debug_breakpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": [], "allowed_factory_prefixes": ["blackbox_stubs/"]}),
                encoding="utf-8",
            )
            stubs = tmp / "blackbox_stubs"
            stubs.mkdir()
            (stubs / "async_stub.py").write_text(
                "class FakeClient:\n"
                "    tag = 'ASYNC'\n"
                "def make_client(args):\n"
                "    return FakeClient()\n",
                encoding="utf-8",
            )
            mod = tmp / "async_svc.py"
            mod.write_text(
                "class AsyncSvc:\n"
                "    async def load(self, item):\n"
                "        val = f'{self.tag}:{item}'\n"
                "        return val\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "async-test",
                    "refs": [],
                    "entries": [
                        {
                            "name": "async_load",
                            "kind": "ast_function",
                            "path": "async_svc.py",
                            "symbol": "load",
                            "inputs": {"item": "42"},
                            "deps": {
                                "self": {
                                    "kind": "factory",
                                    "module": "blackbox_stubs/async_stub.py",
                                    "factory": "make_client",
                                    "args": {},
                                }
                            },
                            "expect": {"return": {"equals": "ASYNC:42"}},
                        }
                    ],
                }),
                encoding="utf-8",
            )

            # 1) Normal replay
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main(["run", "--root", str(tmp), "--format", "json", "--no-history"])
            self.assertEqual(rc, 0, buf.getvalue())

            # 2) Debug breakpoint hit inside async def
            hits = []

            class Probe(bdb.Bdb):
                def user_line(self, frame):
                    if self.break_here(frame):
                        hits.append((frame.f_lineno, frame.f_locals.get("val")))
                    self.set_continue()

            dbg = Probe()
            self.assertIsNone(dbg.set_break(str(mod.resolve()), 4))
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = dbg.runcall(workbench.main, ["debug", "--root", str(tmp), "--case", "async_load"])
            self.assertEqual(rc2, 0, buf2.getvalue())
            self.assertEqual(hits, [(4, "ASYNC:42")])

    def test_async_recorder_capture_and_decorator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            out_file = Path(tmp_str) / "rec.jsonl"

            @recorder.record(out=out_file)
            async def double_async(n: int) -> int:
                await asyncio.sleep(0)
                return n * 2

            val = asyncio.run(double_async(21))
            self.assertEqual(val, 42)
            rows = recorder.load_recordings(out_file)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["symbol"], "double_async")
            self.assertEqual(rows[0]["return_value"], 42)
            self.assertTrue(rows[0]["replayable"])

            # capture_call also handles async def
            cap = recorder.capture_call(double_async.__wrapped__, (5,))
            self.assertEqual(cap["return_value"], 10)


class BoundaryVariantsTest(unittest.TestCase):
    def test_boundary_variants_capture_returns_exceptions_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            (tmp / "calc.py").write_text(
                "from typing import Optional\n"
                "def safe_div(a: int, b: int, label: Optional[str] = 'ok'):\n"
                "    if label is None:\n"
                "        return 'no-label'\n"
                "    return f'{label}:{a // b}'\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "boundary-test",
                    "refs": [],
                    "entries": [
                        {
                            "name": "div_base",
                            "kind": "ast_function",
                            "path": "calc.py",
                            "symbol": "safe_div",
                            "inputs": {"a": 10, "b": 2, "label": "ok"},
                            "expect": {"return": {"equals": "ok:5"}},
                        }
                    ],
                }),
                encoding="utf-8",
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = workbench.main([
                    "boundary", "--root", str(tmp), "--case", "div_base", "--apply", "--format", "json",
                ])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["applied"])
            variants = payload["variants"]
            self.assertGreaterEqual(len(variants), 3)

            # Must include ZeroDivisionError variant for b=0 and 'no-label' variant for label=None
            raises_zero = [v for v in variants if v["inputs"].get("b") == 0 and v["expect"].get("raises") == "ZeroDivisionError"]
            none_label = [v for v in variants if "label" in v["inputs"] and v["inputs"]["label"] is None and v["expect"] == {"return": {"equals": "no-label"}}]
            self.assertEqual(len(raises_zero), 1)
            self.assertEqual(len(none_label), 1)

            # Applied manifest must pass validate AND run 100% green!
            self.assertEqual(workbench.main(["validate", "--root", str(tmp)]), 0)
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc_run = workbench.main(["run", "--root", str(tmp), "--format", "json", "--no-history"])
            self.assertEqual(rc_run, 0, buf2.getvalue())
            run_payload = json.loads(buf2.getvalue())
            self.assertEqual(run_payload["summary"]["failed"], 0)
            self.assertEqual(run_payload["summary"]["total"], 1 + len(variants))

            # Bridge command works too
            self.assertIn("blackbox_boundary_variants", bridge.HANDLERS)
            self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")




class AiHealingContextTest(unittest.TestCase):
    def test_wb_failure_text_includes_traceback_frames(self) -> None:
        from reelcase.bridge.healing import _wb_failure_text

        text = _wb_failure_text({
            "passed": False,
            "checks": [{"name": "return", "passed": False, "detail": "mismatch"}],
            "report": {
                "exception": {
                    "type": "TypeError",
                    "message": "unsupported operand type(s) for +: '_SelfStub' and 'int'",
                    "traceback": [
                        {"file": "/repo/app.py", "line": 12, "function": "run", "source": "return self.count + 1"},
                    ],
                },
                "stderr": "",
            },
        })
        self.assertIn(">>> app.py:12 (run): return self.count + 1", text)
        self.assertIn("TypeError", text)

    def test_referenced_type_defs_extracts_same_file_and_sibling_models(self) -> None:
        from reelcase.bridge.healing import _referenced_type_defs

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "models.py").write_text(
                "from dataclasses import dataclass\n"
                "@dataclass\n"
                "class ExternalCfg:\n"
                "    retries: int = 3\n",
                encoding="utf-8",
            )
            (tmp / "handler.py").write_text(
                "from dataclasses import dataclass\n"
                "from typing import Optional\n"
                "from models import ExternalCfg\n\n"
                "@dataclass\n"
                "class LocalItem:\n"
                "    sku: str\n\n"
                "def process(item: LocalItem, cfg: Optional[ExternalCfg] = None):\n"
                "    return item.sku\n",
                encoding="utf-8",
            )
            defs = _referenced_type_defs(tmp, {"path": "handler.py", "symbol": "process"})
            self.assertIn("class LocalItem:", defs)
            self.assertIn("sku: str", defs)
            self.assertIn("class ExternalCfg:", defs)
            self.assertIn("retries: int = 3", defs)

    def test_stub_failure_hint_routes_self_stub_and_network_errors(self) -> None:
        from reelcase.bridge.healing import _stub_failure_hint

        h_self = _stub_failure_hint(
            "TypeError: unsupported operand type(s) for +: '_SelfStub' and 'int'",
            {"deps": {"self": {"kind": "factory", "factory": "make_self"}}},
        )
        self.assertIn("deps.self.args", h_self)
        self.assertIn("attrs", h_self)

        h_net = _stub_failure_hint("NetworkBlockedError: blocked example.com:80", {})
        self.assertIn("NetworkBlockedError", h_net)
        self.assertIn("deps", h_net)




class ZeroAiFirstRunSuccessTest(unittest.TestCase):
    def test_import_stub_supports_context_manager_async_with_and_containers(self) -> None:
        from reelcase.blackbox import import_stubs

        with import_stubs.stub_modules(["fake_third_party_pkg"]):
            import fake_third_party_pkg as ftp  # type: ignore[import-not-found]

            with ftp.acquire_lock() as handle:
                self.assertIsNotNone(handle)
            self.assertEqual(len(ftp.items), 0)
            self.assertEqual(list(ftp.items), [])
            self.assertFalse("k" in ftp.items)
            self.assertIsNotNone(ftp.config["nested"])

            async def _use_async_ctx():
                async with ftp.AsyncClient() as cli:
                    return str(cli)

            self.assertIn("AsyncClient", asyncio.run(_use_async_ctx()))

    def test_class_method_static_self_inference_passes_first_run_without_ai(self) -> None:
        """含 with self.lock、self.retries > 0、self.cfg.get() 及默认参数的类方法，无 AI 首跑即绿。"""
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({
                    "reports_dir": "runs",
                    "redact_patterns": [],
                    "allowed_factory_prefixes": ["blackbox_stubs/"],
                }),
                encoding="utf-8",
            )
            mod = tmp / "worker.py"
            mod.write_text(
                "class Worker:\n"
                "    def execute(self, divisor: int, mode: str = 'fast'):\n"
                "        with self.lock:\n"
                "            if self.retries > 0:\n"
                "                prefix = self.cfg.get('prefix', 'ok')\n"
                "                return f'{prefix}:{mode}:{10 // divisor}'\n"
                "        return 'skip'\n",
                encoding="utf-8",
            )
            (tmp / "workbench.json").write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "self-infer-test",
                    "refs": [],
                    "entries": [],
                }),
                encoding="utf-8",
            )
            res = bridge.cmd_blackbox_generate_case({
                "root": str(tmp),
                "path": str(mod),
                "symbol": "execute",
            })
            self.assertTrue(res["replay"]["passed"], res)
            self.assertEqual(res["entry"]["inputs"]["mode"], "fast")
            self.assertEqual(res["entry"]["inputs"]["divisor"], 1)
            self.assertEqual(res["entry"]["expect"]["return"]["equals"], "ok:fast:10")
            attrs = res["entry"]["deps"]["self"]["args"]["attrs"]
            self.assertEqual(attrs["lock"], "threading.RLock")
            self.assertGreater(attrs["retries"], 0)
            self.assertEqual(attrs["cfg"], {})




class AiCreateAndRefineTest(unittest.TestCase):
    def test_ai_create_case_validates_replays_and_writes_with_backup(self) -> None:
        from unittest import mock
        from reelcase import aiconfig

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            mod = tmp / "shop.py"
            mod.write_text(
                "def checkout(stock: int, qty: int):\n"
                "    if qty > stock:\n"
                "        raise ValueError('out of stock')\n"
                "    return stock - qty\n",
                encoding="utf-8",
            )
            manifest = tmp / "workbench.json"
            manifest.write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "shop-wb",
                    "refs": [],
                    "entries": [],
                }),
                encoding="utf-8",
            )
            fake_reply = json.dumps({
                "entry": {
                    "name": "ai_checkout",
                    "inputs": {"stock": 2, "qty": 5},
                    "expect": {"raises": "ValueError"},
                }
            })
            with mock.patch.object(bridge, "_require_ai_profile", return_value=mock.Mock()), \
                 mock.patch.object(aiconfig, "chat", return_value=fake_reply):
                self.assertIn("blackbox_ai_create_case", bridge.HANDLERS)
                res = bridge.cmd_blackbox_ai_create_case({
                    "root": str(tmp),
                    "path": str(mod),
                    "symbol": "checkout",
                    "instruction": "库存不足时抛 ValueError",
                })
            self.assertTrue(res["created"], res)
            self.assertEqual(res["name"], "ai_checkout")
            self.assertTrue(Path(res["backup"]).is_file())
            saved = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["entries"]), 1)
            self.assertEqual(saved["entries"][0]["expect"], {"raises": "ValueError"})

    def test_refine_case_adds_variant_that_kills_surviving_mutants(self) -> None:
        from unittest import mock
        from reelcase import aiconfig

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            (tmp / "framework_config.json").write_text(
                json.dumps({"reports_dir": "runs", "redact_patterns": []}),
                encoding="utf-8",
            )
            mod = tmp / "discount.py"
            mod.write_text(
                "def discount(qty: int, price: int):\n"
                "    if qty > 0:\n"
                "        return qty + price\n"
                "    return 0\n",
                encoding="utf-8",
            )
            manifest = tmp / "workbench.json"
            manifest.write_text(
                json.dumps({
                    "schema_version": "workbench-v1",
                    "name": "disc-wb",
                    "refs": [],
                    "entries": [
                        {
                            "name": "disc_pos",
                            "kind": "ast_function",
                            "path": "discount.py",
                            "symbol": "discount",
                            "inputs": {"qty": 10, "price": 5},
                            "expect": {"return": {"equals": 15}},
                        }
                    ],
                }),
                encoding="utf-8",
            )
            # AI adds an extends variant covering qty=0 branch, killing surviving mutants
            fake_reply = json.dumps({
                "mode": "variant",
                "entry": {
                    "name": "disc_zero",
                    "extends": "disc_pos",
                    "inputs": {"qty": 0},
                    "expect": {"return": {"equals": 0}},
                },
            })
            with mock.patch.object(bridge, "_require_ai_profile", return_value=mock.Mock()), \
                 mock.patch.object(aiconfig, "chat", return_value=fake_reply):
                self.assertIn("blackbox_refine_case", bridge.HANDLERS)
                res = bridge.cmd_blackbox_refine_case({
                    "root": str(tmp),
                    "caseName": "disc_pos",
                })
            self.assertTrue(res["refined"], res)
            self.assertEqual(res["mode"], "variant")
            self.assertGreater(res["mutation_after"]["killed"], res["mutation_before"]["killed"])
            saved = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual([e["name"] for e in saved["entries"]], ["disc_pos", "disc_zero"])




class WorkbenchSchemaParityTest(unittest.TestCase):
    def test_schema_covers_all_allowed_entry_and_option_keys(self) -> None:
        schema = json.loads((REPO / "schemas" / "workbench.schema.json").read_text(encoding="utf-8"))
        entry_props = set(schema["definitions"]["entry"]["properties"].keys())
        opt_props = set(schema["definitions"]["options"]["properties"].keys())
        self.assertTrue(
            workbench.ALLOWED_ENTRY.issubset(entry_props),
            f"schema 缺失 entry 字段: {sorted(workbench.ALLOWED_ENTRY - entry_props)}",
        )
        self.assertTrue(
            workbench.ALLOWED_OPTIONS.issubset(opt_props),
            f"schema 缺失 options 字段: {sorted(workbench.ALLOWED_OPTIONS - opt_props)}",
        )
        ret_props = set(schema["definitions"]["entry"]["properties"]["expect"]["properties"]["return"]["properties"].keys())
        for field in ("ignore_fields", "unordered", "comparator"):
            self.assertIn(field, ret_props)
        self.assertIn("null", schema["definitions"]["entry"]["properties"]["expect"]["properties"]["return"]["type"])


if __name__ == "__main__":
    unittest.main()
