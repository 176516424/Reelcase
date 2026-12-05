"""L5 破坏性与并发专项：证明故障注入下不损坏用户数据。

只新增本文件；所有写盘都在 tempfile.TemporaryDirectory() 内，不碰 ROOT 里
真实的 snapshots / workbench / refs，也不碰用户目录。被测对象均为真实实现：
bridge 的 _atomic_write_core 别名 / _FileGuard / bless 备份、assertions 的
create_if_missing=False 分支、executors 的进程组超时 kill、aiconfig 坏文件恢复。
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bridge  # noqa: E402
from reelcase import aiconfig  # noqa: E402
from reelcase.blackbox import assertions, atomic_io, executors, paths, workbench  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_roots():
    """_bb_context 会切模块级 ROOT；每个用例后精确复位，避免污染同进程测试。"""
    old_root = paths.ROOT
    old_workbench = (workbench.ROOT, workbench.REFS_FILE, workbench.DEFAULT_MANIFEST)
    yield
    paths.set_root(old_root)
    workbench.ROOT, workbench.REFS_FILE, workbench.DEFAULT_MANIFEST = old_workbench


def _write_manifest(root: Path, entries: list, name: str = "destructive-wb") -> Path:
    manifest = root / "workbench.json"
    manifest.write_text(json.dumps({
        "schema_version": workbench.SCHEMA_VERSION,
        "name": name,
        "refs": [],
        "entries": entries,
        "options": {"timeout": 30},
    }, ensure_ascii=False), encoding="utf-8")
    return manifest


def _tmp_leftovers(directory: Path) -> list[Path]:
    return [item for item in directory.iterdir() if item.name.endswith(".tmp")]


def _pid_alive(pid: int) -> bool:
    """纯标准库判断 pid 是否仍存在（Windows 用 tasklist，POSIX 用 kill(pid, 0)）。"""
    if os.name == "nt":
        # 中文 Windows 的 tasklist 输出是 GBK，text=True 解码会失败；只看字节里的 pid。
        done = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"],
            capture_output=True, timeout=5,
        )
        return str(pid).encode("ascii") in (done.stdout or b"")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# ---------------------------------------------------------------- 1 原子写中断
def test_atomic_write_interruption_preserves_original_and_cleans_tmp():
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        target = directory / "workbench.json"
        original = b'{"keep": "me"}\n'
        target.write_bytes(original)

        # 规格点名的 atomic_io._atomic_write_core 在本版不存在：真正的核心写是
        # reelcase/blackbox/atomic_io.py:27 的 atomic_write_text，bridge.py:37
        # 才把它别名成 _atomic_write_core。两条路都注入 os.replace 前的 OSError。
        with mock.patch.object(atomic_io.os, "replace", side_effect=OSError("ENOSPC")):
            with pytest.raises(OSError):
                atomic_io.atomic_write_text(target, '{"keep": "new"}')
        assert target.read_bytes() == original
        assert _tmp_leftovers(directory) == []

        with mock.patch.object(bridge, "_atomic_write_core", side_effect=OSError("ENOSPC")):
            with pytest.raises(OSError):
                bridge._atomic_write_text(target, '{"keep": "new"}')
        assert target.read_bytes() == original
        assert _tmp_leftovers(directory) == []

        # 成功路径仍应完整落地，证明上面的保护不是“干脆不写”。
        bridge._atomic_write_text(target, '{"keep": "new"}')
        assert json.loads(target.read_text(encoding="utf-8")) == {"keep": "new"}
        assert _tmp_leftovers(directory) == []


# ------------------------------------------------------------ 2 零写盘快照预览
def test_snapshot_preview_zero_write_when_baseline_missing():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "calc.py").write_text(
            "def get_value():\n    return {'v': 2}\n", encoding="utf-8")
        manifest = _write_manifest(root, [{
            "name": "t1", "path": "calc.py", "kind": "ast_function",
            "symbol": "get_value", "inputs": {}, "expect": {"snapshot": True},
        }])
        baseline = root / "snapshots" / "t1.snapshot.json"
        assert not baseline.exists()

        # 直接走 assertions 的 create_if_missing=False 分支：不创建基线，
        # check=False 且 detail 明示“只读回放”（assertions.py:176-180）。
        checks = assertions.evaluate(
            {"snapshot": True},
            {"return_value": {"v": 2},
             "snapshot": {"dir": str(root / "snapshots"), "case": "t1",
                          "create_if_missing": False}},
        )
        snapshot_check = next(c for c in checks if c["name"] == "snapshot")
        assert snapshot_check["passed"] is False
        assert "只读回放" in snapshot_check["detail"]
        assert not baseline.exists()

        # 真实 preview：bridge.py:175-193 把 snapshots_dir 重定向到临时目录，
        # 真实目录文件不存在也不创建；replay 的报告仍落在 tmp/runs 下。
        result = bridge.cmd_blackbox_snapshot_preview({
            "root": tmp, "manifest": str(manifest), "name": "t1",
        })
        assert result["baseline_text"] == ""
        assert '"v": 2' in result["actual_text"]
        assert not baseline.exists()
        assert not (root / "snapshots").exists()
        reports = list((root / "runs").glob("*/report.json"))
        assert reports, "预览回放应生成报告"
        report = json.loads(reports[-1].read_text(encoding="utf-8"))
        assert report["checks"] and report["return_value"] == {"v": 2}


# -------------------------------------------------------------- 3 并发 guard
def test_file_guard_rejects_concurrent_external_write_without_interleaving():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "refs.json"
        target.write_text('{"v": 0}', encoding="utf-8")
        guard = bridge._FileGuard(target)  # 读时 token
        barrier = threading.Barrier(2)
        external_done = threading.Event()
        outcome: dict[str, str] = {}

        def external_writer():
            """模拟另一进程的裸写（不走 _SELF_WRITE_TOKENS 自写放行）。"""
            barrier.wait()
            target.write_text('{"v": 2}', encoding="utf-8")
            external_done.set()
            outcome["external"] = "wrote"

        def guarded_writer():
            barrier.wait()
            outcome["synced"] = "yes" if external_done.wait(3) else "no"
            try:
                guard.check()  # 写前复核
                data = json.loads(target.read_text(encoding="utf-8"))
                data["v"] = 1
                bridge._atomic_write_text(target, json.dumps(data))
                outcome["guarded"] = "wrote"
            except bridge._FileConflictError:
                outcome["guarded"] = "rejected"

        threads = [threading.Thread(target=external_writer),
                   threading.Thread(target=guarded_writer)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        assert all(not thread.is_alive() for thread in threads)
        assert outcome == {"external": "wrote", "synced": "yes", "guarded": "rejected"}
        # 最终内容是某一方的完整 JSON，没有交错写/半截写。
        assert json.loads(target.read_text(encoding="utf-8")) == {"v": 2}
        assert _tmp_leftovers(Path(tmp)) == []


# -------------------------------------------------------------- 4 备份唯一名
def test_two_blesses_create_unique_pid_uuid_backups_and_keep_originals():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "calc.py"
        source.write_text("def get_value():\n    return 100\n", encoding="utf-8")
        manifest = _write_manifest(root, [{
            "name": "t1", "path": "calc.py", "kind": "ast_function",
            "symbol": "get_value", "inputs": {},
            "expect": {"return": {"equals": -1}},
        }])
        original_first = manifest.read_text(encoding="utf-8")

        first = bridge.cmd_blackbox_bless_case({
            "root": tmp, "manifest": str(manifest), "name": "t1"})
        assert first["blessed"], first.get("reason")
        backup1 = Path(first["backup"])
        assert backup1.is_file()
        assert json.loads(backup1.read_text(encoding="utf-8"))["entries"][0]["expect"]["return"] == {
            "equals": -1}

        # 让第二次 bless 再次面对过期期望：换返回值并重新写坏期望。
        source.write_text("def get_value():\n    return 200\n", encoding="utf-8")
        current = json.loads(manifest.read_text(encoding="utf-8"))
        current["entries"][0]["expect"]["return"] = {"equals": -2}
        manifest.write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        original_second = manifest.read_text(encoding="utf-8")

        second = bridge.cmd_blackbox_bless_case({
            "root": tmp, "manifest": str(manifest), "name": "t1"})
        assert second["blessed"], second.get("reason")
        backup2 = Path(second["backup"])
        assert backup2.is_file()
        assert backup2 != backup1
        # _unique_stamp() = 秒级时间 + pid + uuid4 后缀（bridge.py:140-148）。
        assert re.search(r"-p\d+-[0-9a-f]{8}$", backup2.name), backup2.name
        assert f"-p{os.getpid()}-" in backup2.name
        assert json.loads(backup2.read_text(encoding="utf-8"))["entries"][0]["expect"]["return"] == {
            "equals": -2}

        # 两个回滚点都能把 bless 前的原内容完整恢复。
        for backup, original in ((backup1, original_first), (backup2, original_second)):
            restored = root / "restore.json"
            restored.write_bytes(backup.read_bytes())
            assert restored.read_text(encoding="utf-8") == original


# ---------------------------------------------------------- 5 中文/空格路径
def test_workbench_run_with_chinese_and_space_paths():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "中文 目录" / "带 空格 项目"
        root.mkdir(parents=True)
        (root / "calc.py").write_text(
            "def add(a, b):\n    return a + b\n", encoding="utf-8")
        manifest = _write_manifest(root, [{
            "name": "中文 用例", "path": "calc.py", "kind": "ast_function",
            "symbol": "add", "inputs": {"a": 1, "b": 2},
            "expect": {"return": {"equals": 3}},
        }])

        result = bridge.cmd_blackbox_run_workbench({
            "root": str(root), "manifest": str(manifest)})
        assert result["code"] == 0, result
        assert "1/1 通过" in result["stdout"], result
        assert "[PASS]" in result["stdout"]
        assert (root / "runs").is_dir()
        assert list((root / "runs").glob("*/report.json"))


# ------------------------------------------------------------ 6 只读权限异常
def test_permission_error_returns_structured_error_without_overwriting():
    with tempfile.TemporaryDirectory() as tmp:
        config_path = Path(tmp) / ".reelcase" / "config.json"
        config_path.parent.mkdir(parents=True)
        original = '{"active": "old", "profiles": {}}\n'
        config_path.write_text(original, encoding="utf-8")
        response: dict = {}

        with mock.patch.object(aiconfig, "config_file", return_value=config_path), \
                mock.patch.object(aiconfig, "_atomic_write_text",
                                  side_effect=PermissionError("read-only directory")), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps({
                    "cmd": "config_add", "name": "p1", "preset": "custom"}))), \
                mock.patch.object(bridge, "_emit_response",
                                  side_effect=lambda payload: response.update(payload)):
            code = bridge.main()

        assert code == 1
        assert response["ok"] is False
        assert "PermissionError" in response["error"]
        assert config_path.read_text(encoding="utf-8") == original
        assert _tmp_leftovers(config_path.parent) == []


# ---------------------------------------------------------- 7 进程组超时 kill
def test_process_group_timeout_kill_leaves_no_residual_process():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pid_file = root / "pids.txt"
        target = root / "sleeper.py"
        target.write_text(
            "import os, subprocess, sys\n"
            "child = subprocess.Popen(\n"
            "    [sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "with open(sys.argv[1], 'w', encoding='utf-8') as fh:\n"
            "    fh.write(f'{os.getpid()} {child.pid}\\n')\n"
            "child.wait()\n",
            encoding="utf-8",
        )
        scenario = {
            "schema_version": "v1", "name": "sleeper",
            "target": {"path": str(target), "kind": "subprocess",
                       "argv": [str(pid_file)], "timeout": 1},
            "inputs": {}, "expect": {},
        }
        result = executors.run(scenario, None, {"default_timeout": 30}, str(root))
        assert result["timed_out"] is True
        assert any("进程组整体终止" in warning for warning in result["warnings"])

        deadline = time.monotonic() + 5
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert pid_file.exists()
        pids = [int(value) for value in pid_file.read_text(encoding="utf-8").split()]
        assert len(pids) == 2  # 脚本本身 + sys.executable -c 孙进程

        deadline = time.monotonic() + 5
        alive = [pid for pid in pids if _pid_alive(pid)]
        while alive and time.monotonic() < deadline:
            time.sleep(0.05)
            alive = [pid for pid in pids if _pid_alive(pid)]
        assert alive == [], f"超时 kill 后仍有残留进程: {alive}"


# ------------------------------------------------------------ 8 AI 配置坏文件
def test_bad_ai_config_is_not_overwritten_and_falls_back():
    with tempfile.TemporaryDirectory() as tmp:
        config_path = Path(tmp) / ".reelcase" / "config.json"
        config_path.parent.mkdir(parents=True)
        broken = "{ this is not valid json "
        config_path.write_text(broken, encoding="utf-8")
        backup = Path(str(config_path) + ".bak")
        assert not backup.exists()

        with mock.patch.object(aiconfig, "config_file", return_value=config_path):
            cfg = aiconfig.AIConfig.load()
            assert cfg.load_error  # 明确错误，而不是静默吞掉
            assert cfg.active == "" and cfg.profiles == {}
            with pytest.raises(aiconfig.AIError):
                cfg.save()
            assert config_path.read_text(encoding="utf-8") == broken
            assert not backup.exists()
            # bridge 侧同样返回结构化数据，不崩溃、不覆盖坏文件。
            payload = bridge.cmd_config_get({})
            assert payload["config_path"] == str(config_path)
            assert payload["profiles"] == {}
            assert config_path.read_text(encoding="utf-8") == broken

        # 有合法 .bak 时恢复可用配置，仍然不写坏原文件。
        backup.write_text(json.dumps({"active": "", "profiles": {}}), encoding="utf-8")
        with mock.patch.object(aiconfig, "config_file", return_value=config_path):
            recovered = aiconfig.AIConfig.load()
            assert not recovered.load_error
            assert recovered.active_profile() is None
        assert config_path.read_text(encoding="utf-8") == broken
