"""自包含超时靶：验证目标函数卡死时 harness 仍能按时返回报告。"""


def spin_forever(x):
    """长时间占用 CPU；用有限计数兜底，避免守护线程在测试进程里永久空转。

    10**9 次空循环远大于场景的 1 秒 timeout，效果等价于死循环。
    """
    for _ in range(10 ** 9):
        pass
    return x
