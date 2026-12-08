"""The message bus: a small MQTT-shaped interface with two implementations.

- :class:`MqttBus`: a real broker through paho-mqtt (TCP or WebSocket, TLS on/off,
  username/password, automatic reconnect).
- :class:`InMemoryBroker` / :class:`InMemoryBus`: a broker shared by several
  clients in one process, for the simulator and tests. It honours MQTT
  wildcards, retained messages, last wills and (optionally) a mosquitto
  ``acl_file`` with the same semantics mosquitto 2.1 showed in
  tests/integration/test_broker_parity.py.

Callbacks
    ``callback(msg: BusMessage)``; ``msg.retain`` is True only for a retained
    message delivered because of a (re)subscription. Callbacks may run on any
    thread (paho's network thread for MqttBus; whichever thread is publishing
    for InMemoryBus). They must not block. Asyncio code hands off with
    ``loop.call_soon_threadsafe``. Exceptions in callbacks are logged and
    swallowed (InMemoryBroker also records them in ``broker.errors``).

Sessions are clean: a publish while disconnected is dropped and returns
False, and nothing is queued on the broker for an absent client.
"""

from __future__ import annotations

import collections
import itertools
import logging
import ssl
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Protocol, runtime_checkable

from .topics import is_valid_filter, is_valid_topic, matches

log = logging.getLogger("dusty.bus")

TRANSPORTS = ("tcp", "websockets")


@dataclass(frozen=True)
class BusMessage:
    topic: str
    payload: bytes
    retain: bool = False


MessageCallback = Callable[[BusMessage], None]
ConnectCallback = Callable[[], None]


@runtime_checkable
class Bus(Protocol):
    """What station, relay, viewer and simulator code may use. Nothing else."""

    def set_will(self, topic: str, payload: bytes | str, retain: bool = True, qos: int = 1) -> None:
        """Last will, published by the broker if this client drops without close().
        Call before connect()."""
        ...

    def connect(self, timeout: float = 10.0) -> bool:
        """Start connecting; True once connected, False if not within ``timeout``
        (MqttBus keeps retrying in the background)."""
        ...

    def close(self) -> None:
        """Clean disconnect: the last will is NOT published."""
        ...

    def is_connected(self) -> bool: ...

    def publish(self, topic: str, payload: bytes | str, retain: bool = False, qos: int = 0) -> bool:
        """Send; False if not connected (the message is dropped, never queued).
        ``str`` payloads are sent as UTF-8. A publish the broker's ACL refuses is
        silently dropped by the broker, as in MQTT 3.1.1: this still returns True."""
        ...

    def subscribe(self, pattern: str, callback: MessageCallback) -> None:
        """Deliver messages matching ``pattern`` (MQTT wildcards) to ``callback``.
        Kept across reconnects. May be called before connect()."""
        ...

    def on_connect(self, callback: ConnectCallback) -> None:
        """Call ``callback()`` after every successful (re)connect, after the
        subscriptions are restored. Use it to republish retained status."""
        ...


def _as_bytes(payload: bytes | str) -> bytes:
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return bytes(payload)


# --- ACL (mosquitto acl_file format) ----------------------------------------

ACCESS = ("read", "write", "readwrite", "deny")


class AclError(ValueError):
    pass


