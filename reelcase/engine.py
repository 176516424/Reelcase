"""Reelcase 主引擎 —— 净室复刻 KeelTest 的 agentic 闭环。

    analyze(AST) → plan(AI 规划) → generate(AI 生成)
    → validate(静态校验) → run(pytest 真实执行) → triage(失败分诊)
    → retry(最多 N 轮自愈) → 写测试文件

反作弊原则（继承 KeelTest 设计）：
- 发现源码 bug 时只报告，绝不修改用户源码
- 不通过删断言 / 改测试数据 / 替换被测实现来骗过测试
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import aiconfig, analyzer, validator
from .validator import Issue


# core 路若已提供 atomic_write_text 则优先复用；此处兜底本地实现（tmp+fsync+replace）。
try:
    from .core import atomic_write_text  # type: ignore  # noqa: F401
except ImportError:
    def atomic_write_text(path: str | Path, text: str) -> Path:
        """同目录临时文件 + fsync + os.replace 原子写；失败清理临时文件。"""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return path


@dataclass
class RunResult:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    failures: list[dict] = field(default_factory=list)
    returncode: int = 0
    output: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and self.failed == 0 and self.errors == 0


# ---------- 提示词（借鉴 KeelTest 结构，净室重写） ----------

SYSTEM_GENERATE = """You are an expert Python test engineer. Generate pytest tests that verify REAL behavior.
HARD RULES:
1. NEVER modify the source code under test. If you find a source bug, report it — do not work around it by weakening tests.
2. NEVER delete or comment out assertions, never change test data to force a pass.
3. Use the EXACT import paths given in the analysis. Do not guess module names.
4. Use pytest.raises(..., match="...") for exceptions. Use one test function per scenario with clear assertions.
5. Return ONLY the Python test file content, no explanations, no markdown fences.
6. Do not redefine fixtures or the functions under test. Do not use pytest-mock's `mocker` fixture (not installed)."""


def build_plan_prompt(analysis: dict) -> str:
    funcs = analysis.get("functions", [])
    lines = ["Analyze this Python module and produce a JSON test plan.",
             f"Module: {analysis.get('path', '?')} ({analysis.get('lines', '?')} lines)",
             f"Imports: {', '.join(analysis.get('module_imports', []))}",
             "",
             "For EACH function below, list 2-5 concrete test cases covering normal inputs,",
             "edge cases (empty/None/boundary), and exceptions. Return JSON:",
             '{"functions":[{"name":"...","cases":[{"name":"test_x","inputs":"...",',
             '"expected":"...","category":"normal|edge|exception"}]}]}',
             "",
             "Functions:"]
    for f in funcs:
        params = ", ".join(f"{p['name']}: {p['annotation'] or '?'}" for p in f["params"])
        bits = [f"- {f['name']}({params}) -> {f['returns'] or '?'}"]
        if f["raises"]:
            bits.append(f"  raises: {', '.join(f['raises'])}")
        if f["exception_handlers"]:
            bits.append(f"  handles: {', '.join(f['exception_handlers'])}")
        if f.get("docstring"):
            bits.append(f"  doc: {f['docstring'][:120]}")
        lines.extend(bits)
    return "\n".join(lines)


def build_generate_prompt(analysis: dict, plan: dict, source: str,
                          issues: list[Issue] | None = None,
                          failures: list[dict] | None = None) -> str:
    parts = [
        "Generate a COMPLETE pytest test file for the module below.",
        f"Module: {analysis.get('path', '?')}",
        f"Imports to use: {', '.join(analysis.get('module_imports', []))}",
        "",
        "=== TEST PLAN (follow exactly) ===",
        json.dumps(plan, ensure_ascii=False)[:6000],
        "",
        "=== SOURCE UNDER TEST ===",
        source[:12000],
    ]
    if issues:
        parts += ["", "=== FIX THESE STATIC VALIDATION ERRORS ===",
                  "\n".join(str(i) for i in issues if i.severity == "error")]
    if failures:
        parts += ["", "=== FIX THESE PYTEST FAILURES (tracebacks) ==="]
        for f in failures[:8]:
            parts.append(f"- {f.get('name', '?')}: {f.get('message', '')[:600]}")
        parts.append("If a failure reveals a genuine SOURCE BUG, keep the correct assertion")
        parts.append("and add a comment '# SOURCE BUG:' — do NOT weaken the test.")
    parts += ["", "Return ONLY the Python test file content."]
    return "\n".join(parts)


