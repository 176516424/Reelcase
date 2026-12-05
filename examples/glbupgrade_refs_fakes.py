"""GLB upgrade 的 include_refs 版极简替身模块。

与 glbupgrade_fakes.py 的区别：领域类（UpgradeResult / UpgradeTimeoutError /
UpgradeExecutionError）不再由 fakes 提供——场景 target.include_refs=true 时，
框架从 upgrade_runner.py 同文件自动抽取引用闭包；subprocess 由顶层 import 注入。
fakes 只剩 run_upgrade 的三个对象入参（runner / config / logger）。

⚠️ 口径提醒：本回放是 glb-agent-version-upgrader（bash upgrade_agent.sh），
与 KB C5-S1 的 version-upgrader-service（Pub/Sub + Labels 状态机）是两条实现线。
"""
from __future__ import annotations

import logging
import subprocess
from types import SimpleNamespace

_LOG = logging.getLogger("glb.upgrade.refs")


class RecordingLogger:
    def info(self, message, *args, **kwargs):
        _LOG.info("UPGRADE_LOG info: %s", message)

    def error(self, message, *args, **kwargs):
        _LOG.error("UPGRADE_LOG error: %s", message)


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
                "kwargs": {"timeout": timeout},
            })
            _LOG.info("runner.run cmd=%s timeout=%s", list(command), timeout)
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(command, timeout, output="partial")
            if outcome == "nonzero":
                return subprocess.CompletedProcess(
                    command, 1, "", "ERROR: digest mismatch, upgrade aborted\n"
                )
            return subprocess.CompletedProcess(
                command, 0,
                "upgrade_agent.sh: version 0.0.6 -> 0.0.7 OK\n",
                "",
            )

    namespace = {
        "upgrade_runner": Runner(),
        "upgrade_config": SimpleNamespace(script_path=script_path, upgrade_timeout_sec=timeout),
        "upgrade_logger": RecordingLogger(),
    }
    return namespace, calls_list


def make_happy(args):
    return _build(args, "happy")


def make_nonzero(args):
    return _build(args, "nonzero")
