"""include_refs 闭包抽取的合成靶：checkout 引用 Price 类与 _tax/_normalize 链。

不含 include_refs 时执行 checkout 会 NameError（Price 未定义）；
include_refs=true 时框架从同文件抽出引用闭包一并注入。
"""

TAX_RATE = 0.1


def _normalize(value):
    return max(0, value)


def _tax(value):
    return _normalize(value) * TAX_RATE


class Price:
    def __init__(self, base):
        self.base = base

    def final(self):
        return self.base + _tax(self.base)


def checkout(base, coupon):
    p = Price(base)
    return p.final() - coupon
