"""CI 入口：跑可移植回放并对结果做失败归因，输出 v1 摘要 + 语义退出码。

用法：
    python cross_project/ci_verify.py [--manifest PATH] [--out PATH]

默认跑仓库根目录的 portable workbench（不依赖跨项目绝对路径，
因为 CI runner 上没有那些 G:\\code 引用）。失败时用 classify 归类，
把结构化摘要写到 --out（默认 cross_project/ci_summary.json），
并以语义退出码退出：0 全绿 / 2 case_diff / 3 environment / 4 tool。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

FW = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FW))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from classify import build_summary, exit_code_for  # noqa: E402


def run_workbench(manifest: str | None) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(FW), PYTHONDONTWRITEBYTECODE="1")
    cmd = [sys.executable, "-m", "reelcase.blackbox.workbench", "run"]
    if manifest:
        cmd.append(manifest)
    return subprocess.run(
        cmd, cwd=FW, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="CI replay with failure attribution")
    parser.add_argument("--manifest", default=None, help="workbench manifest path")
    parser.add_argument("--out", default=None, help="summary output path")
    args = parser.parse_args(argv)

    proc = run_workbench(args.manifest)
    summary = build_summary(
        [{"name": "portable-workbench", "stdout": proc.stdout,
          "stderr": proc.stderr, "returncode": proc.returncode}],
        total=1,
    )
    out = Path(args.out) if args.out else FW / "cross_project" / "ci_summary.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 把归因结果交给 workflow 的消费者步骤（P0-1/P1-6）。本地无 GITHUB_OUTPUT 时跳过。
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as fh:
            fh.write(f"category={summary['dominant_category']}\n")

    print(proc.stdout, end="")
    if proc.stderr:
        print(proc.stderr, end="", file=sys.stderr)
    print(f"[ci-verify] schema={summary['schema']} overall={summary['overall']} "
          f"dominant={summary['dominant_category']} summary={out}")
    return exit_code_for(summary)


if __name__ == "__main__":
    raise SystemExit(main())
