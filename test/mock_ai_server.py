"""本地 mock OpenAI 兼容服务器 —— 仅供扩展集成测试使用。

按 system prompt 关键词判断阶段（各调用方的 system 消息固定，关键词稳定）：
  test planner           → 单测规划 JSON（reelcase/engine.py）
  Classify test failures → 单测分诊 JSON（reelcase/engine.py）
  Reelcase 工作台生成器    → Generate Workbench with AI 的 cases JSON（bridge.py）
  Reelcase 修复器          → 生成自愈的 fixes JSON（bridge.py）
  Reelcase 桩修复器        → 桩自愈的完整 Python 源码（bridge.py）
  Reelcase 漂移分析器      → drift 的 analyses JSON（bridge.py）
  Reelcase 分诊器          → triage 的 summary/per_case JSON（bridge.py）
  Reelcase Case 编辑器     → edit 的 mode/entry JSON（bridge.py）
  bless / 采纳             → 预留兜底（Re-bless 本身不调 AI，复用回放输出）
  default                → 可运行的 pytest 测试代码（demo/generate）
不联网、不烧 token。
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8765

PLAN = {
    "functions": [
        {"name": "add", "cases": [
            {"name": "test_add", "inputs": "2,3", "expected": "5", "category": "normal"},
        ]},
        {"name": "divide", "cases": [
            {"name": "test_divide", "inputs": "10,2", "expected": "5", "category": "normal"},
            {"name": "test_divide_zero", "inputs": "1,0", "expected": "ValueError", "category": "exception"},
        ]},
        {"name": "is_even", "cases": [
            {"name": "test_is_even", "inputs": "4,3", "expected": "True,False", "category": "normal"},
        ]},
    ]
}

TEST_CODE = '''import pytest
from sample_calc import add, divide, is_even


def test_add():
    assert add(2, 3) == 5
    assert add(-1, -2) == -3


def test_divide():
    assert divide(10, 2) == 5


def test_divide_zero():
    with pytest.raises(ValueError, match="division by zero"):
        divide(1, 0)


def test_is_even():
    assert is_even(4) is True
    assert is_even(3) is False
'''


def _first_json_after(text, marker):
    """截取 marker 之后出现的第一个完整 JSON 对象/数组；失败返回 None。"""
    pos = (text or "").find(marker)
    if pos < 0:
        return None
    tail_start = pos + len(marker)
    candidates = [p for p in (text.find("{", tail_start), text.find("[", tail_start))
                  if p >= 0]
    if not candidates:
        return None
    begin = min(candidates)
    opening, closing = text[begin], ("]" if text[begin] == "[" else "}")
    depth, in_string, escaped = 0, False, False
    for i in range(begin, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0 and ch == closing:
                try:
                    return json.loads(text[begin:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _heal_stub_source(user):
    """桩自愈要求返回完整 Python 源码（不是 JSON），且保留 factory 契约。"""
    match = re.search(r"def\s+(\w+)\(args\)", user or "")
    factory = match.group(1) if match else "make_self"
    return (
        '"""Mock AI 重写后的 self 替身桩。"""\n\n'
        "class _Stub:\n"
        "    pass\n\n\n"
        f"def {factory}(args):\n"
        "    return _Stub()\n"
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        msgs = body.get("messages", [])
        system = " ".join(m.get("content", "") for m in msgs if m.get("role") == "system")
        user = " ".join(m.get("content", "") for m in msgs if m.get("role") == "user")

        if "test planner" in system:
            content = json.dumps(PLAN, ensure_ascii=False)
        elif "Classify test failures" in system:
            content = json.dumps({"triage": []})
        elif "Reelcase 工作台生成器" in system:
            candidates = _first_json_after(user, "候选函数（JSON）：")
            cases = []
            if isinstance(candidates, list) and candidates:
                first = candidates[0] if isinstance(candidates[0], dict) else {}
                cases.append({
                    "name": "smoke_" + str(first.get("symbol") or "case"),
                    "file": first.get("file") or "",
                    "symbol": first.get("symbol") or "",
                    "inputs": {},
                    "expect": {"logs_none": ["Traceback"]},
                })
            content = json.dumps({"cases": cases}, ensure_ascii=False)
        elif "Reelcase 桩修复器" in system:
            content = _heal_stub_source(user)
        elif "Reelcase 修复器" in system:
            failed = _first_json_after(user, "失败入口（JSON）：")
            fixes = [
                {"name": item.get("name"), "inputs": item.get("inputs") or {}}
                for item in (failed or [])
                if isinstance(item, dict) and item.get("name")
            ] if isinstance(failed, list) else []
            content = json.dumps({"fixes": fixes, "drop": []}, ensure_ascii=False)
        elif "Reelcase 漂移分析器" in system:
            items = _first_json_after(user, "漂移 Case（JSON）：")
            analyses = [
                {"name": item.get("name") or "case", "verdict": "behavior-same",
                 "reason": "源码变更仅为实现细节，行为不变（mock AI）。",
                 "action": "resync"}
                for item in (items or [])
                if isinstance(item, dict)
            ] if isinstance(items, list) else []
            if not analyses:
                analyses = [{"name": "case", "verdict": "behavior-same",
                             "reason": "mock AI 默认判定行为不变。", "action": "resync"}]
            content = json.dumps({"analyses": analyses}, ensure_ascii=False)
        elif "Reelcase 分诊器" in system:
            items = _first_json_after(user, "失败明细（JSON）：")
            per_case = [
                {"name": item.get("name") or "case", "category": "stub",
                 "cause": "替身语义与真实调用不一致（mock AI）。",
                 "suggested_action": "用桩自愈修 make_self"}
                for item in (items or [])
                if isinstance(item, dict)
            ] if isinstance(items, list) else []
            if not per_case:
                per_case = [{"name": "case", "category": "other",
                             "cause": "mock AI 默认根因。", "suggested_action": "重放验证"}]
            content = json.dumps({
                "summary": "mock AI：按替身语义问题归类，建议逐条自愈。",
                "per_case": per_case,
            }, ensure_ascii=False)
        elif "Reelcase Case 编辑器" in system:
            current = _first_json_after(user, "当前 Case 定义：")
            entry = dict(current) if isinstance(current, dict) else {}
            match = re.search(r'extends":"([^"]+)"', user)
            entry.setdefault("name", match.group(1) if match else "case")
            content = json.dumps({"mode": "edit", "entry": entry}, ensure_ascii=False)
        elif "bless" in system.lower() or "采纳" in system:
            # Re-bless 实际复用回放输出、不调用 AI；此分支仅为未来提示词兜底。
            content = json.dumps({"blessed": True, "changes": []}, ensure_ascii=False)
        else:
            content = TEST_CODE

        resp = {"choices": [{"message": {"role": "assistant", "content": content}}],
                "model": body.get("model", "mock"), "usage": {}}
        data = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    print(f"Mock AI server on http://127.0.0.1:{PORT}/v1", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