TRIAGE_PROMPT = """Classify each pytest failure into exactly one category. Return JSON:
{"triage":[{"test":"...","category":"generation_error|source_bug|environment_issue",
"confidence":0.0-1.0,"reason":"..."}]}
- generation_error: bad test code (wrong import, bad mock, syntax) → fixable
- source_bug: the implementation is genuinely wrong → report, do NOT fix by weakening test
- environment_issue: missing dependency, config, path → not fixable in test code

Failures:
"""


# ---------- 引擎 ----------

class Reelcase:
    def __init__(self, profile: aiconfig.AIProfile, *, rounds: int = 3,
                 verbose: bool = True, keep_on_disk: bool = False,
                 config: aiconfig.AIConfig | None = None):
        self.profile = profile
        self.rounds = max(1, rounds)
        self.verbose = verbose
        self.keep_on_disk = keep_on_disk
        # v0.20.0：可选 config 启用跨 profile 降级；不传时行为完全兼容旧版
        self.config = config
        self.usage: list[aiconfig.AIUsage] = []
        self.source_bug_reports: list[dict] = []
        # P1-3：把「读已用 + 实际调用 + 记账」串成临界区，堵住并发 TOCTOU
        self._usage_lock = threading.Lock()

    def log(self, msg: str):
        if self.verbose:
            print(msg, flush=True)

    def _call_ai(self, messages: list[dict], *, stage: str,
                 max_tokens: int | None = None) -> str:
        """AI 调用入口：有 config 走跨档降级，否则单 profile（旧行为）。

        整段持锁：避免两个线程同时读到同一个 session_used 而双双放行（P1-3）。
        """
        with self._usage_lock:
            if self.config is None:
                return aiconfig.chat(
                    self.profile, messages, stage=stage,
                    max_tokens=max_tokens, usage_out=self.usage,
                )
            session_used = sum(u.total_tokens for u in self.usage)
            # P1-5：显式以构造时的 profile 为降级链起点，不能被 config.active 静默改掉
            return aiconfig.chat_with_fallback(
                self.config, messages, stage=stage, max_tokens=max_tokens,
                usage_out=self.usage, session_used=session_used,
                active=self.profile.name,
            )

    def _budget_limit(self) -> int:
        """本次会话的累计预算上限（取所有 profile 会话 cap 的最小正值；0=不限）。"""
        caps: list[int] = []
        profiles = [self.profile]
        if self.config is not None:
            profiles.extend(self.config.profiles.values())
        for p in profiles:
            cap = getattr(p, "max_tokens_per_session", 0)
            if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
                caps.append(cap)
        return min(caps) if caps else 0

    def _budget_blocked(self) -> bool:
        """写盘前统一预算闸门：被拒调用或累计超限都必须拦截。"""
        if any(bool(getattr(u, "rejected", False)) for u in self.usage):
            return True
        limit = self._budget_limit()
        return bool(limit and self.usage_summary()["total_tokens"] > limit)

    def usage_summary(self) -> dict:
        """返回本次会话的 token 汇总，供报告/UI 展示。"""
        total = sum(u.total_tokens for u in self.usage)
        return {
            "calls": len(self.usage),
            "total": total,  # 规格/P2-7 使用的别名
            "total_tokens": total,
            "estimated": any(u.estimated for u in self.usage),
            "estimated_calls": sum(1 for u in self.usage if u.estimated),
            "rejected_calls": sum(1 for u in self.usage
                                  if bool(getattr(u, "rejected", False))),
            "by_profile": sorted({u.profile for u in self.usage if u.profile}),
        }

    def generate(self, source_path: str | Path, output_path: str | Path | None = None,
                 test_root: str | Path | None = None) -> dict:
        """完整闭环；预算异常统一转成 written=False 的结果，不再半路落盘。"""
        try:
            return self._generate_impl(source_path, output_path, test_root)
        except aiconfig.BudgetExceededError as e:
            self.log(f"⛔ token 预算超限，终止生成：{e}")
            return {
                "ok": False, "written": False,
                "error": f"token 预算超限：{e}", "rounds": 0,
                "test_source": "", "source_bugs": self.source_bug_reports,
            }

    def _generate_impl(self, source_path: str | Path,
                       output_path: str | Path | None = None,
                       test_root: str | Path | None = None) -> dict:
        """完整闭环的实际实现（预算异常由 generate 统一兜底）。"""
        source_path = Path(source_path).resolve()
        source = source_path.read_text(encoding="utf-8", errors="replace")
        a = analyzer.analyze_source(source, str(source_path))
        analysis = a.to_dict()
        self.log(f"① 静态分析：{len(analysis['functions'])} 个函数，{a.lines} 行")

        # ② 规划
        plan_prompt = build_plan_prompt(analysis)
        try:
            plan_raw = self._call_ai([
                {"role": "system", "content": "You are a test planner. Return only JSON."},
                {"role": "user", "content": plan_prompt},
            ], stage="planner")
            plan = aiconfig.extract_json(plan_raw)
        except aiconfig.BudgetExceededError:
            raise  # P1-4：预算超限不是"规划失败"，绝不降级成 AST plan
        except aiconfig.AIError as e:
            # 规划失败时降级：用 AST 结果直接构造最小 plan
            self.log(f"   ⚠️ 规划失败（{e}），降级为 AST 直接规划")
            plan = {"functions": [{"name": f["name"],
                                   "cases": [{"name": f"test_{f['name']}",
                                              "inputs": "typical inputs",
                                              "expected": "per implementation",
                                              "category": "normal"}]}
                                  for f in analysis["functions"]]}
        self.log(f"② 语义规划：{len(plan.get('functions', []))} 个函数纳入计划")

        # ③ 生成 → ④ 校验 → ⑤ 执行 → ⑥ 分诊 → 重试
        test_source = ""
        last_issues: list[Issue] = []
        last_failures: list[dict] = []
        run: RunResult | None = None
        used_round = 0
        workdir = Path(test_root) if test_root else source_path.parent
        test_name = f"test_{source_path.stem}.py"
        out = Path(output_path) if output_path else workdir / test_name

        for rnd in range(1, self.rounds + 1):
            used_round = rnd
            self.log(f"③ 生成测试（第 {rnd}/{self.rounds} 轮）…")
            prompt = build_generate_prompt(analysis, plan, source,
                                           issues=last_issues or None,
                                           failures=last_failures or None)
            try:
                raw = self._call_ai([
                    {"role": "system", "content": SYSTEM_GENERATE},
                    {"role": "user", "content": prompt},
                ], stage="generator")
                test_source = aiconfig.strip_code_fence(raw)
            except aiconfig.AIError as e:
                return {"ok": False, "written": False,
                        "error": f"AI 生成失败：{e}", "rounds": rnd}

            # ④ 静态校验
            issues = validator.validate(test_source, source)
            errors = [i for i in issues if i.severity == "error"]
            self.log(f"④ 静态校验：{len(errors)} 错误 / {len(issues) - len(errors)} 警告")
            if errors:
                last_issues = errors
                last_failures = []
                for i in errors[:5]:
                    self.log(f"     {i}")
                continue

            # ⑤ 真实执行 pytest
            self.log("⑤ 本地执行 pytest…")
            run = self._run_pytest(test_source, source_path, workdir)
            self.log(f"     通过 {run.passed} / 失败 {run.failed} / 错误 {run.errors}")
            if run.ok:
                self.log("✅ 全部通过")
                break

            # ⑥ 分诊
            triage = self._triage(run.failures)
            gen_errs = [t for t in triage if t.get("category") == "generation_error"]
            bugs = [t for t in triage if t.get("category") == "source_bug"]
            env = [t for t in triage if t.get("category") == "environment_issue"]
            self.log(f"⑥ 失败分诊：可修复 {len(gen_errs)} / 源码 Bug {len(bugs)} / 环境 {len(env)}")
            self.source_bug_reports.extend(bugs)
            if not gen_errs:
                self.log("   无可修复的生成错误，停止重试")
                break
            last_issues = []
            last_failures = run.failures

        if run is None:
            return {"ok": False, "written": False, "error": "未产生可执行的测试",
                    "rounds": used_round, "test_source": test_source}

        # [S-AI-2] 写盘前置：仅当本轮 pytest 真实通过且当前 test_source 重新校验 0 error。
        # pytest 超时（returncode=-1 / errors>0）或未执行（run.ok=False）一律不写盘。
        written = False
        backup: str | None = None
        # P1-4：写盘前统一预算闸门——被拒调用或累计超 cap 一律不写盘
        budget_blocked = self._budget_blocked()
        if budget_blocked:
            self.log("⛔ token 预算超限或存在被拒调用，拒绝写盘")
        may_write = (output_path or self.keep_on_disk) and run.ok \
            and run.returncode != -1 and run.errors == 0 and not budget_blocked
        if may_write:
            final_errors = [i for i in validator.validate(test_source, source)
                            if i.severity == "error"]
            if final_errors:
                self.log("⛔ 写盘前复检发现静态错误，拒绝写盘："
                         + "; ".join(str(i) for i in final_errors[:3]))
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                # 备份已存在的输出文件（.bak-<uuid>），避免覆盖用户文件不可回滚
                if out.exists():
                    backup_path = out.with_name(f"{out.name}.bak-{uuid.uuid4().hex[:8]}")
                    shutil.copy2(out, backup_path)
                    backup = str(backup_path)
                atomic_write_text(out, test_source)
                written = True
                self.log(f"📝 测试已写入：{out}")

        return {
            "ok": bool(run.ok and written) if (output_path or self.keep_on_disk) else bool(run.ok),
            "written": written,
            "backup": backup,
            "test_source": test_source,
            "output_path": str(out) if written else None,
            "rounds": used_round,
            "passed": run.passed,
            "failed": run.failed,
            "errors": run.errors,
            "source_bugs": self.source_bug_reports,
            "output": run.output,
        }

    def _run_pytest(self, test_source: str, source_path: Path, workdir: Path) -> RunResult:
        """在临时目录跑 pytest：源码 + 生成的测试放一起，避免污染项目。"""
        with tempfile.TemporaryDirectory(prefix="reelcase_") as td:
            tmp = Path(td)
            src_copy = tmp / source_path.name
            src_copy.write_text(source_path.read_text(encoding="utf-8", errors="replace"),
                                encoding="utf-8")
            test_file = tmp / f"test_{source_path.stem}.py"
            test_file.write_text(test_source, encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            # 隔离环境第三方 pytest 插件（如 pylama 缺 pkg_resources 会污染结果）
            env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "pytest", "-q", "--tb=short",
                     "-p", "no:cacheprovider", str(test_file)],
                    cwd=tmp, env=env, capture_output=True, text=True,
                    timeout=120,
                )
                out = proc.stdout + proc.stderr
            except subprocess.TimeoutExpired:
                return RunResult(errors=1, output="pytest 超时（120s）", returncode=-1)
            result = RunResult(returncode=proc.returncode, output=out[-4000:])
            # 解析 pytest 摘要
            m = re.search(r"(\d+) passed", out)
            result.passed = int(m.group(1)) if m else 0
            m = re.search(r"(\d+) failed", out)
            result.failed = int(m.group(1)) if m else 0
            m = re.search(r"(\d+) error", out)
            result.errors = int(m.group(1)) if m else 0
            # 提取失败详情（简化：FAILED 行 + 断言块）
            for block in re.split(r"_{5,}", out):
                if "FAILED" in block or "AssertionError" in block or "Error" in block:
                    lines = [l.strip() for l in block.splitlines() if l.strip()]
                    if lines:
                        result.failures.append({
                            "name": lines[0][:120],
                            "message": "\n".join(lines[:12])[:800],
                        })
            return result

    def _triage(self, failures: list[dict]) -> list[dict]:
        if not failures:
            return []
        prompt = TRIAGE_PROMPT + json.dumps(failures, ensure_ascii=False)[:5000]
        try:
            raw = self._call_ai([
                {"role": "system", "content": "Classify test failures. Return only JSON."},
                {"role": "user", "content": prompt},
            ], stage="triage", max_tokens=2048)
            data = aiconfig.extract_json(raw)
            return data.get("triage", []) if isinstance(data, dict) else []
        except aiconfig.BudgetExceededError:
            raise  # P1-4：预算超限不降级为启发式分诊
        except aiconfig.AIError:
            # 降级：按关键词启发式分类
            out = []
            for f in failures:
                msg = f.get("message", "")
                if re.search(r"ModuleNotFoundError|ImportError|FileNotFoundError|No module", msg):
                    cat = "environment_issue"
                elif re.search(r"AssertionError|assert .* ==", msg):
                    cat = "source_bug" if "SOURCE BUG" in msg else "generation_error"
                else:
                    cat = "generation_error"
                out.append({"test": f.get("name", "?"), "category": cat,
                            "confidence": 0.5, "reason": "heuristic fallback"})
            return out
