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
    # ManifestError 只向 stderr 打中文文案 + "ERROR:"，不打 [FAIL]。
    (r"清单文件不存在|清单 JSON 解析失败|场景文件不存在|未登记的框架外路径|^ERROR:",
     "框架配置/清单错误"),
]
# tool: 框架自身 bug——bridge 协议、符号抽取、文件守卫、框架内 traceback
_TOOL_PATTERNS = [
    (r"LookupError|符号.*抽取失败|could not extract", "符号抽取失败"),
    (r"并发|guard|FileGuard|_SELF_WRITE|文件守卫", "文件并发守卫冲突"),
    # 真实 traceback 跨行：Traceback (...) \n  File "x/bridge.py", line 42。
    (r"Traceback[\s\S]{0,2000}?(?:bridge\.py|reelcase[\\/]blackbox)",
     "框架内部异常 traceback: bridge.py / reelcase.blackbox"),
    (r"non-JSON|JSONDecodeError|响应不是合法 JSON|bridge.*解析", "bridge 协议输出异常"),
    # verify_scenarios：阴性对照/漂移检测未触发 = 框架未检出预期失败。
    (r"阴性对照未触发|未能检出预期失败|框架未检出", "阴性对照未触发，框架未能检出预期失败"),
]
# case_diff: 被测源码或期望变化——断言失败、快照漂移、源码指纹变化
_CASE_PATTERNS = [
    (r"引用指纹失配|sha256.*mismatch|drifted", "源码指纹漂移"),
    (r"快照与基线不一致|snapshot.*mismatch", "快照与基线不一致"),
    # assertions.py 真实失败 check 名前缀，detail 往往是中文且不含 return/equals/raises。
    (r"\[FAIL\].*?(?:stdout_contains|logs_any|logs_none|deps_called|exception|snapshot|return|equals|raises|断言)",
     "断言失败"),
]


def _first_hit(text: str, patterns: list[tuple[str, str]]) -> tuple[bool, str]:
    for pattern, reason in patterns:
        if re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
            return True, reason
    return False, ""


def _excerpt(text: str) -> str:
    """兜底证据：最多 40 行 / 4000 字符；空输出给明确标记而不是空串。"""
    lines = text.splitlines()
    if not lines or not "".join(lines).strip():
        return "(stdout/stderr 均为空，无可用原文)"
    return "\n".join(lines[:40])[:4000]


def classify_run(stdout: str, stderr: str = "", returncode: int = 0) -> dict:
    """对单次运行归一个类；返回 {category, evidence, hint, matched}。"""
    text = (stdout or "") + "\n" + (stderr or "")

    # runner 层 OOM/超时/信号杀死：属于环境故障，绝不误报为框架 bug。
    if returncode < 0 or returncode == 124:
        return {
            "category": "environment",
            "evidence": f"killed by signal/timeout (rc={returncode})",
            "hint": "子进程被信号终止或超时，请检查 runner 资源/时限后重试。",
            "matched": True,
            "evidence_excerpt": _excerpt(text),
        }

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
    has_fail = re.search(r"\[FAIL\]", text) is not None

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
    if has_fail:
        # 真实 workbench 断言失败一律 case_diff：关键词白名单永远追不上 check 名。
        return {
            "category": "case_diff",
            "evidence": "存在 [FAIL] 行且无环境/工具强证据（断言失败）",
            "hint": "确认源码变更是否符合预期：是则重新 bless/drift 更新基线，否则修复代码。",
            "matched": False,
        }
    if returncode != 0:
        # 非零退出且无任何 [FAIL]：配置/启动失败（ManifestError 只打 ERROR:）。
        return {
            "category": "environment",
            "evidence": "退出码非 0 且无 [FAIL] 行（配置/启动失败）",
            "hint": "检查清单/场景文件与启动参数，修环境后重试。",
            "matched": False,
            "evidence_excerpt": _excerpt(text),
        }
    # 兜底归 tool：保守处理，附原始证据
    return {
        "category": "tool",
        "evidence": "未命中任何已知规则，保守归入工具问题",
        "hint": "请人工核查；原始输出前 40 行见 evidence_excerpt。",
        "matched": False,
        "evidence_excerpt": _excerpt(text),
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
    # total 是外部指定的真实规模（如 verify_scenarios 的全部 check 数），
    # 此时 passed 必须按 total-failed 算，否则 total != passed + failed。
    if total is not None and total > failed:
        passed = total - failed
    else:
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


def classify_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """对 workbench run 的结构化 records 执行失败归因并返回 reelcase-ci-summary-v1。"""
    cases: list[dict[str, Any]] = []
    for rec in records:
        if rec.get("passed"):
            cases.append({"name": rec.get("name", "unknown"), "stdout": "", "stderr": "", "returncode": 0})
            continue
        lines: list[str] = []
        err = rec.get("error")
        if isinstance(err, dict):
            lines.append(f"{err.get('type', 'Error')}: {err.get('message', '')}")
        exc = rec.get("exception")
        if exc:
            lines.append(f"exception: {exc}")
        for chk in rec.get("checks") or []:
            if not chk.get("passed"):
                lines.append(f"[FAIL] {chk.get('name', 'check')}: {chk.get('detail', '')}")
        text = "\n".join(lines) or "[FAIL] replay failed"
        cases.append({
            "name": rec.get("name", "unknown"),
            "stdout": text,
            "stderr": "",
            "returncode": 1,
        })
    summary = build_summary(cases, total=len(records))
    summary["exit_code"] = EXIT_CODES.get(summary["dominant_category"], 1)
    return summary
