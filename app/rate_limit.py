from __future__ import annotations

import time
from collections import defaultdict, deque


class SlidingWindowLimiter:
    """Простой in-memory rate limiter (single-process MVP)."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        self.limit = max(0, int(limit))
        self.window_seconds = float(window_seconds)
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        now = time.monotonic()
        bucket = self._events[key]
        while bucket and bucket[0] <= now - self.window_seconds:
            bucket.popleft()
        if len(bucket) >= self.limit:
            return False
        bucket.append(now)
        return True
