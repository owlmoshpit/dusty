"""The forwarder seam, and the public demo forwarder.

The relay server is private (``dusty-relay``). The simulator only needs
*something* in the relay's place that reads uplinks and publishes downlinks, so
it takes a pluggable :class:`Forwarder`:

* :class:`LoopbackForwarder` (here, public): the smallest thing that lets two
  meshes talk. **It is a demo forwarder, not a relay**: no logins of its own,
  no membership policy, no dedup, no overlap detection, no rate limit, no
  notices. Never deploy it.
* The private ``RelayCore`` (phase B) plugs into the same seam unchanged: it has
  the same ``on_message(topic, payload, retain=False)`` and ``tick()`` methods
  and returns objects with ``topic``, ``payload``, ``retain`` and ``qos``.

:class:`ForwarderAgent` connects any forwarder to a :class:`~dusty.bus.Bus`
under the ``relay`` login: an ``InMemoryBus`` in ``SimWorld``, or an
``MqttBus`` against a real broker in tests. Nothing in this repo imports the
private relay.
"""

from __future__ import annotations

import collections
import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from .. import topics, wire
from ..bus import Bus, BusMessage

log = logging.getLogger("dusty.sim")

# What a forwarder without its own ``subscriptions`` gets (the private relay's set).
DEFAULT_SUBSCRIPTIONS: tuple[str, ...] = (topics.ALL_UP_BRIDGE, topics.ALL_STATUS)
RELAY_LOGIN = "relay"


class Forwarder(Protocol):
    """What sits in the relay's place. Called from one thread at a time.

    Optional attributes: ``subscriptions`` (topic filters; default
    :data:`DEFAULT_SUBSCRIPTIONS`) and ``next_wakeup() -> float | None`` (when
    ``tick`` next has work; without it ``SimWorld`` ticks every minute)."""

    def on_message(self, topic: str, payload: bytes, retain: bool = False) -> list[Any]:
        """A message on a subscribed topic. Returns what to publish: objects with
        ``topic``, ``payload``, ``retain`` and ``qos``."""
        ...

    def tick(self) -> list[Any]:
        """Time passed. Returns what to publish (often nothing)."""
        ...


@dataclass(frozen=True)
class Forward:
    """One publish a forwarder asks for (same shape as the relay's own actions)."""

    topic: str
    payload: bytes
    retain: bool = False
    qos: int = 1


class LoopbackForwarder:
    """DEMO ONLY: copies each bridge uplink to the other members of that bridge.

    For ``dusty/v1/up/<net>/bridge/<b>`` it overwrites the envelope's ``origin``
    with ``<net>`` from the topic (the id is not recomputed, so a forged origin
    fails the receiving station's id check) and publishes the result to
    ``dusty/v1/down/<other>/bridge/<b>`` for every other network listed in
    ``members[b]``. It does nothing else.

    MQTT cannot tell a client who is subscribed to what, so ``members``
    (bridge name to network names) is given explicitly; ``SimWorld`` derives
    it from its stations' ``[[bridge]]`` sections (:meth:`for_world`).
    """

    subscriptions: tuple[str, ...] = (topics.ALL_UP_BRIDGE,)

    def __init__(self, members: Mapping[str, Iterable[str]]):
        self.members = {b: tuple(dict.fromkeys(nets)) for b, nets in members.items()}
        self.counters: collections.Counter[str] = collections.Counter()

    @classmethod
    def for_world(cls, world) -> "LoopbackForwarder":
        """The ``SimWorld`` forwarder factory."""
        return cls(world.bridge_members())

    def on_message(self, topic: str, payload: bytes, retain: bool = False) -> list[Forward]:
        try:
            t = topics.parse(topic)
        except topics.TopicError:
            self.counters["ignored"] += 1
            return []
        if t.kind != topics.UP_BRIDGE:
            self.counters["ignored"] += 1
            return []
        try:
            env = wire.from_json(payload, verify_ids=False).with_origin(t.network)
        except wire.WireError:
            self.counters["invalid"] += 1
            return []
        data = env.to_bytes()
        out = [Forward(topics.down_bridge(net, t.name), data)
               for net in self.members.get(t.name, ()) if net != t.network]
        self.counters["forwarded" if out else "no_recipients"] += 1
        return out

    def tick(self) -> list[Forward]:
        return []


class ForwarderAgent:
    """Runs a :class:`Forwarder` on a bus: subscribe, feed it, publish what it returns.

    ``observer(topic, payload, actions)`` sees every handled message and the
    publishes it caused (the simulator's timeline uses it). Thread-safe: an
    ``MqttBus`` calls back on paho's thread."""

    def __init__(self, forwarder: Forwarder, bus: Bus, *,
                 observer: Callable[[str, bytes, list], None] | None = None):
        self.forwarder = forwarder
        self.bus = bus
        self.observer = observer
        self.published = 0
        self.publish_failed = 0
        self._lock = threading.RLock()
        subs: Sequence[str] = getattr(forwarder, "subscriptions", None) or DEFAULT_SUBSCRIPTIONS
        for pattern in subs:
            bus.subscribe(pattern, self._on_message)

    def start(self, timeout: float = 10.0) -> bool:
        return self.bus.connect(timeout)

    def stop(self) -> None:
        self.bus.close()

    def tick(self) -> None:
        with self._lock:
            actions = list(self.forwarder.tick())
            self._publish(actions)

    def _on_message(self, msg: BusMessage) -> None:
        with self._lock:
            actions = list(self.forwarder.on_message(msg.topic, msg.payload, retain=msg.retain))
            if self.observer is not None:
                try:
                    self.observer(msg.topic, msg.payload, actions)
                except Exception:  # noqa: BLE001 - observing must never stop forwarding
                    log.exception("forwarder observer failed")
            self._publish(actions)

    def _publish(self, actions: list) -> None:
        for a in actions:
            if self.bus.publish(a.topic, a.payload, retain=a.retain, qos=a.qos):
                self.published += 1
            else:
                self.publish_failed += 1


__all__ = ["DEFAULT_SUBSCRIPTIONS", "Forward", "Forwarder", "ForwarderAgent", "LoopbackForwarder",
           "RELAY_LOGIN"]
