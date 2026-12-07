"""PLAN §5.3 end-to-end cases in the simulator (owner: T4).

Real ``StationCore``s on ``SimRadio``s, the in-memory broker with the reference
ACL enforced, the public ``LoopbackForwarder`` in the relay's place, and the
virtual clock. These are the cases that need no relay policy:

    1, 2, 3   crossing once, reply once, three meshes -> exactly two transmissions
    4         non-bridged channel and direct message
    5         hand-typed marker (station level; T2 tests it too)
    6         station-side half: two stations on one mesh
    7         station-side half: burst 4, then 12 per hour at each receiving station
    8         airtime cap at SF12
    10        offline for ten minutes, no burst
    14        transmit = false

Phase B (in the private dusty-relay repo, against RelayCore): 9 (broker restart),
11 (forged origin rejected by the relay), 12 and 13 (ACL against the relay stack),
and the relay-side halves of 6 (overlap notices) and 7 (the relay's uplink cap).
Cases 15 and 16 are single-station cases in tests/station/test_cases.py.
"""

from __future__ import annotations

import json
import time

import pytest
from dusty import airtime, topics, wire
from sim.kit import FixedJitter, bridge_topics, heard_relayed, tl, tx_texts, world_with

TEXT = "at the trailhead"


def say_at(world, t, user, text, channel="dusty"):
    radio = world.user(user)
    world.at(t, lambda: radio.say(channel, text))


# --- 1, 2, 3 -----------------------------------------------------------------------------

@pytest.mark.parametrize("mesh_kw,station_kw", [
    ({}, {}),
    ({"repeaters": 2}, {"echo_own": True}),     # re-floods and a companion that echoes its sends
], ids=["plain", "repeaters-and-echo"])
def test_case01_alpha_message_on_bravo_air_once_formatted(mesh_kw, station_kw):
    world = world_with(mesh_kw=mesh_kw, station_kw=station_kw)
    say_at(world, 0, "Ann", TEXT)
    world.run_for(600)

    assert tx_texts(world) == [f"[alpha] Ann: {TEXT}"]                 # once, on bravo only
    assert world.transmissions()[0].network == "bravo"
    for user in ("Bob", "Dee"):
        assert heard_relayed(world.user(user)) == [f"BaseStation: [alpha] Ann: {TEXT}"]
    assert bridge_topics(world, topics.UP_BRIDGE) == ["dusty/v1/up/alpha/bridge/friends"]
    assert bridge_topics(world, topics.DOWN_BRIDGE) == ["dusty/v1/down/bravo/bridge/friends"]
    assert not world.broker.denied                                      # every login stayed in its topics


def test_case02_reply_returns_once_and_nothing_echoes_back():
    world = world_with(mesh_kw={"repeaters": 1}, station_kw={"echo_own": True})
    say_at(world, 0, "Ann", TEXT)
    say_at(world, 30, "Bob", "on my way")
    world.run_for(1800)

    assert tx_texts(world, "bravo") == [f"[alpha] Ann: {TEXT}"]
    assert tx_texts(world, "alpha") == ["[bravo] Bob: on my way"]
    assert heard_relayed(world.user("Ann")) == ["BaseStation: [bravo] Bob: on my way"]
    assert heard_relayed(world.user("Bob")) == [f"BaseStation: [alpha] Ann: {TEXT}"]
    # each station heard its own relayed line back (echo) and kept it home
    for net in ("alpha", "bravo"):
        assert world.station(net).core.drops_up["own_tx"] >= 1
    assert len(bridge_topics(world, topics.UP_BRIDGE)) == 2             # only the two originals went up


def test_case03_three_meshes_one_message_exactly_two_transmissions():
    world = world_with(("alpha", "bravo", "charlie"))
    say_at(world, 0, "Ann", TEXT)
    world.run_for(1800)

    txs = world.transmissions()
    assert sorted(e.network for e in txs) == ["bravo", "charlie"]
    assert {e.text for e in txs} == {f"[alpha] Ann: {TEXT}"}
    assert world.timeline.of(tl.FORWARD)[0].to == ("bravo", "charlie")


# --- 4, 5 -------------------------------------------------------------------------------

