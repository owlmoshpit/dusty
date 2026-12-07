"""The station's policy: a synchronous, clock-injected state machine.

``StationCore`` turns events (a message heard on air, a message from the relay,
a tick of the clock) into :mod:`actions <dusty.station.actions>`. It does no
I/O, starts no tasks and never reads the wall clock: time comes from
``now_fn``, randomness from ``rng`` and persistence from a
:class:`~dusty.station.store.TxStore`. That lets the simulator run it on a
virtual clock, and the real runner (``dusty.station.runner.Station``) on real
time with a real radio and broker.

The rules are PLAN §3.5-3.7 and docs/design/interfaces.md §11. The API, every
counter and every drop reason are documented in docs/design/station.md.
"""

from __future__ import annotations

import collections
import hashlib
import logging
import math
import random
from dataclasses import asdict, dataclass
from typing import Callable

from .. import airtime, topics, wire
from ..config import BridgeConfig, StationConfig
from ..radio.base import ChannelMessage, RadioInfo, SendResult, TelemetryReading, channel_key
from .actions import Action, Publish, RequestReadings, Transmit
from .limits import HOUR_S, AirtimeWindow, TokenBucket
from .lines import default_patterns
from .store import MemoryStore, TxRecord, TxStore

log = logging.getLogger("dusty.station")

SENSOR_STAGGER_S = 20.0       # first polls of several sensors are this far apart
PRUNE_EVERY_S = 600.0         # how often old records are forgotten
MAX_OVERLAP_KEYS = 5000       # bound on remembered heard ckeys / echoes
MIN_ECHO_PREFIX = 16          # truncated echo lines compare on at least this many characters

# Drop reasons, uplink (counted in StationCore.drops_up).
UP_OWN_TX = "own_tx"                # our own transmission reported back, or sender == our radio name
UP_MARKER = "marker"                # text starts with "[net] ": relayed (or imitates it); never sent up
UP_DUPLICATE = "duplicate"          # heard dedup LRU hit
UP_INVALID = "invalid"              # could not build a valid payload (e.g. empty text)
UP_NOT_CONNECTED = "not_connected"  # the bus refused the publish (disconnected)

# Drop reasons, downlink (counted in StationCore.drops_down); "send_<reason>" for radio failures.
DOWN_INVALID = "invalid"
DOWN_UNKNOWN_BRIDGE = "unknown_bridge"
DOWN_TRANSMIT_OFF = "transmit_off"
DOWN_OWN_ORIGIN = "own_origin"
DOWN_STALE = "stale"
DOWN_RADIO_DOWN = "radio_down"
DOWN_DUPLICATE = "duplicate"
DOWN_OVERLAP = "overlap"
DOWN_QUEUE_FULL = "queue_full"
DOWN_RATE_LIMITED = "rate_limited"
DOWN_AIRTIME = "airtime"


@dataclass
class _Queued:
    env: wire.Envelope
    bridge: BridgeConfig
    text: str              # the on-air string, already truncated
    airtime_s: float
    received_at: float
    not_before: float
    expires_at: float
    blocked_by: str = ""   # the limit that held it back last time it was due


