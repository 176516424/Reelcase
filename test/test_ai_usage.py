"""v0.20.0 AI 跨档降级与 token 计量测试（含 R3 九探针回归）。"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase import aiconfig, engine  # noqa: E402


def profile(name, model="m"):
    return aiconfig.AIProfile(
        name=name, base_url="http://127.0.0.1:9/v1", model=model, api_key="x"
    )


def _cfg(*names):
    """构造 active + fallback_profiles 的配置。"""
    profiles = {n: profile(n) for n in names}
    return aiconfig.AIConfig(active=names[0], profiles=profiles,
                             fallback_profiles=list(names[1:]))


class AIUsageTest(unittest.TestCase):
    def test_01_extract_usage_from_response(self):
        result = {
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "choices": [{"message": {"content": "hi"}}],
        }
        u = aiconfig._extract_usage(result, profile("p"), "generator", 100,
                                    [{"content": "q"}], "hi")
        self.assertFalse(u.estimated)
        self.assertEqual(u.total_tokens, 15)
        self.assertEqual(u.profile, "p")

    def test_02_extract_usage_estimated_when_missing(self):
        result = {"choices": [{"message": {"content": "hello world"}}]}
        u = aiconfig._extract_usage(result, profile("p"), "generator", 50,
                                    [{"content": "问题"}], "hello world")
        self.assertTrue(u.estimated)
        self.assertGreater(u.total_tokens, 0)

    def test_03_fallback_profiles_parse_and_save(self):
        cfg = aiconfig.AIConfig(
            active="a",
            profiles={"a": profile("a"), "b": profile("b"), "c": profile("c")},
            fallback_profiles=["b", "c"],
        )
        self.assertEqual([p.name for p in cfg.resolve_fallbacks()], ["a", "b", "c"])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            cfg.save(path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["fallback_profiles"], ["b", "c"])
            loaded = aiconfig.AIConfig._from_data(data)
            self.assertEqual(loaded.fallback_profiles, ["b", "c"])

    def test_04_resolve_fallbacks_dedup_and_missing(self):
        cfg = aiconfig.AIConfig(
            active="a", profiles={"a": profile("a"), "b": profile("b")},
            fallback_profiles=["a", "b", "ghost"],
        )
        self.assertEqual([p.name for p in cfg.resolve_fallbacks()], ["a", "b"])

    def test_05_cross_profile_fallback_on_failure(self):
        cfg = _cfg("a", "b")
        calls = []

        def fake_chat(p, messages, **kwargs):
            calls.append(p.name)
            if p.name == "a":
                raise aiconfig.AIError("模拟 profile A 不可用")
            return "ok-from-b"

        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            text = aiconfig.chat_with_fallback(cfg, [{"content": "q"}])
        self.assertEqual(text, "ok-from-b")
        self.assertEqual(calls, ["a", "b"])

    def test_06_all_profiles_fail_raises(self):
        cfg = _cfg("a", "b")
        with mock.patch.object(aiconfig, "chat",
                               side_effect=aiconfig.AIError("down")):
            with self.assertRaises(aiconfig.AIError) as ctx:
                aiconfig.chat_with_fallback(cfg, [{"content": "q"}])
        self.assertIn("所有 AI profile 均失败", str(ctx.exception))

    def test_07_failed_profile_usage_is_recorded(self):
        """修正：失败档 a 的真实消耗也计入 usage_out（旧断言把资损写成了期望）。"""
        cfg = _cfg("a", "b")

        def fake_chat(p, messages, **kwargs):
            out = kwargs.get("usage_out")
            if out is not None:
                out.append(aiconfig.AIUsage(profile=p.name, total_tokens=5))
            if p.name == "a":
                raise aiconfig.AIError("down")
            return "ok"

        usage_out = []
        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            aiconfig.chat_with_fallback(cfg, [{"content": "q"}], usage_out=usage_out)
        self.assertEqual([u.profile for u in usage_out], ["a", "b"])

    def test_08_session_budget_skips_profile(self):
        cfg = aiconfig.AIConfig(
            active="a",
            profiles={
                "a": aiconfig.AIProfile(name="a", base_url="x", model="m",
                                        max_tokens_per_session=100),
                "b": profile("b"),
            },
            fallback_profiles=["b"],
        )
        calls = []

        def fake_chat(p, messages, **kwargs):
            calls.append(p.name)
            return "ok"

        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            aiconfig.chat_with_fallback(cfg, [{"content": "q"}], session_used=150)
        self.assertEqual(calls, ["b"])

    def test_09_run_budget_rejects_overspend(self):
        p = aiconfig.AIProfile(
            name="p", base_url="http://127.0.0.1:9/v1", model="m",
            max_tokens_per_run=3,
        )
        usage = aiconfig.AIUsage(total_tokens=10, profile="p", model="m")
        out = []
        with self.assertRaises(aiconfig.BudgetExceededError) as ctx:
            aiconfig.record_usage(p, "text", usage, out)
        self.assertIn("单次 token 预算超限", str(ctx.exception))
        # 超限仍先记账（真实花费），但标记 rejected
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].rejected)

    def test_10_run_budget_allows_within_limit(self):
        p = aiconfig.AIProfile(
            name="p", base_url="x", model="m", max_tokens_per_run=100,
        )
        usage = aiconfig.AIUsage(total_tokens=10, profile="p")
        text = aiconfig.record_usage(p, "ok", usage)
        self.assertEqual(text, "ok")
        self.assertFalse(usage.rejected)

    # ---- 以下为 R3 九探针回归新增用例 ----

    def test_11_probe_a_malformed_usage_never_raises(self):
        """探针 A：非法 token 字段返回 estimated AIUsage，绝不抛非 AIError。"""
        result = {
            "usage": {"prompt_tokens": "abc", "completion_tokens": 5,
                      "total_tokens": None},
            "choices": [{"message": {"content": "hi"}}],
        }
        u = aiconfig._extract_usage(result, profile("p"), "generator", 0,
                                    [{"content": "q"}], "hi")
        self.assertIsInstance(u, aiconfig.AIUsage)
        self.assertTrue(u.estimated)
        self.assertEqual(u.total_tokens, 0)

    def test_11b_probe_b_empty_usage_is_estimated(self):
        """探针 B：usage={} 视为缺失，回退粗估而不是精确 0。"""
        result = {"usage": {}, "choices": [{"message": {"content": "hi"}}]}
        u = aiconfig._extract_usage(result, profile("p"), "generator", 0,
                                    [{"content": "问题"}], "回复")
        self.assertTrue(u.estimated)
        self.assertGreater(u.total_tokens, 0)

    def test_12_probe_c_session_preestimate_blocks(self):
        """探针 C：cap=100，used=95，本次估 20 → 不放行，抛预算错误。"""
        cfg = aiconfig.AIConfig(
            active="a",
            profiles={"a": aiconfig.AIProfile(
                name="a", base_url="x", model="m", max_tokens_per_session=100)},
        )
        messages = [{"role": "user", "content": "汉字" * 15}]
        self.assertEqual(aiconfig._estimate_messages(messages), 20)
        calls = []

        def fake_chat(p, messages, **kwargs):
            calls.append(p.name)
            return "ok"

        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            with self.assertRaises(aiconfig.BudgetExceededError):
                aiconfig.chat_with_fallback(cfg, messages, session_used=95)
        self.assertEqual(calls, [])

    def test_13_probe_d_budget_error_not_downgraded(self):
        """探针 D：预算超限立即上抛，不尝试 profile b；已花 token 仍记账。"""
        cfg = _cfg("a", "b")
        calls = []

        def fake_chat(p, messages, **kwargs):
            calls.append(p.name)
            out = kwargs.get("usage_out")
            if p.name == "a":
                if out is not None:
                    out.append(aiconfig.AIUsage(
                        profile="a", total_tokens=10, rejected=True))
                raise aiconfig.BudgetExceededError("单次 token 预算超限：10 > 3")
            return "ok-from-b"

        usage_out = []
        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            with self.assertRaises(aiconfig.BudgetExceededError):
                aiconfig.chat_with_fallback(cfg, [{"content": "q"}],
                                            usage_out=usage_out)
        self.assertEqual(calls, ["a"])
        self.assertEqual(len(usage_out), 1)
        self.assertEqual(usage_out[0].total_tokens, 10)
        self.assertTrue(usage_out[0].rejected)

    def test_14_probe_g_concurrent_budget_not_exceeded(self):
        """探针 G：两线程共享 Reelcase，各消耗 80、cap=100 → 总额不超且第二次被拒。"""
        cfg = aiconfig.AIConfig(
            active="a",
            profiles={"a": aiconfig.AIProfile(
                name="a", base_url="x", model="m", max_tokens_per_session=100)},
        )
        eng = engine.Reelcase(profile("a"), config=cfg, verbose=False)
        messages = [{"role": "user", "content": "汉字" * 15}]  # 预估 20
        results = []

        def fake_chat(p, messages, **kwargs):
            out = kwargs.get("usage_out")
            if out is not None:
                out.append(aiconfig.AIUsage(profile="a", total_tokens=80))
            return "ok"

        def worker():
            try:
                eng._call_ai(messages, stage="generator")
                results.append("ok")
            except aiconfig.BudgetExceededError:
                results.append("budget")
            except Exception as exc:  # 让断言给出可读信息
                results.append(f"other: {exc}")

        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
        self.assertLessEqual(sum(u.total_tokens for u in eng.usage), 100)
        self.assertIn("budget", results)
        self.assertEqual(results.count("ok"), 1)

    def test_15_probe_i_generate_never_writes_on_budget_error(self):
        """探针 I：triage 阶段预算超限 → written=False，文件不落盘。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "calc.py"
            source.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            out = root / "test_calc.py"
            out.write_text("# 原有内容\n", encoding="utf-8")
            eng = engine.Reelcase(profile("a"), rounds=2, verbose=False)

            def fake_call(messages, *, stage, max_tokens=None):
                if stage == "planner":
                    return '{"functions": []}'
                if stage == "generator":
                    return "def test_add():\n    assert add(1, 2) == 3\n"
                raise aiconfig.BudgetExceededError("会话预算超限")

            failed = engine.RunResult(
                failed=1, returncode=1, output="1 failed",
                failures=[{"name": "test_add", "message": "AssertionError"}],
            )
            with mock.patch.object(eng, "_call_ai", side_effect=fake_call), \
                 mock.patch.object(eng, "_run_pytest", return_value=failed), \
                 mock.patch.object(engine.validator, "validate", return_value=[]):
                result = eng.generate(str(source), str(out))
            self.assertFalse(result["ok"])
            self.assertFalse(result["written"])
            self.assertEqual(out.read_text(encoding="utf-8"), "# 原有内容\n")

    def test_16_write_gate_blocks_rejected_usage(self):
        """写盘前统一闸门：usage 中存在 rejected=True 时强制 written=False。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "calc.py"
            source.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            out = root / "test_calc.py"
            eng = engine.Reelcase(profile("a"), rounds=1, verbose=False)
            eng.usage = [aiconfig.AIUsage(profile="a", total_tokens=5,
                                          rejected=True)]
            passed = engine.RunResult(passed=1, returncode=0, output="1 passed")
            with mock.patch.object(eng, "_call_ai",
                                   side_effect=['{"functions": []}',
                                                "def test_add():\n    pass\n"]), \
                 mock.patch.object(eng, "_run_pytest", return_value=passed), \
                 mock.patch.object(engine.validator, "validate", return_value=[]):
                result = eng.generate(str(source), str(out))
            self.assertFalse(result["written"])
            self.assertFalse(out.exists())

    def test_17_active_profile_wins_over_config(self):
        """P1-5：同时传 profile=A 与 config(active=B) 时请求走 A。"""
        cfg = aiconfig.AIConfig(active="b",
                                profiles={"a": profile("a"), "b": profile("b")})
        eng = engine.Reelcase(profile("a"), config=cfg, verbose=False)
        calls = []

        def fake_chat(p, messages, **kwargs):
            calls.append(p.name)
            return "ok"

        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            eng._call_ai([{"content": "q"}], stage="generator")
        self.assertEqual(calls, ["a"])

    def test_18_probe_f_rough_estimate_and_no_hard_gate(self):
        """探针 F：100 汉字粗估 ≤150；estimated 调用不触发单次硬拒。"""
        messages = [{"role": "user", "content": "汉" * 100}]
        self.assertLessEqual(aiconfig._estimate_messages(messages), 150)
        result = {"choices": [{"message": {"content": "字" * 100}}]}
        u = aiconfig._extract_usage(result, profile("p"), "generator", 0,
                                    messages, "字" * 100)
        self.assertTrue(u.estimated)
        self.assertLessEqual(u.total_tokens, 150)
        p = aiconfig.AIProfile(name="p", base_url="x", model="m",
                               max_tokens_per_run=10)
        out = []
        with contextlib.redirect_stderr(io.StringIO()):
            text = aiconfig.record_usage(p, "ok", u, out)
        self.assertEqual(text, "ok")
        self.assertFalse(u.rejected)

    def test_19_probe_h_bad_budget_type_loads_as_zero(self):
        """探针 H：预算字段类型错误在加载时归 0 + warning，不抛 TypeError。"""
        data = {"active": "a", "profiles": {"a": {
            "name": "a", "base_url": "x", "model": "m",
            "max_tokens_per_run": "abc",
            "max_tokens_per_session": -5,
            "timeout": True,
        }}}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            cfg = aiconfig.AIConfig._from_data(data)
        self.assertEqual(cfg.profiles["a"].max_tokens_per_run, 0)
        self.assertEqual(cfg.profiles["a"].max_tokens_per_session, 0)
        self.assertEqual(cfg.profiles["a"].timeout, 0)
        self.assertIn("警告", err.getvalue())

    def test_20_multimodal_content_uses_text_field(self):
        """多模态 content(list[dict]) 只计 text 字段，不把 repr 的引号算进去。"""
        messages = [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "http://x"}},
            {"type": "text", "text": "你好"},
        ]}]
        self.assertEqual(aiconfig._estimate_messages(messages), 2)
        result = {"choices": [{"message": {"content": "ok"}}]}
        u = aiconfig._extract_usage(result, profile("p"), "generator", 0,
                                    messages, "ok")
        self.assertEqual(u.prompt_tokens, 2)

    def test_21_exact_usage_accounting_still_hard_gate(self):
        """精确 usage 仍做硬闸门，并在拒绝前完成记账。"""
        p = aiconfig.AIProfile(name="p", base_url="x", model="m",
                               max_tokens_per_run=3)
        u = aiconfig.AIUsage(profile="p", total_tokens=10, estimated=False)
        out = []
        with self.assertRaises(aiconfig.BudgetExceededError):
            aiconfig.record_usage(p, "text", u, out)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].rejected)


if __name__ == "__main__":
    unittest.main()
