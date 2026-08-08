"""Simple sliding-window rate limiter for privileged Telegram actions."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from threading import Lock


class RateLimiter:
    """Allow at most ``max_calls`` events per ``window_seconds`` per key."""

    def __init__(self, *, max_calls: int = 10, window_seconds: float = 60.0) -> None:
        if max_calls <= 0:
            raise ValueError("max_calls must be positive")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self._max_calls = max_calls
        self._window_seconds = window_seconds
        self._events: dict[int, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: int) -> bool:
        """Return ``True`` when the call is permitted and record it."""
        now = time.monotonic()
        with self._lock:
            bucket = self._events[key]
            cutoff = now - self._window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_calls:
                return False
            bucket.append(now)
            return True

    def remaining(self, key: int) -> int:
        now = time.monotonic()
        with self._lock:
            bucket = self._events[key]
            cutoff = now - self._window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            return max(0, self._max_calls - len(bucket))
