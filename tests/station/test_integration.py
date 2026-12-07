"""A station against a real mosquitto (podman) with the reference ACL.

The station logs in as ``alpha``, the relay is played by the ``relay`` login
publishing downlinks directly, and ``dusty watch`` watches with the ``viewer`` login.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import threading
import time
import uuid

import pytest
from dusty import contracts_dir, wire
from dusty.bus import MqttBus
from dusty.commands import watch
from dusty.radio.fake import FakeRadio
from dusty.station import SqliteStore, Station
from station.kit import FAST, make_cfg, until

pytestmark = pytest.mark.integration

USERS = {"alpha": "pw-alpha-0123", "relay": "pw-relay-0123", "viewer": "pw-viewer-0123"}
ACL = contracts_dir() / "relay" / "acl"
DOWN = "dusty/v1/down/alpha/bridge/friends"
SCRIPT = {"info": {"name": "BaseStation"}, "channels": ["Public", "dusty", "Family"]}


@pytest.fixture(scope="module")
def broker(mosquitto):
    return mosquitto(users=USERS, acl=ACL)


def client(b, user, subs=()):
    bus = MqttBus(b.host, b.tcp_port, client_id=f"{user}-{uuid.uuid4().hex[:6]}", username=user,
                  password=USERS[user])
    for pattern, cb in subs:
        bus.subscribe(pattern, cb)
    assert bus.connect(), bus.last_error
    return bus


def retained_status(b) -> dict | None:
    got: list = []
    c = client(b, "viewer", [("dusty/v1/status/alpha", got.append)])
    deadline = time.monotonic() + 3
    while not got and time.monotonic() < deadline:
        time.sleep(0.05)
    c.close()
    return json.loads(got[-1].payload) if got else None


def test_station_with_real_broker_uplink_downlink_and_clean_offline(broker, tmp_path):
    cfg = make_cfg(limits=FAST, relay={"host": broker.host, "port": broker.tcp_port,
                                       "transport": "tcp", "tls": False})
    radio = FakeRadio(SCRIPT)
    bus = MqttBus(cfg.relay.host, cfg.relay.port, client_id="alpha", username="alpha",
                  password=USERS["alpha"], transport="tcp", tls=False)
    station = Station(cfg, radio, bus, store=SqliteStore(tmp_path / "station-alpha.db"), state_file=False)

    out = io.StringIO()
    viewer = MqttBus(broker.host, broker.tcp_port, client_id="viewer-int", username="viewer",
                     password=USERS["viewer"])
    w = watch.Watcher(viewer, out)
    w.start()
    assert viewer.connect(), viewer.last_error
    relay = client(broker, "relay")
    env = None

    async def main():
        nonlocal env
        task = asyncio.create_task(station.run())
        await asyncio.wait_for(station.ready.wait(), 10)
        assert await until(lambda: "alpha" in out.getvalue() and "online (radio up)" in out.getvalue(), 10)

        await radio.hear("dusty", "Bob", "hello over mqtt")
        await radio.hear("Family", "Ann", "family only")
        assert await until(lambda: "Bob: hello over mqtt" in out.getvalue() and "family only" in
                           out.getvalue(), 10), out.getvalue()

        env = wire.Envelope.create("bravo", "friends", "Cy", "hi from bravo", int(time.time()) - 1,
                                   int(time.time()), 1)
        deadline = time.monotonic() + 10      # republish until the station's SUBSCRIBE has landed
        while not radio.sent and time.monotonic() < deadline:
            await asyncio.to_thread(relay.publish, DOWN, env.to_bytes(), False, 1)
            await until(lambda: bool(radio.sent), 0.5)
        await station.stop()
        await task

    asyncio.run(main())
    viewer.close()
    relay.close()
    assert [(s.channel, s.text) for s in radio.sent] == [("dusty", "[bravo] Cy: hi from bravo")]
    assert station.core.counters["transmitted"] == 1
    assert retained_status(broker)["state"] == "offline"
    assert "[bravo]" not in out.getvalue()                  # the echo guard kept it off the uplink


class Tee(io.StringIO):
    """sys.stdout stand-in that signals when a line containing ``word`` arrives."""

    def __init__(self, word: str):
        super().__init__()
        self.word, self.seen = word, threading.Event()

    def write(self, s):
        if self.word in s:
            self.seen.set()
        return super().write(s)


def test_dusty_watch_command_against_the_broker(broker, monkeypatch):
    monkeypatch.setenv("DUSTY_VIEWER_PASSWORD", USERS["viewer"])
    tee = Tee("watched")
    monkeypatch.setattr(sys, "stdout", tee)
    alpha = client(broker, "alpha")
    args = argparse.Namespace(host=broker.host, port=broker.tcp_port, transport="tcp", no_tls=True,
                              ca_file=None, network="alpha", json=True, config=None)
    e = wire.Envelope.create("alpha", "friends", "Bob", "watched", int(time.time()), int(time.time()), 0)

    def wait(stop):           # stands in for Ctrl-C: return once the line was printed
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not tee.seen.is_set():
            alpha.publish("dusty/v1/up/alpha/bridge/friends", e.to_bytes(), qos=1)
            tee.seen.wait(0.3)

    assert watch.run(args, wait=wait) == 0
    alpha.close()
    lines = [json.loads(x) for x in tee.getvalue().splitlines()]
    assert any(x["topic"] == "dusty/v1/up/alpha/bridge/friends" and x["payload"]["text"] == "watched"
               for x in lines)


def test_the_viewer_login_cannot_send_downlinks(broker):
    """The ACL, not the station, is what keeps a leaked viewer password harmless:
    a downlink published as `viewer` never reaches the station."""
    got: list = []
    alpha = client(broker, "alpha", [(DOWN, got.append)])
    viewer = client(broker, "viewer")
    time.sleep(0.3)
    e = wire.Envelope.create("bravo", "friends", "Eve", "nope", int(time.time()), int(time.time()), 0)
    viewer.publish(DOWN, e.to_bytes(), qos=1)
    time.sleep(0.5)
    viewer.close()
    alpha.close()
    assert got == []
