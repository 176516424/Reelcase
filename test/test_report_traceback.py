"""报告异常位置明细（v0.16.0）回归测试。

覆盖：exc_info 捕获 traceback 帧（文件/行号/函数/源码）、
报告 HTML 渲染"异常位置（报错行 · 调用栈）"表与最后帧标记。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase.blackbox import report_builder  # noqa: E402
from reelcase.blackbox.executors import exc_info  # noqa: E402


def _sample_report(exception=None):
    return {
        "schema_version": "v1",
        "scenario": {
            "name": "demo",
            "description": "test",
            "target": {"path": "x.py", "kind": "ast_function", "symbol": "f"},
            "inputs": {},
            "expect": {},
        },
        "target_sha256": {"before": "a", "after": "a", "match": True},
        "generated_at": "20260101_000000_000000",
        "input_snapshot": {},
        "network": {"mode": "block"},
        "isolation": {},
        "http": None,
        "deps_calls": [],
        "logs": [],
        "stdout": "",
        "stderr": "",
        "return_value": None,
        "exception": exception,
        "checks": [],
        "passed": False,
        "warnings": [],
    }


class ExcInfoTest(unittest.TestCase):
    def test_captures_traceback_frames(self):
        try:
            value = "fixture-value"
            value.desired_digest
        except AttributeError as exc:
            info = exc_info(exc)
        self.assertEqual(info["type"], "AttributeError")
        self.assertIn("traceback", info)
        self.assertTrue(info["traceback"])
        last = info["traceback"][-1]
        self.assertEqual(last["function"], "test_captures_traceback_frames")
        self.assertIn("desired_digest", last["source"])

    def test_legacy_fields_unchanged(self):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            info = exc_info(exc)
        self.assertEqual(info["type"], "ValueError")
        self.assertEqual(info["message"], "boom")
        self.assertFalse(info["framework_error"])


class ReportHtmlTest(unittest.TestCase):
    def test_renders_exception_location(self):
        exception = {
            "type": "AttributeError",
            "message": "'str' object has no attribute 'desired_digest'",
            "framework_error": False,
            "traceback": [
                {"file": "upgrader.py", "line": 426, "function": "execute_upgrade",
                 "source": "desired_d16 = short_digest16(release.desired_digest)"},
                {"file": "harness.py", "line": 231, "function": "_invoke",
                 "source": "result[\"return_value\"] = _call_function(...)"},
            ],
        }
        html = report_builder.build_html(_sample_report(exception))
        self.assertIn("异常位置（报错行 · 调用栈）", html)
        self.assertIn("upgrader.py:426", html)
        self.assertIn("execute_upgrade()", html)
        self.assertIn("desired_d16 = short_digest16", html)
        self.assertIn("&gt;&gt;&gt;", html)

    def test_no_exception_still_renders(self):
        html = report_builder.build_html(_sample_report(None))
        self.assertNotIn("异常位置（报错行", html)


if __name__ == "__main__":
    unittest.main()
