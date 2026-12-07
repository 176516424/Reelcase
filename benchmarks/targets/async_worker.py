"""Benchmark Target 3: 异步缓存与限流 Worker。"""
from __future__ import annotations

import threading


class RateLimiterWorker:
    def __init__(self, cache=None, max_calls: int = 3):
        self.lock = threading.Lock()
        self.cache = cache
        self.max_calls = max_calls

    def check_quota(self, key: str, current_count: int = 0) -> bool:
        with self.lock:
            return current_count < self.max_calls


async def fetch_or_cache(cache, key: str, fallback: str = "empty") -> dict:
    hit = cache.get(key)
    if hit is not None:
        return {"key": key, "value": hit, "cached": True}
    cache.set(key, fallback)
    return {"key": key, "value": fallback, "cached": False}


async def record_webhook_event(request, cache) -> dict:
    body = await request.json()
    event_id = str(body.get("id", "evt_0"))
    count = cache.incr(f"evt:{event_id}")
    return {"method": request.method, "event_id": event_id, "count": count}
