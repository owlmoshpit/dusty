"""Rate and airtime limits for transmissions from the Internet (PLAN §3.7).

Pure arithmetic on times passed in by the caller: no clock is read here, so the
simulator can run an hour of limiting in milliseconds.
"""

from __future__ import annotations

import collections
import math

EPS = 1e-9
HOUR_S = 3600.0


class TokenBucket:
    """``capacity`` tokens, refilled at ``per_hour`` tokens per hour; starts full."""

    def __init__(self, capacity: int, per_hour: float, start: float):
        if capacity < 1 or per_hour <= 0:
            raise ValueError("capacity must be >= 1 and per_hour > 0")
        self.capacity = float(capacity)
        self.rate = per_hour / HOUR_S          # tokens per second
        self.tokens = float(capacity)
        self.t = float(start)

    def _refill(self, now: float) -> None:
        if now > self.t:
            self.tokens = min(self.capacity, self.tokens + (now - self.t) * self.rate)
            self.t = now

    def available(self, now: float) -> float:
        self._refill(now)
        return self.tokens

    def can_take(self, now: float) -> bool:
        return self.available(now) + EPS >= 1.0

    def take(self, now: float, force: bool = False) -> bool:
        """Spend one token. ``force`` spends it even if none is left (replaying history)."""
        self._refill(now)
        if self.tokens + EPS >= 1.0:
            self.tokens = max(0.0, self.tokens - 1.0)
            return True
        if force:
            self.tokens = 0.0
        return False

    def ready_at(self, now: float) -> float:
        """Earliest time >= now at which one token is available."""
        have = self.available(now)
        if have + EPS >= 1.0:
            return now
        return now + (1.0 - have) / self.rate


class AirtimeWindow:
    """Seconds on air within a rolling window (default one hour), against a budget."""

    def __init__(self, budget_s: float, window_s: float = HOUR_S):
        self.budget_s = float(budget_s)
        self.window_s = float(window_s)
        self._items: collections.deque[tuple[float, float]] = collections.deque()

    def add(self, at: float, seconds: float) -> None:
        self._items.append((float(at), float(seconds)))

    def _expire(self, now: float) -> None:
        while self._items and self._items[0][0] <= now - self.window_s:
            self._items.popleft()

    def used(self, now: float) -> float:
        self._expire(now)
        return sum(s for _, s in self._items)

    def fits(self, now: float, seconds: float) -> bool:
        return self.used(now) + seconds <= self.budget_s + EPS

    def ready_at(self, now: float, seconds: float) -> float:
        """Earliest time >= now at which ``seconds`` more fit; ``math.inf`` if never."""
        if seconds > self.budget_s + EPS:
            return math.inf
        used = self.used(now)
        if used + seconds <= self.budget_s + EPS:
            return now
        for at, s in self._items:            # oldest first: each one leaving frees its share
            used -= s
            if used + seconds <= self.budget_s + EPS:
                return at + self.window_s + EPS
        return math.inf  # pragma: no cover - unreachable: an empty window always fits


__all__ = ["AirtimeWindow", "HOUR_S", "TokenBucket"]
