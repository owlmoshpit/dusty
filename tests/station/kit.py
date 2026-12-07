"""Helpers shared by the station tests: ``from station.kit import ...`` (owner: T2).

``tests/`` is on sys.path, and this directory has no ``__init__.py``, so it imports
as the namespace package ``station``.
"""

from __future__ import annotations

import asyncio
import random
import time

from dusty import config, wire
from dusty.radio.base import ChannelMessage, RadioInfo

T0 = 1765100000.0
INFO = RadioInfo(name="BaseStation", freq=910.525, bw=62.5, sf=7, cr=5, tx_power=22, firmware="test")
SF12 = RadioInfo(name="BaseStation", freq=910.525, bw=62.5, sf=12, cr=5, tx_power=22, firmware="test")
DOWN = "dusty/v1/down/alpha/bridge/friends"
NOTICE = "dusty/v1/notice/alpha"

BASE = {
    "network": "alpha",
    "bridge": [{"name": "friends", "channel": "dusty"}],
    "view": [{"channel": "Family"}],
    "sensor": [{"name": "GardenSensor", "every_minutes": 30}],
}

# Downlinks go out at once: no wait, no jitter (runner tests on real time).
FAST = {"tx_delay_s": 0.0, "tx_jitter_s": 0.0}


class Clock:
    """A virtual clock: ``clock()`` reads it, ``advance(s)`` moves it."""

    def __init__(self, t: float = T0):
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += seconds
        return self.t


def make_cfg(limits: dict | None = None, relay: dict | None = None, **top) -> config.StationConfig:
    d = {**BASE, **top}
    if limits:
        d["limits"] = limits
    if relay:
        d["relay"] = relay
    return config.from_dict(d)


def make_core(clock, cfg=None, info=INFO, store=None, seed=0, **limits):
    from dusty.station import MemoryStore, StationCore

    cfg = cfg or make_cfg(limits=limits or None)
    return StationCore(cfg, info, clock, store=store if store is not None else MemoryStore(),
                       rng=random.Random(seed))


def heard(channel="dusty", sender="Bob", text="hello", ts=T0 - 5, at=T0, path_len=1, idx=1):
    return ChannelMessage(channel_idx=idx, channel_name=channel, sender=sender, text=text,
                          sender_timestamp=int(ts), path_len=path_len, heard_at=at)


def env(text="at the trailhead", sender="Bob", origin="bravo", bridge="friends", sent_at=None,
        heard_at=T0):
    """An envelope as the relay would forward it; ``heard_at`` is the origin's clock."""
    heard_at = int(heard_at)
    return wire.Envelope.create(origin, bridge, sender, text,
                                heard_at - 2 if sent_at is None else int(sent_at), heard_at, 1)


def drain(core, clock, until: float):
    """Run the core on the virtual clock up to ``until`` the way a simulator would:
    jump to next_wakeup(), tick, collect the actions. Returns (time, action) pairs."""
    out = []
    for _ in range(100000):
        wake = core.next_wakeup()
        if wake is None or wake > until:
            clock.t = max(clock.t, until)
            return out + [(clock.t, a) for a in core.tick()]
        clock.t = max(clock.t, wake)
        out += [(clock.t, a) for a in core.tick()]
    raise AssertionError("next_wakeup() did not advance: the simulator would spin")


def transmits(actions):
    from dusty.station import Transmit
    return [a for a in actions if isinstance(a, Transmit)]


def publishes(actions, prefix=""):
    from dusty.station import Publish
    return [a for a in actions if isinstance(a, Publish) and a.topic.startswith(prefix)]


async def until(pred, timeout: float = 5.0, step: float = 0.01) -> bool:
    """Wait (real time) until ``pred()`` is true."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(step)
    return bool(pred())
