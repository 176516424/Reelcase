"""桥接层文件原子写、并发冲突守卫与隔离配置工具。"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from reelcase.blackbox import paths as blackbox_paths
from reelcase.bridge._facade import resolve as _resolve

try:  # pragma: no cover - 取决于 core 路是否已合并
    from reelcase.blackbox.atomic_io import atomic_write_text as _atomic_write_core
except (ImportError, AttributeError):  # pragma: no cover
    _atomic_write_core = None  # type: ignore[assignment]


# 本进程原子写后的 (mtime_ns, size) 记录：_FileGuard 据此放行自身写入，
# 只拦截真正的跨进程 lost update。
_SELF_WRITE_TOKENS: dict[str, tuple] = {}

def _atomic_write_text(path: Path, text: str) -> None:
    target = Path(path)
    core_writer = _resolve('_atomic_write_core', _atomic_write_core)
    if core_writer is not None:
        core_writer(target, text)
    else:
        tmp = _stage_text(target, text)
        try:
            os.replace(tmp, target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        stat = target.stat()
        _SELF_WRITE_TOKENS[str(target.resolve())] = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        pass

def _stage_text(dest: Path, text: str) -> Path:
    """同目录暂存并 fsync，返回临时文件（调用方负责 replace 或清理）。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Path(tmp)

def _atomic_commit(plan: list[tuple[Path, str, Path | None]]) -> None:
    """跨文件一致性提交：先全部暂存+fsync，再逐个 replace；失败按备份回滚。

    plan 每项为 (目标路径, 新文本, 回滚备份或 None)。任一步失败时，已替换的
    目标用备份恢复，未替换的临时文件清理干净，不留半提交状态。
    """
    staged: list[tuple[Path, Path, Path | None]] = []
    replaced: list[tuple[Path, Path | None]] = []
    try:
        for dest, text, backup in plan:
            staged.append((dest, _stage_text(dest, text), backup))
        for dest, tmp, backup in staged:
            os.replace(tmp, dest)
            replaced.append((dest, backup))
    except BaseException:
        for _, tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        for dest, backup in reversed(replaced):
            if backup is not None and backup.is_file():
                os.replace(backup, dest)
        raise

class _FileConflictError(RuntimeError):
    """读-改-写期间文件被其他进程改动，拒绝写入以避免 lost update。"""

class _FileGuard:
    """轻量并发保护：读入时记录 mtime+size，写前复核。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.token = self._token(self.path)

    @staticmethod
    def _token(path: Path):
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def check(self) -> None:
        current = self._token(self.path)
        if current == self.token:
            return
        # 本进程自己刚原子写过：token 变化是自身写入，不是并发冲突。
        if current is not None and current == _SELF_WRITE_TOKENS.get(
                str(self.path.resolve())):
            self.token = current
            return
        raise _FileConflictError(
            f"{self.path} 在读取后被其他进程修改，拒绝写入以避免覆盖并发更新，请重试")

    def refresh(self) -> None:
        """自己刚写完目标后刷新基线，避免把自身写入误判为并发冲突。"""
        self.token = self._token(self.path)

def _unique_stamp() -> str:
    """同秒并发也不撞名：秒级时间戳 + pid + uuid4。"""
    return (f"{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            f"-p{os.getpid()}-{uuid.uuid4().hex[:8]}")

def _backup_path(path: Path, tag: str) -> Path:
    target = Path(path)
    return target.with_name(f"{target.name}.bak-{tag}-{_unique_stamp()}")

@contextlib.contextmanager
def _guarded_refs_write(workbench):
    """refs.json 的读-改-写在 bridge 侧加 mtime+size 校验并走原子写。

    workbench.save_refs 由 core 路拥有，这里只在调用期间临时替换，不改 core 源码；
    core 路实现原子写后可移除本包装。
    """
    refs_file = Path(workbench.REFS_FILE)
    guard = _FileGuard(refs_file)
    original_save = workbench.save_refs

    def guarded_save(data, path=None):
        target = Path(path) if path is not None else refs_file
        guard.check()
        _atomic_write_text(
            target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    workbench.save_refs = guarded_save
    try:
        yield
    finally:
        workbench.save_refs = original_save

@contextlib.contextmanager
def _zero_write_replay_config(harness, case_name: str | None = None):
    """验证/预览/自愈回放专用配置：禁建基线，写盘重定向到临时目录。

    预拷真实基线到临时目录，保证比对语义与真实回放一致；所有写盘只落临时目录，
    finally 清理。真实 snapshots 目录在这些命令中只读。
    """
    with tempfile.TemporaryDirectory(prefix="reelcase-verify-") as tmp:
        config = dict(harness.load_config())
        real_dir = Path(config.get("snapshots_dir", "snapshots"))
        if not real_dir.is_absolute():
            real_dir = blackbox_paths.ROOT / real_dir
        config["create_if_missing"] = False
        config["snapshots_dir"] = tmp
        if case_name:
            baseline = real_dir / f"{harness._safe_name(case_name)}.snapshot.json"
            if baseline.is_file():
                shutil.copy2(baseline, Path(tmp) / baseline.name)
        yield config

def _detach_business_stdout() -> None:
    """回放前把业务 stdout 与响应 fd 解耦（core 路提供时调用）。"""
    try:  # pragma: no cover - 取决于 core 路是否已合并
        from reelcase.blackbox.log_capture import LogCapture  # noqa: PLC0415

        detach = getattr(LogCapture, "detach_forever", None)
        if callable(detach):
            detach()
    except Exception:  # noqa: BLE001 - core 未实现时保持现状
        pass

def _json_native(value):
    """把复跑实际返回值转成稳定的 JSON 原生表示（tuple/set → 有序 list）。

    不可无损转成 JSON 的类型（bytes / 自定义对象等）抛 TypeError，由调用方
    拒绝采纳，避免先备份后写盘失败产生孤儿备份。
    """
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, dict):
        return {str(key): _json_native(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_json_native(item) for item in value]
        if isinstance(value, (set, frozenset)):
            items.sort(key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
        return items
    raise TypeError(
        f"返回值类型 {type(value).__name__} 无法写成 JSON；"
        "请让目标函数返回 str/int/float/bool/None/list/tuple/set/dict，或手工修改断言"
    )

def _file_sha256(path) -> str:
    """计算文件 SHA256（Case 创建时登记源码基线用，与 workbench._sha256 同口径）。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
