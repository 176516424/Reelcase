"""Windows 兼容性修复的判别力测试。

1) net_guard 必须放行 asyncio 事件循环 socketpair() 的 AF_INET 回退连接，
   但仍拦截业务代码直连 loopback。
2) history 连接在损坏 DB 的异常路径必须关闭，否则 Windows 文件锁会阻止清理。
"""
from __future__ import annotations

import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path

from reelcase.blackbox import history, net_guard


class SocketPairGuardTest(unittest.TestCase):
    def test_socketpair_allowed_but_direct_loopback_still_blocked(self) -> None:
        with net_guard.blocked_socket(allow_hosts=[]) as attempts:
            # 事件循环 self-pipe：在 Windows 上 socketpair() 回退到 loopback connect。
            left, right = socket.socketpair()
            try:
                left.send(b"x")
                self.assertEqual(right.recv(1), b"x")
            finally:
                left.close()
                right.close()
            self.assertEqual(attempts, [], "事件循环管道不应记为外连尝试")

            # 业务代码直连 loopback 仍必须被拦截。
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                with self.assertRaises(net_guard.NetworkBlockedError):
                    sock.connect(("127.0.0.1", 9))
            finally:
                sock.close()
            self.assertEqual(len(attempts), 1)
            self.assertEqual(attempts[0]["host"], "127.0.0.1")

    def test_socketpair_restored_after_guard_exits(self) -> None:
        original = socket.socketpair
        with net_guard.blocked_socket(allow_hosts=[]):
            self.assertIsNot(socket.socketpair, original)
        self.assertIs(socket.socketpair, original)


class CorruptedDbHandleTest(unittest.TestCase):
    def test_connect_closes_connection_on_corrupt_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "bad.sqlite3"
            db.write_bytes(b"NOT_A_VALID_SQLITE_FILE")
            with self.assertRaises(sqlite3.DatabaseError):
                history._connect(db)
            # 若连接未关闭，Windows 上 unlink 会抛 PermissionError。
            db.unlink()


if __name__ == "__main__":
    unittest.main()
