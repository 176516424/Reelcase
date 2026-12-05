"""自包含 HTML 报告与 JSON / JSONL / console 产物生成。

HTML 只有内联 CSS，无外部资源、无 CDN。写入前对所有字符串统一脱敏。
"""
from __future__ import annotations

from . import paths
from .atomic_io import atomic_write_text

import html
import json
import shutil

from . import executors
def _serialize_fallback(obj):
    """不可 JSON 序列化对象的唯一兜底出口：统一转 repr 字符串。

    序列化兜底只在此单点定义——redact_obj 用它保证兜底内容先过脱敏，
    _pretty 的 json.dumps default 也指向它，避免多处兜底口径不一致。
    """
    return repr(obj)


def redact_obj(obj, redactor):
    """递归脱敏所有字符串（含字典键）。

    不可 JSON 序列化的对象（dataclass / 自定义类）经 _serialize_fallback 单点
    转 repr 后立即脱敏，否则 json.dumps 的 default 兜底会绕过脱敏，
    把对象里的 gs:// 等明文写进报告。
    """
    if isinstance(obj, str):
        return redactor.redact(obj)
    if isinstance(obj, dict):
        return {redactor.redact(str(key)): redact_obj(value, redactor) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(value, redactor) for value in obj]
    try:
        json.dumps(obj)
        return obj
    except (TypeError, ValueError, OverflowError):
        return redactor.redact(_serialize_fallback(obj))


def _esc(value):
    return html.escape(str(value), quote=True)


def _pretty(value):
    # 入参应是 redact_obj 处理过的安全数据；default 兜底指向单点 _serialize_fallback，
    # 与脱敏层共用同一口径。ensure_ascii=True 把非 ASCII（含目标输出里的孤立
    # surrogate）转成 \uXXXX 转义，保证任意目标返回值都能安全落盘。
    return json.dumps(
        value, ensure_ascii=True, indent=2, sort_keys=False,
        default=_serialize_fallback,
    )


def _table(headers, rows):
    pieces = ["<table><thead><tr>"]
    pieces.extend(f"<th>{_esc(h)}</th>" for h in headers)
    pieces.append("</tr></thead><tbody>")
    for row in rows:
        pieces.append("<tr>")
        pieces.extend(f"<td>{_esc(cell)}</td>" for cell in row)
        pieces.append("</tr>")
    pieces.append("</tbody></table>")
    return "".join(pieces)


def _placeholder(kind):
    """空区块的语义化占位文案。"""
    return f'<p class="empty">（无输出：目标函数本次执行未产生{kind}）</p>'


def _esc_keep_angles(value):
    """转义 HTML 特殊字符但保留尖括号字面量，便于在 HTML 中检索原文。"""
    return _esc(value).replace("&lt;", "<").replace("&gt;", ">")


def _lines_block(text, kind):
    """逐行展示文本；无内容时返回语义化占位。"""
    lines = (text or "").splitlines()
    if not lines or not any(line.strip() for line in lines):
        return _placeholder(kind)
    items = "".join(f"<li>{_esc(line)}</li>" for line in lines)
    return f'<ol class="lines">{items}</ol>'


