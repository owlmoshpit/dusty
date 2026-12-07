"""``SimWorld``: several simulated meshes, real station cores, one bus, a forwarder.

Everything runs in one thread on a :class:`~dusty.sim.clock.VirtualClock`:

* each mesh has a :class:`~dusty.sim.air.SimAir`, handheld users and one or more
  base stations;
* each station is T2's real :class:`~dusty.station.core.StationCore` with a
  :class:`~dusty.sim.radio.SimRadio`, logged in to one
  :class:`~dusty.bus.InMemoryBroker` as its network, with the reference ACL
  (``contracts/relay/acl``) enforced;
* a forwarder (by default the demo :class:`~dusty.sim.forwarder.LoopbackForwarder`;
  in phase B the private ``RelayCore``) is logged in as ``relay``.

:meth:`SimWorld.run_until` jumps from one due thing to the next: a packet
arriving, a scripted action, or a station's ``next_wakeup()`` (the clock
contract in docs/design/station.md). An hour of rate limiting takes
milliseconds, and two runs with the same seed give the same timeline.

    world = SimWorld(seed=1)
    alpha, bravo = world.add_mesh("alpha"), world.add_mesh("bravo")
    world.add_station(alpha); world.add_station(bravo)
    ann, bob = world.add_user(alpha, "Ann"), world.add_user(bravo, "Bob")
    world.at(0, lambda: ann.say("dusty", "hello"))
    world.run_for(60)
    world.timeline.of("tx")          # bravo's station sent "[alpha] Ann: hello"

docs/design/sim.md describes the model and the forwarder seam.
"""

from __future__ import annotations

import collections
import json
import random
from typing import Callable, Iterable

from .. import config as _config
from .. import contracts_dir, topics, wire
from ..bus import BusMessage, InMemoryBroker, InMemoryBus
from ..radio.base import ChannelMessage, TelemetryReading
from ..station import MemoryStore, Publish, RequestReadings, StationCore, Transmit
from . import timeline as tl
from .air import MeshSettings, SimAir
from .clock import T0, VirtualClock, run_now
from .forwarder import RELAY_LOGIN, ForwarderAgent, LoopbackForwarder
from .radio import DEFAULT_CHANNELS, SimRadio

FORWARDER_TICK_S = 60.0          # tick a forwarder without next_wakeup() this often
MAX_STEPS_AT_ONE_TIME = 100_000  # more steps than this without time moving = a spin
SIM_RELAY_HOST = "hub.example.org"   # only marks the config as "relay enabled"
VIEWER_LOGIN = "viewer"

ForwarderFactory = Callable[["SimWorld"], object]


class SimMesh:
    """One mesh: its air, its users (handhelds) and its stations."""

    def __init__(self, world: "SimWorld", name: str, air: SimAir):
        self.world = world
        self.name = name
        self.air = air
        self.users: dict[str, SimRadio] = {}
        self.stations: list[SimStation] = []

    def user(self, name: str) -> SimRadio:
        return self.users[name]

    def __repr__(self) -> str:
        return f"SimMesh({self.name!r}, users={list(self.users)}, stations={[s.network for s in self.stations]})"


