"""CI 失败归因：把一次回放/验证的失败归入 environment / tool / case_diff。

设计目标：
  * 纯函数，不执行任何场景、不写文件；
  * 输入是已有的 stdout/stderr/returncode，不要求改调用方；
  * 分类规则按优先级短路，结果给出证据与可执行 hint；
  * 输出符合 reelcase-ci-summary-v1 结构，供 CI 判读。

用法：
    from classify import classify_run, build_summary, EXIT_CODES
    result = classify_run(stdout, stderr, returncode)
    summary = build_summary(cases, total=34)

退出码语义：0 全绿 / 2 case_diff / 3 environment / 4 tool。
多个类别并存时按 tool > environment > case_diff 取最重者（工具 bug 最需人工介入）。
"""
from __future__ import annotations

import json
import re
from typing import Any

SCHEMA = "reelcase-ci-summary-v1"
EXIT_CODES = {"PASS": 0, "case_diff": 2, "environment": 3, "tool": 4}
_SEVERITY = {"PASS": 0, "case_diff": 1, "environment": 2, "tool": 3}

# environment: 运行环境/依赖/编码问题，重试或修环境通常能解决
_ENV_PATTERNS = [
    (r"ModuleNotFoundError|ImportError|No module named", "依赖缺失"),
    (r"PermissionError|Access is denied|Permission denied", "文件权限不足"),
    (r"UnicodeDecodeError|UnicodeEncodeError|codec can't (decode|encode)", "编码问题"),
    (r"FileNotFoundError", "依赖文件或路径不存在"),
    (r"python was not found|python3?: command not found", "Python 解释器不可用"),
]
# tool: 框架自身 bug——bridge 协议、符号抽取、文件守卫、框架内 traceback
_TOOL_PATTERNS = [
    (r"LookupError|符号.*抽取失败|could not extract", "符号抽取失败"),
    (r"并发|guard|FileGuard|_SELF_WRITE|文件守卫", "文件并发守卫冲突"),
    (r"Traceback.*(?:bridge\.py|reelcase[\\/]blackbox)", "框架内部异常"),
    (r"non-JSON|JSONDecodeError|响应不是合法 JSON|bridge.*解析", "bridge 协议输出异常"),
]
# case_diff: 被测源码或期望变化——断言失败、快照漂移、源码指纹变化
_CASE_PATTERNS = [
    (r"引用指纹失配|sha256.*mismatch|drifted", "源码指纹漂移"),
    (r"快照与基线不一致|snapshot.*mismatch", "快照与基线不一致"),
    (r"\[FAIL\].*(?:return|equals|raises|断言)", "断言失败"),
]


def _first_hit(text: str, patterns: list[tuple[str, str]]) -> tuple[bool, str]:
    for pattern, reason in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return True, reason
    return False, ""


def classify_run(stdout: str, stderr: str = "", returncode: int = 0) -> dict:
    """对单次运行归一个类；返回 {category, evidence, hint, matched}。"""
    text = (stdout or "") + "\n" + (stderr or "")
    if returncode == 0 and not re.search(r"\[FAIL\]", text):
        return {
            "category": "PASS",
            "evidence": "退出码 0 且无 FAIL 行",
            "hint": "",
            "matched": False,
        }

    env_hit, env_reason = _first_hit(text, _ENV_PATTERNS)
    tool_hit, tool_reason = _first_hit(text, _TOOL_PATTERNS)
    case_hit, case_reason = _first_hit(text, _CASE_PATTERNS)

    # 优先级：tool > environment > case_diff
    if tool_hit:
        return {
            "category": "tool",
            "evidence": tool_reason,
            "hint": "这是框架自身问题，请附完整 stderr 报告维护者；不要 bless 断言。",
            "matched": True,
        }
    if env_hit:
        return {
            "category": "environment",
            "evidence": env_reason,
            "hint": "检查 Python 版本、依赖安装、文件权限与编码设置后重试。",
            "matched": True,
        }
    if case_hit:
        return {
            "category": "case_diff",
            "evidence": case_reason,
            "hint": "确认源码变更是否符合预期：是则重新 bless/drift 更新基线，否则修复代码。",
            "matched": True,
        }
    # 兜底归 tool：保守处理，附原始证据前 40 行
    excerpt = "\n".join(text.splitlines()[:40])
    return {
        "category": "tool",
        "evidence": "未命中任何已知规则，保守归入工具问题",
        "hint": "请人工核查；原始输出前 40 行见 evidence_excerpt。",
        "matched": False,
        "evidence_excerpt": excerpt,
    }


def build_summary(cases: list[dict[str, Any]], total: int | None = None) -> dict:
    """把多条 {name, stdout, stderr, returncode} 汇总成 v1 结构。"""
    classified = []
    buckets: dict[str, list[str]] = {"environment": [], "tool": [], "case_diff": []}
    for item in cases:
        result = classify_run(
            item.get("stdout", ""), item.get("stderr", ""), item.get("returncode", 0)
        )
        classified.append({"case": item.get("name", "?"), **result})
        cat = result["category"]
        if cat in buckets:
            buckets[cat].append(item.get("name", "?"))

    failed = sum(1 for c in classified if c["category"] != "PASS")
    passed = len(classified) - failed
    overall = "FAIL" if failed else "PASS"
    worst = max((c["category"] for c in classified), key=lambda k: _SEVERITY[k], default="PASS")

    return {
        "schema": SCHEMA,
        "overall": overall,
        "dominant_category": worst if overall == "FAIL" else "PASS",
        "classification": [
            {
                "category": cat,
                "cases": names,
                "hint": (
                    "检查 Python 版本、依赖安装、文件权限与编码设置后重试。"
                    if cat == "environment"
                    else "框架自身问题，附完整 stderr 报告维护者；不要 bless 断言。"
                    if cat == "tool"
                    else "确认源码变更是否符合预期：是则重新 bless，否则修复代码。"
                ),
            }
            for cat, names in buckets.items()
            if names
        ],
        "counts": {
            "total": total if total is not None else len(classified),
            "passed": passed,
            "failed": failed,
        },
        "cases": classified,
    }


def exit_code_for(summary: dict) -> int:
    """从 summary 推导 CI 退出码。"""
    return EXIT_CODES.get(summary.get("dominant_category", "PASS"), 0)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Classify replay/CI failures")
    parser.add_argument("--stdin", action="store_true", help="read one JSON case from stdin")
    args = parser.parse_args()
    if args.stdin:
        import sys
        payload = json.loads(sys.stdin.read())
        print(json.dumps(classify_run(
            payload.get("stdout", ""), payload.get("stderr", ""), payload.get("returncode", 0)
        ), ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"schema": SCHEMA, "exit_codes": EXIT_CODES}, ensure_ascii=False, indent=2))
