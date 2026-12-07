"""Uplink: what a heard channel message becomes (PLAN §3.5-3.6, interfaces §11)."""

from __future__ import annotations

import json

import pytest
from dusty import topics, wire
from dusty.radio.base import SendResult, TelemetryReading
from dusty.station import Publish, RequestReadings
from station.kit import DOWN, INFO, T0, drain, env, heard, make_cfg, make_core, publishes, transmits


def only(actions):
    assert len(actions) == 1, actions
    return actions[0]


def test_bridged_channel_publishes_an_envelope(clock):
    core = make_core(clock)
    p = only(core.on_heard(heard(sender="Bob", text="at the trailhead", ts=T0 - 10, path_len=2)))
    assert isinstance(p, Publish)
    assert p.topic == "dusty/v1/up/alpha/bridge/friends" and p.qos == 1 and not p.retain
    e = wire.from_json(p.payload)            # verifies id and ckey
    assert (e.origin, e.bridge, e.sender, e.text, e.sent_at, e.heard_at, e.hops) == \
        ("alpha", "friends", "Bob", "at the trailhead", int(T0 - 10), int(T0), 2)
    assert core.counters["up_bridge"] == 1


def test_bridge_channel_name_matches_case_insensitively_and_ignores_hash(clock):
    core = make_core(clock)
    assert publishes(core.on_heard(heard(channel="#Dusty")), "dusty/v1/up/alpha/bridge/")


def test_view_channel_publishes_view_message(clock):
    core = make_core(clock)
    p = only(core.on_heard(heard(channel="Family", sender="Ann", text="hi", ts=0, path_len=None)))
    assert p.topic == "dusty/v1/up/alpha/chan/family"
    v = wire.ViewMessage.from_json(p.payload)
    assert (v.origin, v.channel, v.sender, v.text, v.sent_at, v.hops) == ("alpha", "Family", "Ann", "hi", 0, 0)


def test_unlisted_channel_stays_home(clock):
    core = make_core(clock)
    assert core.on_heard(heard(channel="Public")) == []
    assert core.counters["kept_home"] == 1


def test_marker_guard_drops_relayed_looking_text(clock):
    core = make_core(clock)
    assert core.on_heard(heard(sender="Ann", text="[bravo] Bob: hi")) == []
    assert core.drops_up["marker"] == 1


def test_marker_needs_the_exact_form(clock):
    core = make_core(clock)
    # capitals, no space, or a space inside the brackets are not the marker
    for text in ("[Bravo] hi", "[bravo]hi", "[two words] hi"):
        assert publishes(core.on_heard(heard(text=text)), "dusty/v1/up/alpha/bridge/")


def test_own_name_guard(clock):
    core = make_core(clock)
    assert core.on_heard(heard(sender=INFO.name, text="anything")) == []
    assert core.drops_up["own_tx"] == 1


def test_own_transmission_guard_matches_last_sent_strings_for_ten_minutes(clock):
    core = make_core(clock, tx_delay_s=0, tx_jitter_s=0)
    core.on_downlink(DOWN, env(text="hi there").to_bytes())
    (tx,) = transmits(core.tick())
    assert tx.text == "[bravo] Bob: hi there"
    core.on_sent(tx, SendResult(True))
    # a companion that reports its own send back, under a different name than ours
    echo = heard(sender="OtherName", text=tx.text)
    assert core.on_heard(echo) == [] and core.drops_up["own_tx"] == 1
    clock.advance(601)                                   # own_tx_ttl_s = 600
    assert core.on_heard(echo) == []                     # still not sent up: the marker guard
    assert core.drops_up["marker"] == 1


def test_own_transmission_memory_is_bounded(clock):
    core = make_core(clock, own_tx_memory=2, tx_delay_s=0, tx_jitter_s=0, tx_min_interval_s=0,
                     tx_burst=10, tx_per_hour=100)
    for i in range(3):
        core.on_downlink(DOWN, env(text=f"line {i}").to_bytes())
    sent = [a.text for a in transmits(core.tick())]
    assert sent == ["[bravo] Bob: line 0", "[bravo] Bob: line 1", "[bravo] Bob: line 2"]
    core.on_heard(heard(sender="Other", text=sent[0]))   # forgotten: only the marker guard catches it
    core.on_heard(heard(sender="Other", text=sent[2]))   # remembered
    assert (core.drops_up["marker"], core.drops_up["own_tx"]) == (1, 1)


def test_heard_dedup_drops_a_repeat(clock):
    core = make_core(clock)
    m = heard(text="once")
    assert core.on_heard(m) and core.on_heard(m) == []
    assert core.drops_up["duplicate"] == 1


def test_heard_dedup_is_an_lru_of_configured_size(clock):
    core = make_core(clock, heard_dedup_size=3)
    msgs = [heard(text=f"m{i}") for i in range(4)]
    for m in msgs:
        assert core.on_heard(m)
    assert core.on_heard(msgs[3]) == []                  # still remembered
    assert core.on_heard(msgs[0])                        # pushed out of the LRU: sent up again


