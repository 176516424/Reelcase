"""断言初稿生成器：从 report 生成 expect 初稿 JSON（inline-snapshot 思路，不引库）。

只生成非空字段，产物以 JSON 打印到 stdout 供人工复制，绝不写回场景文件。
字符串统一走现有 Redactor 脱敏口径（经 report_builder.redact_obj）。
"""
from __future__ import annotations

from . import paths

import json
from pathlib import Path

from . import log_capture
from . import report_builder
ROOT = paths.ROOT
def _redactor():
    with (ROOT / "framework_config.json").open("r", encoding="utf-8") as handle:
        config = json.load(handle)
    return log_capture.Redactor(
        config.get("redact_patterns", []),
        config.get("redaction_placeholder", "<REDACTED>"),
    )


def build_expect(report) -> dict:
    """从 harness 的完整结果 report 里提取 expect 初稿（只含非空字段）。"""
    redactor = _redactor()
    expect = {}

    returned = report.get("return_value")
    if returned is not None:
        try:
            json.dumps(returned)
        except (TypeError, ValueError, OverflowError):
            expect["return"] = {"type": type(returned).__name__}
        else:
            expect["return"] = {"equals": report_builder.redact_obj(returned, redactor)}

    messages = [
        report_builder.redact_obj(item.get("message"), redactor)
        for item in (report.get("logs") or [])
        if item.get("message")
    ]
    if messages:
        expect["logs_any"] = messages

    deps_called = {}
    for call in report.get("deps_calls") or []:
        name = call.get("name")
        if name and name not in deps_called:
            deps_called[name] = {"min": 1, "max": 1}
    if deps_called:
        expect["deps_called"] = deps_called

    lines = [
        report_builder.redact_obj(line, redactor)
        for line in (report.get("stdout") or "").splitlines()
        if line.strip()
    ]
    if lines:
        expect["stdout_contains"] = lines

    return expect
