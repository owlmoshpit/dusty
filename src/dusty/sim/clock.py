"""Time for the simulator.

- :class:`VirtualClock`: virtual time plus a queue of timed callbacks. ``SimWorld``
  jumps from one due item to the next, so an hour of rate limiting takes
  milliseconds. Ties run in the order they were scheduled, which keeps runs
  deterministic.
- :class:`RealTimeScheduler`: the same two calls on an asyncio loop and the wall
  clock, for ``dusty sim up``.
- :func:`run_now`: run a coroutine that never suspends without an event loop. The
  ``Radio`` interface is async; the virtual world drives ``SimRadio`` through it
  with this, and raises if anything ever really awaits.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import time
from typing import Any, Callable, Coroutine, Protocol

# Virtual worlds start here (unix seconds), so ids and timestamps are the same on
# every run and every machine.
T0 = 1765100000.0


class Scheduler(Protocol):
    """What SimAir needs from time: read it, and run something later."""

    def now(self) -> float: ...

    def call_at(self, when: float, fn: Callable[[], None]) -> None: ...

    def run_coro(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Run a coroutine (a radio's ``on_event``) as this scheduler does it."""
        ...


class VirtualClock:
    """Virtual time and a FIFO-for-ties queue of callbacks. ``clock()`` reads the time."""

    def __init__(self, start: float = T0):
        self.start = float(start)
        self.t = float(start)
        self._heap: list[tuple[float, int, Callable[[], None]]] = []
        self._seq = itertools.count()

    def __call__(self) -> float:
        return self.t

    def now(self) -> float:
        return self.t

    def elapsed(self) -> float:
        """Simulated seconds since the start."""
        return self.t - self.start

    def call_at(self, when: float, fn: Callable[[], None]) -> None:
        heapq.heappush(self._heap, (max(float(when), self.t), next(self._seq), fn))

    def call_later(self, delay: float, fn: Callable[[], None]) -> None:
        self.call_at(self.t + max(0.0, delay), fn)

    def run_coro(self, coro: Coroutine[Any, Any, Any]) -> None:
        run_now(coro)

    def next_due(self) -> float | None:
        """Time of the earliest queued callback, or None."""
        return self._heap[0][0] if self._heap else None

    def pop(self) -> Callable[[], None]:
        """Remove and return the earliest callback (the caller sets the time first)."""
        return heapq.heappop(self._heap)[2]

    def advance_to(self, t: float) -> None:
        """Move time forward (never back)."""
        self.t = max(self.t, float(t))

    def pending(self) -> int:
        return len(self._heap)


class RealTimeScheduler:
    """:class:`Scheduler` on an asyncio loop and the wall clock (``dusty sim up``)."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None,
                 clock: Callable[[], float] = time.time):
        self.loop = loop or asyncio.get_running_loop()
        self.clock = clock

    def now(self) -> float:
        return self.clock()

    def call_at(self, when: float, fn: Callable[[], None]) -> None:
        self.loop.call_later(max(0.0, when - self.clock()), fn)

    def run_coro(self, coro: Coroutine[Any, Any, Any]) -> None:
        self.loop.create_task(coro)


class SuspendedError(RuntimeError):
    """A coroutine driven by :func:`run_now` tried to wait for something."""


def run_now(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run ``coro`` to completion right here, without an event loop, and return its value.

    Only for coroutines that never suspend (``SimRadio``'s methods, the world's
    event handlers). If one does suspend (it awaited a sleep or real I/O), it is
    closed and :class:`SuspendedError` is raised rather than hanging or silently
    dropping the rest of its work."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    coro.close()
    raise SuspendedError("a simulated coroutine tried to suspend; the virtual world cannot wait")


__all__ = ["RealTimeScheduler", "Scheduler", "SuspendedError", "T0", "VirtualClock", "run_now"]
