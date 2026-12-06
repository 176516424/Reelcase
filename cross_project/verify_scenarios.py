"""跨项目矩阵的判别力验证：快照基线 / 阴性对照 / 源码漂移。

用法：python cross_project/verify_scenarios.py
输出：cross_project/verification.json（可复现证据）

每个新增 case 都配两类反证：
  * 故意改坏 expect（或抽掉 factory 依赖）-> 必须 FAIL，杜绝假绿；
  * 故意写假 sha256 -> 必须 drifted，杜绝拿旧代码冒充。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parent
FW = OUT.parent
MANIFEST = OUT / "workbench.json"
ENV = dict(os.environ, PYTHONPATH=str(FW), PYTHONDONTWRITEBYTECODE="1")

sys.path.insert(0, str(FW))
from reelcase.blackbox import workbench  # noqa: E402

NEW_CASES = [
    "gcp_is_jks_classmethod",                 # 类方法 / ClassDef 体抽取
    "gcp_is_jks_classmethod_plain",           # 类方法阴性变体
    "gcp_mask_sensitive",                     # deps.factory 多全局注入（dep_name）
    "gcp_mask_sensitive_unicode",             # extends 深合并 + 中文 UTF-8
    "aws_get_nested_value_none",              # None 返回值 + type NoneType
    "fw_exception_matches_custom_subclass",   # 自定义异常子类继承判定
    "fw_exception_matches_wrong_base",        # 非父类拒绝
    "gcp_joinurl_unicode",                    # 中文字符串断言
]


def load():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def temp_manifest(data, prefix):
    """在 cross_project/ 下建临时清单，调用方负责 finally 删除。"""
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=".json", dir=OUT)
    os.close(fd)
    temp = Path(name)
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return temp


def workbench_run(manifest: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "reelcase.blackbox.workbench", "run", str(manifest)],
        cwd=FW, env=ENV, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def bridge_drift(manifest: Path) -> dict:
    req = {"cmd": "blackbox_case_drift", "root": str(FW),
           "manifest": str(manifest.relative_to(FW))}
    proc = subprocess.run(
        [sys.executable, "bridge.py"], cwd=FW, env=ENV,
        input=json.dumps(req), capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def summary_line(stdout: str) -> str:
    return next((line for line in stdout.splitlines() if line.startswith("汇总")), "")


def marked_fail(stdout: str, name: str) -> bool:
    """FAIL 行可能是 `[FAIL] name  run_dir=...` 或 `[FAIL] name: Error`，两种都要认。"""
    return re.search(rf"^\[FAIL\] {re.escape(name)}(?:[ :]|$)", stdout, re.M) is not None


def snapshot_check() -> dict:
    """首次运行建基线、第二次与基线比对：两次都必须 PASS。"""
    total = len(load()["entries"])
    expect_summary = f"汇总: {total}/{total} 通过"
    first = workbench_run(MANIFEST)
    second = workbench_run(MANIFEST)
    baseline = FW / "snapshots" / "aws_parse_arn_snapshot.snapshot.json"
    first_ok = "[PASS] aws_parse_arn_snapshot" in first.stdout and expect_summary in first.stdout
    second_ok = "[PASS] aws_parse_arn_snapshot" in second.stdout and expect_summary in second.stdout
    return {
        "scenario": "snapshot baseline",
        "total": total,
        "first_run_pass": first_ok,
        "second_run_pass": second_ok,
        "baseline_created": baseline.is_file(),
        "baseline": str(baseline),
        "verified": first_ok and second_ok and baseline.is_file(),
    }


def negative_control() -> dict:
    """把一条老 case 的期望故意改错：框架必须报 FAIL，证明断言不是假绿。"""
    data = load()
    for entry in data["entries"]:
        if entry["name"] == "gcp_joinurl_basic":
            entry["expect"]["return"]["equals"] = "__INTENTIONALLY_WRONG__"
            break
    temp = temp_manifest(data, "negative_")
    try:
        proc = workbench_run(temp)
        exit_nonzero = proc.returncode != 0
        fail_hit = marked_fail(proc.stdout, "gcp_joinurl_basic")
        return {
            "scenario": "negative control (baseline case)",
            "case": "gcp_joinurl_basic",
            "exit_nonzero": exit_nonzero,
            "case_marked_fail": fail_hit,
            "summary": summary_line(proc.stdout),
            "verified": exit_nonzero and fail_hit,
        }
    finally:
        temp.unlink(missing_ok=True)


def drift_check() -> dict:
    """把一条老 Case 的源码基线改成假指纹：drift 检测必须报 drifted。"""
    data = load()
    for entry in data["entries"]:
        if entry["name"] == "gcp_joinurl_basic":
            entry["source_sha256"] = "0" * 64
            break
    temp = temp_manifest(data, "drift_")
    try:
        resp = bridge_drift(temp)
        items = (resp.get("data") or {}).get("entries") or []
        hit = next((i for i in items if i.get("name") == "gcp_joinurl_basic"), {})
        detected = hit.get("status") == "drifted"
        return {
            "scenario": "source drift (baseline case)",
            "case": "gcp_joinurl_basic",
            "bridge_ok": resp.get("ok", False),
            "status": hit.get("status"),
            "detected": detected,
            "verified": resp.get("ok", False) and detected,
        }
    finally:
        temp.unlink(missing_ok=True)


def new_case_negative_controls() -> dict:
    """逐个把新增 case 的 expect 改坏：每个都必须被标记 FAIL。"""
    cases = []
    for name in NEW_CASES:
        data = load()
        entry = next(e for e in data["entries"] if e["name"] == name)
        ret = entry["expect"]["return"]
        key = next((k for k in ("equals", "contains", "type") if k in ret), None)
        ret[key] = "__INTENTIONALLY_WRONG__" if key != "type" else "__WrongType__"
        temp = temp_manifest(data, "negative_new_")
        try:
            proc = workbench_run(temp)
            cases.append({
                "case": name,
                "broken_field": f"expect.return.{key}",
                "exit_nonzero": proc.returncode != 0,
                "case_marked_fail": marked_fail(proc.stdout, name),
                "summary": summary_line(proc.stdout),
            })
        finally:
            temp.unlink(missing_ok=True)
    all_fail = all(c["exit_nonzero"] and c["case_marked_fail"] for c in cases)
    return {
        "scenario": "new-case negative controls",
        "cases": cases,
        "all_fail": all_fail,
        "verified": all_fail,
    }


def new_case_drift_checks() -> dict:
    """逐个把新增 case 的源码基线改成假指纹：每个都必须 drifted。

    extends 变体原始条目没有 path，先按 workbench.resolve_extends 展开拿到父条目
    的 path，再写入假 sha256，保证 bridge 的逐条对比能看到它们。
    """
    resolved = workbench.resolve_extends(load()["entries"])
    by_name = {e["name"]: e for e in resolved}
    cases = []
    for name in NEW_CASES:
        data = load()
        entry = next(e for e in data["entries"] if e["name"] == name)
        entry["path"] = by_name[name]["path"]  # extends 变体继承父条目路径
        entry["source_sha256"] = "0" * 64
        temp = temp_manifest(data, "drift_new_")
        try:
            resp = bridge_drift(temp)
            items = (resp.get("data") or {}).get("entries") or []
            hit = next((i for i in items if i.get("name") == name), {})
            cases.append({
                "case": name,
                "bridge_ok": resp.get("ok", False),
                "status": hit.get("status"),
                "detected": hit.get("status") == "drifted",
            })
        finally:
            temp.unlink(missing_ok=True)
    all_drifted = all(c["bridge_ok"] and c["detected"] for c in cases)
    return {
        "scenario": "new-case source drift",
        "cases": cases,
        "all_drifted": all_drifted,
        "verified": all_drifted,
    }


def extends_deep_merge_check() -> dict:
    """验证 extends 深合并真实生效，并抽掉子条目 deps 证明不是假继承。"""
    resolved = workbench.resolve_extends(load()["entries"])
    parent = next(e for e in resolved if e["name"] == "gcp_mask_sensitive")
    child = next(e for e in resolved if e["name"] == "gcp_mask_sensitive_unicode")
    dep = child["deps"]["MASK_PATTERNS"]
    merged_ok = (
        child["path"] == parent["path"]
        and child["symbol"] == parent["symbol"]
        and dep["kind"] == "factory"
        and dep["module"] == parent["deps"]["MASK_PATTERNS"]["module"]
        and dep["args"] == {"dep_name": "MASK_PATTERNS_ZH", "variant": "zh"}
        and child["inputs"]["text"].startswith("证书续期")
    )

    data = load()
    entry = next(e for e in data["entries"] if e["name"] == "gcp_mask_sensitive_unicode")
    entry["deps"] = {}  # 清空继承来的 factory：目标函数应因缺全局正则而失败
    temp = temp_manifest(data, "no_deep_merge_")
    try:
        proc = workbench_run(temp)
        fail = marked_fail(proc.stdout, "gcp_mask_sensitive_unicode")
    finally:
        temp.unlink(missing_ok=True)
    detected = merged_ok and fail
    return {
        "scenario": "extends deep merge",
        "merged": merged_ok,
        "deps_removed_fails": fail,
        "detected": detected,
        "verified": detected,
    }


def factory_dep_name_check() -> dict:
    """factory 回调必须收到 args.dep_name；删掉它应导致目标 case FAIL。"""
    data = load()
    entry = next(e for e in data["entries"] if e["name"] == "gcp_mask_sensitive")
    entry["deps"]["MASK_PATTERNS"]["args"].pop("dep_name", None)
    temp = temp_manifest(data, "no_dep_name_")
    try:
        proc = workbench_run(temp)
        fail = marked_fail(proc.stdout, "gcp_mask_sensitive")
    finally:
        temp.unlink(missing_ok=True)
    return {
        "scenario": "factory dep_name callback",
        "dep_name_removed_fails": fail,
        "detected": fail,
        "verified": fail,
    }


# 检测类校验（阴性对照/漂移检测）失败 = 框架未检出预期失败 → tool；
# 其余（快照/基线不一致）失败 → case_diff。
_DETECTION_SCENARIOS = {
    "negative control (baseline case)",
    "source drift (baseline case)",
    "new-case negative controls",
    "new-case source drift",
    "extends deep merge",
    "factory dep_name callback",
}


def synthesized_check_case(c: dict) -> dict:
    """为失败 check 合成真实 [FAIL] 行，让归类规则可命中并保留 category/evidence。"""
    scenario = c.get("scenario", "?")
    payload = json.dumps(c, ensure_ascii=False)
    if scenario in _DETECTION_SCENARIOS:
        # 阴性对照未触发：框架 bug 的强证据，tool 优先于 case_diff。
        stdout = f"[FAIL] {scenario}: 阴性对照未触发 {payload}"
    else:
        # 快照/基线类：snapshot_match=false 等，走 case_diff 默认规则。
        stdout = f"[FAIL] {scenario}: {payload}"
    return {"name": scenario, "stdout": stdout, "returncode": 1}


if __name__ == "__main__":
    checks = [
        snapshot_check(),
        negative_control(),
        drift_check(),
        new_case_negative_controls(),
        new_case_drift_checks(),
        extends_deep_merge_check(),
        factory_dep_name_check(),
    ]
    result = {
        "total_cases": len(load()["entries"]),
        "new_cases": NEW_CASES,
        "checks": checks,
        "all_verified": all(c["verified"] for c in checks),
    }
    # v0.19.0：附加 CI 失败归因摘要（若 check 有失败）。不影响既有 checks 结构。
    try:
        import classify as _classify
        failed_checks = [c for c in checks if not c.get("verified", False)]
        if failed_checks:
            result["ci_summary"] = _classify.build_summary(
                [synthesized_check_case(c) for c in failed_checks],
                total=len(checks),
            )
    except Exception as exc:  # 归因失败不应破坏原有验证产物
        result["ci_summary_error"] = f"{type(exc).__name__}: {exc}"
    (OUT / "verification.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