@pytest.mark.parametrize("views", [(), ("Family",)], ids=["family-local", "family-view-only"])
def test_case04_non_bridged_channel_and_direct_message_never_reach_bridge_topics(views):
    world = world_with(station_kw={"views": views})
    say_at(world, 0, "Cat", "dinner at six", channel="Family")
    world.at(10, lambda: world.user("Ann").dm("Cat", "bring the map"))
    world.run_for(600)

    assert bridge_topics(world, topics.UP_BRIDGE) == []
    assert bridge_topics(world, topics.DOWN_BRIDGE) == []
    assert tx_texts(world) == []
    assert heard_relayed(world.user("Bob")) == [] and world.user("Bob").heard == []
    # the direct message reached Cat and nobody else; the station never saw it
    assert [(d.sender, d.text) for d in world.user("Cat").direct] == [("Ann", "bring the map")]
    assert world.station("alpha").radio.direct == []
    alpha = world.station("alpha").core
    assert alpha.counters["heard"] == 1                                 # the Family line only
    payloads = [r.payload for r in world.broker.log]
    assert not any(b"bring the map" in p for p in payloads)
    if views:                                                           # view-only, never bridged
        assert alpha.counters["up_chan"] == 1
        assert [r.topic for r in world.broker.log if "/chan/" in r.topic] == ["dusty/v1/up/alpha/chan/family"]
    else:
        assert alpha.counters["kept_home"] == 1
        assert world.timeline.of(tl.KEPT, network="alpha")


def test_case05_hand_typed_marker_is_not_sent_up():
    world = world_with()
    say_at(world, 0, "Ann", "[bravo] Bob: I typed this")
    say_at(world, 10, "Ann", "[x] so did I")
    world.run_for(600)
    assert bridge_topics(world, topics.UP_BRIDGE) == []
    assert world.station("alpha").core.drops_up["marker"] == 2
    assert tx_texts(world) == []


# --- 6: two stations on one mesh (station-side half) -------------------------------------------

def overlap_world(seed=1, alpha_rngs=(None, None)):
    """Mesh alpha with two stations (alpha, alpha2), mesh bravo with one."""
    from dusty.sim import SimWorld

    world = SimWorld(seed=seed)
    a, b = world.add_mesh("alpha"), world.add_mesh("bravo")
    world.add_station(a, "alpha", radio_name="BaseStation1", rng=alpha_rngs[0])
    world.add_station(a, "alpha2", radio_name="BaseStation2", rng=alpha_rngs[1])
    world.add_station(b, "bravo")
    world.add_user(a, "Ann")
    world.add_user(b, "Bob")
    return world


@pytest.mark.parametrize("seed", range(10))
def test_case06_uplink_both_stations_hear_it_bravo_transmits_once_nothing_comes_back(seed):
    world = overlap_world(seed)
    say_at(world, 0, "Ann", TEXT)
    world.run_for(900)

    assert tx_texts(world) == [f"[alpha] Ann: {TEXT}"]                   # bravo, once
    assert world.transmissions()[0].network == "bravo"
    assert len(bridge_topics(world, topics.UP_BRIDGE)) == 2              # both alpha stations sent it up
    assert world.station("bravo").core.drops_down["duplicate"] == 1      # same ckey via the other origin
    # each alpha station got the other's copy and recognised the line it heard itself
    assert world.station("alpha").core.drops_down["overlap"] == 1
    assert world.station("alpha2").core.drops_down["overlap"] == 1


@pytest.mark.parametrize("early", ["alpha", "alpha2"])
def test_case06_downlink_echo_rule_when_the_jitter_gap_exceeds_airtime(early):
    """T2's echo rule: whoever's jitter ends first transmits; the other station hears
    that line on its own air before its wait is over and drops its copy."""
    rngs = (FixedJitter(0.0), FixedJitter(0.9)) if early == "alpha" else (FixedJitter(0.9), FixedJitter(0.0))
    world = overlap_world(alpha_rngs=rngs)
    say_at(world, 0, "Bob", TEXT)
    world.run_for(900)

    txs = world.transmissions()
    assert [(e.network, e.text) for e in txs] == [(early, f"[bravo] Bob: {TEXT}")]
    late = "alpha2" if early == "alpha" else "alpha"
    assert world.station(late).core.drops_down["overlap"] == 1
    assert world.station(late).core.drops_up["marker"] == 1
    assert heard_relayed(world.user("Ann")) == [f"BaseStation{1 if early == 'alpha' else 2}: [bravo] Bob: {TEXT}"]


