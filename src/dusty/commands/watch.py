# owner: T2
"""`dusty watch`: read-only view of a relay with the `viewer` login.

The viewer login can read ``up/#`` and ``status/#`` and write nothing, so a
leaked viewer password can never make a radio transmit.
"""

from __future__ import annotations

import json
import sys
import threading
from typing import Callable, TextIO


def register(subparsers) -> None:
    p = subparsers.add_parser("watch", help="read-only view of every network on a relay",
                              description="Print status, bridged, view-only and sensor messages "
                                          "from every network on a relay (login `viewer`, password "
                                          "from DUSTY_VIEWER_PASSWORD or secrets.env). Ctrl-C stops.")
    p.add_argument("--host", help="relay host (default: from station.toml)")
    p.add_argument("--port", type=int, help="default 443 (or the port in station.toml)")
    p.add_argument("--transport", choices=["websockets", "tcp"], help="default websockets")
    p.add_argument("--no-tls", action="store_true", help="plain connection (local testing only)")
    p.add_argument("--ca-file", help="CA certificate, only for a self-signed relay")
    p.add_argument("--network", help="only this network")
    p.add_argument("--json", action="store_true", help="one JSON object per line")
    p.add_argument("--config", help="station.toml to take the relay host from")
    p.set_defaults(func=run)


# --- formatting (pure) ----------------------------------------------------------------

def _hhmm(ts) -> str:
    import time
    try:
        return time.strftime("%H:%M:%S", time.localtime(int(ts))) if ts else "--:--:--"
    except (TypeError, ValueError, OverflowError):
        return "--:--:--"


def format_message(topic: str, payload: bytes) -> str | None:
    """One line for a relay message, or None if it is not something a viewer shows."""
    from dusty import topics, wire

    try:
        t = topics.parse(topic)
    except topics.TopicError:
        return None
    try:
        if t.kind == topics.STATUS:
            s = wire.Status.from_json(payload)
            return f"{_hhmm(s.at)} {t.network:<12} {s.state} (radio {s.radio})"
        if t.kind == topics.UP_BRIDGE:
            e = wire.from_json(payload)
            who = f"{e.sender}: " if e.sender else ""
            return f"{_hhmm(e.heard_at)} {t.network:<12} bridge {e.bridge}  {who}{e.text}"
        if t.kind == topics.UP_CHAN:
            m = wire.ViewMessage.from_json(payload)
            who = f"{m.sender}: " if m.sender else ""
            return f"{_hhmm(m.heard_at)} {t.network:<12} #{m.channel}  {who}{m.text}"
        if t.kind == topics.UP_SENSOR:
            m = wire.SensorMessage.from_json(payload)
            vals = ", ".join(f"{r.get('type')}={r.get('value')}" for r in m.readings)
            return f"{_hhmm(m.heard_at)} {t.network:<12} sensor {m.node}  {vals}"
    except wire.WireError as e:
        return f"{t.network:<12} (invalid {t.kind}: {e})"
    return None


def json_line(topic: str, payload: bytes) -> str:
    try:
        body = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        body = payload.decode("utf-8", "replace")
    return json.dumps({"topic": topic, "payload": body}, ensure_ascii=False)


def filters(network: str | None) -> list[str]:
    from dusty import topics
    if network:
        topics.check_network_name(network)
        return [f"{topics.ROOT}/up/{network}/#", topics.status(network)]
    return [topics.ALL_UP, f"{topics.ROOT}/status/#"]


class Watcher:
    """Subscribes a bus to the viewer topics and writes one line per message."""

    def __init__(self, bus, out: TextIO | None = None, network: str | None = None, as_json: bool = False):
        self.bus = bus
        self.out = out or sys.stdout
        self.network = network
        self.as_json = as_json
        self.lines = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        for f in filters(self.network):
            self.bus.subscribe(f, self._on_message)

    def _on_message(self, msg) -> None:
        line = json_line(msg.topic, msg.payload) if self.as_json else format_message(msg.topic, msg.payload)
        if line is None:
            return
        with self._lock:
            self.out.write(line + "\n")
            self.out.flush()
            self.lines += 1


# --- command ----------------------------------------------------------------------------

def run(args, wait: Callable[[threading.Event], None] | None = None) -> int:
    import signal
    import uuid
    from pathlib import Path

    from dusty import config as C
    from dusty.topics import TopicError

    host, port, transport, tls, ws_path = args.host, args.port, args.transport, not args.no_tls, "/mqtt"
    ca_file = args.ca_file
    if not host:
        path = Path(args.config).expanduser() if args.config else C.station_config_path()
        try:
            cfg = C.load(path)
        except C.ConfigError:
            cfg = None
        if cfg is None or not cfg.relay_enabled:
            print("dusty: give the relay with --host (no relay in station.toml)", file=sys.stderr)
            return 2
        r = cfg.relay
        host = r.host
        port = port or r.port
        transport = transport or r.transport
        tls = r.tls and not args.no_tls
        ws_path = r.path
        ca_file = ca_file or r.ca_file or None
    transport = transport or "websockets"
    if port is None:
        port = 443 if transport == "websockets" else (8883 if tls else 1883)
    password = C.get_secret(C.SECRET_VIEWER)
    if not password and sys.stdin.isatty():
        import getpass
        password = getpass.getpass(f"viewer password for {host}: ")
    if not password:
        print(f"dusty: set {C.SECRET_VIEWER} (environment or {C.secrets_path()})", file=sys.stderr)
        return 2

    from dusty.bus import MqttBus

    bus = MqttBus(host, port, client_id=f"viewer-{uuid.uuid4().hex[:8]}", username=C.VIEWER_USERNAME,
                  password=password, transport=transport, tls=tls, ca_file=ca_file, ws_path=ws_path)
    try:
        watcher = Watcher(bus, network=args.network, as_json=args.json)
        watcher.start()
    except TopicError as e:
        print(f"dusty: --network: {e}", file=sys.stderr)
        return 2
    if not bus.connect(timeout=15):
        print(f"dusty: cannot reach {host}:{port} ({transport}): {bus.last_error or 'no answer'}; "
              "still trying (Ctrl-C stops)", file=sys.stderr)
    else:
        print(f"watching {host}:{port} as viewer (Ctrl-C stops)", file=sys.stderr)
    stop = threading.Event()
    try:
        signal.signal(signal.SIGTERM, lambda *a: stop.set())
    except ValueError:      # not the main thread (tests)
        pass
    try:
        (wait or (lambda ev: ev.wait()))(stop)
    except KeyboardInterrupt:
        pass
    bus.close()
    return 0
