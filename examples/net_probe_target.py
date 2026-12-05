"""网络阻断示例目标：被回放守卫拦截时的行为参考。

故意连接一个确定性的本地端口；在 net_guard 默认阻断下，
socket.create_connection 抛出 NetworkBlockedError（OSError 子类），
函数捕获后返回错误类型名，不向调用方传播异常。
"""
import socket


RETRY_LIMIT = 2


def probe_endpoint(host="127.0.0.1", port=59999):
    """尝试连接指定端点；被回放守卫阻断时返回失败信息。"""
    try:
        with socket.create_connection((host, port), timeout=1):
            return {"connected": True, "host": host, "retries": RETRY_LIMIT}
    except OSError as exc:
        return {"connected": False, "host": host, "error": type(exc).__name__}
