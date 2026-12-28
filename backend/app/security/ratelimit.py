"""Small in-memory sliding-window rate limiter (per process)."""

from __future__ import annotations

import threading
import time


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < self.window]
            if len(hits) >= self.limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True

    def blocked(self, key: str) -> bool:
        """True once ``limit`` hits were recorded inside the window (does not record a hit)."""
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < self.window]
            self._hits[key] = hits
            return len(hits) >= self.limit

    def record(self, key: str) -> None:
        with self._lock:
            self._hits.setdefault(key, []).append(time.monotonic())

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


# Public invitation endpoints: per client IP.
invitation_limiter = RateLimiter(limit=20, window_seconds=600)
# Failed sign-ins per client IP, across all accounts. The per-account lockout alone does not stop one
# address from trying one password against many accounts (credential stuffing).
login_failure_limiter = RateLimiter(limit=30, window_seconds=600)
