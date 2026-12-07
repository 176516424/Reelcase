"""v0.26.0 主流框架语义桩（FastAPI/Pydantic/SQLAlchemy/Redis）、隐藏清单探测与 30 秒体检回归测试。"""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from reelcase.blackbox import workbench
from reelcase.bridge.blackbox_ops import cmd_blackbox_quick_onboard


class FakePydanticModel:
    def __init__(self, name: str, age: int):
        self.name = name
        self.age = age

    @classmethod
    def model_validate(cls, data: dict):
        return cls(name=data["name"].upper(), age=int(data["age"]))


class FrameworkPresetsTest(unittest.TestCase):
    def test_dataclass_sqlalchemy_request_and_redis_replay_green_without_ai(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            service_py = root / "service.py"
            service_py.write_text(
                """from dataclasses import dataclass

@dataclass
class UserQuery:
    tenant: str
    limit: int = 10

class Depends:
    def __init__(self, dependency):
        self.dependency = dependency

def get_default_limit():
    return 5

def fetch_users(db, q: UserQuery, limit: int = Depends(get_default_limit)):
    rows = db.query("users").filter(q.tenant).order_by("id").limit(limit).all()
    return {"tenant": q.tenant, "count": len(rows), "limit": limit}

async def handle_webhook(request, cache):
    body = await request.json()
    key = body.get("key", "k")
    cache.set(key, "ok")
    return {"method": request.method, "cached": cache.get(key)}
""",
                encoding="utf-8",
            )
            manifest = {
                "schema_version": "workbench-v1",
                "name": "framework-smoke",
                "refs": [],
                "entries": [
                    {
                        "name": "fetch_users_orm",
                        "path": "service.py",
                        "kind": "ast_function",
                        "symbol": "fetch_users",
                        "include_refs": True,
                        "inputs": {
                            "db": {"rows": [{"id": 1}, {"id": 2}]},
                            "q": {"tenant": "acme", "limit": 5},
                        },
                        "expect": {"return": {"equals": {"tenant": "acme", "count": 2, "limit": 5}}},
                    },
                    {
                        "name": "webhook_async",
                        "path": "service.py",
                        "kind": "ast_function",
                        "symbol": "handle_webhook",
                        "inputs": {
                            "request": {"method": "POST", "json": {"key": "hello"}},
                            "cache": {},
                        },
                        "expect": {"return": {"equals": {"method": "POST", "cached": "ok"}}},
                    },
                ],
            }
            mpath = root / "workbench.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")
            rc = workbench.cmd_run(str(mpath), root=str(root), no_history=True)
            self.assertEqual(rc, 0)

    def test_unannotated_dict_params_keep_plain_dict_semantics(self):
        """回归：无注解参数不得被误判为自定义模型，否则 dict.get/json.dumps 全挂。"""
        from reelcase.blackbox.framework_presets import coerce_call_inputs

        def get_nested(data, key):
            return data.get(key)

        def pretty(value):
            import json
            return json.dumps(value, sort_keys=True)

        self.assertEqual(get_nested(**coerce_call_inputs(get_nested, {"data": {"a": 1}, "key": "a"})), 1)
        self.assertEqual(pretty(**coerce_call_inputs(pretty, {"value": {"b": 1, "a": 2}})), '{"a": 2, "b": 1}')

    def test_pydantic_like_model_validate_coercion(self):
        from reelcase.blackbox.framework_presets import coerce_call_inputs

        def greet(user: FakePydanticModel):
            return f"{user.name}:{user.age}"

        coerced = coerce_call_inputs(greet, {"user": {"name": "alice", "age": 30}})
        self.assertEqual(greet(**coerced), "ALICE:30")


class QuickOnboardAndHiddenManifestTest(unittest.TestCase):
    def test_quick_onboard_writes_hidden_manifest_and_verifies_green(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "app.py").write_text(
                """def add(a: int, b: int) -> int:
    return a + b

def normalize_name(name: str) -> str:
    return name.strip().lower()
""",
                encoding="utf-8",
            )
            res = cmd_blackbox_quick_onboard({"root": str(root), "maxCases": 5})
            self.assertTrue(res["ok"])
            self.assertEqual(res["passed"], 2)
            hidden = root / ".reelcase" / "workbench.json"
            self.assertTrue(hidden.is_file())
            self.assertFalse((root / "workbench.json").exists())

            with workbench._workspace_root(root):
                loaded = workbench.load_manifest()
                self.assertEqual(len(loaded["entries"]), 2)
                rc = workbench.cmd_run(None, root=str(root), no_history=True)
                self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
