"""L1+L2 桥接协议与真实链路补测（125 Python 基线之外的盲区）。

覆盖：stdout 污染解析、UTF-8 往返、fd1/fd2 协议隔离、未知命令兜底、
超时取消不留孤儿、坏输入不写盘。仅用标准库，不起真实网络端口。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

UTF8_ENV = {
    **os.environ,
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUTF8": "1",
    "PYTHONIOENCODING": "utf-8",
}


def parse_bridge_response(stdout):
    """extension.js parseBridgeResponse 的 Python 等价实现：从末尾回找合法 JSON。"""
    for line in reversed(str(stdout or "").splitlines()):
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict) and "ok" in parsed:
            return parsed
    return None


def run_bridge(req=None, *, cwd, raw=None, timeout=20):
    """用与 callBridge 一致的 UTF-8 管道环境跑真实 bridge 子进程。"""
    payload = raw if raw is not None else json.dumps(req, ensure_ascii=False)
    return subprocess.run(
        [sys.executable, str(ROOT / "bridge.py")],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(cwd),
        env=UTF8_ENV,
    )


def _pid_alive(pid: int) -> bool:
    """Windows 不用 os.kill(pid, 0)（那会真杀进程），改用 tasklist。"""
    if os.name == "nt":
        try:
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return str(pid).encode("ascii") in (result.stdout or b"")
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _kill_tree(proc: subprocess.Popen) -> None:
    """超时后杀掉整个进程组/进程树，语义等价 callBridge 的取消路径。"""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    else:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


class BridgeProtocolTest(unittest.TestCase):
    def test_stdout_pollution_last_valid_json(self):
        """JSON 前后混入日志/空行/warning/半截行，仍取最后一条合法 JSON。"""
        good = {"ok": True, "data": {"answer": "中文😀"}}
        polluted = "\n".join([
            "[INFO] bridge starting",
            "",
            '{"ok": true, "data": {"noise": 1}}',
            "UserWarning: legacy engine log",
            '{"ok": broken',
            '   {"ok": true, "data": {"stale": 1}}   ',
            json.dumps(good, ensure_ascii=False),
            "[INFO] daemon tail",
        ])
        self.assertEqual(parse_bridge_response(polluted), good)
        # 尾部再来噪音时向前回退，仍命中同一条
        self.assertEqual(parse_bridge_response(polluted + "\n[WARN] tail"), good)
        self.assertIsNone(parse_bridge_response("[INFO] only noise\n\n"))

        # Python 侧真实 bridge：输出协议本身为纯 JSON 一行，无污染
        proc = run_bridge({"cmd": "ping"}, cwd=ROOT)
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1, repr(proc.stdout))
        self.assertTrue(lines[0].lstrip().startswith("{"))
        self.assertTrue(parse_bridge_response(proc.stdout)["ok"])

    def test_utf8_roundtrip(self):
        """中文/emoji 参数经 bridge 往返不乱码，落盘也是原样 UTF-8。"""
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            (td / ".reelcase").mkdir()
            name = "中文😀配置"
            note = "备注🚀 测试"
            proc = run_bridge({
                "cmd": "config_add", "name": name, "note": note,
                "preset": "custom", "base_url": "http://x/v1", "model": "m",
            }, cwd=td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            resp = parse_bridge_response(proc.stdout)
            self.assertTrue(resp["ok"], resp)
            self.assertEqual(resp["data"]["added"], name)
            self.assertEqual(resp["data"]["profile"]["note"], note)
            cfg_text = (td / ".reelcase" / "config.json").read_text(encoding="utf-8")
            self.assertIn(name, cfg_text)
            self.assertIn(note, cfg_text)
            self.assertNotIn("\ufffd", cfg_text)
        self.assertEqual(UTF8_ENV["PYTHONUTF8"], "1")
        self.assertEqual(UTF8_ENV["PYTHONIOENCODING"], "utf-8")

    def test_json_protocol_isolation(self):
        """stdout 严格一行合法 JSON；日志（损坏配置告警）只走 stderr。"""
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            (td / ".reelcase").mkdir()
            (td / ".reelcase" / "config.json").write_text('{"active": ', encoding="utf-8")
            proc = run_bridge({"cmd": "config_get"}, cwd=td)
            lines = proc.stdout.splitlines()
            self.assertEqual(len(lines), 1, repr(proc.stdout))
            self.assertTrue(lines[0].lstrip().startswith("{"))
            resp = json.loads(lines[0])
            self.assertTrue(resp["ok"])
            self.assertTrue(proc.stderr.strip())
            self.assertIn("损坏", proc.stderr)
            self.assertNotIn("警告", proc.stdout)

    def test_unknown_command_fallback(self):
        """未知命令/坏请求 JSON 都返回 ok:false + error，进程不崩溃且退出码可控。"""
        cmd = "不存在的命令_😀"
        proc = run_bridge({"cmd": cmd}, cwd=ROOT)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        resp = json.loads(proc.stdout)
        self.assertIs(resp["ok"], False)
        self.assertIn("未知命令", resp["error"])
        self.assertIn(cmd, resp["error"])
        self.assertNotIn("Traceback", proc.stderr)

        bad = run_bridge(raw="{not json", cwd=ROOT)
        self.assertEqual(bad.returncode, 1)
        bad_resp = parse_bridge_response(bad.stdout)
        self.assertIs(bad_resp["ok"], False)
        self.assertIn("请求 JSON 解析失败", bad_resp["error"])

        # 兜底后进程仍可被再次调用，没有崩溃残留
        again = run_bridge({"cmd": "ping"}, cwd=ROOT)
        self.assertTrue(json.loads(again.stdout)["ok"])

    def test_timeout_cancels_process_group(self):
        """communicate(timeout) 超时后 kill 进程组/进程树，不留孤儿进程。"""
        script = (
            "import os, subprocess, sys, time\n"
            "from pathlib import Path\n"
            "out = Path(sys.argv[1])\n"
            "code = ('import os,sys,time;from pathlib import Path;"
            "Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(15)')\n"
            "g = subprocess.Popen([sys.executable, '-c', code, str(out/'grandchild.pid')],\n"
            "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(out))\n"
            "(out/'parent.pid').write_text(str(os.getpid()))\n"
            "(out/'child.pid').write_text(str(g.pid))\n"
            "time.sleep(15)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            script_path = td / "slow_bridge.py"
            script_path.write_text(script, encoding="utf-8")
            kw = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "cwd": str(td),
            }
            if os.name == "nt":
                kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kw["start_new_session"] = True
            proc = subprocess.Popen([sys.executable, str(script_path), str(td)], **kw)
            try:
                deadline = time.monotonic() + 5
                while not ((td / "parent.pid").is_file()
                           and (td / "grandchild.pid").is_file()):
                    self.assertLess(time.monotonic(), deadline, "子进程未写出 pid")
                    time.sleep(0.02)
                pids = [int((td / n).read_text(encoding="ascii"))
                        for n in ("parent.pid", "grandchild.pid")]
                self.assertTrue(all(_pid_alive(p) for p in pids))

                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.communicate(timeout=1.0)
                _kill_tree(proc)

                deadline = time.monotonic() + 5
                while any(_pid_alive(p) for p in pids):
                    left = [p for p in pids if _pid_alive(p)]
                    self.assertLess(time.monotonic(), deadline, f"疑似孤儿进程：{left}")
                    time.sleep(0.05)
                self.assertTrue(all(not _pid_alive(p) for p in pids))
            finally:
                if proc.poll() is None:
                    _kill_tree(proc)

    def test_bad_input_never_writes(self):
        """损坏 JSON 配置与畸形 workbench 路径都不得新建/覆盖任何文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            cfg_dir = td / ".reelcase"
            cfg_dir.mkdir()
            cfg = cfg_dir / "config.json"
            original = b'{"active": "x", \n'
            cfg.write_bytes(original)
            before = {p.name: p.read_bytes() for p in td.rglob("*") if p.is_file()}
            proc = run_bridge({"cmd": "config_add", "name": "新配置", "note": "中文"}, cwd=td)
            self.assertEqual(proc.returncode, 1)
            resp = parse_bridge_response(proc.stdout)
            self.assertIs(resp["ok"], False)
            self.assertIn("拒绝覆盖坏文件", resp["error"])
            self.assertEqual(cfg.read_bytes(), original)
            after = {p.name: p.read_bytes() for p in td.rglob("*") if p.is_file()}
            self.assertEqual(after, before)

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            manifest = td / "workbench.json"
            original = b'{"schema_version": 1, "name": "keep"}\n'
            manifest.write_bytes(original)
            before = {p.name: p.read_bytes() for p in td.iterdir() if p.is_file()}
            proc = run_bridge({
                "cmd": "blackbox_snapshot_preview", "root": str(td),
                "manifest": str(td / "missing.json"), "name": "t1",
            }, cwd=td)
            self.assertEqual(proc.returncode, 1)
            resp = parse_bridge_response(proc.stdout)
            self.assertIs(resp["ok"], False)
            self.assertIn("工作台清单不存在", resp["error"])
            self.assertEqual(manifest.read_bytes(), original)
            after = {p.name: p.read_bytes() for p in td.iterdir() if p.is_file()}
            self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
