"""What :class:`dusty.station.core.StationCore` asks its runner to do.

The core never performs I/O. Each event method returns a list of these actions;
the runner (``dusty.station.runner.Station`` on real time, or the simulator on a
virtual clock) carries them out and reports results back to the core.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Union


@dataclass(frozen=True)
class Publish:
    """Publish ``payload`` on the bus. The topic is always one this station may write."""

    topic: str
    payload: bytes
    retain: bool = False
    qos: int = 0


@dataclass(frozen=True)
class Transmit:
    """Send ``text`` on the local channel ``channel`` now, then call ``core.on_sent(tx, result)``.

    ``tick()`` returns a Transmit only once it is due and every limit has
    passed, so ``not_before <= now`` when the runner receives it: send right
    away. ``not_before`` is when the item became eligible (receive time + delay
    + jitter). The id and the transmitted text are already recorded (dedup and
    own-transmission guards) when this is returned.
    """

    channel: str
    text: str
    not_before: float
    id: str = ""            # envelope id
    ckey: str = ""          # envelope content key
    bridge: str = ""        # relay-side bridge name
    origin: str = ""        # network that heard the message first
    airtime_s: float = 0.0  # estimated time on air, already charged to the budget


@dataclass(frozen=True)
class RequestReadings:
    """Ask sensor ``node`` for telemetry, then call ``core.on_readings(node, reading)``.

    ``password_env`` names the secrets key holding the node's login ("" for none);
    the runner resolves it (the core never sees secrets).
    """

    node: str
    password_env: str = ""


Action = Union[Publish, Transmit, RequestReadings]

__all__ = ["Action", "Publish", "RequestReadings", "Transmit"]
