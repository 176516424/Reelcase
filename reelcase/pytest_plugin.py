"""pytest 集成插件（v0.5.0）：把清单 Case 暴露为 pytest 收集项。

启用方式（项目 conftest.py）::

    pytest_plugins = ["reelcase.pytest_plugin"]

或命令行临时启用::

    pytest -p reelcase.pytest_plugin --reelcase-manifest=workbench.json

每个清单入口生成一个 pytest item（``reelcase::<name>``），失败时报告
逐条断言明细。指纹失配显式放行（跨代码版本使用时 SHA 必然漂移），
清单入口按 manifest 所在目录为项目根解析。
"""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest


class ReelcaseFailure(Exception):
    """单条 Case 回放未通过。"""


def pytest_addoption(parser):
    group = parser.getgroup("reelcase")
    group.addoption(
        "--reelcase-manifest",
        action="store",
        default=None,
        metavar="PATH",
        help="把该 workbench 清单的每条 Case 暴露为 pytest 测试项",
    )


def _bind_root(manifest_path):
    """加载清单并返回 (workbench 模块, 清单数据, 根快照)。

    收集期不再修改 paths / workbench 的全局根：同一 pytest 会话收集多个清单时，
    每个 Item 必须各自持有不可变快照，否则全部 Case 会用到最后绑定的根/refs。
    """
    from .blackbox import workbench

    root = manifest_path.parent.resolve()
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    return workbench, workbench.validate_manifest(raw), root


class WorkbenchFile(pytest.File):
    """一个被 --reelcase-manifest 选中的清单文件 = 一组 reelcase 测试项。"""

    def collect(self):
        manifest_path = Path(self.path)
        try:
            workbench, manifest, root = _bind_root(manifest_path)
        except Exception as exc:  # noqa: BLE001 - 收集期错误直接报给 pytest
            raise pytest.Collector.CollectError(
                f"Reelcase 清单加载失败 {manifest_path}: {exc}"
            ) from exc
        refs = manifest.get("refs") or []
        if isinstance(refs, str):
            refs_target = root / refs
            refs = json.loads(refs_target.read_text(encoding="utf-8")).get("refs") or []
        options = copy.deepcopy(manifest.get("options") or {})
        refs_snapshot = tuple(copy.deepcopy(refs))
        for index, entry in enumerate(manifest["entries"], start=1):
            name = entry.get("name") or entry.get("scenario") or f"entry_{index}"
            yield WorkbenchItem.from_parent(
                self,
                name=f"reelcase::{name}",
                workbench=workbench,
                entry=copy.deepcopy(entry),
                index=index,
                options=options,
                refs=refs_snapshot,
                root=root,
            )


class WorkbenchItem(pytest.Item):
    """单条清单 Case 的 pytest 测试项。"""

    def __init__(self, *, workbench, entry, index, options, refs, root, **kwargs):
        super().__init__(**kwargs)
        self._workbench = workbench
        self._entry = entry
        self._index = index
        self._options = options
        self._refs = refs
        # 收集期快照：root/refs 不再从全局 workbench.ROOT 读取，
        # 多清单同会话时每个 Item 固化自己清单的根。
        self._root = root

    def runtest(self):
        from .blackbox import harness

        tmp_dir = None
        try:
            scene_path, ref_check, tmp_dir = self._workbench._scene_for_entry(
                self._entry, self._index, self._options, self._refs, True,
                root=self._root,
            )
            result = harness.run_scenario(
                str(scene_path), root=self._root, ref_check=ref_check
            )
            if not result["passed"]:
                lines = []
                for check in result["checks"]:
                    flag = "PASS" if check["passed"] else "FAIL"
                    lines.append(f"[{flag}] {check['name']}: {check['detail']}")
                raise ReelcaseFailure(
                    f"{self.name} 回放未通过:\n" + "\n".join(lines)
                )
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def repr_failure(self, excinfo, style=None):
        if isinstance(excinfo.value, ReelcaseFailure):
            return str(excinfo.value)
        return super().repr_failure(excinfo, style)

    def reportinfo(self):
        return self.path, 0, f"reelcase: {self.name}"


def pytest_collect_file(file_path, parent):
    """仅当 --reelcase-manifest 指向该文件时收集。"""
    target = parent.config.option.reelcase_manifest
    if not target:
        return None
    if Path(target).resolve() == Path(file_path).resolve():
        return WorkbenchFile.from_parent(parent, path=file_path)
    return None
