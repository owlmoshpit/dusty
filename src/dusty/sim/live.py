"""``dusty sim up``: one simulated mesh with a real ``Station`` against a real broker.

PLAN Phase 1b: the owner's real station (``alpha``, a real radio) talks through
the local relay stack to a simulated ``bravo``. :class:`LiveSim` runs, on real
time:

* a :class:`~dusty.sim.air.SimAir` for the mesh (scheduled on the asyncio loop);
* the base station: T2's :class:`~dusty.station.runner.Station` on a
  :class:`~dusty.sim.radio.SimRadio`, logged in to the broker as the network;
* simulated handhelds, created on demand by ``dusty sim say`` through the
  control socket (:mod:`dusty.sim.control`).

Everything that happens is printed as a timeline line.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from pathlib import Path
from typing import Callable

from .. import topics, wire
from ..bus import Bus, BusMessage
from ..config import StationConfig
from ..radio.base import ChannelMessage, channel_key
from ..station import Drop, MemoryStore, Station
from . import control
from . import timeline as tl
from .air import MeshSettings, SimAir
from .clock import RealTimeScheduler
from .radio import SimRadio, check_radio_name

LOCAL_CHANNEL = "Family"      # a channel the simulated mesh has but never bridges


def mesh_channels(cfg: StationConfig) -> list[str]:
    """``Public``, the bridged channels, and one local channel (for trying a
    non-bridged message), without duplicates."""
    out: list[str] = []
    for name in ["Public", *(b.channel for b in cfg.bridges), LOCAL_CHANNEL]:
        if all(channel_key(name) != channel_key(o) for o in out):
            out.append(name)
    return out


class TapBus:
    """A :class:`~dusty.bus.Bus` wrapper that reports what the station publishes
    (``on_up``, on the caller's thread) and receives (``on_down``, on the bus's
    thread). Everything else passes through."""

    def __init__(self, inner: Bus, on_up: Callable[[str, bytes], None],
                 on_down: Callable[[BusMessage], None]):
        self.inner = inner
        self.on_up = on_up
        self.on_down = on_down

    def __getattr__(self, name: str):           # last_error and friends
        return getattr(self.inner, name)

    def set_will(self, topic, payload, retain=True, qos=1) -> None:
        self.inner.set_will(topic, payload, retain=retain, qos=qos)

    def connect(self, timeout: float = 10.0) -> bool:
        return self.inner.connect(timeout)

    def close(self) -> None:
        self.inner.close()

    def is_connected(self) -> bool:
        return self.inner.is_connected()

    def publish(self, topic, payload, retain=False, qos=0) -> bool:
        ok = self.inner.publish(topic, payload, retain=retain, qos=qos)
        if ok:
            self.on_up(topic, payload.encode("utf-8") if isinstance(payload, str) else bytes(payload))
        return ok

    def subscribe(self, pattern, callback) -> None:
        def tapped(msg: BusMessage) -> None:
            self.on_down(msg)
            callback(msg)
        self.inner.subscribe(pattern, tapped)

    def on_connect(self, callback) -> None:
        self.inner.on_connect(callback)


class TapRadio:
    """A radio wrapper that shows every radio event to ``on_event_seen`` before the
    station gets it. Everything else passes through to the inner radio."""

    def __init__(self, inner, on_event_seen: Callable[[object], None]):
        self.inner = inner
        self.on_event_seen = on_event_seen

    def __getattr__(self, name: str):
        return getattr(self.inner, name)

    async def start(self, on_event) -> None:
        async def tapped(ev) -> None:
            self.on_event_seen(ev)
            await on_event(ev)
        await self.inner.start(tapped)


class LiveSim:
    """One simulated mesh and its real ``Station`` on real time. ``await run(stop)``.

    ``bus`` is the station's connection (an ``MqttBus`` logged in as the
    network, or an ``InMemoryBus`` in tests). ``socket``: the control socket
    path (None: no control socket). ``out`` gets each timeline line.
    ``station_kwargs`` go to ``Station`` (tests shorten its timers).
    """

    def __init__(self, cfg: StationConfig, bus: Bus, *, socket: Path | None = None,
                 radio_name: str = "BaseStation", settings: MeshSettings | None = None,
                 out: Callable[[str], None] = print, delay_s: float = 0.05, loss: float = 0.0,
                 repeaters: int = 0, clock: Callable[[], float] = time.time,
                 rng: random.Random | None = None, station_kwargs: dict | None = None):
        self.cfg = cfg
        self.network = cfg.network
        self.bus = bus
        self.socket = socket
        self.radio_name = check_radio_name(radio_name)
        self.settings = settings or MeshSettings()
        self.channels = mesh_channels(cfg)
        self.clock = clock
        self.rng = rng if rng is not None else random.Random()
        self.delay_s, self.loss, self.repeaters = delay_s, loss, repeaters
        self.station_kwargs = dict(station_kwargs or {})
        self.timeline = tl.Timeline()
        self.timeline.sinks.append(lambda e: out(tl.describe(e)))
        self.users: dict[str, SimRadio] = {}
        self.air: SimAir | None = None
        self.radio: SimRadio | None = None
        self.station: Station | None = None
        self.stop_event: asyncio.Event | None = None
        self.serving = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------ running
    async def run(self, stop: asyncio.Event | None = None) -> None:
        loop = self._loop = asyncio.get_running_loop()
        self.stop_event = stop or asyncio.Event()
        self.air = SimAir(self.network, RealTimeScheduler(loop, self.clock), settings=self.settings,
                          rng=self.rng, timeline=self.timeline, delay_s=self.delay_s, loss=self.loss,
                          repeaters=self.repeaters)
        self.radio = SimRadio(self.air, self.radio_name, role="station", channels=self.channels,
                              network=self.network)
        server = None
        if self.socket is not None:
            server = await control.serve(self.socket, self.handle)   # refuses a second sim up
        self.station = Station(self.cfg, TapRadio(self.radio, self._on_radio_event),
                               TapBus(self.bus, self._on_up, self._on_down),
                               store=MemoryStore(), clock=self.clock, rng=self.rng, state_file=False,
                               **self.station_kwargs)
        self.station.core.on_drop = self._on_drop     # the runner's core, on this loop's thread
        self.serving.set()
        try:
            await self.station.run(self.stop_event)
        finally:
            if server is not None:
                server.close()
                await server.wait_closed()
                try:
                    self.socket.unlink()
                except FileNotFoundError:
                    pass

    def stop(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()

    # ------------------------------------------------------------------ control requests
    async def handle(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd == "ping":
            return {"ok": True, "network": self.network, "pid": os.getpid(), "radio": self.radio_name}
        if cmd == "say":
            return self.say(str(req.get("text", "")), sender=str(req.get("sender") or "SimUser"),
                            channel=req.get("channel") or None)
        if cmd == "status":
            return self.status()
        if cmd == "stop":
            self.stop()
            return {"ok": True, "network": self.network}
        return {"ok": False, "error": f"unknown command {cmd!r} (ping, say, status, stop)"}

    def say(self, text: str, *, sender: str = "SimUser", channel: str | None = None) -> dict:
        """A simulated handheld named ``sender`` sends ``text`` on ``channel``
        (default: the first bridged channel)."""
        channel = channel or (self.cfg.bridges[0].channel if self.cfg.bridges else "Public")
        try:
            check_radio_name(sender)
        except ValueError as e:
            return {"ok": False, "error": f"sender: {e}"}
        if sender == self.radio_name:
            return {"ok": False, "error": f"{sender!r} is the base station's own name; the station "
                                          "ignores its own name, so pick another sender"}
        user = self.users.get(sender)
        if user is None:
            user = self.users[sender] = SimRadio(self.air, sender, channels=self.channels)
        if not user.has_channel(channel):
            return {"ok": False, "error": f"no channel {channel!r} on this simulated mesh "
                                          f"(it has {', '.join(self.channels)})"}
        try:
            seconds = user.say(channel, text)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "network": self.network, "sender": sender, "channel": channel,
                "airtime_s": round(seconds, 3)}

    def status(self) -> dict:
        core = self.station.core
        return {
            "ok": True, "network": self.network, "pid": os.getpid(), "radio": self.radio_name,
            "bus_connected": bool(self.bus.is_connected()), "channels": list(self.channels),
            "users": list(self.users), "radio_state": core.radio_state,
            "counters": dict(core.counters), "drops_up": dict(core.drops_up),
            "drops_down": dict(core.drops_down), "notices": dict(core.notices),
            "station_sent": [s.text for s in self.radio.sent],
            "airtime_s": {k: round(v, 3) for k, v in self.air.airtime.items()},
            "heard": {name: r.heard_lines()[-20:] for name, r in self.users.items()},
        }

    # ------------------------------------------------------------------ timeline
    def _ev(self, kind: str, **kw) -> None:
        self.timeline.add(tl.Event(self.clock(), self.network, kind, who=self.network,
                                   network=self.network, **kw))

    def _on_up(self, topic: str, payload: bytes) -> None:
        try:
            t = topics.parse(topic)
            d = json.loads(payload)
        except (topics.TopicError, ValueError, UnicodeDecodeError):
            return
        if not isinstance(d, dict):
            return
        if t.kind == topics.UP_BRIDGE:
            self._ev(tl.UP, bridge=t.name, text=str(d.get("text", "")), sender=str(d.get("sender", "")))
        elif t.kind == topics.UP_CHAN:
            self._ev(tl.VIEW, channel=str(d.get("channel", "")), text=str(d.get("text", "")),
                     sender=str(d.get("sender", "")))
        elif t.kind == topics.STATUS:
            self._ev(tl.STATUS, reason=str(d.get("state", "?")))

    def _on_down(self, msg: BusMessage) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._record_down, msg)
        except RuntimeError:        # loop closed
            pass

    def _record_down(self, msg: BusMessage) -> None:
        try:
            t = topics.parse(msg.topic)
        except topics.TopicError:
            return
        if t.kind == topics.DOWN_BRIDGE:
            try:
                env = wire.from_json(msg.payload, verify_ids=False)
            except wire.WireError:
                self._ev(tl.DOWN, bridge=t.name, text="(not a valid envelope)")
                return
            self._ev(tl.DOWN, bridge=t.name, text=env.text, sender=env.sender, origin=env.origin)
        elif t.kind == topics.NOTICE:
            try:
                n = wire.Notice.from_json(msg.payload)
            except wire.WireError:
                return
            self._ev(tl.NOTICE, reason=n.kind, detail=n.other, bridge=n.bridge)

    def _on_drop(self, d: Drop) -> None:
        if d.direction == "up":
            self._ev(tl.DROP_UP, reason=d.reason, text=d.text, sender=d.sender, channel=d.channel)
        else:
            self._ev(tl.DROP_DOWN, reason=d.reason, text=d.text, sender=d.sender, origin=d.origin,
                     bridge=d.bridge)

    def _on_radio_event(self, ev) -> None:
        """A channel the station neither bridges nor shows: the message stays home."""
        if isinstance(ev, ChannelMessage) and self.cfg.bridge_for_channel(ev.channel_name) is None \
                and self.cfg.view_for_channel(ev.channel_name) is None:
            self._ev(tl.KEPT, channel=ev.channel_name, text=ev.text, sender=ev.sender)


__all__ = ["LOCAL_CHANNEL", "LiveSim", "TapBus", "TapRadio", "mesh_channels"]