def build_html(report):
    verdict = "PASS" if report.get("passed") else "FAIL"
    target = report["scenario"]["target"]
    sha = report["target_sha256"]
    rows_info = [
        ("场景名", report["scenario"]["name"]),
        ("说明", report["scenario"].get("description") or ""),
        ("执行后端", target["kind"]),
        ("目标路径", target["path"]),
        ("符号", target.get("symbol") or "-"),
        ("argv", " ".join(target.get("argv") or []) or "-"),
        (
            "HTTP/VCR",
            (
                f"{http_cfg['mode']} -> {http_cfg['cassette']}"
                + (f"（脱敏命中 {http_cfg.get('redact_hits', 0)}）" if http_cfg.get("redact") else "（未脱敏）")
                if (http_cfg := report.get("http"))
                else "-"
            ),
        ),
        (
            "隔离边界",
            (
                f"{iso['backend']} / 进程内守卫={'是' if iso.get('in_process_net_guard') else '否'}"
                f" / 子进程={'是' if iso.get('is_subprocess') else '否'}"
                f" / 网络已隔离={'是' if iso.get('network_isolated') else '否'}"
                + ("；" + iso["note"] if iso.get("note") else "")
            )
            if (iso := report.get("isolation"))
            else "-",
        ),
        ("生成时间", report["generated_at"]),
        ("结论", verdict),
    ]
    sections = []
    sections.append("<h2>1. 场景信息</h2>" + _table(["字段", "值"], rows_info))
    if report.get("warnings"):
        sections.append(
            '<div class="warn"><strong>警告</strong><ul>'
            + "".join(f"<li>{_esc(w)}</li>" for w in report["warnings"])
            + "</ul></div>"
        )
    sections.append(
        "<h2>2. 目标源码 SHA256</h2>"
        + _table(
            ["项", "值"],
            [
                ("回放前", sha.get("before") or "-"),
                ("回放后", sha.get("after") or "-"),
                ("一致", "是" if sha.get("match") else "否"),
            ],
        )
    )
    injection = report.get("injection_manifest") or {}
    constants_rows = [
        (item.get("name", ""), _pretty(item.get("value")))
        for item in injection.get("constants", [])
    ]
    imports_rows = [
        (item.get("statement", ""), item.get("status", ""), item.get("warning", "") or "-")
        for item in injection.get("imports", [])
    ]
    sections.append(
        "<h2>3. 顶层依赖注入清单</h2>"
        "<h3>字面量常量</h3>"
        + _table(["常量名", "值"], constants_rows or [("(无)", "-")])
        + "<h3>顶层 import</h3>"
        + _table(["语句", "结果", "警告"], imports_rows or [("(无)", "-", "-")])
        + "<h3>引用闭包（include_refs 抽出的同文件函数/类）</h3>"
        + _lines_block(
            ", ".join(injection.get("refs", [])) if injection.get("refs") else None,
            "引用闭包",
        )
    )
    sections.append(
        "<h2>4. 入参快照</h2><pre>"
        + _esc(_pretty(report["input_snapshot"]))
        + "</pre>"
    )

    # 5. 执行结果：把真实返回值 / stdout / stderr / 异常独立展示，避免只藏在断言 detail 里。
    returned = report.get("return_value")
    returned_repr = repr(returned)
    returned_type = type(returned).__name__
    expect_cfg = report["scenario"].get("expect") or {}
    expected_raises = expect_cfg.get("raises")
    exception = report.get("exception")
    expected_exception = bool(
        exception and expected_raises and exception.get("type") == expected_raises
    )
    return_rows = (
        '<tr><td>返回值 repr</td><td data-return-repr="'
        + _esc_keep_angles(returned_repr)
        + '">'
        + _esc(returned_repr)
        + "</td></tr>"
        + f"<tr><td>返回值类型</td><td>{_esc(returned_type)}</td></tr>"
    )
    if report.get("return_code") is not None:
        return_rows += (
            f"<tr><td>退出码（return_code）</td><td>{_esc(report['return_code'])}</td></tr>"
        )
    if exception:
        exc_label = "预期异常" if expected_exception else "异常"
        exc_html = (
            f'<div class="exc"><strong>{_esc(exc_label)}</strong> '
            f'<code>{_esc(exception.get("type") or "-")}</code>: '
            f'<code>{_esc(exception.get("message") or "")}</code></div>'
        )
        if exception.get("framework_error"):
            exc_html += '<div class="warn">该项为框架级错误，非目标函数行为。</div>'
        # v0.16.0：异常位置明细——哪一行、什么内容报错（调用栈逐帧）。
        tb_frames = exception.get("traceback") or []
        if tb_frames:
            exc_html += "<h3>异常位置（报错行 · 调用栈）</h3>"
            tb_rows = []
            for i, frame in enumerate(tb_frames):
                location = (
                    f'{_esc(frame.get("file") or "?")}:{_esc(frame.get("line") or "?")}'
                    f' · {_esc(frame.get("function") or "?")}()'
                )
                source = frame.get("source") or ""
                marker = " >>> " if i == len(tb_frames) - 1 else "     "
                tb_rows.append(
                    (marker, location, f'<code>{_esc(source)}</code>' if source else "-")
                )
            exc_html += _table(["", "位置（文件:行号 · 函数）", "源码内容"], tb_rows)
            exc_html += (
                '<div class="hint">最后一帧（<code>&gt;&gt;&gt;</code>）即抛出异常的位置；'
                '行号对应源文件真实行号，可直接跳转查看。</div>'
            )
    else:
        exc_html = _placeholder("异常")
    sections.append(
        "<h2>5. 执行结果</h2>"
        "<h3>返回值</h3>"
        '<table><thead><tr><th>项</th><th>值</th></tr></thead><tbody>'
        + return_rows
        + "</tbody></table>"
        "<h3>标准输出</h3>"
        + _lines_block(report.get("stdout"), "标准输出")
        + "<h3>标准错误</h3>"
        + _lines_block(report.get("stderr"), "标准错误")
        + "<h3>异常</h3>"
        + exc_html
    )

    deps_rows = [
        (
            call.get("name", ""),
            _pretty(call.get("args", [])),
            _pretty(call.get("kwargs", {})),
            call.get("ts", ""),
        )
        for call in report.get("deps_calls", [])
    ]
    sections.append(
        "<h2>6. 依赖调用记录</h2>"
        + (
            _table(["依赖名", "位置参数", "关键字参数", "时间"], deps_rows)
            if deps_rows
            else _placeholder("依赖调用记录")
        )
    )
    log_rows = [
        (item.get("ts", ""), item.get("type", ""), item.get("level", ""), item.get("message", ""))
        for item in report.get("logs", [])
    ]
    sections.append(
        "<h2>7. 日志时间线</h2>"
        + (
            _table(["时间", "来源", "级别", "内容"], log_rows)
            if log_rows
            else _placeholder("日志")
        )
    )
    sections.append(
        "<h2>8. 断言结果表</h2>"
        + _table(
            ["断言", "结果", "说明"],
            [(c["name"], "PASS" if c["passed"] else "FAIL", c["detail"]) for c in report.get("checks", [])]
            or [("-", "-", "-")],
        )
    )

    css = (
        "body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;margin:0 auto;"
        "max-width:1080px;padding:24px;color:#222;background:#fafafa}"
        "h1{border-bottom:2px solid #444;padding-bottom:8px}"
        "h2{margin-top:28px;font-size:1.15rem;color:#17365d}"
        "h3{font-size:1rem;color:#444}"
        "table{border-collapse:collapse;width:100%;background:#fff;margin:8px 0}"
        "th,td{border:1px solid #ccc;padding:6px 10px;text-align:left;vertical-align:top;"
        "font-size:0.9rem;word-break:break-all}"
        "th{background:#eef2f7}"
        "pre{background:#fff;border:1px solid #ccc;padding:10px;white-space:pre-wrap;"
        "word-break:break-all;font-size:0.85rem}"
        ".badge{display:inline-block;padding:4px 12px;border-radius:4px;color:#fff;font-weight:bold}"
        ".ok{background:#2e7d32}.bad{background:#c62828}"
        ".warn{background:#fff3cd;border:1px solid #ffeeba;padding:10px 16px;margin:12px 0}"
        ".empty{color:#777;font-style:italic;background:#fff;border:1px dashed #ccc;"
        "padding:10px;margin:8px 0}"
        "ol.lines{margin:8px 0;padding:8px 28px;background:#fff;border:1px solid #ccc}"
        "ol.lines li{padding:2px 0;font-family:ui-monospace,Consolas,monospace;"
        "font-size:0.85rem;word-break:break-all}"
        ".exc{background:#fff;border:1px solid #ccc;padding:10px;margin:8px 0}"
        ".exc code{background:#f5f5f5;padding:1px 4px}"
        ".hint{color:#666;font-size:0.85rem;margin:6px 0 12px}"
    )
    return (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>Blackbox Report - " + _esc(report["scenario"]["name"]) + "</title>"
        "<style>" + css + "</style></head><body>"
        "<h1>Blackbox 回放报告 <span class=\"badge " + ("ok" if report.get("passed") else "bad") + "\">"
        + verdict + "</span></h1>"
        + "".join(sections)
        + "</body></html>"
    )


