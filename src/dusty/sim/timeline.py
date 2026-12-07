"""What happened in a simulation, as a list of :class:`Event`, and how to print it.

Every part of the simulator records into one :class:`Timeline`: the air (who
transmitted, who heard it), the stations (what went up to the relay, what came
down, what was dropped and why) and the forwarder (what crossed). ``dusty sim
demo`` and ``dusty sim up`` print it with :func:`describe`; the tests assert on
the events themselves. Two runs with the same seed give equal timelines.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Iterable

# --- event kinds --------------------------------------------------------------
# on the air (where = mesh)
SAY = "say"                  # a handheld user typed on a channel
DIRECT = "direct"            # a handheld user sent a direct message
TX = "tx"                    # a base station's radio transmitted (a relayed line)
REPEAT = "repeat"            # a repeater re-flooded a packet
HEARD = "heard"              # radios that decoded a packet (one event per wave)
MISSED = "missed"            # radios that never got a packet (loss)
DIRECT_HEARD = "direct_heard"  # the one radio a direct message is for
# at a station (where = mesh, network = the station's network)
UP = "up"                    # sent up to the relay on a bridge topic
VIEW = "view"                # published view-only (a [[view]] channel or a camera line)
KEPT = "kept"                # heard on a channel that is neither bridged nor viewed
DROP_UP = "drop_up"          # heard on a bridged channel, but not sent up (reason)
DOWN = "down"                # a downlink arrived and was queued
DROP_DOWN = "drop_down"      # a downlink was not transmitted (reason)
NOTICE = "notice"            # a relay notice arrived
STATUS = "status"            # the station went online / offline on the bus
# at the relay (where = "relay")
FORWARD = "forward"          # forwarded an uplink to other networks
NOT_FORWARDED = "not_forwarded"  # an uplink went nowhere (reason)
RELAY_NOTICE = "relay_notice"    # the relay sent a notice to a network
# narration
NOTE = "note"

RELAY = "relay"

PRIMARY = frozenset({SAY, DIRECT, TX, NOTE, STATUS})


@dataclass(frozen=True)
class Event:
    t: float                      # clock time (virtual unix seconds in SimWorld)
    where: str                    # mesh name, or "relay"
    kind: str
    who: str = ""                 # radio name (air events), network (station/relay events)
    text: str = ""                # message text without the "Name: " prefix
    sender: str = ""              # who wrote the message
    channel: str = ""
    to: tuple[str, ...] = ()      # receivers / target networks
    network: str = ""             # the station's network (station events, TX)
    origin: str = ""              # the network that first heard a relayed message
    bridge: str = ""
    reason: str = ""
    airtime: float = 0.0          # seconds on air (SAY, DIRECT, TX, REPEAT)
    detail: str = ""


class Timeline(list):
    """A list of events plus listeners (``sinks``) called for each new one."""

    def __init__(self, events: Iterable[Event] = ()):
        super().__init__(events)
        self.sinks: list[Callable[[Event], None]] = []

    def add(self, ev: Event) -> Event:
        self.append(ev)
        for sink in list(self.sinks):
            sink(ev)
        return ev

    def of(self, *kinds: str, **match) -> list[Event]:
        """Events of these kinds whose fields equal ``match`` (e.g. ``network="bravo"``)."""
        return [e for e in self if (not kinds or e.kind in kinds)
                and all(getattr(e, k) == v for k, v in match.items())]


# --- printing ------------------------------------------------------------------

DOWN_REASONS = {
    "invalid": "the relay's message did not check out (bad payload or id)",
    "unknown_bridge": "this station does not bridge that",
    "transmit_off": "this station is receive-only (transmit = false)",
    "own_origin": "it came from this network in the first place",
    "stale": "too old to send (heard more than 2 minutes ago)",
    "radio_down": "the radio is down",
    "duplicate": "already sent or queued (duplicate)",
    "overlap": "this mesh already heard it on the air",
    "queue_full": "the transmit queue is full (oldest dropped)",
    "rate_limited": "rate limit (burst 4, then 12 an hour)",
    "airtime": "airtime limit (1 % of each hour)",
}
UP_REASONS = {
    "own_tx": "it is this station's own transmission",
    "marker": "it starts with [net], the mark of a relayed line",
    "duplicate": "already sent up (duplicate)",
    "invalid": "it cannot be sent as a valid message",
    "not_connected": "the station is offline",
}


def _quote(text: str, limit: int = 90) -> str:
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return f'"{text}"'


def join_names(names: Iterable[str]) -> str:
    names = list(names)
    if not names:
        return "nobody"
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _line(e: Event, relay: str = "relay") -> str:
    who_said = f"{e.sender}: {e.text}" if e.sender else e.text
    if e.kind == SAY:
        return f"{e.who} on #{e.channel}: {_quote(e.text)}"
    if e.kind == DIRECT:
        return f"{e.who} sends a direct message to {join_names(e.to)}: {_quote(e.text)}"
    if e.kind == TX:
        return (f"station {e.network} transmits on #{e.channel}: {_quote(e.text, 110)}"
                f"  ({e.airtime:.2f} s on air)")
    if e.kind == REPEAT:
        return f"{e.who} repeats it ({e.airtime:.2f} s on air)"
    if e.kind == HEARD:
        via = f" via {e.reason}" if e.reason else ""
        return f"heard by {join_names(e.to)}{via}, shown as {_quote(f'{e.who}: {e.text}', 80)}"
    if e.kind == MISSED:
        return f"not heard by {join_names(e.to)} (lost on the air)"
    if e.kind == DIRECT_HEARD:
        return (f"only {join_names(e.to)} receives it; direct messages never reach a station "
                f"or the {relay}")
    if e.kind == UP:
        return f"station {e.network} sends it to the {relay} (bridge {e.bridge})"
    if e.kind == VIEW:
        return f"station {e.network} publishes it view-only on #{e.channel} (never relayed)"
    if e.kind == KEPT:
        return f"stays in {e.where}: #{e.channel} is not a bridged channel"
    if e.kind == DROP_UP:
        return f"station {e.network} does not send it up: {UP_REASONS.get(e.reason, e.reason)}"
    if e.kind == DOWN:
        wait = f"; waits {e.detail} s first, in case another station on {e.where} sends it" \
            if e.detail else ""
        return f"station {e.network} gets {_quote(who_said, 60)} from the {relay}{wait}"
    if e.kind == DROP_DOWN:
        what = f" {_quote(who_said, 60)}" if e.text else ""
        return f"station {e.network} drops{what}: {DOWN_REASONS.get(e.reason, e.reason)}"
    if e.kind == NOTICE:
        other = f" with {e.detail}" if e.detail else ""
        return f"station {e.network} gets a {relay} notice: {e.reason}{other}"
    if e.kind == STATUS:
        return f"station {e.network} is {e.reason}"
    if e.kind == FORWARD:
        return f"{relay} forwards it from {e.who} to {join_names(e.to)} (bridge {e.bridge})"
    if e.kind == NOT_FORWARDED:
        return f"{relay} does not forward it from {e.who}: {e.reason}"
    if e.kind == RELAY_NOTICE:
        return f"{relay} sends {join_names(e.to)} a notice: {e.reason}"
    if e.kind == NOTE:
        return e.detail
    return f"{e.kind} {e.who} {e.text}".strip()


def sim_time(seconds: float) -> str:
    """Simulated time since the start: ``0:03.2``, ``1:02:03.0``."""
    seconds = max(0.0, seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h >= 1:
        return f"{int(h)}:{int(m):02d}:{s:04.1f}"
    return f"{int(m)}:{s:04.1f}"


def wall_time(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def describe(e: Event, start: float | None = None, where_width: int = 6, *,
             relay: str = "relay", relay_where: str = RELAY) -> str:
    """One printable line. ``start`` set: times relative to it; else wall-clock time.
    ``relay`` names what forwards between stations (``sim demo``: its demo forwarder),
    and ``relay_where`` is its short name in the where column."""
    when = sim_time(e.t - start) if start is not None else wall_time(e.t)
    indent = "" if e.kind in PRIMARY else "  "
    where = relay_where if e.where == RELAY else e.where
    return f"{when:>7}  {where:<{where_width}} {indent}{_line(e, relay)}"


__all__ = [
    "DIRECT", "DIRECT_HEARD", "DOWN", "DROP_DOWN", "DROP_UP", "Event", "FORWARD", "HEARD", "KEPT",
    "MISSED", "NOTE", "NOTICE", "NOT_FORWARDED", "RELAY", "RELAY_NOTICE", "REPEAT", "SAY", "STATUS",
    "TX", "Timeline", "UP", "VIEW", "describe", "join_names", "sim_time", "wall_time",
]
