"""R1 审查发现的回归测试：字段级比对规则在边界输入下不得崩溃/假绿。

每条都对应 R1-compare.md 的一个具体发现，且带阴性对照。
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


class CompareRulesReviewTest(unittest.TestCase):
    # ---- P0-1：异构 list 在 unordered 下崩溃 ----
    def test_01_unordered_heterogeneous_list_no_crash(self):
        cases = [
            ([1, {"a": 1}], [{"a": 1}, 1]),
            ([{"a": 1}, {"a": {"b": 2}}], [{"a": {"b": 2}}, {"a": 1}]),
            ([None, "x", 3, True], [True, 3, "x", None]),
        ]
        for actual, expected in cases:
            with self.subTest(actual=actual):
                # 不得抛 TypeError；判定结果允许因语义不同而 False/True
                passed, detail = match({"items": actual}, {"items": expected},
                                       unordered=["items"])
                self.assertIsInstance(passed, bool)
                self.assertIsInstance(detail, str)

    def test_02_unordered_heterogeneous_equivalent_passes(self):
        actual = {"items": [1, {"a": 1}, "x"]}
        expected = {"items": ["x", 1, {"a": 1}]}
        passed, _ = match(actual, expected, unordered=["items"])
        self.assertTrue(passed)
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    # ---- P1-1：大整数精度 / 溢出 ----
    def test_03_semantic_json_large_int_no_precision_loss(self):
        big_a, big_b = 9007199254740993, 9007199254740992
        passed, _ = match({"n": big_a}, {"n": big_b}, comparator="semantic_json")
        self.assertFalse(passed)  # 旧实现用 float() 会误判相等

    def test_04_semantic_json_huge_int_no_overflow(self):
        huge = 10 ** 400
        passed, detail = match({"n": huge}, {"n": huge}, comparator="semantic_json")
        self.assertTrue(passed)  # 旧实现 float(10**400) 抛 OverflowError

    def test_05_semantic_json_1_equals_1_0(self):
        passed, _ = match({"n": 1}, {"n": 1.0}, comparator="semantic_json")
        self.assertTrue(passed)

    # ---- P1-2：数组下标 ignore 必须真删除 ----
    def test_06_ignore_list_index_truly_removes(self):
        # 规则语义：从实际与期望「同时」剔除同一下标（两边第一个元素都是动态的）
        actual = {"items": [10, 20, 30]}
        expected = {"items": [999, 20, 30]}
        passed, _ = match(actual, expected, ignore_fields=["items.0"])
        self.assertTrue(passed)
        passed_off, _ = match(actual, expected)
        self.assertFalse(passed_off)

    def test_07_ignore_array_index_no_none_placeholder(self):
        # 旧实现置 None：[10,20] ignore items.0 → [None,20]，与 [20] 不等
        dropped = assertions._drop_path({"items": [10, 20]}, ("items", "0"))
        self.assertEqual(dropped, {"items": [20]})

    # ---- P1-3：unordered 不得污染其他路径的 tuple/list ----
    def test_08_unordered_does_not_leak_to_other_paths(self):
        actual = {"other": (1, 2), "items": [2, 1]}
        expected = {"other": [1, 2], "items": [1, 2]}
        passed, _ = match(actual, expected, unordered=["items"])
        self.assertFalse(passed)  # exact 下 (1,2) != [1,2]，必须仍失败

    def test_09_unordered_keeps_unhit_tuple_type(self):
        norm, _ = assertions._sort_unordered({"other": (1, 2), "items": [2, 1]},
                                             ["items"])
        self.assertIsInstance(norm["other"], tuple)
        self.assertIsInstance(norm["items"], list)

    # ---- P2-1：NaN 自等 ----
    def test_10_nan_self_equal(self):
        nan = float("nan")
        passed, _ = match({"n": nan}, {"n": nan}, comparator="semantic_json")
        self.assertTrue(passed)

    # ---- P2-2：规则类型校验 ----
    def test_11_ignore_string_is_single_path(self):
        # 'ts' 应作为单个字段路径；旧实现按字符拆成 't'/'s'
        passed, _ = match({"ts": 1, "ok": True}, {"ts": 9, "ok": True},
                          ignore_fields="ts")
        self.assertTrue(passed)

    def test_12_ignore_int_does_not_crash(self):
        passed, _ = match({"a": 1}, {"a": 1}, ignore_fields=1)
        self.assertTrue(passed)

    # ---- P2-3：超长数字下标 / 超长路径 ----
    def test_13_huge_index_no_crash(self):
        dropped = assertions._drop_path({"items": [10]}, ("items", "9" * 5000))
        self.assertEqual(dropped, {"items": [10]})

    def test_14_huge_path_no_crash(self):
        passed, _ = match({"a": 1}, {"a": 1}, ignore_fields=["a." + "x" * 5000])
        self.assertTrue(passed)

    # ---- P2-5：失败详情不重复、有截断 ----
    def test_15_failure_detail_no_duplicate_raw(self):
        actual = {"big": "x" * 1000, "ok": False}
        expected = {"big": "y" * 1000, "ok": True}
        _, detail = match(actual, expected, ignore_fields=["nothing"])
        # 旧实现三份未截断 payload 会超 6000；新实现两份 _brief(300) + 单行截断 diff
        self.assertLess(len(detail), 2000)
        self.assertEqual(detail.count("1000"), 0)  # 不应出现未截断的完整字符串

    def test_16_success_detail_keeps_actual(self):
        _, detail = match({"ok": True}, {"ok": True}, comparator="exact")
        self.assertIn("实际", detail)


if __name__ == "__main__":
    unittest.main()