class SimStation:
    """A base station in the world: a real ``StationCore`` on a ``SimRadio`` and an
    ``InMemoryBus`` client. It carries out the core's actions the way the real
    runner does, and records what happened (and why) in the world's timeline."""

    def __init__(self, world: "SimWorld", mesh: SimMesh, cfg: _config.StationConfig,
                 radio: SimRadio, rng: random.Random):
        self.world = world
        self.mesh = mesh
        self.cfg = cfg
        self.network = cfg.network
        self.radio = radio
        self.rng = rng
        self.store = MemoryStore()
        self.core: StationCore | None = None
        self.bus: InMemoryBus | None = None

    # ------------------------------------------------------------------ wiring
    def start(self, broker: InMemoryBroker) -> None:
        info = run_now(self.radio.info())
        self.core = StationCore(self.cfg, info, self.world.clock, store=self.store, rng=self.rng)
        self.bus = broker.client(self.network, self.network, self.world.password(self.network))
        topic, payload = self.core.will()
        self.bus.set_will(topic, payload, retain=True, qos=1)
        for pattern in self.core.subscriptions():
            self.bus.subscribe(pattern, self._on_bus)
        self.bus.on_connect(lambda: self._call(self.core.on_connected))
        run_now(self.radio.start(self._on_radio_event))
        self.bus.connect()

    @property
    def online(self) -> bool:
        return bool(self.bus and self.bus.is_connected())

    def next_wakeup(self) -> float | None:
        return self.core.next_wakeup() if self.core else None

    def tick(self) -> None:
        self._call(self.core.tick)

    # ------------------------------------------------------------------ inputs
    async def _on_radio_event(self, ev) -> None:
        if isinstance(ev, ChannelMessage):
            self._call(self.core.on_heard, ev, heard=ev)
        elif isinstance(ev, TelemetryReading):
            self._call(self.core.on_telemetry, ev)

    def _on_bus(self, msg: BusMessage) -> None:
        env = None
        try:
            if topics.parse(msg.topic).kind == topics.DOWN_BRIDGE:
                env = wire.from_json(msg.payload, verify_ids=False)
        except (topics.TopicError, wire.WireError):
            pass
        self._call(self.core.on_bus_message, msg.topic, msg.payload, env=env)

    # ------------------------------------------------------------------ actions
    def _execute(self, actions: list) -> None:
        for a in actions:
            if isinstance(a, Publish):
                # recorded before publishing: in-memory delivery is synchronous, so what the
                # forwarder and the other stations do with it lands in the timeline after this
                if self.bus.is_connected():
                    self._note_publish(a)
                ok = self.bus.publish(a.topic, a.payload, retain=a.retain, qos=a.qos)
                if not ok:
                    self._call(lambda a=a: self.core.on_publish_failed(a) or [], publish=a)
            elif isinstance(a, Transmit):
                result = run_now(self.radio.send_channel(a.channel, a.text))
                self._call(self.core.on_sent, a, result)
            elif isinstance(a, RequestReadings):
                reading = run_now(self.radio.request_readings(a.node, ""))
                self._call(self.core.on_readings, a.node, reading)

    def _call(self, fn, *args, heard: ChannelMessage | None = None,
              env: wire.Envelope | None = None, publish: Publish | None = None) -> None:
        """Call a core method, record what changed, carry out the actions."""
        core = self.core
        before = (collections.Counter(core.counters), collections.Counter(core.drops_up),
                  collections.Counter(core.drops_down), collections.Counter(core.notices))
        queued_before = _queued(core)
        actions = fn(*args) or []
        self._record(before, queued_before, actions, heard, env, publish)
        self._execute(actions)

    # ------------------------------------------------------------------ timeline
    def _ev(self, kind: str, **kw) -> None:
        self.world.timeline.add(tl.Event(self.world.clock(), self.mesh.name, kind, who=self.network,
                                         network=self.network, **kw))

    def _record(self, before, queued_before, actions, heard, env, publish) -> None:
        core = self.core
        counters0, up0, down0, notices0 = before
        msg_kw = {}
        if heard is not None:
            msg_kw = {"text": heard.text, "sender": heard.sender, "channel": heard.channel_name}
        elif publish is not None:
            msg_kw = _publish_fields(publish)
        if core.counters["kept_home"] > counters0["kept_home"]:
            self._ev(tl.KEPT, **msg_kw)
        for reason, n in sorted((core.drops_up - up0).items()):
            for _ in range(n):
                self._ev(tl.DROP_UP, reason=reason, **msg_kw)
        if core.counters["queued"] > counters0["queued"] and env is not None:
            wait = next((nb for e, nb in _queued(core) if e.id == env.id), None)
            self._ev(tl.DOWN, text=env.text, sender=env.sender, origin=env.origin, bridge=env.bridge,
                     detail="" if wait is None else f"{max(0.0, wait - self.world.clock()):.1f}")
        dropped = (core.drops_down - down0)
        if dropped:
            sent = {a.id for a in actions if isinstance(a, Transmit)}
            now_ids = {e.id for e, _ in _queued(core)}
            gone = [e for e, _ in queued_before if e.id not in now_ids and e.id not in sent]
            if env is not None and all(e.id != env.id for e, _ in _queued(core)) \
                    and core.counters["queued"] == counters0["queued"]:
                gone.append(env)        # the new downlink itself was refused
            reasons = [r for r, n in sorted(dropped.items()) for _ in range(n)]
            for i, reason in enumerate(reasons):
                e = gone[i] if i < len(gone) else None
                kw = {"text": e.text, "sender": e.sender, "origin": e.origin, "bridge": e.bridge} if e else {}
                self._ev(tl.DROP_DOWN, reason=reason, **kw)
        n_new = sum((core.notices - notices0).values())
        if n_new:
            for n in list(core.last_notices)[-n_new:]:
                self._ev(tl.NOTICE, reason=n.get("kind", ""), detail=n.get("other", ""),
                         bridge=n.get("bridge", ""))

    def _note_publish(self, a: Publish) -> None:
        try:
            t = topics.parse(a.topic)
        except topics.TopicError:
            return
        if t.kind == topics.UP_BRIDGE:
            self._ev(tl.UP, **{**_publish_fields(a), "bridge": t.name})
        elif t.kind == topics.UP_CHAN:
            self._ev(tl.VIEW, **_publish_fields(a))
        elif t.kind == topics.STATUS:
            try:
                state = wire.Status.from_json(a.payload).state
            except wire.WireError:
                state = "?"
            self._ev(tl.STATUS, reason=state)


