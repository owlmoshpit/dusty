"""The Station runner with FakeRadio and an InMemoryBroker enforcing the reference ACL."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from dusty import contracts_dir, wire
from dusty.bus import InMemoryBroker
from dusty.radio.fake import FakeRadio
from dusty.station import LocalBus, MemoryStore, Station, read_state, state_path
from dusty.station import admin
from station.kit import DOWN, FAST, NOTICE, env, make_cfg, until

USERS = {"alpha": "pw-alpha", "relay": "pw-relay", "viewer": "pw-viewer"}
SCRIPT = {
    "info": {"name": "BaseStation"},
    "channels": ["Public", "dusty", "Family"],
    "events": [
        {"type": "channel", "channel": "dusty", "sender": "Bob", "text": "hello", "sender_timestamp": 1765000000},
        {"type": "channel", "channel": "Family", "sender": "Ann", "text": "view only"},
        {"type": "channel", "channel": "Public", "sender": "Cy", "text": "stays home"},
        {"type": "channel", "channel": "dusty", "sender": "Ann", "text": "[bravo] looks relayed"},
        {"type": "telemetry", "node": "GardenSensor", "readings": [{"channel": 1, "type": "temperature",
                                                                    "value": 21.5}]},
    ],
    "readings": {"GardenSensor": [{"channel": 1, "type": "humidity", "value": 40.0}]},
}


class Inbox(list):
    def __call__(self, msg):
        self.append(msg)

    def topics(self, prefix=""):
        return [m.topic for m in self if m.topic.startswith(prefix)]


class Rig:
    def __init__(self, cfg=None, radio=None, **station_kw):
        self.cfg = cfg or make_cfg(limits=FAST)
        self.broker = InMemoryBroker(acl=contracts_dir() / "relay" / "acl", users=USERS)
        self.radio = radio or FakeRadio(SCRIPT)
        self.bus = self.broker.client("alpha", "alpha", USERS["alpha"])
        self.relay = self.broker.client("relay", "relay", USERS["relay"])
        self.viewer = self.broker.client("viewer-1", "viewer", USERS["viewer"])
        self.seen, self.relay_seen = Inbox(), Inbox()
        self.viewer.subscribe("dusty/v1/up/#", self.seen)
        self.viewer.subscribe("dusty/v1/status/#", self.seen)
        self.relay.subscribe("dusty/v1/#", self.relay_seen)
        assert self.viewer.connect() and self.relay.connect()
        kw = {"store": MemoryStore(), "state_file": False, "health_every_s": 0.02, **station_kw}
        self.station = Station(self.cfg, self.radio, self.bus, **kw)

    def status(self):
        raw = self.broker.retained.get("dusty/v1/status/alpha")
        return json.loads(raw) if raw else None

    def run(self, scenario):
        async def main():
            task = asyncio.create_task(self.station.run())
            await asyncio.wait_for(self.station.ready.wait(), 5)
            try:
                await scenario(self)
            finally:
                await self.station.stop()
                await task
        asyncio.run(main())
        assert not self.broker.denied, self.broker.denied
        assert not self.broker.errors, self.broker.errors


def test_uplinks_go_to_the_right_topics_and_nothing_else():
    rig = Rig()

    async def scenario(r):
        await r.radio.wait_played()
        assert await until(lambda: len(r.seen.topics("dusty/v1/up/")) == 3)
        await asyncio.sleep(0.05)

    rig.run(scenario)
    assert sorted(rig.seen.topics("dusty/v1/up/")) == [
        "dusty/v1/up/alpha/bridge/friends", "dusty/v1/up/alpha/chan/family",
        "dusty/v1/up/alpha/sensor/gardensensor"]
    up = [m for m in rig.seen if m.topic.endswith("/bridge/friends")][0]
    e = wire.from_json(up.payload)
    assert (e.origin, e.sender, e.text, e.sent_at) == ("alpha", "Bob", "hello", 1765000000)
    c = rig.station.core
    assert (c.counters["kept_home"], c.drops_up["marker"]) == (1, 1)


def test_status_online_with_radio_up_then_offline_on_clean_stop():
    rig = Rig()
    states = []

    async def scenario(r):
        assert await until(lambda: (r.status() or {}).get("radio") == "up")
        states.append(r.status())

    rig.run(scenario)
    assert states[0]["state"] == "online"
    final = rig.status()
    assert final["state"] == "offline" and final["at"] > 0          # clean stop, not the will


def test_last_will_fires_on_an_unclean_drop_and_online_returns_on_reconnect():
    rig = Rig()
    seen = []

    async def scenario(r):
        assert await until(lambda: (r.status() or {}).get("radio") == "up")
        r.broker.drop(r.bus)
        seen.append(r.status())
        r.broker.reconnect(r.bus)
        assert await until(lambda: r.status()["state"] == "online")
        seen.append(r.status())

    rig.run(scenario)
    assert seen[0] == {"state": "offline", "at": 0, "radio": "unknown", "v": 1}   # Status.will()
    assert seen[1]["state"] == "online" and seen[1]["radio"] == "up"


def test_downlink_from_the_relay_is_transmitted():
    rig = Rig()

    async def scenario(r):
        r.relay.publish(DOWN, env(text="hi alpha", heard_at=time.time()).to_bytes(), qos=1)
        assert await until(lambda: len(r.radio.sent) == 1)

    rig.run(scenario)
    s = rig.radio.sent[0]
    assert (s.channel, s.text) == ("dusty", "[bravo] Bob: hi alpha")
    assert rig.station.core.counters["transmitted"] == 1


def test_an_echo_of_our_own_send_is_not_sent_back_up():
    rig = Rig(radio=FakeRadio(SCRIPT | {"events": []}, echo_sends=True))

    async def scenario(r):
        r.relay.publish(DOWN, env(text="echo me", heard_at=time.time()).to_bytes(), qos=1)
        assert await until(lambda: r.station.core.drops_up["own_tx"] == 1)

    rig.run(scenario)
    assert rig.seen.topics("dusty/v1/up/") == []


def test_notices_from_the_relay_are_counted():
    rig = Rig()

    async def scenario(r):
        n = wire.Notice("overlap", int(time.time()), bridge="friends", other="bravo")
        r.relay.publish(NOTICE, n.to_bytes())
        assert await until(lambda: r.station.core.notices["overlap"] == 1)

    rig.run(scenario)


def test_publish_while_disconnected_is_dropped_and_counted():
    rig = Rig(radio=FakeRadio(SCRIPT | {"events": []}))

    async def scenario(r):
        r.broker.drop(r.bus)
        await r.radio.hear("dusty", "Bob", "nobody hears this")
        assert await until(lambda: r.station.core.drops_up["not_connected"] == 1)

    rig.run(scenario)


class FlakyRadio(FakeRadio):
    """A FakeRadio whose link can drop (``connected``) and whose first start fails."""

    def __init__(self, *a, fail_starts=0, **kw):
        super().__init__(*a, **kw)
        self.connected = True
        self.fail_starts = fail_starts

    async def start(self, on_event):
        if self.fail_starts:
            self.fail_starts -= 1
            raise OSError("no such device")
        await super().start(on_event)


def test_radio_down_and_up_are_published_in_status():
    radio = FlakyRadio(SCRIPT | {"events": []})
    rig = Rig(radio=radio)
    seen = []

    async def scenario(r):
        assert await until(lambda: (r.status() or {}).get("radio") == "up")
        radio.connected = False
        assert await until(lambda: r.status()["radio"] == "down")
        seen.append(r.status())
        r.relay.publish(DOWN, env(heard_at=time.time()).to_bytes())
        assert await until(lambda: r.station.core.drops_down["radio_down"] == 1)
        radio.connected = True
        assert await until(lambda: r.status()["radio"] == "up")

    rig.run(scenario)
    assert seen[0]["state"] == "online" and radio.sent == []


def test_radio_that_fails_to_start_is_retried():
    radio = FlakyRadio(SCRIPT | {"events": []}, fail_starts=2)
    rig = Rig(radio=radio, radio_retry_s=0.02)

    async def scenario(r):
        assert r.station.core.radio_state == "up"

    rig.run(scenario)
    assert radio.fail_starts == 0


def test_without_a_relay_publishes_are_only_logged(caplog):
    cfg = make_cfg(limits=FAST)
    radio = FakeRadio(SCRIPT)
    station = Station(cfg, radio, None, store=MemoryStore(), state_file=False)
    assert isinstance(station.bus, LocalBus)

    async def main():
        task = asyncio.create_task(station.run())
        await asyncio.wait_for(station.ready.wait(), 5)
        await radio.wait_played()
        assert await until(lambda: len([t for t, _, _ in station.bus.published if "/up/" in t]) == 3)
        await station.stop()
        await task

    with caplog.at_level("INFO", logger="dusty.station"):
        asyncio.run(main())
    assert "local only (no relay): dusty/v1/up/alpha/bridge/friends" in caplog.text
    assert "no relay configured: running local only" in caplog.text
    assert "connected to the relay" not in caplog.text


def test_state_file_is_written_and_status_reads_it(tmp_path, capsys):
    from dusty import cli

    cfg_path = tmp_path / "station.toml"
    cfg = make_cfg(limits=FAST)
    admin.write_config(cfg_path, cfg)
    rig = Rig(cfg=cfg, state_file=None, state_every_s=0.05)

    async def scenario(r):
        r.relay.publish(DOWN, env(text="counted", heard_at=time.time()).to_bytes(), qos=1)
        assert await until(lambda: r.station.core.counters["transmitted"] == 1)
        assert await until(lambda: (read_state(state_path(cfg)) or {}).get("running") is True)

    rig.run(scenario)
    state = read_state(state_path(cfg))
    assert state["running"] is False and state["counters"]["transmitted"] == 1
    assert cli.main(["station", "status", "--config", str(cfg_path)]) == 0
    out = capsys.readouterr().out
    assert "station alpha: not running" in out and "1 transmitted" in out
    assert cli.main(["station", "status", "--config", str(cfg_path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["state"]["counters"]["transmitted"] == 1 and data["live"] is False
    assert cli.main(["relay", "status", "--config", str(cfg_path)]) == 0
    assert "at most 12 transmissions per hour" in capsys.readouterr().out


@pytest.mark.parametrize("sig_stop", [True, False])
def test_run_stops_on_an_external_event(sig_stop):
    cfg = make_cfg(limits=FAST)
    station = Station(cfg, FakeRadio(SCRIPT), None, store=MemoryStore(), state_file=False)

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(station.run(stop) if sig_stop else station.run())
        await asyncio.wait_for(station.ready.wait(), 5)
        if sig_stop:
            stop.set()
        else:
            await station.stop()
        await asyncio.wait_for(task, 5)

    asyncio.run(main())
    assert station.stopped.is_set()
