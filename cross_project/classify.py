"""CI 失败归因兼容入口（正式实现已沉淀至 reelcase.blackbox.classify）。"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from reelcase.blackbox.classify import *  # noqa: E402, F401, F403
