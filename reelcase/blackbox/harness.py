"""主编排：加载场景 -> 建替身环境 -> 执行 -> 采日志 -> 断言 -> 出报告。

导入本模块不会执行任何场景；所有实际动作发生在 run_scenario() 被调用时。
"""
from __future__ import annotations

from . import paths

import hashlib
import json
from datetime import datetime
from pathlib import Path

from . import assertions
from . import deps
from . import executors
from . import log_capture
from . import net_guard
from . import report_builder
from . import scene_loader

def load_config(path=None):
    config_path = Path(path) if path else paths.config_path()
    with config_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_name(name):
    return "".join(char if char.isalnum() or char in "-_" else "_" for char in name)


def _declared_network_block(scenario_path):
    """场景文件是否显式声明 network.mode=block（区分「显式声明」与 schema 缺省）。

    subprocess 后端只有在场景显式禁止出网时才默认 FAIL；未声明 network 的既有
    自包含场景保持向后兼容（报告仍标明子进程隔离不适用，但不判失败）。
    """
    try:
        raw = json.loads(Path(scenario_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    network = raw.get("network") if isinstance(raw, dict) else None
    return isinstance(network, dict) and network.get("mode") == "block"


def run_scenario(scenario_path, config=None, root=None, ref_check=None,
                 write_report=True, snapshot_write_enabled=True,
                 debug_mode=False, stop_on_call=False, ast_override_node=None):
    """执行单个场景，返回含 passed / run_dir / checks / report 的结果字典。

    ref_check 可选：工作台引用指纹校对结果，原样写入 report.ref_check 供报告追溯。
    write_report=False 为内存模式：不建 runs 目录、不落任何产物（diff 对比回放用，
    以免污染 old/new 两个代码版本根目录）。
    """
    root = Path(root) if root else paths.ROOT
    # 配置必须按本次运行根解析，再透传给 load_scenario 做 factory allowlist 校验，
    # 否则工作区自定义 framework_config.json 永远被扩展根的快照覆盖。
    config = config or load_config(paths.config_path_for(root))
    scenario = scene_loader.load_scenario(scenario_path, config=config, root=root)

    redactor = log_capture.Redactor(
        config.get("redact_patterns", []),
        config.get("redaction_placeholder", "<REDACTED>"),
    )
    target_path = executors.resolve_path(scenario["target"]["path"], root)
    sha_before = _sha256(target_path) if target_path.is_file() else None
    # v0.8.0：显式传当前运行根——deps 模块级 ROOT 是 import 时快照，set_root
    # 之后不会自动跟随；factory 替身模块的相对路径（blackbox_stubs/…）必须
    # 相对本次运行根解析，否则相对到扩展根导致 FileNotFoundError。
    registry = deps.DepRegistry(scenario.get("deps") or {}, root=root)

    warnings = []
    if scenario["target"]["kind"] == "import_call":
        warnings.append(
            "import 副作用：import_call 后端经 importlib 加载目标模块，可能触发模块顶层代码副作用。"
        )

    network_cfg = scenario.get("network") or {"mode": "block", "allow_hosts": []}
    network_mode = network_cfg.get("mode", "block")
    allow_hosts = list(network_cfg.get("allow_hosts") or [])
    if debug_mode:
        for loopback in ("127.0.0.1", "::1", "localhost"):
            if loopback not in allow_hosts:
                allow_hosts.append(loopback)
        warnings.append(
            "调试模式：已禁用目标超时并放行本地回环（127.0.0.1/::1/localhost）供调试器通信，外部外连仍受 net_guard 阻断。"
        )
    if network_mode != "block":
        warnings.append(
            "network.mode=allow：本场景回放期间未启用网络阻断，目标代码可能真实外连。"
        )

    # W2：隔离边界写入稳定字段。进程内后端只有 socket.connect 级虚拟化；子进程
    # 不受本进程 net_guard / pyfakefs 约束，脚本里的 bash / gcloud 可真实出网。
    backend = scenario["target"]["kind"]
    is_subprocess = backend == "subprocess"
    in_process_guard = network_mode == "block" and not is_subprocess
    declared_block = _declared_network_block(scenario_path)
    isolation_failed = is_subprocess and declared_block
    isolation = {
        "backend": backend,
        "is_subprocess": is_subprocess,
        "in_process_net_guard": in_process_guard,
        "network_isolated": in_process_guard,
        "env_isolated": not is_subprocess,
        "subprocess_not_isolated": is_subprocess,
        "note": (
            "子进程后端：本进程 net_guard / pyfakefs 无法约束子进程，脚本内的 bash/gcloud 可真实出网。"
            if is_subprocess
            else "进程内后端：net_guard 仅 patch 本进程 socket.connect；"
                 "pyfakefs 类虚拟只覆盖 Python 层 open/os，不是全量 I/O 虚拟化。"
        ),
    }
    if is_subprocess:
        warnings.append(isolation["note"])
    if isolation_failed:
        warnings.append(
            "subprocess 后端显式声明 network.mode=block：父进程无法隔离子进程外连，"
            "按默认 FAIL 策略判失败，避免把未隔离当成隔离成功。"
        )

    http_cfg = scenario.get("http")
    http_summary = None
    if http_cfg:
        http_summary = {
            "mode": http_cfg["mode"],
            "cassette": http_cfg["cassette"],
            "redact": bool(http_cfg.get("redact", True)),
            "redact_hits": 0,
        }
        if http_cfg["mode"] == "record" and not allow_hosts:
            warnings.append(
                "http.mode=record 需要真实网络，但 network.allow_hosts 为空；"
                "net-guard 会阻断录制期间的连接，请把目标主机加入 allow_hosts。"
            )

    with log_capture.LogCapture(redactor) as capture:
        http_context = None
        if http_cfg:
            from . import vcr_backend
            http_context = vcr_backend.cassette_context(
                http_cfg["cassette"], mode=http_cfg["mode"], root=root
            )
        try:
            if http_context is not None:
                with http_context:
                    if network_mode == "block":
                        with net_guard.blocked_socket(allow_hosts) as attempts:
                            result = executors.run(scenario, registry, config, root, debug_mode=debug_mode, stop_on_call=stop_on_call, ast_override_node=ast_override_node)
                    else:
                        attempts = []
                        result = executors.run(scenario, registry, config, root, debug_mode=debug_mode, stop_on_call=stop_on_call, ast_override_node=ast_override_node)
            else:
                if network_mode == "block":
                    with net_guard.blocked_socket(allow_hosts) as attempts:
                        result = executors.run(scenario, registry, config, root, debug_mode=debug_mode, stop_on_call=stop_on_call, ast_override_node=ast_override_node)
                else:
                    attempts = []
                    result = executors.run(scenario, registry, config, root, debug_mode=debug_mode, stop_on_call=stop_on_call, ast_override_node=ast_override_node)
            if http_cfg and http_cfg["mode"] == "record" and http_cfg.get("redact", True):
                from . import vcr_backend
                http_summary["redact_hits"] = vcr_backend.redact_cassette(
                    http_cfg["cassette"], redactor, root=root
                )
            for attempt in attempts:
                capture.add_external(
                    "log",
                    f"net-guard blocked: {attempt['host']}:{attempt['port']}",
                    level="WARNING",
                    logger="net-guard",
                )
        except BaseException as exc:  # 框架级错误也要落报告，SystemExit 不得穿透进程
            result = executors.base_result()
            result["exception"] = executors.exc_info(exc)
            result["exception"]["framework_error"] = True
            warnings.append(f"框架执行失败: {type(exc).__name__}: {exc}")

    # 执行后端产生的 warning（timeout 边界、进程组终止、大输出截断等）必须
    # 出现在报告里，不能只留在内部 result 中。
    for warning in result.get("warnings") or []:
        if warning not in warnings:
            warnings.append(warning)

    # S-Run-1/2：超时后如实降级隔离状态。守护线程无法强杀，net_guard/env/stub
    # 上下文随调用返回而退出，后台线程可能已脱离隔离继续执行；报告不得报绿。
    isolation_degraded = bool(result.get("timed_out"))
    if isolation_degraded:
        isolation["network_isolated"] = False
        isolation["env_isolated"] = False
        isolation["degraded"] = True
        isolation["note"] += (
            "；超时后隔离上下文已解除，后台线程的真实外连/写盘不受隔离承诺保护"
        )
        warnings.append(
            "超时后隔离已解除：后台线程可能在无 net_guard/env/stub 保护下继续运行。"
        )
        if backend in ("ast_function", "import_call"):
            # stdout 仍可能被守护线程写入 capture 流；core 提供 detach_forever()
            # 供 bridge 路在超时后调用，避免后台 print 污染 JSON 响应协议。
            result["stdout_detached"] = True
            warnings.append(
                "超时后 stdout 可能仍被后台线程写入；建议 bridge 路调用 "
                "LogCapture.detach_forever() 或改用独立响应通道。"
            )

    sub_stdout = result.get("stdout") or ""
    sub_stderr = result.get("stderr") or ""
    for line in sub_stdout.splitlines():
        if line.strip():
            capture.add_external("stdout", line)
    for line in sub_stderr.splitlines():
        if line.strip():
            capture.add_external("stderr", line)

    logs = capture.records
    stdout_all = capture.stdout + sub_stdout
    stderr_all = capture.stderr + sub_stderr

    sha_after = _sha256(target_path) if target_path.is_file() else None
    if sha_before != sha_after:
        warnings.append("目标源码 SHA256 前后不一致：框架未写入目标文件，请检查外部修改。")

    checks = assertions.evaluate(
        scenario.get("expect") or {},
        {
            "exception": result.get("exception"),
            "return_value": result.get("return_value"),
            "stdout": stdout_all,
            "logs": logs,
            "deps_calls": registry.calls,
            "snapshot": {
                "dir": root / config.get("snapshots_dir", "snapshots"),
                "case": _safe_name(scenario["name"]),
                "scrubbers": assertions.resolve_scrubbers(scenario.get("scrubbers") or [])[0],
                "refresh": bool(
                    isinstance((scenario.get("expect") or {}).get("snapshot"), dict)
                    and (scenario.get("expect") or {}).get("snapshot", {}).get("refresh")
                ),
                "write_enabled": bool(snapshot_write_enabled),
            },
        },
    )
    checks.append(
        {
            "name": "isolation",
            "passed": not isolation_failed and not isolation_degraded,
            "detail": (
                "子进程显式声明禁止出网但父进程无法隔离，默认 FAIL"
                if isolation_failed
                else (
                    "超时后隔离上下文已解除，按 FAIL 处理（不再报隔离成功）"
                    if isolation_degraded
                    else isolation["note"]
                )
            ),
        }
    )
    framework_error = bool((result.get("exception") or {}).get("framework_error"))
    passed = (
        all(check["passed"] for check in checks)
        and not framework_error
        and not isolation_failed
        and not isolation_degraded
    )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    if write_report:
        run_dir = (
            root / config.get("runs_dir", "runs")
            / f"{timestamp}_{_safe_name(scenario['name'])}"
        )
        run_dir.mkdir(parents=True, exist_ok=False)
    else:
        run_dir = None

    report = {
        "schema_version": "v1",
        "scenario": scenario,
        "scenario_file": str(scenario_path),
        "generated_at": timestamp,
        "target_sha256": {
            "before": sha_before,
            "after": sha_after,
            "match": sha_before == sha_after,
        },
        "input_snapshot": {
            "inputs": scenario.get("inputs") or {},
            "input_order": scenario.get("input_order") or [],
        },
        "network": {
            "mode": network_mode,
            "allow_hosts": allow_hosts,
            "blocked_attempts": len(attempts),
        },
        "isolation": isolation,
        "http": http_summary,
        "deps_calls": registry.to_dict(),
        "logs": logs,
        "stdout": stdout_all,
        "stderr": stderr_all,
        "return_value": result.get("return_value"),
        "exception": result.get("exception"),
        "return_code": result.get("return_code"),
        "timed_out": bool(result.get("timed_out", False)),
        "stdout_detached": bool(result.get("stdout_detached", False)),
        "checks": checks,
        "passed": passed,
        "warnings": warnings,
        "run_dir": str(run_dir) if run_dir is not None else None,
    }
    if ref_check is not None:
        report["ref_check"] = ref_check
    if write_report:
        artifacts = report_builder.write_artifacts(run_dir, report, redactor)
    else:
        # 内存模式仍保留注入清单供消费方读取，只是不建目录、不写盘。
        report["injection_manifest"] = executors.get_last_injection()
        artifacts = []
    return {
        "passed": passed,
        "run_dir": str(run_dir) if run_dir is not None else None,
        "checks": checks,
        "artifacts": artifacts,
        "report": report,
    }
