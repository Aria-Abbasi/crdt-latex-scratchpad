"""Token bucket rate limiting for WebSocket frames."""

from __future__ import annotations

import time


class TokenBucket:
    """Classic token bucket with a burst capacity and a refill rate per second."""

    __slots__ = ("rate", "capacity", "tokens", "updated")

    def __init__(self, rate: float, capacity: float, *, now: float | None = None) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.updated = time.monotonic() if now is None else now

    def _refill(self, now: float) -> None:
        if now <= self.updated:
            return
        elapsed = now - self.updated
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.updated = now

    def take(self, amount: float = 1.0, *, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        self._refill(moment)
        if self.tokens >= amount:
            self.tokens -= amount
            return True
        return False

    def retry_after(self, amount: float = 1.0, *, now: float | None = None) -> float:
        moment = time.monotonic() if now is None else now
        self._refill(moment)
        missing = amount - self.tokens
        if missing <= 0:
            return 0.0
        return missing / self.rate