def _queued(core) -> list[tuple[wire.Envelope, float]]:
    """(envelope, not_before) of the core's transmit queue.

    Reads ``StationCore._queue``: the core has no public accessor for queued
    items, and the timeline wants to say which message a drop was about. If the
    attribute ever goes away, the timeline just loses that detail."""
    try:
        return [(item.env, float(item.not_before)) for item in getattr(core, "_queue", [])]
    except (AttributeError, TypeError, ValueError):   # pragma: no cover - defensive
        return []


def _json(payload: bytes) -> dict:
    try:
        d = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return {}
    return d if isinstance(d, dict) else {}


def _publish_fields(a: Publish) -> dict:
    d = _json(a.payload)
    return {k: str(d.get(k2, "")) for k, k2 in
            (("text", "text"), ("sender", "sender"), ("channel", "channel"), ("bridge", "bridge"))
            if d.get(k2) is not None}


class SimWorld:
    """N meshes, their stations and users, one in-memory broker with the reference
    ACL, a forwarder in the relay's place, and a virtual clock. See the module
    docstring.

    ``seed`` makes every random choice repeatable (loss, the stations' transmit
    jitter). ``forwarder(world) -> Forwarder`` builds what sits in the relay's
    place once all stations are added (default :meth:`LoopbackForwarder.for_world`).
    """

    def __init__(self, seed: int | str = 0, *, forwarder: ForwarderFactory | None = None,
                 start: float = T0):
        self.seed = seed
        self.clock = VirtualClock(start)
        self.timeline = tl.Timeline()
        self.meshes: dict[str, SimMesh] = {}
        self.stations: list[SimStation] = []
        self.forwarder_factory: ForwarderFactory = forwarder or LoopbackForwarder.for_world
        self.broker: InMemoryBroker | None = None
        self.forwarder = None
        self.agent: ForwarderAgent | None = None
        self.started = False

    # ------------------------------------------------------------------ building
    def rng(self, *parts: str) -> random.Random:
        """A random source derived from the seed and ``parts`` (string seeds are
        hashed the same way on every run and machine)."""
        return random.Random(":".join([str(self.seed), *parts]))

    def password(self, login: str) -> str:
        return f"sim-{login}-pw"

    def add_mesh(self, name: str, *, sf: int = 7, bw: float = 62.5, cr: int = 5,
                 freq: float = 910.525, delay_s: float = 0.05, loss: float = 0.0,
                 repeaters: int = 0) -> SimMesh:
        if self.started:
            raise RuntimeError("add meshes before start()")
        if name in self.meshes or name == tl.RELAY:
            raise ValueError(f"mesh name {name!r} is taken")
        air = SimAir(name, self.clock, settings=MeshSettings(freq=freq, bw=bw, sf=sf, cr=cr),
                     rng=self.rng("air", name), timeline=self.timeline, delay_s=delay_s,
                     loss=loss, repeaters=repeaters)
        mesh = SimMesh(self, name, air)
        self.meshes[name] = mesh
        return mesh

    def add_station(self, mesh: SimMesh | str, network: str | None = None, *,
                    radio_name: str = "BaseStation", bridges: Iterable = (("friends", "dusty"),),
                    views: Iterable[str] = (), limits: dict | None = None, transmit: bool = True,
                    channels=DEFAULT_CHANNELS, echo_own: bool = False,
                    rng: random.Random | None = None,
                    config: _config.StationConfig | None = None) -> SimStation:
        """A base station on ``mesh``. ``network`` defaults to the mesh name for the
        first station and ``<mesh><n>`` after that. ``bridges`` are (bridge,
        channel) pairs; ``limits`` override ``[limits]`` keys; ``transmit=False``
        is ``[relay] transmit = false``. Or pass a whole ``config``."""
        if self.started:
            raise RuntimeError("add stations before start()")
        mesh = self.meshes[mesh] if isinstance(mesh, str) else mesh
        if config is None:
            if network is None:
                network = mesh.name if not mesh.stations else f"{mesh.name}{len(mesh.stations) + 1}"
            config = _config.from_dict({
                "network": network,
                "relay": {"host": SIM_RELAY_HOST, "transmit": transmit},
                "bridge": [{"name": b, "channel": c} for b, c in bridges],
                "view": [{"channel": v} for v in views],
                "limits": dict(limits or {}),
            })
        if any(s.network == config.network for s in self.stations):
            raise ValueError(f"network {config.network!r} already has a station")
        radio = SimRadio(mesh.air, radio_name, role="station", channels=channels,
                         network=config.network, echo_own=echo_own)
        st = SimStation(self, mesh, config, radio, rng or self.rng("station", config.network))
        mesh.stations.append(st)
        self.stations.append(st)
        return st

    def add_user(self, mesh: SimMesh | str, name: str, channels=DEFAULT_CHANNELS) -> SimRadio:
        """A handheld on ``mesh`` held by ``name`` (also the radio's node name)."""
        mesh = self.meshes[mesh] if isinstance(mesh, str) else mesh
        radio = SimRadio(mesh.air, name, role="handheld", channels=channels)
        mesh.users[name] = radio
        return radio

    def bridge_members(self) -> dict[str, list[str]]:
        """Bridge name -> networks whose station bridges it, in the order added."""
        out: dict[str, list[str]] = {}
        for st in self.stations:
            for b in st.cfg.bridges:
                out.setdefault(b.name, []).append(st.network)
        return out

    def logins(self) -> dict[str, str]:
        """Broker users: one per station network, plus ``relay`` and ``viewer``."""
        users = {st.network: self.password(st.network) for st in self.stations}
        users[RELAY_LOGIN] = self.password(RELAY_LOGIN)
        users[VIEWER_LOGIN] = self.password(VIEWER_LOGIN)
        return users

    # ------------------------------------------------------------------ running
    def start(self) -> "SimWorld":
        """Create the broker and the forwarder, connect everything. Called by the
        first ``run_*`` if you do not."""
        if self.started:
            return self
        self.started = True
        self.broker = InMemoryBroker(acl=contracts_dir() / "relay" / "acl", users=self.logins())
        self.forwarder = self.forwarder_factory(self)
        bus = self.broker.client(RELAY_LOGIN, RELAY_LOGIN, self.password(RELAY_LOGIN))
        self.agent = ForwarderAgent(self.forwarder, bus, observer=self._observe_forwarder)
        if not self.agent.start():
            raise RuntimeError("the forwarder could not log in to the simulated broker")
        for st in self.stations:
            st.start(self.broker)
        if not callable(getattr(self.forwarder, "next_wakeup", None)):
            self._schedule_forwarder_tick()
        return self

    def _schedule_forwarder_tick(self) -> None:
        def tick() -> None:
            self.agent.tick()
            self.clock.call_later(FORWARDER_TICK_S, tick)
        self.clock.call_later(FORWARDER_TICK_S, tick)

    def now(self) -> float:
        """Simulated seconds since the start."""
        return self.clock.elapsed()

    def at(self, t: float, fn: Callable[[], object]) -> None:
        """Run ``fn`` at ``t`` simulated seconds after the start."""
        self.clock.call_at(self.clock.start + t, lambda: fn())

    def after(self, delay: float, fn: Callable[[], object]) -> None:
        self.clock.call_later(delay, lambda: fn())

    def run_for(self, seconds: float) -> "SimWorld":
        return self.run_until(self.now() + seconds)

    def run_until(self, t: float) -> "SimWorld":
        """Advance to ``t`` simulated seconds after the start, doing everything due on
        the way: queued callbacks (packets, scripted actions) and station ticks. At a
        shared instant, queued callbacks go first (a radio hears before it decides)."""
        self.start()
        end = self.clock.start + t
        same_time_steps = 0
        last_t = self.clock.t
        while True:
            due = self.clock.next_due()
            wake = self._next_wakeup()
            cands = [x for x in (due, wake) if x is not None]
            if not cands or min(cands) > end:
                break
            self.clock.advance_to(min(cands))
            if self.clock.t == last_t:
                same_time_steps += 1
                if same_time_steps > MAX_STEPS_AT_ONE_TIME:
                    raise RuntimeError(f"simulation stuck at t={self.now():.3f}: next_wakeup() does not advance")
            else:
                same_time_steps, last_t = 0, self.clock.t
            if due is not None and (wake is None or due <= wake):
                self.clock.pop()()
            else:
                self._tick_due()
        self.clock.advance_to(end)
        return self

    def _next_wakeup(self) -> float | None:
        wakes = [w for w in (st.next_wakeup() for st in self.stations) if w is not None]
        fw = getattr(self.forwarder, "next_wakeup", None)
        if callable(fw):
            w = fw()
            if w is not None:
                wakes.append(w)
        return max(min(wakes), self.clock.t) if wakes else None

    def _tick_due(self) -> None:
        now = self.clock.t
        for st in self.stations:
            w = st.next_wakeup()
            if w is not None and w <= now:
                st.tick()
        fw = getattr(self.forwarder, "next_wakeup", None)
        if callable(fw):
            w = fw()
            if w is not None and w <= now:
                self.agent.tick()

    # ------------------------------------------------------------------ failure injection
    def drop_station(self, network: str) -> None:
        """The station's Internet goes away (unclean: its last will fires)."""
        st = self.station(network)
        self.broker.drop(st.bus)
        self.timeline.add(tl.Event(self.clock(), st.mesh.name, tl.STATUS, who=network,
                                   network=network, reason="offline"))

    def reconnect_station(self, network: str) -> None:
        self.broker.reconnect(self.station(network).bus)

    # ------------------------------------------------------------------ lookups
    def station(self, network: str) -> SimStation:
        for st in self.stations:
            if st.network == network:
                return st
        raise KeyError(network)

    def mesh(self, name: str) -> SimMesh:
        return self.meshes[name]

    def user(self, name: str) -> SimRadio:
        for mesh in self.meshes.values():
            if name in mesh.users:
                return mesh.users[name]
        raise KeyError(name)

    def transmissions(self, network: str | None = None) -> list[tl.Event]:
        """Station transmissions (relayed lines put on the air), optionally of one network."""
        return [e for e in self.timeline if e.kind == tl.TX and (network is None or e.network == network)]

    def airtime(self, mesh: str) -> dict[str, float]:
        """Seconds on air per radio (repeaters included) on one mesh."""
        return dict(self.meshes[mesh].air.airtime)

    # ------------------------------------------------------------------ forwarder timeline
    def _observe_forwarder(self, topic: str, payload: bytes, actions: list) -> None:
        try:
            t = topics.parse(topic)
        except topics.TopicError:
            return
        now = self.clock()
        if t.kind != topics.UP_BRIDGE:
            return
        d = _json(payload)
        fields = {"text": str(d.get("text", "")), "sender": str(d.get("sender", ""))}
        downs, notices = [], []
        for a in actions:
            try:
                at = topics.parse(a.topic)
            except topics.TopicError:
                continue
            if at.kind == topics.DOWN_BRIDGE:
                downs.append(at.network)
            elif at.kind == topics.NOTICE:
                try:
                    kind = wire.Notice.from_json(a.payload).kind
                except wire.WireError:
                    kind = "?"
                notices.append((at.network, kind))
        if downs:
            self.timeline.add(tl.Event(now, tl.RELAY, tl.FORWARD, who=t.network, to=tuple(downs),
                                       origin=t.network, bridge=t.name, **fields))
        else:
            last = getattr(self.forwarder, "last", None)
            reason = (getattr(last, "reason", "") or getattr(last, "result", "")
                      or "no other network is on that bridge")
            self.timeline.add(tl.Event(now, tl.RELAY, tl.NOT_FORWARDED, who=t.network,
                                       origin=t.network, bridge=t.name, reason=str(reason), **fields))
        for net, kind in notices:
            self.timeline.add(tl.Event(now, tl.RELAY, tl.RELAY_NOTICE, who=t.network, to=(net,),
                                       reason=kind, bridge=t.name))


__all__ = ["FORWARDER_TICK_S", "SimMesh", "SimStation", "SimWorld"]
