"""v0.18.0 字段级比对规则测试：ignore_fields / unordered / semantic_json。

每项阴性对照：去掉规则后必须 FAIL，证明规则确实生效（不是空壳断言）。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reelcase.blackbox import assertions  # noqa: E402


def match(actual, expected, **rules):
    spec = {"equals": expected}
    spec.update(rules)
    return assertions._match_return(actual, spec)


class CompareRulesTest(unittest.TestCase):
    def test_01_ignore_single_field(self):
        actual = {"ok": True, "ts": 111}
        expected = {"ok": True, "ts": 999}
        passed, _ = match(actual, expected, ignore_fields=["ts"])
        self.assertTrue(passed)
        # 阴性对照：不忽略则失败
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    def test_02_ignore_nested_path(self):
        actual = {"meta": {"created_at": "a", "version": 1}, "data": [1, 2]}
        expected = {"meta": {"created_at": "b", "version": 1}, "data": [1, 2]}
        passed, _ = match(actual, expected, ignore_fields=["meta.created_at"])
        self.assertTrue(passed)
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    def test_03_ignore_wildcard_path(self):
        actual = {"a": {"created_at": 1}, "b": {"created_at": 2}}
        expected = {"a": {"created_at": 9}, "b": {"created_at": 8}}
        passed, _ = match(actual, expected, ignore_fields=["*.created_at"])
        self.assertTrue(passed)
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    def test_04_unordered_list_reversed(self):
        actual = {"items": [3, 1, 2]}
        expected = {"items": [1, 2, 3]}
        passed, _ = match(actual, expected, unordered=["items"])
        self.assertTrue(passed)
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    def test_05_unordered_keeps_duplicates(self):
        # 集合语义排序后仍保留重复：[1,1,2] 不应等于 [1,2]
        actual = {"items": [1, 1, 2]}
        expected = {"items": [2, 1]}
        passed, _ = match(actual, expected, unordered=["items"])
        self.assertFalse(passed)

    def test_06_semantic_json_tuple_list_equivalence(self):
        # semantic_json 真实价值①：tuple 与 list 都是 JSON 数组，视为相等；
        # exact 模式下 Python 的 (1,2) != [1,2]，会误报。
        actual = {"n": (1, 2)}
        expected = {"n": [1, 2]}
        passed, _ = match(actual, expected, comparator="semantic_json")
        self.assertTrue(passed)
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    def test_06b_semantic_json_distinguishes_bool_from_number(self):
        # semantic_json 真实价值②：Python 里 1 == True 为 True（布尔是 int 子类），
        # exact 会把数字 1 与布尔 True 误判相等；semantic_json 严格区分。
        passed_exact, _ = match({"n": 1}, {"n": True})
        self.assertTrue(passed_exact)
        passed, _ = match({"n": 1}, {"n": True}, comparator="semantic_json")
        self.assertFalse(passed)

    def test_07_semantic_json_case_sensitive(self):
        actual = {"s": "a"}
        expected = {"s": "A"}
        passed, _ = match(actual, expected, comparator="semantic_json")
        self.assertFalse(passed)

    def test_08_all_rules_combined(self):
        actual = {"ts": 1, "items": [2, 1], "n": 1, "ok": True}
        expected = {"ts": 999, "items": [1, 2], "n": 1.0, "ok": True}
        passed, detail = match(
            actual, expected,
            ignore_fields=["ts"],
            unordered=["items"],
            comparator="semantic_json",
        )
        self.assertTrue(passed)
        self.assertIn("剔除字段", detail)
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    def test_09_failure_detail_shows_rules(self):
        actual = {"ok": False, "ts": 1}
        expected = {"ok": True, "ts": 999}
        passed, detail = match(actual, expected, ignore_fields=["ts"])
        self.assertFalse(passed)
        self.assertIn("比对规则", detail)
        self.assertIn("归一化后", detail)


if __name__ == "__main__":
    unittest.main()
