"""GLB agent version upgrader 的受控替身模块。

回放目标：04_GLB/glb-agent-version-upgrader/upgrade_runner.py::run_upgrade

关键边界：run_upgrade 依赖同文件顶层 class（UpgradeResult / UpgradeTimeoutError /
UpgradeExecutionError）。框架只注入字面量常量与 import，不注入 class 定义，
因此这些 class 需由 factory 以 namespace_dict 形式显式注入。
其余 runner / config / logger 是函数入参或全局引用，一并提供替身。

⚠️ 与 KB C5-S1 的区别：C5-S1 记录的是 glb-certificate-renewal-master_new/version-upgrader-service
（Pub/Sub + Labels 状态机），本回放是 glb-agent-version-upgrader（bash upgrade_agent.sh）。
两条不同实现线，不要混用口径。
"""
from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from types import SimpleNamespace

_LOG = logging.getLogger("glb.upgrade.replay")


@dataclass(frozen=True)
class UpgradeResult:
    return_code: int
    stdout: str
    stderr: str


class UpgradeTimeoutError(Exception):
    pass


class UpgradeExecutionError(Exception):
    pass


class RecordingLogger:
    """把 logger 调用转成结构化日志，供报告时间线采集。"""

    def info(self, message, *args, **kwargs):
        _LOG.info("UPGRADE_LOG info: %s", message)

    def error(self, message, *args, **kwargs):
        _LOG.error("UPGRADE_LOG error: %s", message)

    def warning(self, message, *args, **kwargs):
        _LOG.warning("UPGRADE_LOG warning: %s", message)


def _build(args, outcome):
    args = dict(args or {})
    calls_list = []

    script_path = args.get("script_path") or "/opt/glb-agent/upgrade_agent.sh"
    timeout = args.get("timeout") or 300

    class Runner:
        def run(self, command, env=None, timeout=None):
            calls_list.append({
                "name": "CommandRunner.run",
                "args": [list(command)],
                "kwargs": {
                    "env": {k: v for k, v in (env or {}).items() if "TOKEN" not in k.upper() and "KEY" not in k.upper()},
                    "timeout": timeout,
                },
            })
            _LOG.info("runner.run cmd=%s timeout=%s", list(command), timeout)
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(command, timeout, output="partial")
            if outcome == "oserror":
                raise OSError("No such file or directory: upgrade_agent.sh")
            if outcome == "nonzero":
                return subprocess.CompletedProcess(
                    command, 1, "", "ERROR: digest mismatch, upgrade aborted\n"
                )
            return subprocess.CompletedProcess(
                command, 0,
                "upgrade_agent.sh: pulling gs://fixture-bucket/agent/zerotouch-glb-agent@sha256:abc\n"
                "upgrade_agent.sh: version 0.0.6 -> 0.0.7 OK\n",
                "",
            )

    config = SimpleNamespace(script_path=script_path, upgrade_timeout_sec=timeout)
    runner = Runner()
    logger = RecordingLogger()
    namespace = {
        "UpgradeResult": UpgradeResult,
        "UpgradeTimeoutError": UpgradeTimeoutError,
        "UpgradeExecutionError": UpgradeExecutionError,
        "CommandRunner": Runner,
        "Config": SimpleNamespace,
        "subprocess": subprocess,
        # 供 inputs 里 {"$dep": "..."} 绑定到 run_upgrade 的对象入参
        "upgrade_runner": runner,
        "upgrade_config": config,
        "upgrade_logger": logger,
    }
    return namespace, calls_list


def make_happy(args):
    return _build(args, "happy")


def make_timeout(args):
    return _build(args, "timeout")


def make_oserror(args):
    return _build(args, "oserror")


def make_nonzero(args):
    return _build(args, "nonzero")
