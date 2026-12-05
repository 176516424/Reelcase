"""Reelcase CLI 入口。"""

from __future__ import annotations

import sys

from . import __version__, aiconfig, analyzer, engine


HELP = """Reelcase v{ver} —— 可配置 AI 的净室单元测试生成器

用法：
  reelcase ai <show|list|add|use|remove|test|presets> [参数]   配置 AI 后端
  reelcase analyze <file.py|目录> [--json]                    AST 静态分析
  reelcase gen <file.py> [-o 输出.py] [--rounds N] [--quiet]    生成并验证测试
  reelcase demo                                              用 mock AI 跑一遍全流程

示例：
  reelcase ai add deepseek --preset deepseek --key sk-xxxx
  reelcase ai test
  reelcase gen calculator.py -o test_calculator.py --rounds 3

设计原则：不改源码、不删断言、发现源码 bug 只报告。
"""


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(HELP.format(ver=__version__))
        return 0
    if argv[0] in ("-V", "--version"):
        print(f"Reelcase {__version__}")
        return 0

    cmd, rest = argv[0], argv[1:]

    if cmd == "ai":
        return aiconfig.cli(rest)
    if cmd == "analyze":
        return analyzer.cli(rest)
    if cmd == "gen":
        return _gen(rest)
    if cmd == "demo":
        from .demo import run_demo
        return run_demo(rest)

    print(f"未知命令：{cmd}\n", file=sys.stderr)
    print(HELP.format(ver=__version__), file=sys.stderr)
    return 2


def _gen(args: list[str]) -> int:
    if not args:
        print("用法：reelcase gen <file.py> [-o 输出.py] [--rounds N] [--quiet]", file=sys.stderr)
        return 2
    target = args[0]
    output = None
    rounds = 3
    quiet = False
    i = 1
    while i < len(args):
        if args[i] == "-o" and i + 1 < len(args):
            output = args[i + 1]
            i += 2
        elif args[i] == "--rounds" and i + 1 < len(args):
            try:
                rounds = int(args[i + 1])
            except ValueError:
                print(f"错误：--rounds 需要整数，收到 {args[i + 1]!r}", file=sys.stderr)
                return 2
            i += 2
        elif args[i] == "--quiet":
            quiet = True
            i += 1
        else:
            i += 1

    profile = aiconfig.AIConfig.load().active_profile()
    if profile is None:
        print("❌ 尚未配置 AI 后端。先执行：\n"
              "   reelcase ai add myai --preset deepseek --key sk-xxxx\n"
              "   reelcase ai test", file=sys.stderr)
        return 2

    tf = engine.Reelcase(profile, rounds=rounds, verbose=not quiet, keep_on_disk=bool(output))
    result = tf.generate(target, output_path=output)
    if result.get("source_bugs"):
        print("\n⭐ HIGH PRIORITY — 疑似源码 Bug（未修改你的源码）：")
        for b in result["source_bugs"]:
            print(f"   - {b.get('test', '?')}: {b.get('reason', '')[:150]}")
    if not result.get("ok"):
        print(f"\n❌ 生成未完全通过：{result.get('error') or result.get('output', '')[:400]}",
              file=sys.stderr)
        return 1
    print(f"\n✅ 完成：{result.get('passed')} 个测试通过"
          + (f"，写入 {result['output_path']}" if result.get("output_path") else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
