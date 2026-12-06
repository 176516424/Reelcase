"""v0.20.0 AI 跨档降级与 token 计量测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase import aiconfig  # noqa: E402


def profile(name, model="m"):
    return aiconfig.AIProfile(
        name=name, base_url="http://127.0.0.1:9/v1", model=model, api_key="x"
    )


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
        cfg = aiconfig.AIConfig(
            active="a", profiles={"a": profile("a"), "b": profile("b")},
            fallback_profiles=["b"],
        )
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
        cfg = aiconfig.AIConfig(
            active="a", profiles={"a": profile("a"), "b": profile("b")},
            fallback_profiles=["b"],
        )
        with mock.patch.object(aiconfig, "chat",
                               side_effect=aiconfig.AIError("down")):
            with self.assertRaises(aiconfig.AIError) as ctx:
                aiconfig.chat_with_fallback(cfg, [{"content": "q"}])
        self.assertIn("所有 AI profile 均失败", str(ctx.exception))

    def test_07_usage_out_only_has_success_profile(self):
        cfg = aiconfig.AIConfig(
            active="a", profiles={"a": profile("a"), "b": profile("b")},
            fallback_profiles=["b"],
        )
        ub = aiconfig.AIUsage(profile="b", total_tokens=7)

        def fake_chat(p, messages, **kwargs):
            out = kwargs.get("usage_out")
            if p.name == "a":
                if out is not None:
                    out.append(aiconfig.AIUsage(profile="a", total_tokens=5))
                raise aiconfig.AIError("down")
            if out is not None:
                out.append(ub)
            return "ok"

        usage_out = []
        with mock.patch.object(aiconfig, "chat", side_effect=fake_chat):
            aiconfig.chat_with_fallback(cfg, [{"content": "q"}], usage_out=usage_out)
        # 失败档 a 的 usage 用了局部 list，不应污染外部；外部只有成功的 b
        self.assertEqual([u.profile for u in usage_out], ["b"])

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
        # a 超预算被跳过，直接用 b
        self.assertEqual(calls, ["b"])

    def test_09_run_budget_rejects_overspend(self):
        p = aiconfig.AIProfile(
            name="p", base_url="http://127.0.0.1:9/v1", model="m",
            max_tokens_per_run=3,
        )
        usage = aiconfig.AIUsage(total_tokens=10, profile="p", model="m")
        out = []
        with self.assertRaises(aiconfig.AIError) as ctx:
            aiconfig.record_usage(p, "text", usage, out)
        self.assertIn("单次 token 预算超限", str(ctx.exception))
        # 超限仍记录 usage（便于核对花了多少），但不返回文本
        self.assertEqual(len(out), 1)

    def test_10_run_budget_allows_within_limit(self):
        p = aiconfig.AIProfile(
            name="p", base_url="x", model="m", max_tokens_per_run=100,
        )
        usage = aiconfig.AIUsage(total_tokens=10, profile="p")
        text = aiconfig.record_usage(p, "ok", usage)
        self.assertEqual(text, "ok")


if __name__ == "__main__":
    unittest.main()
