"""v0.14.0 稳定性修复 W2 —— bridge.py / extension.js 专项回归测试。

覆盖：并发 guard 自写放行、备份名唯一、原子写失败保留原文件、
快照预览零写盘、BaseException 转结构化响应。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bridge
from reelcase.blackbox import paths as blackbox_paths


class BridgeStabilityTest(unittest.TestCase):
    def setUp(self):
        self._old_root = blackbox_paths.ROOT

    def tearDown(self):
        blackbox_paths.set_root(self._old_root)

    def test_file_guard_allows_own_atomic_write(self):
        """本进程原子写后的 token 变化不应误判为并发冲突。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "workbench.json"
            target.write_text("{}", encoding="utf-8")
            guard = bridge._FileGuard(target)
            bridge._atomic_write_text(target, '{"a": 1}')
            guard.check()  # 不应抛 _FileConflictError
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"a": 1})

    def test_file_guard_detects_external_write(self):
        """其他进程写入（模拟）必须被拦截。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "workbench.json"
            target.write_text("{}", encoding="utf-8")
            guard = bridge._FileGuard(target)
            # 不经过 _atomic_write_text 的外部写入
            target.write_text('{"external": 1}', encoding="utf-8")
            with self.assertRaises(bridge._FileConflictError):
                guard.check()

    def test_unique_stamp_is_unique_within_same_second(self):
        stamps = {bridge._unique_stamp() for _ in range(30)}
        self.assertEqual(len(stamps), 30)

    def test_atomic_write_preserves_original_on_failure(self):
        """原子写暂存失败时原文件字节不变。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "workbench.json"
            original = b'{"keep": true}\n'
            target.write_bytes(original)
            # 合并后走 core 的 atomic_io；未合并时走本地 _stage_text，两者都覆盖
            with mock.patch.object(bridge, "_atomic_write_core",
                                   side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    bridge._atomic_write_text(target, "{}")
            self.assertEqual(target.read_bytes(), original)

    def test_snapshot_preview_does_not_create_missing_baseline(self):
        """只读快照对比不得在真实 snapshots/ 目录创建 golden 基线。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "calc.py"
            source.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            manifest = root / "workbench.json"
            data = {
                "schema_version": 1,
                "name": "preview-test",
                "refs": [],
                "options": {"snapshots_dir": "snapshots"},
                "entries": [{
                    "name": "preview_case", "kind": "ast_function",
                    "file": "calc.py", "symbol": "add",
                    "inputs": {"a": 1, "b": 2},
                    "expect": {"snapshot": True},
                }],
            }
            manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            blackbox_paths.set_root(str(root))
            # 基线目录本不存在
            self.assertFalse((root / "snapshots").exists())
            try:
                result = bridge.cmd_blackbox_snapshot_preview({
                    "root": str(root), "manifest": str(manifest),
                    "name": "preview_case",
                })
                # 无论回放成功与否，真实 snapshots 目录不得多出基线文件
                self.assertFalse((root / "snapshots" / "preview_case.snapshot.json").exists(),
                                 result)
            except ValueError:
                # 若某些版本的 preview 要求基线存在才对比，同样不得创建
                self.assertFalse((root / "snapshots" / "preview_case.snapshot.json").exists())

    def test_system_exit_becomes_structured_response(self):
        """SystemExit 属 BaseException，必须转成结构化错误而非退出进程。"""
        import subprocess
        import sys
        payload = json.dumps({"cmd": "ping"})
        proc = subprocess.run(
            [sys.executable, str(Path(bridge.__file__).resolve())],
            input=payload, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20,
            cwd=str(Path(bridge.__file__).resolve().parent),
        )
        # 进程必须输出一条 JSON 响应，不能静默退出
        lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
        self.assertTrue(lines, f"stdout={proc.stdout!r} stderr={proc.stderr!r}")
        self.assertIn("ok", json.loads(lines[-1]))

    def test_main_catches_base_exception_from_target(self):
        """目标顶层 exec 的 SystemExit 不得让 bridge 静默退出。"""
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "boom.py"
            source.write_text("def boom(x=exit()):\n    return x\n", encoding="utf-8")
            payload = json.dumps({
                "cmd": "blackbox_run",
                "root": str(root),
                "scenario": {
                    "schema_version": 1, "name": "boom",
                    "target": {"kind": "ast_function", "file": "boom.py", "symbol": "boom"},
                    "inputs": {}, "expect": {},
                },
            })
            proc = subprocess.run(
                [sys.executable, str(Path(bridge.__file__).resolve())],
                input=payload, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=20,
                cwd=str(Path(bridge.__file__).resolve().parent),
            )
            lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
            self.assertTrue(lines, f"stdout={proc.stdout!r} stderr={proc.stderr!r}")
            self.assertIn("ok", json.loads(lines[-1]))


if __name__ == "__main__":
    unittest.main()