class Acl:
    """A mosquitto ``acl_file``: ``user``, ``topic [access] t`` and ``pattern [access] t`` lines.

    Semantics (checked against mosquitto 2.1.2):
    - ``topic`` lines belong to the most recent ``user`` line (before any, to
      anonymous clients); ``pattern`` lines apply to every client, with ``%u``
      replaced by the username and ``%c`` by the client id. A ``%u`` pattern
      never matches an anonymous client.
    - access defaults to ``readwrite``; ``deny`` entries are checked first and win.
    - a subscription is always granted; each delivery (live or retained) is
      checked for ``read`` on the concrete topic, each publish for ``write``.
    """

    def __init__(self) -> None:
        self.anonymous: list[tuple[str, str]] = []
        self.users: dict[str, list[tuple[str, str]]] = {}
        self.patterns: list[tuple[str, str]] = []

    @classmethod
    def from_text(cls, text: str) -> "Acl":
        acl = cls()
        current: list[tuple[str, str]] = acl.anonymous
        for n, raw in enumerate(text.splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            word, _, rest = line.partition(" ")
            rest = rest.strip()
            if word == "user":
                if not rest:
                    raise AclError(f"acl line {n}: 'user' needs a name")
                current = acl.users.setdefault(rest, [])
            elif word in ("topic", "pattern"):
                first, _, after = rest.partition(" ")
                if first in ACCESS and after.strip():
                    access, topic = first, after.strip()
                else:
                    access, topic = "readwrite", rest
                if not topic or not is_valid_filter(topic.replace("%u", "u").replace("%c", "c")):
                    raise AclError(f"acl line {n}: bad topic {topic!r}")
                (acl.patterns if word == "pattern" else current).append((access, topic))
            else:
                raise AclError(f"acl line {n}: unknown keyword {word!r}")
        return acl

    @classmethod
    def load(cls, path: str | Path) -> "Acl":
        return cls.from_text(Path(path).read_text())

    def _entries(self, username: str | None, client_id: str) -> list[tuple[str, str]]:
        own = self.users.get(username, []) if username is not None else self.anonymous
        out = list(own)
        for access, pat in self.patterns:
            if "%u" in pat:
                if username is None or any(c in username for c in "/+#"):
                    continue
                pat = pat.replace("%u", username)
            if "%c" in pat:
                if any(c in client_id for c in "/+#"):
                    continue
                pat = pat.replace("%c", client_id)
            out.append((access, pat))
        return out

    def allows(self, username: str | None, client_id: str, topic: str, access: str) -> bool:
        """``access`` is ``"read"`` or ``"write"``."""
        if access not in ("read", "write"):
            raise ValueError("access must be 'read' or 'write'")
        entries = self._entries(username, client_id)
        for acc, pat in entries:
            if acc == "deny" and matches(pat, topic):
                return False
        for acc, pat in entries:
            if (acc == access or acc == "readwrite") and matches(pat, topic):
                return True
        return False


# --- in-memory broker ---------------------------------------------------------

@dataclass(frozen=True)
class PublishRecord:
    """One publish attempt seen by an InMemoryBroker (for test assertions)."""

    client_id: str
    username: str | None
    topic: str
    payload: bytes
    retain: bool
    allowed: bool


class InMemoryBroker:
    """A broker in this process. Clients come from :meth:`client`.

    Delivery is FIFO and synchronous. Used from one thread, by the time the
    outermost ``publish`` returns every message it caused (including ones
    published from inside callbacks) has been delivered. With several threads,
    whichever thread is already delivering also delivers the others' messages.
    """

    def __init__(self, acl: Acl | str | Path | None = None,
                 users: Mapping[str, str] | None = None, persistent: bool = False):
        if isinstance(acl, Path) or (isinstance(acl, str) and "\n" not in acl and Path(acl).is_file()):
            acl = Acl.load(acl)
        elif isinstance(acl, str):
            acl = Acl.from_text(acl)
        self.acl: Acl | None = acl
        self.users = dict(users) if users is not None else None
        self.persistent = persistent
        self.log: list[PublishRecord] = []
        self.errors: list[BaseException] = []
        self._retained: dict[str, bytes] = {}
        self._clients: dict[str, InMemoryBus] = {}
        self._queue: collections.deque = collections.deque()
        self._draining = False
        self._lock = threading.RLock()
        self._running = True
        self._was_connected: list[InMemoryBus] = []
        self._ids = itertools.count(1)

    # clients
    def client(self, client_id: str = "", username: str | None = None,
               password: str | None = None) -> "InMemoryBus":
        if not client_id:
            client_id = f"auto-{next(self._ids)}"
        return InMemoryBus(self, client_id, username, password)

    @property
    def retained(self) -> dict[str, bytes]:
        with self._lock:
            return dict(self._retained)

    @property
    def denied(self) -> list[PublishRecord]:
        return [r for r in self.log if not r.allowed]

    def connected_clients(self) -> list[str]:
        with self._lock:
            return sorted(cid for cid, c in self._clients.items() if c._connected)

    # failure injection
    def drop(self, bus: "InMemoryBus") -> None:
        """Unclean disconnect of one client (its network went away): the will fires."""
        with self._lock:
            if not bus._connected:
                return
            bus._connected = False
            if self._clients.get(bus.client_id) is bus:
                del self._clients[bus.client_id]
            will = bus._will
        if will and self._running:
            self._route(bus, will[0], will[1], will[2])
        self._drain()

    def reconnect(self, bus: "InMemoryBus") -> bool:
        """Bring a dropped client back, as paho's auto-reconnect would."""
        return bus.connect()

    def stop(self) -> None:
        """The broker goes down: every client is disconnected, no wills are sent,
        retained messages are lost unless ``persistent``."""
        with self._lock:
            self._running = False
            self._was_connected = [c for c in self._clients.values() if c._connected]
            for c in self._was_connected:
                c._connected = False
            self._clients.clear()
            self._queue.clear()
            if not self.persistent:
                self._retained.clear()

    def start(self) -> None:
        """The broker is back: clients that were connected reconnect."""
        with self._lock:
            self._running = True
            back, self._was_connected = self._was_connected, []
        for c in back:
            if not c._closed:
                c.connect()

    def restart(self) -> None:
        self.stop()
        self.start()

    # internals
    def _auth(self, username: str | None, password: str | None) -> bool:
        if self.users is None:
            return True
        return username is not None and self.users.get(username) == password

    def _can(self, bus: "InMemoryBus", topic: str, access: str) -> bool:
        return self.acl is None or self.acl.allows(bus.username, bus.client_id, topic, access)

    def _attach(self, bus: "InMemoryBus") -> bool:
        with self._lock:
            if not self._running or not self._auth(bus.username, bus._password):
                return False
            old = self._clients.get(bus.client_id)
        if old is not None and old is not bus:
            self.drop(old)  # session takeover, as mosquitto does
        with self._lock:
            self._clients[bus.client_id] = bus
            bus._connected = True
            patterns = bus._subs_patterns()
            for topic, payload in self._retained.items():  # once per topic, not per pattern
                if any(matches(p, topic) for p in patterns) and self._can(bus, topic, "read"):
                    self._queue.append((bus, BusMessage(topic, payload, True)))
        return True

    def _detach(self, bus: "InMemoryBus") -> None:
        with self._lock:
            bus._connected = False
            if self._clients.get(bus.client_id) is bus:
                del self._clients[bus.client_id]

    def _enqueue_retained(self, bus: "InMemoryBus", pattern: str) -> None:
        for topic, payload in self._retained.items():
            if matches(pattern, topic) and self._can(bus, topic, "read"):
                self._queue.append((bus, BusMessage(topic, payload, True)))

    def _subscribed(self, bus: "InMemoryBus", pattern: str) -> None:
        with self._lock:
            if bus._connected:
                self._enqueue_retained(bus, pattern)
        self._drain()

    def _route(self, sender: "InMemoryBus", topic: str, payload: bytes, retain: bool) -> None:
        with self._lock:
            allowed = self._can(sender, topic, "write")
            self.log.append(PublishRecord(sender.client_id, sender.username, topic, payload,
                                          retain, allowed))
            if not allowed:
                log.debug("acl: %s may not write %s", sender.username, topic)
                return
            if retain:
                if payload:
                    self._retained[topic] = payload
                else:
                    self._retained.pop(topic, None)
            for c in self._clients.values():
                if c._connected and c._wants(topic) and self._can(c, topic, "read"):
                    self._queue.append((c, BusMessage(topic, payload, False)))

    def _publish(self, sender: "InMemoryBus", topic: str, payload: bytes, retain: bool) -> None:
        self._route(sender, topic, payload, retain)
        self._drain()

    def _drain(self) -> None:
        with self._lock:
            if self._draining:
                return
            self._draining = True
        try:
            while True:
                with self._lock:
                    if not self._queue:
                        # cleared in the same critical section that saw the queue empty, so a
                        # publish from another thread cannot be stranded in the queue
                        self._draining = False
                        return
                    bus, msg = self._queue.popleft()
                if bus._connected:
                    bus._dispatch(msg)
        except BaseException:
            with self._lock:
                self._draining = False
            raise


class InMemoryBus:
    """One client of an :class:`InMemoryBroker`. Implements :class:`Bus`."""

    def __init__(self, broker: InMemoryBroker, client_id: str, username: str | None,
                 password: str | None):
        self.broker = broker
        self.client_id = client_id
        self.username = username
        self._password = password
        self._subs: list[tuple[str, MessageCallback]] = []
        self._listeners: list[ConnectCallback] = []
        self._will: tuple[str, bytes, bool] | None = None
        self._connected = False
        self._closed = False

    def set_will(self, topic: str, payload: bytes | str, retain: bool = True, qos: int = 1) -> None:
        if not is_valid_topic(topic):
            raise ValueError(f"bad will topic {topic!r}")
        self._will = (topic, _as_bytes(payload), retain)

    def connect(self, timeout: float = 10.0) -> bool:
        self._closed = False
        if self._connected:
            return True
        if not self.broker._attach(self):
            return False
        self.broker._drain()
        for cb in list(self._listeners):
            self._safe(cb)
        return True

    def close(self) -> None:
        self._closed = True
        self.broker._detach(self)

    def is_connected(self) -> bool:
        return self._connected

    def publish(self, topic: str, payload: bytes | str, retain: bool = False, qos: int = 0) -> bool:
        if not is_valid_topic(topic):
            raise ValueError(f"bad topic {topic!r}")
        if not self._connected:
            return False
        self.broker._publish(self, topic, _as_bytes(payload), retain)
        return True

    def subscribe(self, pattern: str, callback: MessageCallback) -> None:
        if not is_valid_filter(pattern):
            raise ValueError(f"bad topic filter {pattern!r}")
        self._subs.append((pattern, callback))
        self.broker._subscribed(self, pattern)

    def on_connect(self, callback: ConnectCallback) -> None:
        self._listeners.append(callback)

    # internals
    def _subs_patterns(self) -> list[str]:
        return list(dict.fromkeys(p for p, _ in self._subs))

    def _wants(self, topic: str) -> bool:
        return any(matches(p, topic) for p, _ in self._subs)

    def _dispatch(self, msg: BusMessage) -> None:
        for pattern, cb in list(self._subs):
            if matches(pattern, msg.topic):
                self._safe(cb, msg)

    def _safe(self, cb, *args) -> None:
        try:
            cb(*args)
        except Exception as e:  # noqa: BLE001 - a broken subscriber must not stop delivery
            log.exception("bus callback failed")
            self.broker.errors.append(e)


# --- paho ---------------------------------------------------------------------

class MqttBus:
    """A real broker connection through paho-mqtt 2.x. Implements :class:`Bus`.

    ``transport`` is ``"tcp"`` or ``"websockets"`` (``ws_path`` defaults to
    ``/mqtt``). ``tls=True`` verifies the server against the system CAs, or
    ``ca_file``. Reconnects with backoff from ``reconnect_min`` to
    ``reconnect_max`` seconds; subscriptions are restored on every reconnect.
    """

    def __init__(self, host: str, port: int, *, client_id: str, username: str | None = None,
                 password: str | None = None, transport: str = "tcp", tls: bool = False,
                 ca_file: str | None = None, ws_path: str = "/mqtt", keepalive: int = 60,
                 reconnect_min: int = 1, reconnect_max: int = 30):
        import paho.mqtt.client as mqtt

        if transport not in TRANSPORTS:
            raise ValueError(f"transport must be one of {TRANSPORTS}")
        self._mqtt = mqtt
        self.host, self.port, self.client_id = host, int(port), client_id
        self.transport, self.tls, self.keepalive = transport, tls, keepalive
        self.ca_file = ca_file or None
        self.last_error = ""
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                                   transport=transport, protocol=mqtt.MQTTv311, clean_session=True)
        if transport == "websockets":
            self._client.ws_set_options(path=ws_path)
        if username is not None:
            self._client.username_pw_set(username, password)
        if tls:
            self._client.tls_set(ca_certs=ca_file or None, tls_version=ssl.PROTOCOL_TLS_CLIENT)
        self._client.reconnect_delay_set(reconnect_min, reconnect_max)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._connected = threading.Event()
        self._lock = threading.Lock()
        self._subs: list[tuple[str, MessageCallback]] = []
        self._listeners: list[ConnectCallback] = []
        self._pending: list = []
        self._started = False

    def set_will(self, topic: str, payload: bytes | str, retain: bool = True, qos: int = 1) -> None:
        if not is_valid_topic(topic):
            raise ValueError(f"bad will topic {topic!r}")
        self._client.will_set(topic, _as_bytes(payload), qos=qos, retain=retain)

    def connect(self, timeout: float = 10.0) -> bool:
        if not self._started:
            self._started = True
            self._client.connect_async(self.host, self.port, keepalive=self.keepalive)
            self._client.loop_start()
        ok = self._connected.wait(timeout)
        if not ok and not self.last_error:
            # paho retries socket and TLS failures silently; say which one it is
            self.last_error = self.diagnose()
        return ok

    def diagnose(self, timeout: float = 5.0) -> str:
        """One plain TCP (+TLS) attempt, to name why the connection fails."""
        import socket

        try:
            with socket.create_connection((self.host, self.port), timeout) as s:
                if self.tls:
                    ctx = ssl.create_default_context(cafile=self.ca_file)
                    with ctx.wrap_socket(s, server_hostname=self.host):
                        pass
        except ssl.SSLCertVerificationError as e:
            return (f"the relay's certificate is not trusted ({e.verify_message}); check the "
                    "computer's clock, or give --ca-file for a self-signed relay")
        except ssl.SSLError as e:
            return f"TLS failed ({e.reason or e}); is this the relay's TLS port?"
        except ConnectionRefusedError:
            return f"connection refused: nothing listens on {self.host}:{self.port}"
        except TimeoutError:
            return f"no answer from {self.host}:{self.port} within {timeout:.0f} s"
        except OSError as e:
            return str(e)
        return "the relay host answers, but its MQTT service does not (broker down, or a wrong path)"

    def close(self, timeout: float = 5.0) -> None:
        with self._lock:
            pending, self._pending = self._pending, []
        for info in pending:
            try:
                info.wait_for_publish(timeout)
            except (RuntimeError, ValueError):
                pass
        if self._started:
            self._client.disconnect()
            self._client.loop_stop()
            self._started = False
        self._connected.clear()

    def is_connected(self) -> bool:
        return self._connected.is_set() and self._client.is_connected()

    def publish(self, topic: str, payload: bytes | str, retain: bool = False, qos: int = 0) -> bool:
        if not is_valid_topic(topic):
            raise ValueError(f"bad topic {topic!r}")
        if not self.is_connected():
            return False
        info = self._client.publish(topic, _as_bytes(payload), qos=qos, retain=retain)
        if qos > 0:
            with self._lock:
                self._pending = [i for i in self._pending if not i.is_published()] + [info]
        return info.rc == self._mqtt.MQTT_ERR_SUCCESS

    def subscribe(self, pattern: str, callback: MessageCallback) -> None:
        if not is_valid_filter(pattern):
            raise ValueError(f"bad topic filter {pattern!r}")
        with self._lock:
            self._subs.append((pattern, callback))
        if self.is_connected():
            self._client.subscribe(pattern, qos=1)

    def on_connect(self, callback: ConnectCallback) -> None:
        self._listeners.append(callback)

    # paho callbacks (network thread)
    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            if str(reason_code) != self.last_error:     # once per cause, not on every retry
                log.error("broker %s:%s refused the connection: %s", self.host, self.port, reason_code)
            self.last_error = str(reason_code)
            return
        self.last_error = ""
        with self._lock:
            patterns = list(dict.fromkeys(p for p, _ in self._subs))
        for p in patterns:
            client.subscribe(p, qos=1)
        self._connected.set()
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("on_connect listener failed")

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        was_connected = self._connected.is_set()
        self._connected.clear()
        # A refused CONNECT already recorded its reason in _on_connect; keep it.
        if was_connected and reason_code is not None and getattr(reason_code, "is_failure", False):
            self.last_error = str(reason_code)
            log.warning("lost the connection to %s:%s (%s); reconnecting", self.host, self.port, reason_code)

    def _on_message(self, client, userdata, msg) -> None:
        m = BusMessage(msg.topic, bytes(msg.payload), bool(msg.retain))
        with self._lock:
            subs = list(self._subs)
        for pattern, cb in subs:
            if matches(pattern, m.topic):
                try:
                    cb(m)
                except Exception:  # noqa: BLE001
                    log.exception("bus callback failed")


__all__ = [
    "Acl", "AclError", "Bus", "BusMessage", "ConnectCallback", "InMemoryBroker", "InMemoryBus",
    "MessageCallback", "MqttBus", "PublishRecord", "TRANSPORTS",
]
