"""logging / stdout / stderr 采集与脱敏。

Redactor 按 framework_config.json 的 redact_patterns 做字面子串替换（正则转义后合并），
所有落盘产物在写入前统一脱敏，避免密钥类明文泄漏。
LogCapture 是上下文管理器：进入时接管 stdout/stderr 并挂根 logger 处理器，退出时恢复。
"""
from __future__ import annotations

from . import paths

import io
import logging
import re
import sys
from datetime import datetime


def _now():
    return datetime.now().isoformat(timespec="milliseconds")


class Redactor:
    def __init__(self, patterns, placeholder="<REDACTED>"):
        self.placeholder = placeholder
        patterns = [p for p in (patterns or []) if isinstance(p, str) and p]
        patterns.sort(key=len, reverse=True)
        self._pattern = (
            re.compile("|".join(re.escape(p) for p in patterns)) if patterns else None
        )

    def redact(self, text):
        if not isinstance(text, str):
            text = str(text)
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda _match: self.placeholder, text)

    def count_hits(self, text):
        """统计 text 中命中的脱敏模式次数（不做替换）。"""
        if not isinstance(text, str) or self._pattern is None:
            return 0
        return len(self._pattern.findall(text))


class _CaptureStream(io.TextIOBase):
    """把写入内容同时保存到缓冲区与结构化事件列表。"""

    encoding = "utf-8"

    def __init__(self, channel, capture):
        super().__init__()
        self.channel = channel
        self.capture = capture
        self._buffer = io.StringIO()

    def write(self, text):
        if not isinstance(text, str):
            text = str(text)
        self._buffer.write(text)
        for line in text.splitlines():
            if line.strip():
                self.capture._emit(self.channel, line.rstrip("\r\n"))
        return len(text)

    def flush(self):
        return None

    def getvalue(self):
        return self._buffer.getvalue()


class _CaptureHandler(logging.Handler):
    def __init__(self, capture):
        super().__init__(level=logging.NOTSET)
        self.capture = capture

    def emit(self, record):
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        self.capture._emit("log", message, level=record.levelname, logger=record.name)


class LogCapture:
    def __init__(self, redactor):
        self.redactor = redactor
        self.records = []
        self.stdout = ""
        self.stderr = ""
        self._out = _CaptureStream("stdout", self)
        self._err = _CaptureStream("stderr", self)
        self._handler = _CaptureHandler(self)
        self._saved = None
        self._detached = False

    def _emit(self, event_type, message, **extra):
        record = {
            "ts": _now(),
            "type": event_type,
            "message": self.redactor.redact(message),
        }
        record.update(extra)
        self.records.append(record)

    def add_external(self, event_type, message, **extra):
        """供 subprocess 后端把子进程输出并入同一时间线。"""
        self._emit(event_type, message, **extra)

    def __enter__(self):
        root = logging.getLogger()
        self._saved = (sys.stdout, sys.stderr, root.level)
        sys.stdout = self._out
        sys.stderr = self._err
        root.setLevel(logging.DEBUG)
        root.addHandler(self._handler)
        return self

    def detach_forever(self):
        """超时后放弃恢复 stdout/stderr：后台守护线程的输出继续落回 capture 流。

        守护线程无法强杀，超时后它仍可能 print；若此时 __exit__ 把 sys.stdout
        恢复成调用方真实 stdout，这些 print 会污染 bridge 的 JSON 响应协议。
        调用本方法后 __exit__ 只恢复 logging，不恢复 stdout/stderr；调用方
        （bridge 路）负责用独立响应通道输出最终 JSON。result 中的
        stdout_detached 字段用于感知这一状态。
        """
        self._detached = True

    def __exit__(self, exc_type, exc, tb):
        saved_out, saved_err, old_level = self._saved
        root = logging.getLogger()
        root.removeHandler(self._handler)
        root.setLevel(old_level)
        if not self._detached:
            sys.stdout, sys.stderr = saved_out, saved_err
        self.stdout = self.redactor.redact(self._out.getvalue())
        self.stderr = self.redactor.redact(self._err.getvalue())
        return False
