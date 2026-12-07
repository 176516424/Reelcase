"""主流 Python 业务框架零依赖语义桩与入参适配器（v0.26.0）。

覆盖 FastAPI / Pydantic / SQLAlchemy / Django / Redis 常见模式：
- 运行环境已装真实库（如 pydantic）时优先用真实模型实例化校验；
- 缺失第三方依赖或处于离线沙箱时自动回退标准库替身，保证零第三方依赖与开箱首跑通过率。
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
from types import SimpleNamespace
from typing import Any


class ChainableQueryStub:
    """SQLAlchemy / Django ORM 链式查询替身：支持常见过滤、排序、分页与终结方法。"""

    def __init__(self, rows: list[Any] | None = None, scalar_value: Any = None):
        self._rows = list(rows) if rows is not None else []
        self._scalar = scalar_value
        self.added: list[Any] = []
        self.committed = False
        self.rolled_back = False

    # Query-building chain methods
    def query(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def filter(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def filter_by(self, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def where(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def order_by(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def limit(self, _n: int) -> "ChainableQueryStub":
        return self

    def offset(self, _n: int) -> "ChainableQueryStub":
        return self

    def join(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def outerjoin(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def options(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    def execute(self, *_args: Any, **_kwargs: Any) -> "ChainableQueryStub":
        return self

    # Terminal query methods
    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def one_or_none(self) -> Any:
        return self._rows[0] if len(self._rows) == 1 else None

    def one(self) -> Any:
        if not self._rows:
            raise LookupError("No row was found when one() was required")
        return self._rows[0]

    def scalar(self) -> Any:
        if self._scalar is not None:
            return self._scalar
        return self.first()

    def scalars(self) -> "ChainableQueryStub":
        return self

    def count(self) -> int:
        return len(self._rows)

    # Session write lifecycle methods
    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def add_all(self, objs: list[Any]) -> None:
        self.added.extend(objs)

    def delete(self, _obj: Any) -> None:
        return None

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def refresh(self, _obj: Any) -> None:
        return None

    def close(self) -> None:
        return None


class RequestStub:
    """FastAPI / Flask / Django 请求上下文替身。"""

    def __init__(
        self,
        *,
        method: str = "GET",
        url: str = "http://localhost/",
        headers: dict[str, str] | None = None,
        query_params: dict[str, Any] | None = None,
        path_params: dict[str, Any] | None = None,
        json_body: Any = None,
        user: Any = None,
    ):
        self.method = method
        self.url = url
        self.headers = dict(headers or {})
        self.query_params = dict(query_params or {})
        self.args = dict(self.query_params)  # Flask compatibility
        self.GET = dict(self.query_params)   # Django compatibility
        self.POST = dict(json_body) if isinstance(json_body, dict) else {}
        self.path_params = dict(path_params or {})
        self.cookies: dict[str, str] = {}
        self.state = SimpleNamespace()
        self.user = user if user is not None else SimpleNamespace(id=1, username="test_user", is_authenticated=True)
        self._json = json_body if json_body is not None else {}

    async def json(self) -> Any:
        return self._json

    def get_json(self, **_kwargs: Any) -> Any:
        return self._json

    async def body(self) -> bytes:
        import json
        return json.dumps(self._json).encode("utf-8")


class RedisStub:
    """内存版 Redis 客户端替身（支持常见 get/set/delete/exists/incr/hash）。"""

    def __init__(self, initial: dict[str, Any] | None = None):
        self._store: dict[str, Any] = dict(initial or {})

    def get(self, key: str) -> Any:
        return self._store.get(key)

    def set(self, key: str, value: Any, ex: int | None = None, **_kwargs: Any) -> bool:  # noqa: ARG002
        self._store[key] = value
        return True

    def setex(self, key: str, _seconds: int, value: Any) -> bool:
        self._store[key] = value
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self._store:
                del self._store[key]
                removed += 1
        return removed

    def exists(self, *keys: str) -> int:
        return sum(1 for key in keys if key in self._store)

    def incr(self, key: str, amount: int = 1) -> int:
        val = int(self._store.get(key, 0)) + amount
        self._store[key] = val
        return val

    def expire(self, key: str, _seconds: int) -> bool:
        return key in self._store


# 可直接写入 workbench.json 顶层 presets 的通用框架预设模板
FRAMEWORK_PRESETS: dict[str, dict[str, Any]] = {
    "sqlalchemy_session": {
        "stub_imports": ["sqlalchemy", "sqlalchemy.orm"],
        "timeout": 10,
    },
    "fastapi_endpoint": {
        "stub_imports": ["fastapi", "pydantic"],
        "timeout": 10,
    },
    "django_view": {
        "stub_imports": ["django", "django.http"],
        "timeout": 10,
    },
    "redis_basic": {
        "stub_imports": ["redis"],
        "timeout": 10,
    },
}


def _is_stub_or_framework_type(ann: Any, names: tuple[str, ...]) -> bool:
    if ann is inspect.Parameter.empty or ann is None:
        return False
    type_name = getattr(ann, "__name__", "") or str(ann)
    return any(n.lower() == type_name.lower() or n.lower() in type_name.lower() for n in names)


def _dict_to_namespace(data: dict[str, Any]) -> SimpleNamespace:
    out = {}
    for k, v in data.items():
        out[k] = _dict_to_namespace(v) if isinstance(v, dict) else v
    return SimpleNamespace(**out)


def _resolve_annotation(ann: Any, fn_globals: dict[str, Any] | None) -> Any:
    if isinstance(ann, str) and fn_globals:
        base = ann.split("[", 1)[0].split("|", 1)[0].strip()
        if base in fn_globals:
            return fn_globals[base]
    return ann


def coerce_single_input(value: Any, param: inspect.Parameter, fn_globals: dict[str, Any] | None = None) -> Any:
    """按参数名、默认值与注解把 JSON 入参适配为框架对象（真实模型优先，缺失回退替身）。"""
    ann = _resolve_annotation(param.annotation, fn_globals)
    pname = param.name.lower()

    # 1. SQLAlchemy / ORM Session 参数
    if _is_stub_or_framework_type(ann, ("Session", "AsyncSession")) or (
        pname in ("db", "session", "db_session") and isinstance(value, dict)
    ):
        if isinstance(value, dict):
            return ChainableQueryStub(rows=value.get("rows"), scalar_value=value.get("scalar"))

    # 2. FastAPI / Flask / Django Request 参数
    if _is_stub_or_framework_type(ann, ("Request", "HttpRequest")) or (
        pname in ("request", "req") and isinstance(value, dict)
    ):
        if isinstance(value, dict):
            return RequestStub(
                method=value.get("method", "GET"),
                url=value.get("url", "http://localhost/"),
                headers=value.get("headers"),
                query_params=value.get("query_params"),
                path_params=value.get("path_params"),
                json_body=value.get("json"),
                user=value.get("user"),
            )

    # 3. Redis 客户端参数
    if _is_stub_or_framework_type(ann, ("Redis", "StrictRedis")) or (
        pname in ("redis_client", "redis", "cache") and isinstance(value, dict)
    ):
        if isinstance(value, dict):
            return RedisStub(initial=value)

    # 4. Pydantic BaseModel / dataclass / 自定义模型类
    # inspect.Parameter.empty 本身是个类：若不排除，普通无注解参数会被误判为
    # 自定义模型并转成 SimpleNamespace，破坏 dict.get / json.dumps 等既有语义。
    if (isinstance(value, dict) and isinstance(ann, type)
            and ann is not inspect.Parameter.empty and ann is not None):
        # 保留内置 dict/object 语义
        if issubclass(ann, dict) or ann in (object,):
            return value
        if hasattr(ann, "model_validate") and callable(ann.model_validate):
            try:
                return ann.model_validate(value)
            except Exception:  # noqa: BLE001
                pass
        if hasattr(ann, "parse_obj") and callable(ann.parse_obj):
            try:
                return ann.parse_obj(value)
            except Exception:  # noqa: BLE001
                pass
        if dataclasses.is_dataclass(ann):
            try:
                return ann(**value)
            except Exception:  # noqa: BLE001
                pass
        # 如果是 PEP 562 替身或无 __init__ 签名冲突的普通类，回退属性可访问对象
        mod_name = getattr(ann, "__module__", "")
        if "import_stubs" in mod_name or getattr(ann, "__qualname__", "") == "_Stub":
            return _dict_to_namespace(value)
        try:
            return ann(**value)
        except Exception:  # noqa: BLE001
            return _dict_to_namespace(value)

    return value


def coerce_call_inputs(fn: Any, resolved: dict[str, Any]) -> dict[str, Any]:
    """对解析后的 kwargs 做框架类型适配，不改变原始 dict 外部引用。"""
    try:
        sig = inspect.signature(fn)
    except (ValueError, TypeError):
        return resolved

    fn_globals = getattr(fn, "__globals__", None)
    out = dict(resolved)
    for name, param in sig.parameters.items():
        if name in out:
            out[name] = coerce_single_input(out[name], param, fn_globals=fn_globals)
        elif param.default is not inspect.Parameter.empty:
            # 识别 FastAPI Depends(...) 默认值：若未提供入参，剥离 Depends 注入轻量默认值
            default_type = type(param.default).__name__
            if default_type == "Depends" or (
                hasattr(param.default, "dependency") and callable(getattr(param.default, "dependency", None))
            ):
                dep_fn = getattr(param.default, "dependency", None)
                if callable(dep_fn):
                    try:
                        out[name] = dep_fn()
                    except Exception:  # noqa: BLE001
                        out[name] = ChainableQueryStub()
    return out


def extract_class_fields_from_source(tree: ast.Module) -> dict[str, dict[str, Any]]:
    """从同文件 AST 提取 BaseModel / dataclass 字段样例值，供零 AI 首跑填充结构化入参。"""
    type_defaults = {
        "str": "sample",
        "int": 1,
        "float": 1.0,
        "bool": True,
        "list": [],
        "dict": {},
    }
    models: dict[str, dict[str, Any]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        fields: dict[str, Any] = {}
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fname = stmt.target.id
                if stmt.value is not None:
                    try:
                        val = ast.literal_eval(stmt.value)
                        fields[fname] = val
                        continue
                    except Exception:  # noqa: BLE001
                        pass
                ann_src = ast.unparse(stmt.annotation) if stmt.annotation is not None else "str"
                base_type = ann_src.split("[", 1)[0].split("|", 1)[0].strip()
                fields[fname] = type_defaults.get(base_type, "sample")
        if fields:
            models[node.name] = fields
    return models
