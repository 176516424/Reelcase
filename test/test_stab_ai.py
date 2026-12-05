"""AI 链路稳定性失败注入测试（零第三方依赖，python -m unittest 可跑）。

覆盖 v0.13.1 稳定性 Review 的 AI 条目：
- S-AI-1  chat 超时归一 + 慢速滴流总期限
- S-Data-2 配置原子写 / 坏 JSON 恢复 / 禁止静默覆盖
- S-AI-6  分层模型 404 回退主 model
- S-AI-2  generate 失败轮次绝不写盘
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase import aiconfig, engine  # noqa: E402


def _profile(**overrides) -> aiconfig.AIProfile:
    base = dict(name="stab", base_url="http://127.0.0.1:9/v1",
                model="main-model", api_key="sk-test", timeout=1)
    base.update(overrides)
    return aiconfig.AIProfile(**base)


def _chat_reply(text: str = "OK") -> bytes:
    return json.dumps({"choices": [{"message": {"content": text}}]}).encode("utf-8")


class _FakeResponse:
    """一次性返回完整 JSON 的 urlopen 响应替身。"""

    def __init__(self, payload: bytes):
        self.payload = payload
        self.sent = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read1(self, _n=-1):
        if self.sent:
            return b""
        self.sent = True
        return self.payload

    def read(self, _n=-1):
        return self.read1()

    def close(self):
        pass


class ChatStabilityTest(unittest.TestCase):
    def test_native_timeout_error_is_normalized(self):
        """原生 TimeoutError 不是 URLError 子类，必须归一为带 timeout 的 AIError。"""
        with mock.patch.object(aiconfig.urllib.request, "urlopen",
                               side_effect=TimeoutError("timed out")):
            with self.assertRaises(aiconfig.AIError) as ctx:
                aiconfig.chat(_profile(), [{"role": "user", "content": "hi"}])
        self.assertIn("timeout", str(ctx.exception).lower())

    def test_slow_drip_is_bounded_by_total_deadline(self):
        """慢速滴流端点：每 0.2s 发 5 字节，持续远超 2×timeout；必须在总期限内失败。"""
        interval = 0.2

        class DripHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(b"xxxxx")
                        self.wfile.flush()
                        time.sleep(interval)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), DripHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        started = time.monotonic()
        try:
            profile = _profile(
                base_url=f"http://127.0.0.1:{server.server_port}/v1", timeout=0.3)
            with self.assertRaises(aiconfig.AIError) as ctx:
                aiconfig.chat(profile, [{"role": "user", "content": "hi"}])
            elapsed = time.monotonic() - started
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)
        self.assertIn("timeout", str(ctx.exception).lower())
        self.assertLess(elapsed, 3.0, f"慢速滴流未在总期限内返回：{elapsed:.2f}s")

    def test_layered_model_404_falls_back_to_main_model(self):
        """分层模型名拼错返回 404/invalid model 时，自动回退主 model 一次。"""
        seen: list[str] = []

        def fake_urlopen(req, timeout=None):
            model = json.loads(req.data.decode("utf-8"))["model"]
            seen.append(model)
            if model == "typo-model":
                raise urllib.error.HTTPError(
                    req.full_url, 404, "Not Found", {},
                    io.BytesIO(b'{"error":"invalid model"}'))
            return _FakeResponse(_chat_reply("fallback-ok"))

        profile = _profile(model="main-model", planner_model="typo-model")
        with mock.patch.object(aiconfig.urllib.request, "urlopen", side_effect=fake_urlopen):
            out = aiconfig.chat(profile, [{"role": "user", "content": "hi"}],
                                stage="planner")
        self.assertEqual(out, "fallback-ok")
        self.assertEqual(seen, ["typo-model", "main-model"])

    def test_valid_layered_model_is_not_retried(self):
        """正常路径：有效分层模型仍优先，且只请求一次。"""
        seen: list[str] = []

        def fake_urlopen(req, timeout=None):
            seen.append(json.loads(req.data.decode("utf-8"))["model"])
            return _FakeResponse(_chat_reply("planner-ok"))

        profile = _profile(model="main-model", planner_model="good-planner")
        with mock.patch.object(aiconfig.urllib.request, "urlopen", side_effect=fake_urlopen):
            out = aiconfig.chat(profile, [{"role": "user", "content": "hi"}],
                                stage="planner")
        self.assertEqual(out, "planner-ok")
        self.assertEqual(seen, ["good-planner"])


class ConfigStabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "config.json"

    def _cfg(self) -> aiconfig.AIConfig:
        cfg = aiconfig.AIConfig()
        cfg.add("preset", "custom", base_url="http://x/v1", model="m",
                api_key="sk-secret")
        return cfg

    def test_save_is_atomic_on_write_failure(self):
        """写入中失败（fsync 抛错）时原 config 字节不变，且临时文件被清理。"""
        cfg = self._cfg()
        cfg.save(self.path)
        before = self.path.read_bytes()
        cfg.profiles["preset"].api_key = "sk-new-secret"
        with mock.patch.object(aiconfig.os, "fsync", side_effect=OSError("disk full")):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(OSError):
                    cfg.save(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn(b"sk-new-secret", self.path.read_bytes())
        self.assertEqual(list(self.path.parent.glob(".*.tmp")), [])

    def test_bad_json_is_not_silently_loaded_as_empty(self):
        """坏 JSON 必须带 load_error 标记 + stderr 警告，且非 force 拒绝覆盖。"""
        self.path.write_text("{ this is not json", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            cfg = aiconfig.AIConfig.load(self.path)
        self.assertTrue(cfg.load_error)
        self.assertIn("警告", err.getvalue())
        with self.assertRaises(aiconfig.AIError):
            cfg.save(self.path)
        self.assertIn("not json", self.path.read_text(encoding="utf-8"))
        # force=True 才允许显式覆盖坏文件
        cfg.save(self.path, force=True)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")),
                         {"active": "", "profiles": {}})

    def test_bad_json_recovers_from_bak(self):
        """有合法 .bak 时从备份恢复，不产生 load_error。"""
        cfg = self._cfg()
        cfg.save(self.path)
        cfg.save(self.path)  # 本次把上一版合法内容备份为 .bak
        bak = Path(str(self.path) + ".bak")
        self.assertTrue(bak.exists())
        self.path.write_text("{ broken", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            loaded = aiconfig.AIConfig.load(self.path)
        self.assertEqual(loaded.load_error, "")
        self.assertIn("preset", loaded.profiles)
        self.assertEqual(loaded.profiles["preset"].api_key, "sk-secret")


class GenerateStabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "calc.py"
        self.source.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        self.out = self.root / "test_calc.py"
        self.out.write_text("# 用户已有文件，失败时不得改动\n", encoding="utf-8")

    def _engine(self, rounds: int) -> engine.Reelcase:
        return engine.Reelcase(_profile(), rounds=rounds, verbose=False)

    def test_second_round_syntax_error_never_writes(self):
        """第 1 轮 pytest 失败、第 2 轮语法错误：不写盘，原文件字节不变。"""
        valid = "def test_add():\n    assert add(1, 2) == 3\n"
        bad = "def test_add(:\n    pass\n"
        plan = '{"functions": []}'
        triage = ('{"triage":[{"test":"test_add","category":"generation_error",'
                  '"confidence":0.9,"reason":"syntax"}]}')
        before = self.out.read_bytes()
        eng = self._engine(2)
        with mock.patch.object(aiconfig, "chat", side_effect=[plan, valid, triage, bad]), \
             mock.patch.object(eng, "_run_pytest",
                               return_value=engine.RunResult(failed=1, returncode=1,
                                                             output="1 failed")):
            result = eng.generate(str(self.source), str(self.out))
        self.assertFalse(result["ok"])
        self.assertFalse(result["written"])
        self.assertEqual(self.out.read_bytes(), before)

    def test_pytest_timeout_never_writes(self):
        """pytest 超时（returncode=-1 / errors>0）一律不写盘。"""
        valid = "def test_add():\n    assert add(1, 2) == 3\n"
        before = self.out.read_bytes()
        eng = self._engine(1)
        timed_out = engine.RunResult(errors=1, returncode=-1, output="pytest 超时（120s）")
        with mock.patch.object(aiconfig, "chat",
                               side_effect=['{"functions": []}', valid]), \
             mock.patch.object(eng, "_run_pytest", return_value=timed_out):
            result = eng.generate(str(self.source), str(self.out))
        self.assertFalse(result["ok"])
        self.assertFalse(result["written"])
        self.assertEqual(self.out.read_bytes(), before)

    def test_success_writes_atomically_with_backup(self):
        """成功路径：原子写盘并备份原文件，written=True 与 ok=True 一致。"""
        valid = "def test_add():\n    assert add(1, 2) == 3\n"
        before = self.out.read_bytes()
        eng = self._engine(1)
        passed = engine.RunResult(passed=1, returncode=0, output="1 passed")
        with mock.patch.object(aiconfig, "chat",
                               side_effect=['{"functions": []}', valid]), \
             mock.patch.object(eng, "_run_pytest", return_value=passed):
            result = eng.generate(str(self.source), str(self.out))
        self.assertTrue(result["ok"])
        self.assertTrue(result["written"])
        self.assertEqual(self.out.read_text(encoding="utf-8"), valid.strip())
        backups = list(self.root.glob("test_calc.py.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