def test_lru_default_is_1000(clock):
    core = make_core(clock)
    for i in range(1001):
        core.on_heard(heard(text=f"m{i}"))
    assert len(core._heard) == 1000


def test_camera_lines_are_view_only_never_bridged(clock):
    core = make_core(clock)
    p = only(core.on_heard(heard(sender="Cam1", text="det animal 0.87 x=41 y=22 seq=118")))
    assert p.topic == "dusty/v1/up/alpha/chan/dusty"
    assert wire.ViewMessage.from_json(p.payload).text.startswith("det animal")
    assert core.counters["camera_line"] == 1 and core.counters["up_bridge"] == 0


@pytest.mark.parametrize("text", ["st b=3.91 n=36 wake=1204 night=0 clk=set", "boot 2.1.7-n6 cfg=8",
                                  "night 1 lum=9"])
def test_every_lines_toml_uplink_pattern_is_kept_off_the_bridge(clock, text):
    core = make_core(clock)
    assert only(core.on_heard(heard(text=text))).topic.startswith("dusty/v1/up/alpha/chan/")


def test_empty_text_is_invalid_not_published(clock):
    core = make_core(clock)
    assert core.on_heard(heard(text="")) == []
    assert core.drops_up["invalid"] == 1


def test_heard_message_records_its_ckey_for_the_overlap_check(clock):
    core = make_core(clock)
    m = heard(sender="Bob", text="hi", ts=T0 - 3)
    core.on_heard(m)
    assert wire.content_key("Bob", int(T0 - 3), "hi", int(T0)) in core._heard_ckeys


def test_never_publishes_outside_its_own_network(clock):
    core = make_core(clock)
    actions = core.on_connected() + core.on_heard(heard()) + core.on_heard(heard(channel="Family"))
    assert all(topics.station_may_publish("alpha", a.topic) for a in actions)
    with pytest.raises(RuntimeError):
        core._publish("dusty/v1/up/bravo/bridge/friends", b"{}")
    with pytest.raises(RuntimeError):
        core._publish("dusty/v1/down/alpha/bridge/friends", b"{}")


# --- sensors (ported from the old gateway tests) -----------------------------------

def test_readings_are_requested_only_from_configured_nodes(clock):
    core = make_core(clock)
    actions = [a for _, a in drain(core, clock, clock() + 3600)]
    reqs = [a for a in actions if isinstance(a, RequestReadings)]
    assert {r.node for r in reqs} == {"GardenSensor"}
    assert len(reqs) == 1    # still waiting for the answer: the next poll is skipped, not doubled
    core.on_readings("GardenSensor", None)
    reqs = [a for _, a in drain(core, clock, clock() + 1800) if isinstance(a, RequestReadings)]
    assert len(reqs) == 1


def test_readings_are_published_and_a_silent_sensor_publishes_nothing(clock):
    core = make_core(clock)
    assert core.on_readings("GardenSensor", None) == []
    r = TelemetryReading("GardenSensor", [{"channel": 1, "type": "temperature", "value": 21.5},
                                          {"not": "a reading"}], clock())
    p = only(core.on_readings("GardenSensor", r))
    assert p.topic == "dusty/v1/up/alpha/sensor/gardensensor"
    m = json.loads(p.payload)
    assert m["readings"] == [{"channel": 1, "type": "temperature", "value": 21.5}]
    assert core.counters["sensor_silent"] == 1


def test_pushed_telemetry_from_unlisted_nodes_stays_home(clock):
    core = make_core(clock)
    assert core.on_telemetry(TelemetryReading("Stranger", [{"type": "t", "value": 1}], clock())) == []
    assert core.on_telemetry(TelemetryReading("GardenSensor", [{"type": "t", "value": 1}], clock()))


def test_sensor_polls_are_staggered_and_need_the_radio(clock):
    cfg = make_cfg(sensor=[{"name": "A"}, {"name": "B"}])
    core = make_core(clock, cfg=cfg)
    first = core.tick()
    assert [a.node for a in first if isinstance(a, RequestReadings)] == ["A"]
    clock.advance(20)
    assert [a.node for a in core.tick() if isinstance(a, RequestReadings)] == ["B"]
    core.on_radio(False)
    clock.advance(1800)
    assert not [a for a in core.tick() if isinstance(a, RequestReadings)]
    assert core.counters["sensor_skipped"] >= 1


def test_direct_messages_have_no_way_in():
    """The Radio interface carries no direct messages and the core has no handler for
    them; the MeshCore adapter never subscribes to CONTACT_MSG_RECV."""
    import inspect

    from dusty.radio import meshcore as adapter
    from dusty.station import core
    assert "CONTACT_MSG_RECV" not in inspect.getsource(adapter).split('"""', 2)[2]
    assert not [n for n in dir(core.StationCore) if "direct" in n.lower()]
