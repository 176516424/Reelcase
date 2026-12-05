"""跨项目矩阵的判别力验证：快照基线 / 阴性对照 / 源码漂移。

用法：python cross_project/verify_scenarios.py
输出：cross_project/verification.json（可复现证据）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parent
FW = OUT.parent
MANIFEST = OUT / "workbench.json"
ENV = dict(os.environ, PYTHONPATH=str(FW), PYTHONDONTWRITEBYTECODE="1")


def workbench_run(manifest: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "reelcase.blackbox.workbench", "run", str(manifest)],
        cwd=FW, env=ENV, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def snapshot_check() -> dict:
    """首次运行建基线、第二次与基线比对：两次都必须 PASS。"""
    first = workbench_run(MANIFEST)
    second = workbench_run(MANIFEST)
    baseline = FW / "snapshots" / "aws_parse_arn_snapshot.snapshot.json"
    return {
        "scenario": "snapshot baseline",
        "first_run_pass": "[PASS] aws_parse_arn_snapshot" in first.stdout and "汇总: 26/26 通过" in first.stdout,
        "second_run_pass": "[PASS] aws_parse_arn_snapshot" in second.stdout and "汇总: 26/26 通过" in second.stdout,
        "baseline_created": baseline.is_file(),
        "baseline": str(baseline),
    }


def negative_control() -> dict:
    """把一条期望故意改错：框架必须报 FAIL，证明断言不是假绿。"""
    fd, name = tempfile.mkstemp(prefix="negative_", suffix=".json", dir=OUT)
    os.close(fd)
    temp = Path(name)
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        for entry in data["entries"]:
            if entry["name"] == "gcp_joinurl_basic":
                entry["expect"]["return"]["equals"] = "__INTENTIONALLY_WRONG__"
                break
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        proc = workbench_run(temp)
        stdout = proc.stdout
        return {
            "scenario": "negative control",
            "exit_nonzero": proc.returncode != 0,
            "case_marked_fail": "[FAIL] gcp_joinurl_basic" in stdout,
            "summary": next((line for line in stdout.splitlines() if line.startswith("汇总")), ""),
        }
    finally:
        temp.unlink(missing_ok=True)


def drift_check() -> dict:
    """把一条 Case 的源码基线改成假指纹：drift 检测必须报 drifted。"""
    fd, name = tempfile.mkstemp(prefix="drift_", suffix=".json", dir=OUT)
    os.close(fd)
    temp = Path(name)
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        for entry in data["entries"]:
            if entry["name"] == "gcp_joinurl_basic":
                entry["source_sha256"] = "0" * 64
                break
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        req = {"cmd": "blackbox_case_drift", "root": str(FW),
               "manifest": str(temp.relative_to(FW))}
        proc = subprocess.run(
            [sys.executable, "bridge.py"], cwd=FW, env=ENV,
            input=json.dumps(req), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        resp = json.loads(proc.stdout.strip().splitlines()[-1])
        items = (resp.get("data") or {}).get("entries") or []
        hit = next((i for i in items if i.get("name") == "gcp_joinurl_basic"), {})
        return {
            "scenario": "source drift",
            "bridge_ok": resp.get("ok", False),
            "status": hit.get("status"),
            "detected": hit.get("status") == "drifted",
        }
    finally:
        temp.unlink(missing_ok=True)


if __name__ == "__main__":
    result = {
        "total_cases": len(json.loads(MANIFEST.read_text(encoding="utf-8"))["entries"]),
        "checks": [snapshot_check(), negative_control(), drift_check()],
    }
    (OUT / "verification.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
