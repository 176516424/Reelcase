"""简单计算器 —— 扩展集成测试用被测模块。"""


def add(a, b):
    """返回两数之和。"""
    return a + b


def divide(a, b):
    """除法，b 为 0 时抛 ValueError。"""
    if b == 0:
        raise ValueError("division by zero")
    return a / b


def is_even(n):
    """判断偶数。"""
    return n % 2 == 0
