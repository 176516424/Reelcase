"""迁移后自检（替代原 09 框架的 verify_framework.py 平铺布局自检）。

覆盖迁移必须保持的行为：场景 schema、三种后端、替身调用记录、网络守卫、
脱敏、报告稳定字段、工作台 refs-status 只读契约。
零第三方依赖；输出 ``VERIFY PASSED (n/n)`` 且退出码 0 表示通过。
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path

from . import paths

ROOT = paths.ROOT
PKG = Path(__file__).resolve().parent


def _run(name: str):
    from . import harness

    return harness.run_scenario(ROOT / "examples" / f"{name}.json")


def check_compile():
    files = sorted(PKG.glob("*.py"))
    for path in files:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    return f"{len(files)} 个模块编译通过"


def check_schema():
    from . import scene_loader

    scene = scene_loader.load_scenario(ROOT / "examples" / "ex_ast_function.json")
    assert scene["target"]["kind"] == "ast_function"
    try:
        scene_loader.validate({"schema_version": "v1", "name": "bad", "target": {}, "unknown": 1})
    except scene_loader.SchemaError:
        return "合法场景通过，未知字段被拒绝"
    raise AssertionError("未知字段未被拒绝")


def check_ast_backend():
    result = _run("ex_ast_function")
    assert result["passed"], result["report"]["checks"]
    report = result["report"]
    assert report["target_sha256"]["match"] is True
    assert any(call["name"] == "fetch_remote" for call in report["deps_calls"])
    return "ast_function 通过，SHA256 一致，替身调用有记录"


def check_import_backend():
    result = _run("ex_import_call")
    assert result["passed"], result["report"]["checks"]
    assert result["report"]["isolation"]["in_process_net_guard"] is True
    return "import_call 通过，进程内守卫字段正确"


def check_subprocess_backend():
    result = _run("ex_subprocess")
    assert result["passed"], result["report"]["checks"]
    assert result["report"]["isolation"]["is_subprocess"] is True
    assert result["report"]["isolation"]["network_isolated"] is False
    return "subprocess 通过，子进程不受父进程隔离（如实标注）"


def check_exceptions():
    result = _run("ex_raises")
    assert result["passed"], result["report"]["checks"]
    assert result["report"]["exception"]["type"] == "ValueError"
    return "异常分支断言通过"


def check_net_guard():
    result = _run("ex_net_blocked")
    assert result["passed"], result["report"]["checks"]
    assert result["report"]["network"]["blocked_attempts"] >= 1
    return "网络守卫拦截并计入报告"


def check_report_contract():
    result = _run("ex_ast_function")
    report = result["report"]
    for key in ("schema_version", "scenario", "target_sha256", "input_snapshot",
                "network", "isolation", "checks", "passed", "return_value",
                "exception", "timed_out"):
        assert key in report, f"缺少稳定字段 {key}"
    html = (Path(result["run_dir"]) / "report.html").read_text(encoding="utf-8")
    assert "执行结果" in html
    return "report.json 稳定字段齐全且 HTML 含执行结果区块"


def check_redaction():
    from . import log_capture

    rules = json.loads((ROOT / "framework_config.json").read_text(encoding="utf-8"))
    redactor = log_capture.Redactor(rules["redact_patterns"], rules["redaction_placeholder"])
    assert redactor.redact("key at gs://bucket/key.pem") == "key at <REDACTED>bucket/key<REDACTED>"
    return "脱敏规则生效"


def check_workbench_status():
    from . import workbench

    buf = io.StringIO()
    with redirect_stdout(buf):
        code = workbench.cmd_refs_status()
    assert code == 0
    payload = json.loads(buf.getvalue().splitlines()[0])
    assert payload["schema_version"] == "refs-status-v1"
    assert payload["manifest_ok"] is True
    expected_local_entries = ["smoke_ast", "direct_symbol"]
    actual_entries = [entry["name"] for entry in payload["entries"]]
    assert actual_entries == expected_local_entries, actual_entries
    assert all(entry["runnable"] for entry in payload["entries"])
    assert payload["refs"] == []
    return "refs-status 只读契约通过（默认工作台的两个本地入口均可运行且无外部引用）"


def check_quickrun():
    from . import quickrun

    result = quickrun.run(
        "examples/sample_target.py", "load_secret",
        inputs={"key": "fixture-token"},
        deps={"fetch_remote": {"kind": "record"}},
        expect={"return": {"equals": "fixture-token"}},
    )
    assert result["passed"], result["report"]["checks"]
    return "quickrun 零第三方便捷入口通过"


CHECKS = [
    check_compile, check_schema, check_ast_backend, check_import_backend,
    check_subprocess_backend, check_exceptions, check_net_guard,
    check_report_contract, check_redaction, check_workbench_status, check_quickrun,
]


def main() -> int:
    paths.set_root(None)
    passed = 0
    for check in CHECKS:
        try:
            detail = check()
            print(f"[PASS] {check.__name__}: {detail}")
            passed += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] {check.__name__}: {type(exc).__name__}: {exc}")
    total = len(CHECKS)
    print(f"汇总: {passed}/{total} 通过")
    if passed == total:
        print(f"VERIFY PASSED ({passed}/{total})")
        return 0
    print(f"VERIFY FAILED ({passed}/{total})")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
