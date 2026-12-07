"""Benchmark Target 2: CLI / 数据解析与配置归一化工具库。"""
from __future__ import annotations


def parse_semver(version: str) -> tuple[int, int, int]:
    cleaned = version.strip().lstrip("v")
    parts = cleaned.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError(f"invalid semver: {version}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def normalize_tags(raw_tags: list[str], limit: int = 5) -> list[str]:
    seen = set()
    out = []
    for item in raw_tags:
        tag = str(item).strip().lower()
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
        if len(out) >= limit:
            break
    return out


def clamp_retry_budget(retries: int, max_retries: int = 5) -> int:
    if retries < 0:
        return 0
    if retries > max_retries:
        return max_retries
    return retries


def build_cache_key(namespace: str, item_id: str, version: int = 1) -> str:
    ns = namespace.strip().lower() or "default"
    return f"{ns}:v{version}:{item_id.strip()}"
