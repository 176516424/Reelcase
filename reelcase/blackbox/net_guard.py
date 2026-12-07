"""网络阻断守卫：回放执行窗口内默认掐断 socket 外连。

参照 pytest-recording 的 block_network 思路：ast_function / import_call 后端
在进程内执行业务代码，若目标函数含网络调用会真实外发请求。本守卫在执行窗口
用 contextmanager 替换 socket.socket.connect，未命中 allowlist 的连接抛出
NetworkBlockedError 并把尝试记录到 attempts（harness 会并入日志时间线）。

已知边界：subprocess 后端起的是独立进程，父进程内无法拦截其 socket，
需要网络防护的子进程场景应在目标脚本内部自行约束。
"""
from __future__ import annotations

from . import paths

import socket
import threading
from contextlib import contextmanager

# Windows 上 asyncio 的 ProactorEventLoop 用 socket.socketpair() 建 self-pipe；
# Python 在 AF_UNIX 不可用时回退到 AF_INET loopback connect。这个 connect 属于
# 事件循环内部管道，必须放行，否则任何 async def 回放都会被 net_guard 误杀。
# 用线程局部深度标记，只放行标准库 socketpair() 内部的连接，业务代码直连
# loopback 仍然被拦截。
_socketpair_depth = threading.local()


class NetworkBlockedError(ConnectionError):
    """场景回放期间的网络连接被回放守卫阻断。"""


def _host_of(address):
    """从 connect 的 address 参数提取主机名（IPv4/IPv6 元组或 AF_UNIX 字符串）。"""
    if isinstance(address, tuple) and address:
        return str(address[0])
    if isinstance(address, str):
        return address
    return None


def _allowed(host, allow_hosts):
    """主机名是否命中豁免清单；"*" 全放行，"*.example.com" 按后缀通配。"""
    host_lower = (host or "").lower()
    for pattern in allow_hosts or []:
        pattern_lower = str(pattern).lower()
        if pattern_lower == "*" or host_lower == pattern_lower:
            return True
        if pattern_lower.startswith("*.") and host_lower.endswith(pattern_lower[1:]):
            return True
        if host_lower.endswith("." + pattern_lower):
            return True
    return False


class _GuardState:
    """守卫运行期状态：豁免清单与被阻断的连接尝试记录。"""

    def __init__(self, allow_hosts):
        self.allow_hosts = list(allow_hosts or [])
        self.attempts = []


def _make_connect(original, state):
    """生成替换 socket.socket.connect 的普通函数（函数是描述符，实例调用可正确绑定 self）。"""

    def connect(self, address):
        # socketpair() 内部回退连接：asyncio 事件循环管道，非业务外连。
        if getattr(_socketpair_depth, "depth", 0):
            return original(self, address)
        host = _host_of(address)
        if host is None or not _allowed(host, state.allow_hosts):
            port = address[1] if isinstance(address, tuple) and len(address) > 1 else ""
            state.attempts.append({"host": host, "port": port})
            raise NetworkBlockedError(
                f"网络连接被回放守卫阻断（未在 network.allow_hosts 中）: {host}:{port}"
            )
        return original(self, address)

    return connect


def _make_socketpair_wrapper(original_pair):
    """标记 socketpair() 内部调用窗口，放行其 AF_INET 回退连接。"""
    def socketpair(*args, **kwargs):
        _socketpair_depth.depth = getattr(_socketpair_depth, "depth", 0) + 1
        try:
            return original_pair(*args, **kwargs)
        finally:
            _socketpair_depth.depth -= 1
    return socketpair


@contextmanager
def blocked_socket(allow_hosts=None):
    """回放执行窗口：替换 socket.socket.connect，退出时无条件恢复。"""
    original = socket.socket.connect
    original_pair = socket.socketpair
    state = _GuardState(allow_hosts)
    socket.socket.connect = _make_connect(original, state)
    socket.socketpair = _make_socketpair_wrapper(original_pair)
    try:
        yield state.attempts
    finally:
        socket.socket.connect = original
        socket.socketpair = original_pair
