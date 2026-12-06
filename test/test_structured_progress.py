"""v0.21.0 结构化进度的 Python 侧真实覆盖（P1-3 / P1-4）。

Node fixture 只能验证 Node 侧解析；本文件直接调用 bridge.py 的
emit_progress / _ProgressWriter / _capture 以及真实的
cmd_blackbox_run_workbench，覆盖默认关闭、开启后的事件序列、缩进行误计、
异常契约、畸形 message 与 TextIO 替身接口。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bridge  # noqa: E402

ENV_KEY = "REELCASE_STRUCTURED_PROGRESS"


@contextlib.contextmanager
def env_progress(value):
    """临时设置 / 清除结构化进度开关。"""
    old = os.environ.get(ENV_KEY)
    if value is None:
        os.environ.pop(ENV_KEY, None)
    else:
        os.environ[ENV_KEY] = str(value)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(ENV_KEY, None)
        else:
            os.environ[ENV_KEY] = old


@contextlib.contextmanager
def capture_ndjson():
    """截获 emit_progress 写入 fd 2 的 NDJSON；其余 fd 原样透传。

    emit_progress 用 os.write(2, ...) 绕过 sys.stderr，因此必须 spy os.write，
    contextlib.redirect_stderr 抓不到这些事件。
    """
    records = []
    original = os.write

    def spy(fd, data):
        if fd == 2:
            records.append(data)
            return len(data)
        return original(fd, data)

    with mock.patch.object(os, "write", spy):
        yield records


def as_events(records):
    return [json.loads(data.decode("utf-8")) for data in records]


class StructuredProgressTests(unittest.TestCase):
    # --- 默认关闭：零行为变化 ------------------------------------------------
    def test_01_default_off_is_byte_identical(self):
        """env 未设置 / 为 0 时，_capture 输出与旧实现逐字节一致。"""

        def reference(fn, *args, **kwargs):
            out, err = io.StringIO(), io.StringIO()
            code = 0
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                try:
                    code = int(fn(*args, **kwargs) or 0)
                except Exception as exc:  # noqa: BLE001 - 复刻旧 _capture 契约
                    err.write(f"{type(exc).__name__}: {exc}\n")
                    code = 1
            return {"code": code, "stdout": out.getvalue(), "stderr": err.getvalue()}

        def fn():
            print("[PASS] case_a  run_dir=x")
            print("    [PASS] return: detail")
            return 0

        with capture_ndjson() as records:
            for value in (None, "0"):
                with env_progress(value):
                    self.assertEqual(bridge._capture(fn), reference(fn))
            self.assertEqual(records, [], "默认关闭不得向 fd 2 输出 NDJSON")

    # --- 开启：事件序列、total、name ------------------------------------------
    def test_02_env_on_event_sequence(self):
        """index 从 1 连续递增；total 等于 Case 数；name 不含冒号。"""

        def fn():
            print("[PASS] case_a: detail")
            print("[PASS] case_b  run_dir=x")
            print("[FAIL] case_c  run_dir=y")
            return 1

        with env_progress("1"), capture_ndjson() as records:
            result = bridge._capture(fn, _progress_total=3)
        events = as_events(records)
        self.assertEqual([e["index"] for e in events], [1, 2, 3])
        self.assertEqual([e["total"] for e in events], [3, 3, 3])
        self.assertEqual([e["message"] for e in events], ["case_a", "case_b", "case_c"])
        self.assertTrue(all(":" not in e["message"] for e in events))
        self.assertTrue(all(
            e["type"] == "progress" and e["phase"] == "executing"
            and e["op"] == "blackbox.runAll" for e in events
        ))
        self.assertEqual(result["code"], 1)
        self.assertIn("[PASS] case_a: detail", result["stdout"])

    # --- 缩进行不误计 ---------------------------------------------------------
    def test_03_indented_check_lines_ignored(self):
        """4 空格 / tab 缩进的 [PASS]/[FAIL] check 行不产生事件。"""

        def fn():
            print("[PASS] case_a  run_dir=x")
            print("    [PASS] return: 42")
            print("    [FAIL] logs_none: Traceback")
            print("\t[PASS] tab_indented: x")
            return 0

        with env_progress("1"), capture_ndjson() as records:
            bridge._capture(fn, _progress_total=1)
        events = as_events(records)
        self.assertEqual(len(events), 1, "只允许顶层 Case 行产生一条事件")
        self.assertEqual(events[0]["message"], "case_a")
        self.assertEqual(events[0]["index"], 1)
        self.assertEqual(events[0]["total"], 1)

    # --- 异常契约 -------------------------------------------------------------
    def test_04_exception_contract_and_restore(self):
        """fn 抛异常时 stdout/stderr/退出码契约不变，且 sys.stdout 被还原。"""
        original_stdout = sys.stdout

        def fn():
            print("before boom")
            raise ValueError("boom")

        with env_progress("1"), capture_ndjson() as records:
            result = bridge._capture(fn)
        self.assertEqual(result["code"], 1)
        self.assertIn("before boom", result["stdout"])
        self.assertIn("ValueError: boom", result["stderr"])
        self.assertIs(sys.stdout, original_stdout, "redirect_stdout 必须还原")
        self.assertEqual(records, [], "没有顶层 Case 行时不得产生事件")

    # --- 畸形 message 容错（P2-6） ---------------------------------------------
    def test_05_malformed_surrogate_no_unicode_error(self):
        """孤立 surrogate 导致 encode 失败时不得冒泡 UnicodeEncodeError。"""
        with env_progress("1"), capture_ndjson() as records:
            bridge.emit_progress("blackbox.runAll", "executing", 1, 2, "\ud800bad")
        self.assertEqual(records, [], "编码异常应被吞掉")

    # --- TextIO 替身接口（P2-2） ----------------------------------------------
    def test_06_textio_interface(self):
        """_ProgressWriter 具备 isatty/writelines/write 返回写入数等接口。"""
        sink = io.StringIO()
        with env_progress("1"), capture_ndjson() as records:
            writer = bridge._ProgressWriter(sink, "blackbox.runAll", 2)
            self.assertIsInstance(writer, io.TextIOBase)
            self.assertFalse(writer.isatty())
            self.assertTrue(writer.writable())
            self.assertIsInstance(writer.encoding, str)
            self.assertEqual(writer.write("ab"), 2)
            self.assertEqual(writer.write("\n"), 1)
            writer.writelines(["[PASS] case_a\n", "[PASS] case_b\n"])
            writer.flush()
            events = as_events(records)
        self.assertEqual(sink.getvalue(), "ab\n[PASS] case_a\n[PASS] case_b\n")
        self.assertEqual([e["message"] for e in events], ["case_a", "case_b"])
        with self.assertRaises(io.UnsupportedOperation):
            writer.fileno()

    # --- P1-1 真实链路验收 -----------------------------------------------------
    def test_07_real_workbench_infers_total(self):
        """真实 cmd_blackbox_run_workbench 的 NDJSON total 来自 manifest 条目数。"""
        manifest = "cross_project/workbench.json"
        expected_total = len(
            json.loads((ROOT / manifest).read_text(encoding="utf-8"))["entries"]
        )
        req = {"manifest": manifest, "root": str(ROOT), "allowOverride": False}
        try:
            with env_progress("1"), capture_ndjson() as records:
                result = bridge.cmd_blackbox_run_workbench(req)
        finally:
            bridge.blackbox_paths.set_root(None)
        events = as_events(records)
        self.assertGreater(len(events), 0)
        self.assertTrue(all(e["total"] == expected_total for e in events))
        self.assertEqual(events[0]["index"], 1)
        self.assertEqual([e["index"] for e in events], list(range(1, len(events) + 1)))
        self.assertLessEqual(len(events), expected_total)
        self.assertEqual(
            set(result), {"code", "stdout", "stderr"}, "CLI 响应契约不变"
        )


if __name__ == "__main__":
    unittest.main()
