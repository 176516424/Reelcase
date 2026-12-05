"""同目录临时文件 + fsync + os.replace 的原子文本写入工具。

所有 Core 路写盘点统一走这里：中断/异常只会留下一个被清理的临时文件，
目标文件要么保持原字节，要么一次性替换成完整新内容。
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path


def _fsync_dir(directory):
    """尽力 fsync 父目录，让 rename 本身也落盘（Windows 不支持时静默跳过）。"""
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_text(path, data, *, mode=None, encoding="utf-8"):
    """原子写入文本：写临时文件 -> flush -> fsync -> 可选 chmod -> os.replace。

    临时文件与目标同目录（uuid4 名），确保 os.replace 是同一文件系统内的
    原子 rename。任何异常路径只清理临时文件，绝不触碰到原文件；因此写入
    失败时原文件字节不变。

    mode 用于保留类似 config.json 的 0600 权限语义；encoding 之外的不可编码
    字符（如目标输出里的孤立 surrogate）用 backslashreplace 兜底，保证任意
    字符串都能落盘、不会让整个报告生成炸掉。
    """
    target = Path(path)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp = parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        with tmp.open("w", encoding=encoding, errors="backslashreplace", newline="") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    _fsync_dir(parent)
    return target