def build_console(report):
    lines = []
    lines.append("=" * 60)
    lines.append(f"BLACKBOX REPORT: {report['scenario']['name']}  [{'PASS' if report.get('passed') else 'FAIL'}]")
    lines.append("=" * 60)
    lines.append(f"说明: {report['scenario'].get('description') or ''}")
    lines.append(f"后端: {report['scenario']['target']['kind']}")
    iso = report.get("isolation") or {}
    if iso:
        lines.append(
            f"隔离边界: 进程内守卫={'是' if iso.get('in_process_net_guard') else '否'} "
            f"子进程={'是' if iso.get('is_subprocess') else '否'} "
            f"网络已隔离={'是' if iso.get('network_isolated') else '否'}"
        )
        lines.append(f"隔离说明: {iso.get('note') or '-'}")
    lines.append(f"目标 SHA256: before={report['target_sha256'].get('before')} after={report['target_sha256'].get('after')}")
    lines.append(f"入参: {_pretty(report['input_snapshot'])}")
    for warning in report.get("warnings", []):
        lines.append(f"[WARN] {warning}")
    lines.append(f"返回值: {_pretty(report.get('return_value'))}")
    lines.append(f"异常: {_pretty(report.get('exception'))}")
    lines.append("--- stdout ---")
    lines.append(report.get("stdout") or "(空)")
    lines.append("--- stderr ---")
    lines.append(report.get("stderr") or "(空)")
    lines.append("--- 依赖调用 ---")
    for call in report.get("deps_calls", []):
        lines.append(f"{call.get('name')} args={_pretty(call.get('args'))} kwargs={_pretty(call.get('kwargs'))}")
    lines.append("--- 日志 ---")
    for item in report.get("logs", []):
        lines.append(f"[{item.get('ts')}] {item.get('type')} {item.get('message')}")
    lines.append("--- 断言 ---")
    for check in report.get("checks", []):
        lines.append(f"[{'PASS' if check['passed'] else 'FAIL'}] {check['name']}: {check['detail']}")
    lines.append("=" * 60)
    return "\n".join(lines) + "\n"


def write_artifacts(run_dir, report, redactor):
    """原子写入四份产物，返回文件名列表；失败时清理刚创建的 run_dir。"""
    written = []
    try:
        report["injection_manifest"] = executors.get_last_injection()
        safe = redact_obj(report, redactor)
        artifacts = {
            "report.json": _pretty(safe) + "\n",
            "report.html": build_html(safe),
            "structured_log.jsonl": "".join(
                _pretty(item) + "\n" for item in safe.get("logs", [])
            ),
            "console.log": build_console(safe),
        }
        for filename, content in artifacts.items():
            atomic_write_text(run_dir / filename, content)
            written.append(filename)
        return written
    except BaseException:
        # 目录是先 mkdir 的；写产物失败必须回滚，避免留下空目录/半截文件。
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
