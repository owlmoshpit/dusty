"""PLAN §5.3 end-to-end cases that involve one station only: 5, 10, 14, 15, 16.

The multi-station cases (1-4, 6-9, 11-13) are the simulator's (T4) and the private
relay's. Cases 7 and 8 also have station-level tests in test_limits.py.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from dusty import config, contracts_dir, wire
from dusty.bus import InMemoryBroker
from dusty.radio.fake import FakeRadio
from dusty.station import MemoryStore, Station
from station.kit import DOWN, FAST, T0, Clock, drain, env, heard, make_cfg, make_core, transmits, until

USERS = {"alpha": "pw-alpha", "relay": "pw-relay", "viewer": "pw-viewer"}
SCRIPT = {"info": {"name": "BaseStation"}, "channels": ["Public", "dusty", "Family"]}


def broker():
    return InMemoryBroker(acl=contracts_dir() / "relay" / "acl", users=USERS)


class Inbox(list):
    def __call__(self, msg):
        self.append(msg)

    def topics(self, prefix=""):
        return [m.topic for m in self if m.topic.startswith(prefix)]


def run_station(cfg, scenario, clock=None, radio=None):
    """Run ``scenario(station, radio, broker, relay, inbox)`` against a live Station."""
    b = broker()
    radio = radio or FakeRadio(SCRIPT, clock=clock or __import__("time").time)
    bus = b.client("alpha", "alpha", USERS["alpha"])
    relay = b.client("relay", "relay", USERS["relay"])
    inbox = Inbox()
    relay.subscribe("dusty/v1/#", inbox)
    assert relay.connect()

    async def main():
        station = Station(cfg, radio, bus, store=MemoryStore(), state_file=False,
                          clock=clock or __import__("time").time, health_every_s=0.02)
        task = asyncio.create_task(station.run())
        await asyncio.wait_for(station.ready.wait(), 5)
        try:
            await scenario(station, radio, b, relay, inbox)
        finally:
            await station.stop()
            await task

    asyncio.run(main())
    assert not b.denied, b.denied               # the station stayed inside its own topics
    return b


def test_case05_hand_typed_marker_is_not_sent_up():
    cfg = make_cfg(limits=FAST)

    async def scenario(station, radio, b, relay, inbox):
        await radio.hear("dusty", "Ann", "[x] I typed this to look relayed")
        await radio.hear("dusty", "Ann", "[bravo] Bob: so did I")
        await radio.hear("dusty", "Ann", "a normal line")
        assert await until(lambda: station.core.counters["heard"] == 3)

    run_station(cfg, scenario)
    # core level as well, for every marker form in the contract vectors
    clock = Clock()
    core = make_core(clock)
    cases = json.loads((contracts_dir() / "vectors" / "relay_marker.json").read_text())["cases"]
    for i, c in enumerate(cases):
        out = core.on_heard(heard(sender="Ann", text=c["text"], ts=T0 - i))
        assert (out == []) == c["marker"], c


def test_case05_station_level_publishes():
    cfg = make_cfg(limits=FAST)
    seen = {}

    async def scenario(station, radio, b, relay, inbox):
        await radio.hear("dusty", "Ann", "[x] not up")
        await radio.hear("dusty", "Ann", "up")
        assert await until(lambda: len(inbox.topics("dusty/v1/up/")) == 1)
        seen["texts"] = [json.loads(m.payload)["text"] for m in inbox if "/up/" in m.topic]
        seen["marker"] = station.core.drops_up["marker"]

    run_station(cfg, scenario)
    assert seen == {"texts": ["up"], "marker": 1}


def test_case10_station_offline_for_ten_minutes_no_burst_on_reconnect():
    clock = Clock()
    cfg = make_cfg(limits=FAST)
    result = {}

    async def scenario(station, radio, b, relay, inbox):
        old = [env(text=f"while away {i}", heard_at=clock()) for i in range(5)]
        b.drop(station.bus)                                 # the station's Internet goes away
        assert await until(lambda: json.loads(b.retained["dusty/v1/status/alpha"])["state"] == "offline")
        for e in old:                                       # the relay forwards while we are away
            relay.publish(DOWN, e.to_bytes(), qos=1)
        clock.advance(600)
        b.reconnect(station.bus)
        assert await until(lambda: json.loads(b.retained["dusty/v1/status/alpha"])["state"] == "online")
        for e in old:                                       # even a relay that replays them
            relay.publish(DOWN, e.to_bytes(), qos=1)
        assert await until(lambda: station.core.drops_down["stale"] == 5)
        await asyncio.sleep(0.1)
        result["sent"] = list(radio.sent)
        result["downlinks"] = station.core.counters["downlinks"]

    run_station(cfg, scenario, clock=clock)
    assert result == {"sent": [], "downlinks": 5}            # the first five never arrived


def test_case14_transmit_false_uplinks_flow_zero_transmissions():
    cfg = make_cfg(limits=FAST, relay={"host": "hub.example.org", "transmit": False})
    seen = {}

    async def scenario(station, radio, b, relay, inbox):
        await radio.hear("dusty", "Bob", "hello from alpha")
        assert await until(lambda: inbox.topics("dusty/v1/up/alpha/bridge/friends"))
        relay.publish(DOWN, env().to_bytes(), qos=1)
        assert await until(lambda: station.core.drops_down["transmit_off"] == 1)
        await asyncio.sleep(0.1)
        seen["sent"] = list(radio.sent)

    run_station(cfg, scenario)
    assert seen["sent"] == []
    # and on the core alone, over an hour of downlinks
    clock = Clock()
    core = make_core(clock, cfg=cfg)
    for i in range(20):
        core.on_downlink(DOWN, env(text=f"m{i}", heard_at=clock()).to_bytes())
        clock.advance(60)
    assert transmits([a for _, a in drain(core, clock, clock() + 3600)]) == []
    assert core.drops_down["transmit_off"] == 20


def multibyte_300() -> str:
    s = ("Grüße 🏔 — Wetter hält, Wasser reicht. ") * 10
    out = ""
    for ch in s:
        if len((out + ch).encode()) > 300:
            break
        out += ch
    return out


def test_case15_300_byte_multibyte_text_truncated_on_a_code_point_to_130(clock):
    text = multibyte_300()
    assert 296 <= len(text.encode()) <= 300 and len(text.encode()) != len(text)
    core = make_core(clock)
    core.on_downlink(DOWN, env(text=text).to_bytes())
    (tx,) = transmits([a for _, a in drain(core, clock, T0 + 30)])
    raw = tx.text.encode("utf-8")
    assert len(raw) <= 130 and tx.text.endswith("..")
    assert raw.decode("utf-8") == tx.text                         # whole code points only
    assert tx.text == wire.truncate_utf8(f"[bravo] Bob: {text}", 130)
    assert ("[bravo] Bob: " + text).startswith(tx.text[:-2])


def test_case15_golden_on_air_vectors_through_the_station(clock):
    """Every relay_on_air vector, including the long multi-byte one, comes out of the
    station byte for byte. The station's own network (zulu) matches no vector origin,
    so none is skipped as own_origin."""
    vec = json.loads((contracts_dir() / "vectors" / "relay_on_air.json").read_text())
    cfg = make_cfg(network="zulu", limits={"tx_min_interval_s": 0, "tx_burst": 10, "tx_per_hour": 100})
    core = make_core(clock, cfg=cfg)
    ran = 0
    for i, c in enumerate(vec["cases"]):
        inp = c["input"]
        e = wire.Envelope.create(inp["origin"], "friends", inp["sender"], inp["text"],
                                 int(T0) - 100 + i, int(clock()), 0)
        core.on_downlink("dusty/v1/down/zulu/bridge/friends", e.to_bytes())
        (tx,) = transmits([a for _, a in drain(core, clock, clock() + 10)])
        assert tx.text == c["expect"] and len(tx.text.encode()) == c["expect_bytes"], c["description"]
        ran += 1
    assert ran == len(vec["cases"]) == 5
    assert any(len(c["input"]["text"].encode()) > len(c["input"]["text"]) and c["expect_bytes"] == 130
               for c in vec["cases"])                  # the multi-byte truncation case is among them


def test_case15_golden_truncate_inputs_through_the_station(clock):
    """The relay_truncate inputs over 130 bytes (multi-byte ones included) sent as the
    text of a downlink: the line is cut on a code point to the 130-byte budget."""
    vec = json.loads((contracts_dir() / "vectors" / "relay_truncate.json").read_text())
    cases = [c for c in vec["cases"] if c["max_bytes"] == 130
             and 130 < len(c["input"].encode()) <= wire.MAX_TEXT_BYTES]
    assert len(cases) >= 5 and any(len(c["input"].encode()) > len(c["input"]) for c in cases)
    core = make_core(clock, tx_min_interval_s=0, tx_burst=20, tx_per_hour=100)
    for i, c in enumerate(cases):
        e = wire.Envelope.create("bravo", "friends", "", c["input"], int(T0) - 100 + i, int(clock()), 0)
        core.on_downlink(DOWN, e.to_bytes())
        (tx,) = transmits([a for _, a in drain(core, clock, clock() + 10)])
        raw = tx.text.encode("utf-8")
        assert len(raw) <= 130 and raw.decode("utf-8") == tx.text and tx.text.endswith("..")
        assert tx.text == wire.truncate_utf8("[bravo] " + c["input"], 130)


def test_case16_public_bridge_without_allow_public_is_a_config_error():
    with pytest.raises(config.ConfigError, match="allow_public"):
        make_cfg(bridge=[{"name": "friends", "channel": "Public"}])
    with pytest.raises(config.ConfigError):
        make_cfg(bridge=[{"name": "friends", "channel": "#public"}])
    ok = make_cfg(bridge=[{"name": "friends", "channel": "Public", "allow_public": True}])
    assert ok.bridges[0].allow_public


def test_case16_relay_join_refuses_public(tmp_path, capsys):
    from dusty import cli
    token = "dusty1:hub.example.org:alpha:" + "s" * 32
    path = tmp_path / "station.toml"
    assert cli.main(["relay", "join", token, "--channel", "Public", "--config", str(path)]) == 2
    assert "allow-public" in capsys.readouterr().err and not path.exists()
    assert cli.main(["relay", "join", token, "--channel", "Public", "--allow-public",
                     "--config", str(path)]) == 0
    assert config.load(path).bridges[0].allow_public
