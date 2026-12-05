"""框架自测靶子（非业务代码，仅供 verify_framework.py 使用）。

构成：3 个纯函数 + 1 个抛异常函数 + 1 个调用外部依赖 fetch_remote() 的函数，
外加 fetch_remote 占位与 import_call 演示函数。
故意打印 gs://fixture-bucket/secrets/private-key.pem 与 AKIA... 以验证脱敏。
"""
import logging

logger = logging.getLogger("sample_target")


def add(a, b):
    """纯函数：相加。"""
    return a + b


def greet(name):
    """纯函数：拼接问候语。"""
    return "hello, " + name


def summarize(items):
    """纯函数：拼接列表。"""
    return "|".join(str(i) for i in items)


def fail_hard():
    """故意抛出 ValueError，供 raises 断言使用。"""
    raise ValueError("boom: deliberate failure")


def fetch_remote(key):
    """外部依赖占位：真实代码里这里会访问网络。"""
    return {"remote": True, "key": key}


def load_secret(key):
    """调用外部依赖，并故意打印需要脱敏的密钥路径与凭证。"""
    print("loading gs://fixture-bucket/secrets/private-key.pem")
    print("credential AKIAEXAMPLEACCESSKEY0000")
    return fetch_remote(key)


def log_then_return(value):
    """写一条 logging 记录后返回，供 import_call 后端演示。"""
    logger.info("processing value=%s", value)
    return "ok:" + str(value)


if __name__ == "__main__":
    import sys

    print("subprocess-demo: argv=" + repr(sys.argv[1:]))
    print("secret path gs://fixture-bucket/secrets/private-key.pem")
    print("done")
