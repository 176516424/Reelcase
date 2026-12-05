"""本地 mock OpenAI 兼容服务器 —— 仅供扩展集成测试使用。

按 system prompt 关键词判断阶段：
  planner   → 返回测试计划 JSON
  generator → 返回可运行的 pytest 测试代码（针对 sample_calc.py）
  triage    → 返回空分诊
不联网、不烧 token。
"""
from __future__ import annotations

import json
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


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        msgs = body.get("messages", [])
        system = " ".join(m.get("content", "") for m in msgs if m.get("role") == "system")
        if "test planner" in system:
            content = json.dumps(PLAN, ensure_ascii=False)
        elif "Classify test failures" in system:
            content = json.dumps({"triage": []})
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