def test_case06_every_duplicate_is_a_race_the_stations_cannot_see():
    """With the default 2 s + up to 1 s jitter, both alpha stations sometimes transmit.
    Each time, the second one started before the first one's line had even finished on
    the air (airtime + delay): the guard catches every duplicate it physically can."""
    dupes = 0
    for seed in range(100):
        world = overlap_world(seed)
        say_at(world, 0, "Bob", TEXT)
        world.run_for(300)
        txs = world.transmissions()
        assert 1 <= len(txs) <= 2
        if len(txs) == 2:
            dupes += 1
            first, second = txs
            assert second.t - first.t < first.airtime + world.mesh("alpha").air.delay_s
    assert dupes > 0          # the race is real; see the xfail below and docs/design/sim.md


@pytest.mark.xfail(strict=True, reason=(
    "station-core gap (T2): with tx_delay_s=2 and tx_jitter_s=1, two stations on one mesh both "
    "transmit the same relayed line in about half of all runs (measured 193/400 seeds for a "
    "16-byte text, 310/400 for 100 bytes at SF7/BW62.5), because the later station's wait ends "
    "before the earlier one's line has finished on the air. Needs a station-side fix "
    "(e.g. deterministic per-station transmit slots) or the relay sending a downlink to only "
    "one network of an overlapping pair (phase B)."))
def test_case06_two_stations_one_mesh_zero_duplicate_transmissions_with_default_jitter():
    dupes = 0
    for seed in range(200):
        world = overlap_world(seed)
        say_at(world, 0, "Bob", TEXT)
        world.run_for(300)
        dupes += len(world.transmissions()) - 1
    assert dupes == 0, f"{dupes}/200 runs transmitted twice"


# --- 7: rate limit at each receiving station (station-side half) ----------------------------

def test_case07_100_uplinks_in_a_minute_burst_4_then_12_per_hour_at_each_receiver():
    from dusty.sim import SimWorld

    world = SimWorld(seed=3)
    for name, users in (("alpha", ["Ann"]), ("bravo", ["Bob", "Dee", "Gus", "Hal"]), ("charlie", ["Eve"])):
        mesh = world.add_mesh(name)
        world.add_station(mesh)
        for u in users:
            world.add_user(mesh, u)
    talkers = [world.user(u) for u in ("Bob", "Dee", "Gus", "Hal")]
    for i in range(100):                                    # 100 uplinks in the first minute
        world.at(i * 0.6, lambda i=i: talkers[i % 4].say("dusty", f"flood {i}"))
    for k in range(180):                                    # then one a minute for three hours
        world.at(60 + 60 * k, lambda k=k: talkers[k % 4].say("dusty", f"steady {k}"))
    started = time.perf_counter()
    world.run_for(3 * 3600 + 300)
    assert time.perf_counter() - started < 10               # three hours of limiting, quickly

    assert len(bridge_topics(world, "up_bridge")) == 280    # the demo forwarder has no cap (phase B)
    for net in ("alpha", "charlie"):
        ts = [e.t - world.clock.start for e in world.transmissions(net)]
        assert sum(1 for x in ts if x < 60) == 4                                   # burst 4
        hours = [sum(1 for x in ts if h * 3600 <= x < (h + 1) * 3600) for h in range(3)]
        assert hours[0] <= 4 + 12                                                  # burst + refill
        assert 11 <= hours[1] <= 13 and 11 <= hours[2] <= 13                       # 12 an hour
        assert min(b - a for a, b in zip(ts, ts[1:])) >= 5.0                       # 5 s apart
        drops = world.station(net).core.drops_down
        assert drops["rate_limited"] > 0 and sum(drops.values()) == 280 - len(ts)
    assert tx_texts(world, "bravo") == []


# --- 8: airtime cap at SF12 --------------------------------------------------------------------

LONG = ("The trail past the second bridge is washed out, take the ridge route instead "
        "and stay left at the fork after the pines")