class StationCore:
    """See the module docstring and docs/design/station.md.

    ``config``: the validated station config. ``radio_info``: the radio's
    settings and name, or None while the radio is not up (the runner calls
    :meth:`on_radio` when it is). ``now_fn``: unix seconds. ``store``: where
    transmitted ids live (default: in memory). ``rng``: jitter source.
    ``camera_patterns``: compiled lines.toml uplink patterns (default: the
    contract's).
    """

    def __init__(self, config: StationConfig, radio_info: RadioInfo | None,
                 now_fn: Callable[[], float], *, store: TxStore | None = None,
                 rng: random.Random | None = None, camera_patterns=None):
        self.cfg = config
        self.net = config.network
        self.lim = config.limits
        self.now = now_fn
        self.store: TxStore = store if store is not None else MemoryStore()
        self.rng = rng if rng is not None else random.Random()
        self.patterns = default_patterns() if camera_patterns is None else tuple(camera_patterns)
        self.radio_info = radio_info
        self.radio_state = "up" if radio_info is not None else "unknown"

        t0 = self.now()
        self.started_at = t0
        self.counters: collections.Counter[str] = collections.Counter()
        self.drops_up: collections.Counter[str] = collections.Counter()
        self.drops_down: collections.Counter[str] = collections.Counter()
        self.notices: collections.Counter[str] = collections.Counter()
        self.last_notices: collections.deque[dict] = collections.deque(maxlen=20)
        self.last_status: dict | None = None
        self.last_tx_count: int | None = None

        self._heard: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._own_tx: collections.deque[tuple[float, str]] = collections.deque()
        self._heard_ckeys: dict[str, float] = {}
        self._echoes: collections.deque[tuple[float, str, str]] = collections.deque()
        self._queue: list[_Queued] = []
        self._buckets = {b.name: TokenBucket(self.lim.tx_burst, self.lim.tx_per_hour, t0)
                         for b in config.bridges}
        self._airtime = AirtimeWindow(self.lim.airtime_pct / 100.0 * HOUR_S)
        self._last_tx_at = -math.inf
        self._next_poll = {s.name: t0 + i * SENSOR_STAGGER_S for i, s in enumerate(config.sensors)}
        self._polling: set[str] = set()
        self._last_prune = t0
        self._restore(t0)

    # ------------------------------------------------------------------ wiring helpers
    def subscriptions(self) -> list[str]:
        """Topic filters to subscribe; route what arrives to :meth:`on_bus_message`."""
        return topics.station_subscriptions(self.net)

    def will(self) -> tuple[str, bytes]:
        """(topic, payload) for ``bus.set_will(topic, payload, retain=True, qos=1)``."""
        return topics.status(self.net), wire.Status.will().to_bytes()

    # ------------------------------------------------------------------ uplink
    def on_heard(self, msg: ChannelMessage) -> list[Action]:
        """A channel message the radio heard. Returns the publishes it causes (0 or 1)."""
        now = self.now()
        self.counters["heard"] += 1
        bridge = self.cfg.bridge_for_channel(msg.channel_name)
        view = None if bridge else self.cfg.view_for_channel(msg.channel_name)
        if bridge is None and view is None:
            self.counters["kept_home"] += 1
            return []
        if self._is_own(msg, now):
            return self._drop_up(UP_OWN_TX, msg)
        if bridge is None:
            return self._view(msg)
        if wire.has_marker(msg.text):
            # another station's relayed line (or a hand-typed imitation): never up,
            # but remember it so we do not transmit the same line again (overlap)
            self._remember_echo(now, msg.channel_name, msg.text)
            return self._drop_up(UP_MARKER, msg)
        heard_at = int(msg.heard_at)
        self._remember_ckey(wire.content_key(msg.sender, msg.sender_timestamp, msg.text, heard_at), now)
        if any(p.match(msg.text) for p in self.patterns):
            self.counters["camera_line"] += 1
            return self._view(msg)
        try:
            env = wire.Envelope.create(self.net, bridge.name, msg.sender, msg.text,
                                       msg.sender_timestamp, heard_at, msg.path_len or 0)
        except wire.WireError:
            return self._drop_up(UP_INVALID, msg)
        if not self._first_time(env.id):
            return self._drop_up(UP_DUPLICATE, msg)
        self.counters["up_bridge"] += 1
        return [self._publish(topics.up_bridge(self.net, bridge.name), env.to_bytes(), qos=1)]

    def on_telemetry(self, reading: TelemetryReading) -> list[Action]:
        """Telemetry the radio pushed. Published only for nodes listed under [[sensor]]."""
        if not any(s.name == reading.node for s in self.cfg.sensors):
            self.counters["telemetry_kept_home"] += 1
            return []
        return self._sensor(reading)

    def on_readings(self, node: str, reading: TelemetryReading | None) -> list[Action]:
        """The answer to a :class:`RequestReadings` (None: the node did not answer)."""
        self._polling.discard(node)
        if reading is None:
            self.counters["sensor_silent"] += 1
            return []
        return self._sensor(reading)

    # ------------------------------------------------------------------ downlink
    def on_bus_message(self, topic: str, payload: bytes) -> list[Action]:
        """Anything that arrived on :meth:`subscriptions`: downlinks and notices."""
        try:
            t = topics.parse(topic)
        except topics.TopicError:
            self.counters["bus_ignored"] += 1
            return []
        if t.network == self.net and t.kind == topics.DOWN_BRIDGE:
            return self.on_downlink(topic, payload)
        if t.network == self.net and t.kind == topics.NOTICE:
            return self.on_notice(topic, payload)
        self.counters["bus_ignored"] += 1
        return []

    def on_downlink(self, topic: str, payload: bytes | str) -> list[Action]:
        """An envelope from the relay on ``down/<net>/bridge/<b>``: validate, then queue.

        Never transmits directly: queued items come out of :meth:`tick`."""
        now = self.now()
        self.counters["downlinks"] += 1
        try:
            t = topics.parse(topic)
        except topics.TopicError:
            return self._drop_down(DOWN_INVALID)
        if t.kind != topics.DOWN_BRIDGE or t.network != self.net:
            return self._drop_down(DOWN_INVALID)
        try:
            env = wire.from_json(payload)
        except wire.WireError as e:
            return self._drop_down(DOWN_INVALID, detail=str(e))
        if env.bridge != t.name:
            return self._drop_down(DOWN_INVALID, env, "bridge in payload differs from topic")
        bridge = self.cfg.bridge_named(t.name)
        if bridge is None:
            return self._drop_down(DOWN_UNKNOWN_BRIDGE, env)
        if not self.cfg.relay.transmit:
            return self._drop_down(DOWN_TRANSMIT_OFF, env)
        if env.origin == self.net:
            return self._drop_down(DOWN_OWN_ORIGIN, env)
        if now - env.heard_at > self.lim.max_age_s:
            return self._drop_down(DOWN_STALE, env)
        if not self._radio_ok():
            return self._drop_down(DOWN_RADIO_DOWN, env)
        if (self.store.has_id(env.id, now - self.lim.downlink_dedup_s)
                or any(q.env.id == env.id for q in self._queue)):
            return self._drop_down(DOWN_DUPLICATE, env)
        if (self.store.has_ckey(env.ckey, now - self.lim.overlap_window_s)
                or any(q.env.ckey == env.ckey for q in self._queue)):
            return self._drop_down(DOWN_DUPLICATE, env, "same content already sent or queued")
        text = wire.format_on_air(env, self._on_air_budget())
        if self._overlaps(env, bridge, text, now):
            return self._drop_down(DOWN_OVERLAP, env)
        item = _Queued(env=env, bridge=bridge, text=text, airtime_s=self._airtime_of(text),
                       received_at=now,
                       not_before=now + self.lim.tx_delay_s + self.rng.uniform(0.0, self.lim.tx_jitter_s),
                       expires_at=min(float(env.heard_at), now) + self.lim.max_age_s)
        ready, reason = self._ready_at(item, now)
        if max(ready, item.not_before) >= item.expires_at:
            return self._drop_down(reason or DOWN_STALE, env, "cannot go out before it is stale")
        if len(self._queue) >= self.lim.queue_max:
            oldest = self._queue.pop(0)
            self._drop_down(DOWN_QUEUE_FULL, oldest.env)
        self._queue.append(item)
        self.counters["queued"] += 1
        return []

    def on_notice(self, topic: str, payload: bytes | str) -> list[Action]:
        """A notice from the relay: counted by kind and logged."""
        now = self.now()
        try:
            t = topics.parse(topic)
            if t.kind != topics.NOTICE or t.network != self.net:
                raise topics.TopicError(topic)
            n = wire.Notice.from_json(payload)
        except (topics.TopicError, wire.WireError):
            self.counters["notice_invalid"] += 1
            return []
        self.notices[n.kind] += 1
        self.last_notices.append({**asdict(n), "received_at": now})
        level = logging.INFO if n.kind == "info" else logging.WARNING
        log.log(level, "relay notice %s: bridge=%s other=%s id=%s %s",
                n.kind, n.bridge or "-", n.other or "-", n.id or "-", n.detail)
        return []

    def on_sent(self, tx: Transmit, result: SendResult) -> list[Action]:
        """The radio's answer to a :class:`Transmit`. Failures are counted; never retried."""
        if result.tx_count_after is not None:
            self.last_tx_count = result.tx_count_after
        if result.ok:
            self.counters["transmitted"] += 1
            log.info("transmitted on %s (%s, %.2f s on air): %s", tx.channel, tx.id, tx.airtime_s, tx.text)
        else:
            reason = result.reason or "error"
            self.drops_down[f"send_{reason}"] += 1
            log.warning("radio refused a transmission on %s (%s): %s", tx.channel, tx.id, reason)
        return []

    # ------------------------------------------------------------------ connection and radio state
    def on_connected(self) -> list[Action]:
        """The bus (re)connected: republish our retained status (the will may have fired)."""
        self.counters["bus_connects"] += 1
        return [self._status("online")]

    def on_radio(self, up: bool, info: RadioInfo | None = None) -> list[Action]:
        """The radio came up (with its info) or went down. Publishes status on a change.
        Going down drops every queued downlink (``radio_down``)."""
        if info is not None:
            self.radio_info = info
        new = "up" if up and self.radio_info is not None else "down"
        changed = new != self.radio_state
        self.radio_state = new
        if new != "up":
            for item in self._queue:
                self._drop_down(DOWN_RADIO_DOWN, item.env)
            self._queue.clear()
        if changed:
            log.info("radio %s", new)
            return [self._status("online")]
        return []

    def on_publish_failed(self, action: Publish) -> None:
        """The runner could not publish (bus disconnected). Uplinks are dropped, not queued."""
        try:
            kind = topics.parse(action.topic).kind
        except topics.TopicError:
            kind = ""
        if kind == topics.STATUS:
            self.counters["status_not_sent"] += 1
        else:
            self.drops_up[UP_NOT_CONNECTED] += 1

    def shutdown(self) -> list[Action]:
        """Clean stop: the retained ``offline`` status to publish before closing the bus."""
        return [self._status("offline")]

    # ------------------------------------------------------------------ time
    def tick(self) -> list[Action]:
        """Release due downlinks within the limits, drop expired ones, and poll sensors."""
        now = self.now()
        self._housekeeping(now)
        out: list[Action] = []
        keep: list[_Queued] = []
        for item in self._queue:
            if now >= item.expires_at:
                self._drop_down(item.blocked_by or DOWN_STALE, item.env)
                continue
            if now >= item.not_before and self._overlaps(item.env, item.bridge, item.text, now):
                self._drop_down(DOWN_OVERLAP, item.env)
                continue
            ready, reason = self._ready_at(item, now)
            when = max(ready, item.not_before)
            if when <= now and self._radio_ok():
                out.append(self._release(item, now))
                continue
            if when >= item.expires_at:
                self._drop_down(reason or DOWN_STALE, item.env, "cannot go out before it is stale")
                continue
            if now >= item.not_before:
                item.blocked_by = reason
            keep.append(item)
        self._queue = keep
        for s in self.cfg.sensors:
            if now >= self._next_poll[s.name]:
                self._next_poll[s.name] = now + s.every_minutes * 60.0
                if self._radio_ok() and s.name not in self._polling:
                    self._polling.add(s.name)
                    out.append(RequestReadings(s.name, s.password_env))
                else:
                    self.counters["sensor_skipped"] += 1
        return out

    def next_wakeup(self) -> float | None:
        """When :meth:`tick` next has something to do (absolute time), or None.

        A value <= now means tick() would act right now. A runner may tick more
        often; it must tick no later than this."""
        now = self.now()
        cands: list[float] = []
        for item in self._queue:
            cands.append(item.expires_at)
            ready, _ = self._ready_at(item, now)
            if math.isfinite(ready):
                cands.append(max(ready, item.not_before))
        cands.extend(self._next_poll.values())
        return min(cands) if cands else None

    # ------------------------------------------------------------------ state for status/logs
    @property
    def queue_length(self) -> int:
        return len(self._queue)

    def snapshot(self) -> dict:
        """Counters, limits and state as plain JSON-able data (the state file)."""
        now = self.now()
        info = asdict(self.radio_info) if self.radio_info else None
        return {
            "network": self.net,
            "at": now,
            "started_at": self.started_at,
            "radio": {"state": self.radio_state, "info": info, "tx_count": self.last_tx_count},
            "status": self.last_status,
            "counters": dict(self.counters),
            "drops_up": dict(self.drops_up),
            "drops_down": dict(self.drops_down),
            "notices": dict(self.notices),
            "last_notices": list(self.last_notices),
            "limits": {
                "transmit": self.cfg.relay.transmit,
                "tx_per_hour": self.lim.tx_per_hour,
                "tx_burst": self.lim.tx_burst,
                "tx_min_interval_s": self.lim.tx_min_interval_s,
                "airtime_pct": self.lim.airtime_pct,
                "airtime_budget_s": self._airtime.budget_s,
                "airtime_used_s": round(self._airtime.used(now), 3),
                "tokens": {name: round(b.available(now), 3) for name, b in self._buckets.items()},
                "queue": len(self._queue),
                "queue_max": self.lim.queue_max,
                "max_age_s": self.lim.max_age_s,
                "tx_last_hour": len(self.store.since(now - HOUR_S)),
                "on_air_budget": self._on_air_budget() if self.radio_info else None,
            },
        }

    # ------------------------------------------------------------------ internals
    def _publish(self, topic: str, payload: bytes, retain: bool = False, qos: int = 0) -> Publish:
        # belt and braces: the broker ACL also refuses other networks' topics
        if not topics.station_may_publish(self.net, topic):
            raise RuntimeError(f"refusing to publish outside this network's topics: {topic}")
        return Publish(topic, payload, retain, qos)

    def _status(self, state: str) -> Publish:
        st = wire.Status(state=state, at=int(self.now()), radio=self.radio_state)
        self.last_status = asdict(st)
        return self._publish(topics.status(self.net), st.to_bytes(), retain=True, qos=1)

    def _radio_ok(self) -> bool:
        return self.radio_state == "up" and self.radio_info is not None

    def _drop_up(self, reason: str, msg: ChannelMessage) -> list[Action]:
        self.drops_up[reason] += 1
        log.debug("not sent up (%s): %s on %r", reason, msg.sender or "?", msg.channel_name)
        return []

    def _drop_down(self, reason: str, env: wire.Envelope | None = None, detail: str = "") -> list[Action]:
        self.drops_down[reason] += 1
        log.debug("downlink dropped (%s) %s %s", reason, env.id if env else "", detail)
        return []

    def _is_own(self, msg: ChannelMessage, now: float) -> bool:
        if self.radio_info is not None and msg.sender and msg.sender == self.radio_info.name:
            return True
        self._expire_own(now)
        return any(text == msg.text for _, text in self._own_tx)

    def _expire_own(self, now: float) -> None:
        while self._own_tx and now - self._own_tx[0][0] > self.lim.own_tx_ttl_s:
            self._own_tx.popleft()

    def _first_time(self, key: str) -> bool:
        if key in self._heard:
            self._heard.move_to_end(key)
            return False
        self._heard[key] = None
        while len(self._heard) > self.lim.heard_dedup_size:
            self._heard.popitem(last=False)
        return True

    def _remember_ckey(self, ckey: str, now: float) -> None:
        self._heard_ckeys[ckey] = now
        if len(self._heard_ckeys) > MAX_OVERLAP_KEYS:
            self._prune_overlap(now)

    def _remember_echo(self, now: float, channel_name: str, text: str) -> None:
        self._echoes.append((now, channel_key(channel_name), text))
        while len(self._echoes) > MAX_OVERLAP_KEYS:
            self._echoes.popleft()

    def _prune_overlap(self, now: float) -> None:
        cutoff = now - self.lim.overlap_window_s
        self._heard_ckeys = {k: t for k, t in self._heard_ckeys.items() if t >= cutoff}
        while len(self._heard_ckeys) > MAX_OVERLAP_KEYS:      # pathological: keep the newest
            self._heard_ckeys.pop(next(iter(self._heard_ckeys)))
        while self._echoes and self._echoes[0][0] < cutoff:
            self._echoes.popleft()

    def _overlaps(self, env: wire.Envelope, bridge: BridgeConfig, text: str, now: float) -> bool:
        """True if this mesh already heard the message on air: its ckey (an original
        heard here too) or the same relayed line from another station on this mesh."""
        t = self._heard_ckeys.get(env.ckey)
        if t is not None and now - t <= self.lim.overlap_window_s:
            return True
        key = channel_key(bridge.channel)
        return any(ck == key and now - te <= self.lim.overlap_window_s and same_on_air(heard, text)
                   for te, ck, heard in self._echoes)

    def _on_air_budget(self) -> int:
        name = self.radio_info.name if self.radio_info else ""
        return max(2, min(self.lim.max_on_air_bytes, wire.on_air_budget(name)))

    def _airtime_of(self, text: str) -> float:
        info = self.radio_info
        assert info is not None
        n = airtime.group_text_packet_len(info.name, text)
        try:
            return airtime.time_on_air(n, sf=info.sf, bw_khz=info.bw, cr=info.cr,
                                       preamble=airtime.MESHCORE_PREAMBLE_ASSUMED)
        except ValueError:
            # radio reported settings outside LoRa's range: count the worst case
            return airtime.time_on_air(n, sf=12, bw_khz=62.5, cr=8,
                                       preamble=airtime.MESHCORE_PREAMBLE_ASSUMED)

    def _ready_at(self, item: _Queued, now: float) -> tuple[float, str]:
        """Earliest time >= now the limits allow ``item`` out, and the limit that binds."""
        when, reason = now, ""
        gap = self._last_tx_at + self.lim.tx_min_interval_s
        if gap > when:
            when, reason = gap, DOWN_RATE_LIMITED
        bucket = self._buckets[item.bridge.name]
        bt = bucket.ready_at(now)
        if bt > when:
            when, reason = bt, DOWN_RATE_LIMITED
        at = self._airtime.ready_at(now, item.airtime_s)
        if at > when:
            when, reason = at, DOWN_AIRTIME
        return when, reason

    def _release(self, item: _Queued, now: float) -> Transmit:
        env = item.env
        self._buckets[item.bridge.name].take(now)
        self._airtime.add(now, item.airtime_s)
        self._last_tx_at = now
        # recorded before the send: a crash mid-send cannot repeat it, and an
        # echo that arrives during the send is already recognised as our own
        self.store.record(TxRecord(env.id, env.ckey, item.bridge.name, now, item.airtime_s))
        self._own_tx.append((now, item.text))
        while len(self._own_tx) > self.lim.own_tx_memory:
            self._own_tx.popleft()
        self.counters["released"] += 1
        return Transmit(channel=item.bridge.channel, text=item.text, not_before=item.not_before,
                        id=env.id, ckey=env.ckey, bridge=item.bridge.name, origin=env.origin,
                        airtime_s=item.airtime_s)

    def _restore(self, now: float) -> None:
        """Rebuild the limits from the last hour of stored transmissions (restart)."""
        records = self.store.since(now - HOUR_S)
        if not records:
            return
        start = records[0].at
        self._buckets = {b.name: TokenBucket(self.lim.tx_burst, self.lim.tx_per_hour, start)
                         for b in self.cfg.bridges}
        for r in records:
            if r.bridge in self._buckets:
                self._buckets[r.bridge].take(r.at, force=True)
            self._airtime.add(r.at, r.airtime_s)
            self._last_tx_at = max(self._last_tx_at, r.at)

    def _housekeeping(self, now: float) -> None:
        if now - self._last_prune < PRUNE_EVERY_S:
            return
        self._last_prune = now
        self._expire_own(now)
        self._prune_overlap(now)
        self.store.prune(now - max(self.lim.downlink_dedup_s, self.lim.overlap_window_s, HOUR_S))

    def _view(self, msg: ChannelMessage) -> list[Action]:
        heard_at = int(msg.heard_at)
        ts = wire.effective_sent_at(msg.sender_timestamp, heard_at)
        key = "view:" + hashlib.sha256(
            f"{channel_key(msg.channel_name)}|{msg.sender}|{ts}|{msg.text}".encode()).hexdigest()[:16]
        if not self._first_time(key):
            return self._drop_up(UP_DUPLICATE, msg)
        try:
            payload = wire.ViewMessage(origin=self.net, channel=msg.channel_name, sender=msg.sender,
                                       text=msg.text, sent_at=msg.sender_timestamp, heard_at=heard_at,
                                       hops=msg.path_len or 0).to_bytes()
        except wire.WireError:
            return self._drop_up(UP_INVALID, msg)
        self.counters["up_chan"] += 1
        return [self._publish(topics.up_chan(self.net, msg.channel_name), payload)]

    def _sensor(self, reading: TelemetryReading) -> list[Action]:
        readings = [r for r in reading.readings
                    if isinstance(r, dict) and isinstance(r.get("type"), str) and "value" in r]
        if not readings:
            self.counters["sensor_empty"] += 1
            return []
        heard_at = int(reading.heard_at) if reading.heard_at >= 1 else int(self.now())
        try:
            payload = wire.SensorMessage(origin=self.net, node=reading.node, readings=readings,
                                         heard_at=heard_at).to_bytes()
        except wire.WireError:
            self.drops_up[UP_INVALID] += 1
            return []
        self.counters["up_sensor"] += 1
        return [self._publish(topics.up_sensor(self.net, reading.node), payload)]


def same_on_air(a: str, b: str) -> bool:
    """True if two on-air lines carry the same relayed message.

    Equal, or one was truncated (ends with ``..``) and the other starts with
    what is left of it. Two stations truncate at different lengths when their
    radio names differ in length (``wire.on_air_budget``)."""
    if a == b:
        return True
    for short, long_ in ((a, b), (b, a)):
        if short.endswith(wire.ELLIPSIS):
            stem = short[: -len(wire.ELLIPSIS)]
            if len(stem) >= MIN_ECHO_PREFIX and long_.startswith(stem):
                return True
    return False


__all__ = [
    "DOWN_AIRTIME", "DOWN_DUPLICATE", "DOWN_INVALID", "DOWN_OVERLAP", "DOWN_OWN_ORIGIN",
    "DOWN_QUEUE_FULL", "DOWN_RADIO_DOWN", "DOWN_RATE_LIMITED", "DOWN_STALE", "DOWN_TRANSMIT_OFF",
    "DOWN_UNKNOWN_BRIDGE", "StationCore", "UP_DUPLICATE", "UP_INVALID", "UP_MARKER",
    "UP_NOT_CONNECTED", "UP_OWN_TX", "same_on_air",
]
