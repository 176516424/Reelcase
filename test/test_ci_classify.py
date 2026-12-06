"""v0.19.0 CI 失败归因测试：三分类 + 退出码语义 + 阴性对照。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cross_project"))

import classify  # noqa: E402


class ClassifyTest(unittest.TestCase):
    def test_01_pass(self):
        r = classify.classify_run("汇总: 34/34 通过\n[PASS] gcp_joinurl_basic", "", 0)
        self.assertEqual(r["category"], "PASS")

    def test_02_environment_module_missing(self):
        r = classify.classify_run("ModuleNotFoundError: No module named 'yaml'", "", 1)
        self.assertEqual(r["category"], "environment")
        self.assertIn("依赖", r["evidence"])

    def test_03_environment_permission(self):
        r = classify.classify_run("PermissionError: [Errno 13] Permission denied", "", 1)
        self.assertEqual(r["category"], "environment")

    def test_04_tool_lookup_error(self):
        r = classify.classify_run("LookupError: 无法抽取符号 foo", "", 1)
        self.assertEqual(r["category"], "tool")

    def test_05_tool_bridge_traceback(self):
        r = classify.classify_run("Traceback ... File bridge.py line 42", "", 1)
        self.assertEqual(r["category"], "tool")

    def test_06_case_diff_drift(self):
        r = classify.classify_run("引用指纹失配: sha256 mismatch", "", 1)
        self.assertEqual(r["category"], "case_diff")

    def test_07_case_diff_assertion(self):
        r = classify.classify_run("[FAIL] gcp_joinurl_basic: 期望 equals A，实际 B", "", 1)
        self.assertEqual(r["category"], "case_diff")

    def test_08_priority_tool_over_environment(self):
        # 同时含依赖缺失与工具 traceback：应归 tool（最需人工介入）
        text = "ModuleNotFoundError: yaml\nTraceback ... File bridge.py line 9"
        r = classify.classify_run(text, "", 1)
        self.assertEqual(r["category"], "tool")

    def test_09_no_fail_nonzero_rc_falls_back_to_environment(self):
        r = classify.classify_run("something unexpected happened", "", 1)
        self.assertEqual(r["category"], "environment")
        self.assertFalse(r["matched"])
        self.assertIn("evidence_excerpt", r)

    def test_10_exit_code_semantics(self):
        self.assertEqual(classify.EXIT_CODES["PASS"], 0)
        self.assertEqual(classify.EXIT_CODES["case_diff"], 2)
        self.assertEqual(classify.EXIT_CODES["environment"], 3)
        self.assertEqual(classify.EXIT_CODES["tool"], 4)

    def test_11_build_summary_schema(self):
        cases = [
            {"name": "a", "stdout": "汇总: 1/1 通过", "returncode": 0},
            {"name": "b", "stdout": "ModuleNotFoundError: yaml", "returncode": 1},
            {"name": "c", "stdout": "LookupError: 无法抽取符号", "returncode": 1},
        ]
        s = classify.build_summary(cases, total=3)
        self.assertEqual(s["schema"], "reelcase-ci-summary-v1")
        self.assertEqual(s["counts"], {"total": 3, "passed": 1, "failed": 2})
        self.assertEqual(s["dominant_category"], "tool")
        self.assertEqual(classify.exit_code_for(s), 4)
        cats = {c["category"] for c in s["classification"]}
        self.assertEqual(cats, {"environment", "tool"})

    def test_12_summary_all_pass(self):
        cases = [{"name": "a", "stdout": "汇总: 1/1 通过", "returncode": 0}]
        s = classify.build_summary(cases, total=1)
        self.assertEqual(s["overall"], "PASS")
        self.assertEqual(classify.exit_code_for(s), 0)


    # ---- 真实 workbench/assertions 输出格式回归（不是自证式合成串）----
    def test_13_real_stdout_contains_fail_is_case_diff(self):
        r = classify.classify_run("[FAIL] stdout_contains:k: 日志中未命中 'k'", "", 1)
        self.assertEqual(r["category"], "case_diff")

    def test_14_real_deps_called_fail_is_case_diff(self):
        r = classify.classify_run("[FAIL] deps_called:f:min: 调用 0 次，少于 1", "", 1)
        self.assertEqual(r["category"], "case_diff")

    def test_15_real_multiline_traceback_is_tool(self):
        stdout = ('Traceback (most recent call last):\n'
                  '  File "x/bridge.py", line 42\n'
                  '    raise RuntimeError("boom")')
        r = classify.classify_run(stdout, "", 1)
        self.assertEqual(r["category"], "tool")
        self.assertTrue(r["matched"])
        self.assertIn("bridge.py", r["evidence"])

    def test_16_manifest_error_chinese_is_environment(self):
        r = classify.classify_run("", "ERROR: 清单文件不存在: /home/runner/x", 1)
        self.assertEqual(r["category"], "environment")

    def test_17_killed_by_signal_empty_output_is_environment(self):
        r = classify.classify_run("", "", -9)
        self.assertEqual(r["category"], "environment")
        self.assertIn("rc=-9", r["evidence"])
        self.assertTrue(r["evidence_excerpt"])

    def test_18_counts_self_consistency_with_explicit_total(self):
        cases = [
            {"name": "a", "stdout": "汇总: 1/1 通过", "returncode": 0},
            {"name": "b", "stdout": "[FAIL] stdout_contains:k: 日志中未命中 'k'", "returncode": 1},
            {"name": "c", "stdout": "[FAIL] deps_called:f:min: 调用 0 次，少于 1", "returncode": 1},
        ]
        s = classify.build_summary(cases, total=7)
        self.assertEqual(s["counts"], {"total": 7, "passed": 5, "failed": 2})

    def test_19_exit_code_for_all_categories(self):
        for category, expected in (("PASS", 0), ("case_diff", 2),
                                   ("environment", 3), ("tool", 4)):
            with self.subTest(category=category):
                self.assertEqual(
                    classify.exit_code_for({"dominant_category": category}), expected)


if __name__ == "__main__":
    unittest.main()
