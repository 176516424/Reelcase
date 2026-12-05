"""glb-certificate-renewal-master_new 的受控替身模块（编译正则注入）。

回放目标（本仓库 EXTERNAL_PROJECTS.md 的接入线）：
- 04_GLB/glb-certificate-renewal-master_new/agent/main.py::_redact_secret_paths
- 04_GLB/glb-certificate-renewal-master_new/version-upgrader-service/src/upgrader.py::normalize_vpc_connector

边界说明：ast_function 后端只注入顶层字面量常量与 import，不注入
re.compile(...) 这类表达式常量。目标函数引用的模块级编译正则由本模块的
factory 以 namespace dict 形式展开注入（deps.py：dict 按 key 展开进全局名）。

⚠️ 正则模式必须与源文件逐字一致，登记引用的 SHA256 变化时需人工复核本文件。
"""
from __future__ import annotations

import re


def make_re_globals(args):
    """返回 namespace dict：目标文件顶层编译正则的逐字副本。"""
    return {
        # agent/main.py:54
        "_GS_URI_RE": re.compile(r"gs://[^\s]+"),
        # version-upgrader-service/src/upgrader.py:44-46
        "RE_CONNECTOR_FULL": re.compile(
            r"^projects/[A-Za-z0-9._-]+/locations/[A-Za-z0-9.-]+/connectors/[A-Za-z0-9._-]+$"
        ),
    }