def test_case08_airtime_cap_bites_before_the_count_limit_at_sf12():
    world = world_with(mesh_kw={"sf": 12})
    for i in range(6):
        say_at(world, 30 * i, "Bob", f"{i} {LONG}")
    world.run_for(900)

    alpha = world.station("alpha").core
    txs = world.transmissions("alpha")
    assert len(txs) == 2                                        # 2 x 12.7 s fit in 36 s; a third does not
    assert all(len(e.text.encode()) == 130 for e in txs)        # full-length (truncated) lines
    assert alpha.drops_down["airtime"] == 4 and alpha.drops_down["rate_limited"] == 0
    limits = alpha.snapshot()["limits"]
    assert limits["tokens"]["friends"] > 1                      # tokens were left: airtime bit first
    used = world.airtime("alpha")["BaseStation"]                # SimAir's sum, same formula
    assert used == pytest.approx(limits["airtime_used_s"], abs=1e-3)
    assert used <= limits["airtime_budget_s"] == pytest.approx(36.0)
    expected = airtime.time_on_air(airtime.group_text_packet_len("BaseStation", txs[0].text), sf=12,
                                   bw_khz=62.5, cr=5, preamble=airtime.MESHCORE_PREAMBLE_ASSUMED)
    assert txs[0].airtime == pytest.approx(expected)


# --- 10: offline for ten minutes ---------------------------------------------------------------

def test_case10_station_offline_ten_minutes_no_burst_when_it_returns():
    world = world_with()
    world.at(10, lambda: world.drop_station("alpha"))
    for i in range(5):
        say_at(world, 20 + 100 * i, "Bob", f"while alpha is away {i}")
    say_at(world, 300, "Ann", "is anyone there?")                  # alpha's uplink fails: offline
    world.at(610, lambda: world.reconnect_station("alpha"))
    world.run_until(1500)

    status = json.loads(world.broker.retained["dusty/v1/status/alpha"])
    assert status["state"] == "online"
    assert tx_texts(world, "alpha") == []                          # nothing from while it was away
    assert world.station("alpha").core.counters["downlinks"] == 0  # clean session: never delivered
    assert world.station("alpha").core.drops_up["not_connected"] == 1
    assert tx_texts(world, "bravo") == []
    offline = [e for e in world.timeline.of(tl.STATUS, network="alpha") if e.reason == "offline"]
    assert offline and offline[0].t - world.clock.start == pytest.approx(10)

    say_at(world, 1600, "Bob", "welcome back")                     # and it works again, once
    world.run_until(2400)
    assert tx_texts(world, "alpha") == ["[bravo] Bob: welcome back"]


# --- 14: transmit = false -----------------------------------------------------------------------

def test_case14_transmit_false_uplinks_flow_zero_transmissions():
    world = world_with(per_station={"alpha": {"transmit": False}})
    say_at(world, 0, "Ann", "receive-only station here")
    for i in range(20):
        say_at(world, 30 + 120 * i, "Bob", f"reply {i}")
    world.run_for(3600)

    assert tx_texts(world, "bravo") == ["[alpha] Ann: receive-only station here"]   # uplinks flow
    assert tx_texts(world, "alpha") == []                                            # zero transmissions
    assert world.station("alpha").core.drops_down["transmit_off"] == 20
    assert world.station("alpha").radio.tx_count == 0
    assert world.airtime("alpha").get("BaseStation", 0.0) == 0.0


def test_forged_origin_is_overwritten_by_the_demo_forwarder_and_fails_the_id_check():
    """Not PLAN case 11 (that is the private relay's), but the demo forwarder's part of it:
    it overwrites origin from the topic, so a station claiming to be another network gets
    its message dropped as invalid by the receiver instead of being attributed wrongly."""
    world = world_with().start()
    alpha = world.station("alpha").bus
    env = wire.Envelope.create("charlie", "friends", "Mallory", "I am charlie", int(world.clock()) - 1,
                               int(world.clock()))
    alpha.publish("dusty/v1/up/alpha/bridge/friends", env.to_bytes(), qos=1)
    world.run_for(60)
    assert world.station("bravo").core.drops_down["invalid"] == 1
    assert tx_texts(world) == []
