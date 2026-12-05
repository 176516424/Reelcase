"""demo：用 mock AI 后端演示完整闭环，不调用真实 AI、不烧 token。

mock 后端根据请求内容返回：
- planner 阶段：固定测试计划
- generator 阶段：一段可运行的 pytest 测试
- triage 阶段：不调用（测试全过则无需分诊）
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from . import aiconfig, engine

MOCK_SOURCE = '''"""简单计算器 —— demo 被测模块。"""


def add(a, b):
    """返回两数之和。"""
    return a + b


def divide(a, b):
    """除法，b 为 0 时抛 ValueError。"""
    if b == 0:
        raise ValueError("division by zero")
    return a / b


def is_even(n):
    return n % 2 == 0
'''

MOCK_TEST = '''import pytest
from demo_calc import add, divide, is_even


def test_add_positive():
    assert add(2, 3) == 5


def test_add_negative():
    assert add(-1, -2) == -3


def test_divide_normal():
    assert divide(10, 2) == 5


def test_divide_by_zero():
    with pytest.raises(ValueError, match="division by zero"):
        divide(1, 0)


def test_is_even():
    assert is_even(4) is True
    assert is_even(3) is False
'''

MOCK_PLAN = {
    "functions": [
        {"name": "add", "cases": [
            {"name": "test_add_positive", "inputs": "2,3", "expected": "5", "category": "normal"},
            {"name": "test_add_negative", "inputs": "-1,-2", "expected": "-3", "category": "edge"},
        ]},
        {"name": "divide", "cases": [
            {"name": "test_divide_normal", "inputs": "10,2", "expected": "5", "category": "normal"},
            {"name": "test_divide_by_zero", "inputs": "1,0", "expected": "ValueError", "category": "exception"},
        ]},
        {"name": "is_even", "cases": [
            {"name": "test_is_even", "inputs": "4,3", "expected": "True,False", "category": "normal"},
        ]},
    ]
}


class MockProfile(aiconfig.AIProfile):
    """继承 AIProfile，chat 通过 monkeypatch aiconfig.chat 拦截。"""

    def __init__(self):
        super().__init__(name="mock", base_url="mock://local", model="mock-model")


def run_demo(args: list[str]) -> int:
    print("Reelcase Demo —— mock AI 后端（不联网、不烧 token）\n")

    with tempfile.TemporaryDirectory(prefix="reelcase_demo_") as td:
        root = Path(td)
        src = root / "demo_calc.py"
        src.write_text(MOCK_SOURCE, encoding="utf-8")

        # 用 monkeypatch 替换 chat
        original_chat = aiconfig.chat
        calls: list[str] = []

        def mock_chat(profile, messages, *, stage="generator", **kwargs):
            calls.append(stage)
            user = messages[-1]["content"]
            if stage == "planner":
                import json
                return json.dumps(MOCK_PLAN)
            if stage == "triage":
                return '{"triage":[]}'
            # generator：首次给正确测试；若提示里含 FIX 则模拟修复（仍返回正确版）
            return MOCK_TEST

        aiconfig.chat = mock_chat
        try:
            tf = engine.Reelcase(MockProfile(), rounds=2, verbose=True)
            result = tf.generate(str(src), output_path=str(root / "test_demo_calc.py"))
        finally:
            aiconfig.chat = original_chat

        print(f"\nAI 调用阶段序列：{' → '.join(calls)}")
        print(f"结果：ok={result['ok']} 通过={result.get('passed')} 失败={result.get('failed')} "
              f"轮次={result.get('rounds')}")
        if result.get("output_path"):
            print(f"测试文件：{Path(result['output_path']).name} "
                  f"({len(Path(result['output_path']).read_text().splitlines())} 行)")
        if not result["ok"]:
            print("\n输出片段：\n" + result.get("output", "")[-800:], file=sys.stderr)
            return 1
        print("\n✅ Demo 完成：analyze → plan → generate → validate → pytest 全链路打通")
        return 0
