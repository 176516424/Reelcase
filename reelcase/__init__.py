"""Reelcase —— 可配置 AI 的净室单元测试生成器。

借鉴 KeelTest 的 agentic 验证闭环，全部净室重写：
analyze → plan → generate → validate → pytest → triage → retry。

AI 后端通过 `reelcase ai add` 配置，支持任意 OpenAI 兼容 API。
"""

__version__ = "0.17.0"
