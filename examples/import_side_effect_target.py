"""import_call 注入顺序靶（自包含，不 import 真实 google.cloud、不联网）。

模块顶层就调用 storage.Client()：框架必须先把 deps / env 注入再 exec_module，
替身才能拦住顶层副作用。storage 由框架通过点分替身 "storage.Client" 预置到
sys.modules 并装进模块对象；没有替身时按约定抛 RuntimeError，绝不访问真实 GCP。
"""
import importlib
import os

try:
    # 动态导入：替身模块由框架在 exec_module 前预置到 sys.modules；
    # 写成 importlib.import_module 避免静态扫描把假模块误判成第三方依赖。
    storage = importlib.import_module("storage")
except ImportError:
    raise RuntimeError("NO_SUBSTITUTE: storage 替身未注入") from None

# 顶层副作用：没有替身时上面已经失败；有替身时只打到替身并记录调用。
TOP_LEVEL_CLIENT = storage.Client("top-level")
TOP_LEVEL_ENV = os.environ.get("IMPORT_SIDE_EFFECT_PROBE", "")


def use_client(x):
    """函数体再次调用同一替身，验证顶层与调用期都命中替身，且 env 仍可见。"""
    return "client:" + str(TOP_LEVEL_CLIENT) + ":" + str(storage.Client(x)) + ":" + TOP_LEVEL_ENV


def read_env(name):
    """供 ast_function env 注入验收：读取场景注入的环境变量。"""
    return os.environ.get(name, "")
