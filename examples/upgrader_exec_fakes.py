"""version-upgrader-service execute_upgrade 的受控替身模块（脚本化 transport）。

回放目标：04_GLB/glb-certificate-renewal-master_new/
          version-upgrader-service/src/upgrader.py::CloudRunUpgrader.execute_upgrade
          （类方法，门禁切流状态机）

为什么需要本模块：
1. execute_upgrade 是类方法，框架 import_call 后端的 symbol 解析是
   getattr(module, symbol)，不支持点分路径 —— 因此由 factory 注入一个
   模块级包装函数 ``_exec_entry`` 作为场景 symbol，内部调用真实方法。
2. execute_upgrade 的全部外部 I/O 通过构造函数注入（transport/lock/clock/
   sleeper），本模块用 ScriptedTransport 脚本化 HTTP 响应替代真网络 ——
   与项目自带 pytest 的 MagicMock(spec=RestTransport) 同思路，但替身是
   显式声明的，会记入报告 deps_calls。

如实说明的能力边界：
- factory 构建时按路径加载一次 upgrader.py（模块名 _upg_fakes_target_），
  框架 import_call 再加载一次（_blackbox_target_）。同一份源码加载两次，
  SHA256 引用校验不受影响。
- upgrader.py 的 `from state import ...` 不含 LABEL_* 常量与 HttpResponse，
  因此本模块从 state 模块直接取（真实类型，非鸭子替身）。
- 本批 4 个场景均为「早退出」分支：transport 只需 1 次 GET service
  （already_serving 额外 1 次 GET revision）。正分支主链、deadline、
  etag 冲突留待第二批。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading
from pathlib import Path

_TARGET_PATH = Path(os.environ.get(
    "REELCASE_UPGRADER_PATH",
    "GLB_PROJECT_ROOT/version-upgrader-service/src/upgrader.py",
)).expanduser()
_MODULE_NAME = "_upg_fakes_target_"

_PROJECT = "proj-fixture"
_REGION = "asia-east1"
_SERVICE = "svc-demo"
_CONTAINER = "agent"
_IMAGE_PREFIX = "us-docker.pkg.dev/proj-fixture/repo/"
_DIGEST = "sha256:" + "a" * 64
_IMAGE = _IMAGE_PREFIX + "agent@sha256:" + "a" * 64
_OTHER_DIGEST = "sha256:" + "b" * 64
_SERVICE_URL = f"https://run.googleapis.com/v2/projects/{_PROJECT}/locations/{_REGION}/services/{_SERVICE}"


def _load_modules():
    """按路径加载目标模块（连带兄弟模块 state），返回 (upgrader 模块, state 模块)。"""
    if _MODULE_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(_MODULE_NAME, _TARGET_PATH)
        module = importlib.util.module_from_spec(spec)
        parent = str(_TARGET_PATH.parent)
        inserted = parent not in sys.path
        if inserted:
            sys.path.insert(0, parent)
        # exec 前注册进 sys.modules：dataclass 解析字符串注解时会按
        # cls.__module__ 回查 sys.modules（与框架 executors.py 同一坑）。
        sys.modules[_MODULE_NAME] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(_MODULE_NAME, None)
            if inserted:
                sys.path.remove(parent)
            raise
    return sys.modules[_MODULE_NAME], sys.modules["state"]


class ScriptedTransport:
    """按 (method, url 子串) 匹配返回预置响应；记录全部调用供报告核对。"""

    def __init__(self, script):
        # script: list[(method, url_contains, HttpResponse)]
        self.script = list(script)
        self.calls = []

    def get_access_token(self):
        self.calls.append({"name": "get_access_token", "args": [], "kwargs": {}})
        return "fake-access-token"

    def get_id_token(self, audience=None):
        self.calls.append({"name": "get_id_token", "args": [], "kwargs": {"audience": audience}})
        return "fake-id-token"

    def request_json(self, method, url, headers=None, body=None, timeout=20):
        self.calls.append({"name": f"{method} {url}", "args": [method, url], "kwargs": {}})
        for m, u, resp in self.script:
            if m == method and u in url:
                return resp
        raise AssertionError(f"脚本未覆盖的请求: {method} {url}")


def _service_body(labels, traffic_statuses=None, reconciling=False):
    return {
        "name": _SERVICE_URL,
        "etag": "etag-fixture-1",
        "reconciling": reconciling,
        "labels": labels,
        "template": {"containers": [{"name": _CONTAINER, "image": _IMAGE_PREFIX + "agent:0.0.6"}]},
        "traffic": [],
        "trafficStatuses": traffic_statuses or [],
    }


def _upgrader_and_release(transport, **release_kwargs):
    """构造带注入替身的真实 CloudRunUpgrader 实例与 ReleaseSpec 夹具。"""
    module, _state = _load_modules()
    config = module.UpgraderConfig(
        target_project=_PROJECT,
        target_region=_REGION,
        target_service=_SERVICE,
        target_container=_CONTAINER,
        allowed_image_prefix=_IMAGE_PREFIX,
        exception_topic=f"projects/{_PROJECT}/topics/upgrader-exceptions",
        smoke_path="",
    )
    release = module.ReleaseSpec(
        schema_version=1,
        release_id="rel-0007",
        release_sequence=7,
        agent_version="0.0.7",
        image=_IMAGE,
        desired_digest=_DIGEST,
        candidate_tag="cand-0007",
        **release_kwargs,
    )
    upgrader = module.CloudRunUpgrader(
        config=config,
        transport=transport,
        lock=threading.Lock(),
        clock=lambda: 1000.0,
        sleeper=lambda seconds: None,
    )
    return upgrader, release


def _make_namespace(upgrader, release):
    def _exec_entry(release, execution_id):
        return upgrader.execute_upgrade(release, execution_id)

    return {
        "_exec_entry": _exec_entry,
        "release_spec": release,
    }


def make_conflict(args):
    """SEQUENCE_CONFLICT：labels 登记的 seq=7 对应另一个 digest → QuarantineError。"""
    _target, state = _load_modules()
    body = _service_body(labels={
        state.LABEL_HIGHEST_SEQ: "7",
        state.LABEL_HIGHEST_DIGEST: _OTHER_DIGEST[7:23],
        state.LABEL_LAST_SEQ: "7",
        state.LABEL_LAST_DIGEST: _OTHER_DIGEST[7:23],
        state.LABEL_PHASE: "promoted",
    })
    transport = ScriptedTransport([("GET", "/services/svc-demo", state.HttpResponse(200, body))])
    upgrader, release = _upgrader_and_release(transport)
    return _make_namespace(upgrader, release), transport.calls


def make_stale(args):
    """SKIPPED_STALE_SEQUENCE：已登记 seq=9 > 发布 seq=7 → 早退出。"""
    _target, state = _load_modules()
    body = _service_body(labels={
        state.LABEL_HIGHEST_SEQ: "9",
        state.LABEL_HIGHEST_DIGEST: _OTHER_DIGEST[7:23],
        state.LABEL_LAST_SEQ: "9",
        state.LABEL_LAST_DIGEST: _OTHER_DIGEST[7:23],
        state.LABEL_PHASE: "promoted",
    })
    transport = ScriptedTransport([("GET", "/services/svc-demo", state.HttpResponse(200, body))])
    upgrader, release = _upgrader_and_release(transport)
    return _make_namespace(upgrader, release), transport.calls


def make_sa_mismatch(args):
    """SKIPPED_TARGET_MISMATCH：release 指定 runtime SA，服务实际跑的是别的 SA。

    注意：upgrader.py 读取路径是 svc_obj.spec.template.spec.serviceAccountName
    （Cloud Run v2 Service 资源结构），不是 template 顶层。
    """
    _target, state = _load_modules()
    body = _service_body(labels={})
    body["spec"] = {
        "template": {"spec": {"serviceAccountName": "other-sa@proj-fixture.iam"}},
    }
    transport = ScriptedTransport([("GET", "/services/svc-demo", state.HttpResponse(200, body))])
    upgrader, release = _upgrader_and_release(
        transport, target_runtime_sa="agent-sa@proj-fixture.iam"
    )
    return _make_namespace(upgrader, release), transport.calls


def make_already_serving(args):
    """SKIPPED_ALREADY_SERVING：100% 流量已在跑目标 digest 且 labels 已 promoted。"""
    _target, state = _load_modules()
    desired16 = state.short_digest16(_DIGEST)
    body = _service_body(
        labels={
            state.LABEL_HIGHEST_SEQ: "7",
            state.LABEL_HIGHEST_DIGEST: desired16,
            state.LABEL_LAST_SEQ: "7",
            state.LABEL_LAST_DIGEST: desired16,
            state.LABEL_PHASE: "promoted",
        },
        traffic_statuses=[
            {"percent": 100, "revision": f"{_SERVICE_URL}/revisions/rev-serving-100"},
        ],
    )
    rev_body = {"containers": [{"name": _CONTAINER, "image": _IMAGE}]}
    # 匹配按脚本顺序进行：revision URL 同时包含 "/services/svc-demo"，
    # 必须把更具体的 /revisions/ 条目放前面。
    transport = ScriptedTransport([
        ("GET", "/revisions/rev-serving-100", state.HttpResponse(200, rev_body)),
        ("GET", "/services/svc-demo", state.HttpResponse(200, body)),
    ])
    upgrader, release = _upgrader_and_release(transport)
    return _make_namespace(upgrader, release), transport.calls
