"""依赖替身注册表与调用记录。

替身支持声明式 kind：return / raise / identity / record，以及受控 factory：
factory 只按 framework_config.json 的 allowlist 从显式路径加载替身模块并调用工厂函数，
场景 JSON 中没有任何代码字符串，框架不会 eval/exec 场景字段。
"""
from __future__ import annotations

from . import paths

import builtins
import importlib.util
import json
import sys
import threading
from datetime import datetime
from pathlib import Path

from . import scene_loader
_FACTORY_MODULE_SEQ = 0


def _json_safe(value):
    """把不可序列化的入参转成可写入报告的字符串。"""
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError, OverflowError):
        return repr(value)


def _now():
    return datetime.now().isoformat(timespec="milliseconds")


class DepCall:
    """一次替身调用的记录。"""

    def __init__(self, name, args, kwargs):
        self.name = name
        self.args = [_json_safe(a) for a in args]
        self.kwargs = {str(k): _json_safe(v) for k, v in kwargs.items()}
        self.ts = _now()

    def to_dict(self):
        return {
            "name": self.name,
            "args": self.args,
            "kwargs": self.kwargs,
            "ts": self.ts,
        }


def _call_factory_with_timeout(factory, spec, name, config):
    """factory 软超时：守护线程 + join，超时抛明确异常，不让单进程永久挂死。

    factory 来自 allowlist 模块但仍是可执行用户代码；target.timeout 不覆盖
    这一段，因此单独用 framework_config.json 的 factory_timeout（默认 5s）
    看门狗。守护线程无法强杀，超时后只放弃等待并记录明确异常。
    """
    timeout = config.get("factory_timeout", 5)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        timeout = 5
    box = {}

    def runner():
        try:
            box["value"] = factory(dict(spec.get("args") or {}))
        except BaseException as exc:
            box["error"] = exc

    thread = threading.Thread(
        target=runner, name=f"blackbox-factory-{name}", daemon=True
    )
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(
            f"deps.{name}.factory 调用超过 {timeout} 秒，已放弃等待（守护线程无法强杀）；"
            "可用 framework_config.json 的 factory_timeout 调整软超时。"
        )
    if "error" in box:
        raise box["error"]
    return box.get("value")


class DepRegistry:
    def __init__(self, specs=None, root=None, config=None):
        self.specs = dict(specs or {})
        self.root = Path(root).resolve() if root else paths.ROOT.resolve()
        if config is None:
            # 实时按本次运行根取配置（原 ROOT 快照在 set_root 后不跟随）。
            with paths.config_path_for(self.root).open("r", encoding="utf-8") as handle:
                config = json.load(handle)
        self.config = config
        self._calls = []
        self._factory_calls = []
        self._substitutes = {}
        self._build()

    @property
    def calls(self):
        """所有调用记录；首次访问时把 factory 运行时产生的记录并入。"""
        self._collect_factory_calls()
        return self._calls

    def _collect_factory_calls(self):
        pending = self._factory_calls
        self._factory_calls = []
        for entries in pending:
            for item in entries or []:
                if isinstance(item, DepCall):
                    self._calls.append(item)
                elif isinstance(item, dict):
                    self._calls.append(
                        DepCall(
                            item.get("name") or "factory",
                            item.get("args") or [],
                            item.get("kwargs") or {},
                        )
                    )

    def substitutes(self):
        """返回 {全局引用名: 替身对象}，供执行后端注入 namespace。"""
        return dict(self._substitutes)

    def _build(self):
        """注册替身；factory 在构建期只调用一次，记录其可变 calls_list 引用。"""
        for name, spec in self.specs.items():
            if not isinstance(spec, dict):
                continue  # schema 校验阶段已拒绝
            if spec.get("kind") == "factory":
                replacement, calls_list = self._make_factory(name, spec)
                # 工厂返回 dict 时视为 namespace 清单，展开注入多个全局引用名。
                if isinstance(replacement, dict):
                    self._substitutes.update(replacement)
                else:
                    self._substitutes[name] = replacement
                if calls_list is not None:
                    self._factory_calls.append(calls_list)
            else:
                self._substitutes[name] = self._make(name, spec)

    def _make_factory(self, name, spec):
        global _FACTORY_MODULE_SEQ
        module_path = spec.get("module")
        factory_name = spec.get("factory")
        if not isinstance(module_path, str) or not module_path.strip():
            raise ValueError(f"deps.{name}.factory 缺少 module 字符串")
        if not isinstance(factory_name, str) or not factory_name.strip():
            raise ValueError(f"deps.{name}.factory 缺少 factory 字符串")
        if not scene_loader.factory_allowed(module_path, root=self.root, config=self.config):
            raise ValueError(
                f"deps.{name}.module 不在 factory_allowlist 中: {module_path!r}"
            )

        path = Path(module_path)
        if not path.is_absolute():
            path = self.root / path
        _FACTORY_MODULE_SEQ += 1
        module_name = f"_blackbox_factory_{_FACTORY_MODULE_SEQ}"
        module_spec = importlib.util.spec_from_file_location(module_name, path)
        if module_spec is None or module_spec.loader is None:
            raise ImportError(f"无法加载 factory 模块: {path}")
        module = importlib.util.module_from_spec(module_spec)
        # 注册到 sys.modules 再 exec：dataclass / pickle / 部分装饰器依赖
        # cls.__module__ 能在 sys.modules 中查到，否则 @dataclass 会 AttributeError。
        sys.modules[module_name] = module
        try:
            module_spec.loader.exec_module(module)
            factory = getattr(module, factory_name, None)
            if not callable(factory):
                raise AttributeError(f"factory 模块 {path} 中没有可调用函数 {factory_name}")
            result = _call_factory_with_timeout(factory, spec, name, self.config)
            if isinstance(result, tuple) and len(result) == 2:
                return result[0], result[1]
            return result, None
        finally:
            # S-Run-7：成功路径也要无条件清理，避免同一进程多次构造 registry
            # 时 _blackbox_factory_N 持续累积、闭包与资源无法回收。
            sys.modules.pop(module_name, None)

    def _make(self, name, spec):
        kind = spec.get("kind", "return")

        def substitute(*args, **kwargs):
            self.calls.append(DepCall(name, args, kwargs))
            if kind == "raise":
                exc_name = spec.get("exc") or "RuntimeError"
                cls = getattr(builtins, exc_name, None)
                if not isinstance(cls, type) or not issubclass(cls, BaseException):
                    cls = type(str(exc_name), (Exception,), {})
                detail = spec.get("value")
                raise cls(str(detail) if detail is not None else str(exc_name))
            if kind == "return":
                return spec.get("value")
            # identity / record：返回首个入参，优先位置参数，其次首个关键字参数。
            if args:
                return args[0]
            for value in kwargs.values():
                return value
            return None

        substitute.__name__ = f"dep_{name}"
        substitute.__doc__ = f"blackbox declarative dependency substitute ({kind})"
        return substitute

    def get_calls(self, name=None):
        calls = self.calls
        if name is None:
            return list(calls)
        return [call for call in calls if call.name == name]

    def to_dict(self):
        return [call.to_dict() for call in self.calls]
