"""桥接层 JSON 协议响应与结构化 NDJSON 进度流。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import time


def emit_progress(op, phase, index=None, total=None, message=""):
    """v0.21.0：向 stderr 输出 NDJSON 进度行（默认关闭，完全兼容旧行为）。

    开启方式：环境变量 REELCASE_STRUCTURED_PROGRESS=1。
    extension.js 的 onProgress 会解析 {"type":"progress",...}，纯文本行仍原样转发。
    """
    if os.environ.get("REELCASE_STRUCTURED_PROGRESS", "") != "1":
        return
    payload = {
        "type": "progress", "op": op, "phase": phase,
        "index": index, "total": total, "message": str(message),
        "ts": int(time.time()),
    }
    try:
        os.write(2, (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    except (OSError, UnicodeError):
        pass

# 顶层 Case 行以 [PASS]/[FAIL] 开头；workbench._print_result 的 check 行有
# 4 空格缩进，绝不能被误计为 Case（P1-2）。name 用捕获组提取并去掉尾随冒号。
_PROGRESS_LINE_RE = re.compile(r"^\[(PASS|FAIL)\]\s+(\S+)")

class _ProgressWriter(io.TextIOBase):
    """边捕获 stdout 边把顶层 [PASS]/[FAIL] 行转成进度事件。

    继承 TextIOBase 以充当完整 sys.stdout 替身（P2-2）：isatty/writelines/
    encoding/fileno 具备与 StringIO 一致的行为，write 返回写入字符数。
    """

    def __init__(self, sink, op, total):
        super().__init__()
        self.sink = sink
        self.op = op
        self.total = total
        self.count = 0
        self.buffer = ""

    @property
    def encoding(self):
        return getattr(self.sink, "encoding", None) or "utf-8"

    def isatty(self):
        return False

    def fileno(self):
        return self.sink.fileno()

    def writable(self):
        return True

    def write(self, text):
        written = self.sink.write(text)
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            match = _PROGRESS_LINE_RE.match(line)
            if match:
                self.count += 1
                name = match.group(2).rstrip(":")
                emit_progress(self.op, "executing", self.count, self.total, name)
        return written

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        try:
            self.sink.flush()
        except Exception:
            pass

def _capture(fn, *args, **kwargs):
    """捕获 CLI 的 stdout/stderr 与退出码，供 Node 侧按原 stdout 契约解析。"""
    import contextlib
    import io

    # 结构化进度总额由调用方（cmd_blackbox_run_workbench）从 manifest 推断；
    # 无法推断时用 None，Node 侧 total != null 判据不会显示分母（P1-1）。
    progress_total = kwargs.pop("_progress_total", None)
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stderr(err):
        # 仅在结构化进度开启时包装 stdout，避免影响旧行为的精确输出
        stdout_writer = _ProgressWriter(out, "blackbox.runAll", progress_total) \
            if os.environ.get("REELCASE_STRUCTURED_PROGRESS", "") == "1" else out
        with contextlib.redirect_stdout(stdout_writer):
            try:
                result = fn(*args, **kwargs)
                code = int(result or 0)
            except Exception as exc:  # noqa: BLE001
                err.write(f"{type(exc).__name__}: {exc}\n")
                code = 1
    return {"code": code, "stdout": out.getvalue(), "stderr": err.getvalue()}

def _emit_response(resp: dict) -> None:
    """响应直接写 fd 1：业务 print 污染 sys.stdout 时协议仍不被破坏。"""
    os.write(1, json.dumps(resp, ensure_ascii=False).encode("utf-8") + b"\n")
