"""Downlink: what an envelope from the relay goes through before it is transmitted."""

from __future__ import annotations

import dataclasses
import json

import pytest
from dusty import wire
from dusty.radio.base import SendResult
from dusty.station import MemoryStore, Transmit, same_on_air
from dusty.station.core import SLOT_MARGIN_S, transmit_slot
from station.kit import DOWN, INFO, NOTICE, T0, drain, env, heard, make_cfg, make_core, transmits


def queue_and_drain(core, clock, *envs, until=60.0):
    for e in envs:
        core.on_downlink(DOWN, e.to_bytes() if isinstance(e, wire.Envelope) else e)
    return transmits([a for _, a in drain(core, clock, clock() + until)])


def test_downlink_waits_two_to_three_seconds_then_transmits_the_on_air_line(clock):
    core = make_core(clock)
    assert core.on_downlink(DOWN, env().to_bytes()) == []
    assert transmits(core.tick()) == []                       # not yet: tx_delay_s
    wake = core.next_wakeup()
    assert T0 + 2.0 <= wake <= T0 + 3.0                       # 2 s + up to 1 s jitter
    clock.t = wake
    (tx,) = transmits(core.tick())
    assert isinstance(tx, Transmit)
    assert (tx.channel, tx.text, tx.bridge, tx.origin) == ("dusty", "[bravo] Bob: at the trailhead",
                                                            "friends", "bravo")
    assert tx.not_before == wake and tx.airtime_s > 0


def test_transmit_slot_is_a_hash_of_network_and_message_not_the_rng(clock):
    """Replaces the random jitter: the wait is tx_delay_s plus a slot picked
    with sha256(network|id), so it is the same for any rng, process or restart."""
    a = make_core(clock, seed=1)
    b = make_core(clock, seed=2)
    for core in (a, b):
        core.on_downlink(DOWN, env().to_bytes())
    (qa,), (qb,) = a.queued(), b.queued()
    assert qa.not_before == qb.not_before
    e = env()
    assert qa.not_before == T0 + 2.0 + transmit_slot("alpha", e.id, qa.airtime_s, 1.0)


def test_transmit_slots_are_spread_over_the_window_and_more_than_a_line_apart():
    import math

    for airtime_s, k in ((0.222, 3), (0.508, 2), (0.9, 1), (5.4, 1)):
        offsets = {transmit_slot(net, f"{i:016x}", airtime_s, 1.0)
                   for net in ("alpha", "alpha2", "bravo") for i in range(200)}
        assert len(offsets) == k and min(offsets) == 0.0
        assert max(offsets) == (1.0 if k > 1 else 0.0)                 # never past tx_jitter_s
        gaps = [y - x for x, y in zip(sorted(offsets), sorted(offsets)[1:])]
        assert all(g >= airtime_s + SLOT_MARGIN_S for g in gaps)
    assert transmit_slot("alpha", "x", 0.2, 0.0) == 0.0                 # no jitter, no slots
    picks = [transmit_slot("alpha", f"{i:016x}", 0.222, 1.0) for i in range(3000)]
    assert all(math.isclose(picks.count(o) / 3000, 1 / 3, abs_tol=0.04) for o in set(picks))


def test_queued_is_a_read_only_view_of_the_queue(clock):
    core = make_core(clock)
    e = env()
    core.on_downlink(DOWN, e.to_bytes())
    (q,) = core.queued()
    assert (q.id, q.ckey, q.bridge, q.channel, q.line) == (e.id, e.ckey, "friends", "dusty",
                                                            "[bravo] Bob: at the trailhead")
    assert q.received_at == T0 and q.expires_at == T0 + 120 and q.envelope == e
    with pytest.raises(dataclasses.FrozenInstanceError):
        q.not_before = 0.0                                              # type: ignore[misc]
    assert core.queue_length == 1


def test_on_drop_names_the_message_for_every_drop(clock):
    seen = []
    core = make_core(clock)
    core.on_drop = seen.append
    stale = env(text="old news", heard_at=T0 - 121)
    core.on_downlink(DOWN, stale.to_bytes())
    core.on_downlink(DOWN, b"not json")
    core.on_heard(heard(text="[bravo] Bob: relayed"))
    core.on_publish_failed(core.on_heard(heard(text="lost on the way"))[0])
    tx = Transmit("dusty", "[bravo] Bob: x", T0, id="i1", ckey="c1", bridge="friends", origin="bravo")
    core.on_sent(tx, SendResult(False, "radio_error"))
    got = [(d.direction, d.reason, d.id, d.text) for d in seen]
    assert got == [("down", "stale", stale.id, "old news"), ("down", "invalid", "", ""),
                   ("up", "marker", "", "[bravo] Bob: relayed"),
                   ("up", "not_connected", got[3][2], "lost on the way"),
                   ("down", "send_radio_error", "i1", "[bravo] Bob: x")]
    assert len(got[3][2]) == 16                                         # the envelope's id
    assert seen[3].bridge == "friends" and seen[3].sender == "Bob"
    assert core.drops_down == {"stale": 1, "invalid": 1, "send_radio_error": 1}
    assert core.drops_up == {"marker": 1, "not_connected": 1}


def test_on_publish_failed_returns_an_empty_list(clock):
    core = make_core(clock)
    (status,) = core.on_connected()
    assert core.on_publish_failed(status) == [] and core.counters["status_not_sent"] == 1


def test_a_failing_on_drop_callback_does_not_break_the_core(clock):
    def boom(_):
        raise RuntimeError("boom")

    core = make_core(clock)
    core.on_drop = boom
    assert core.on_downlink(DOWN, b"not json") == []
    assert core.drops_down["invalid"] == 1


def test_stale_downlink_is_dropped(clock):
    core = make_core(clock)
    assert queue_and_drain(core, clock, env(heard_at=T0 - 121)) == []
    assert core.drops_down["stale"] == 1
    assert len(queue_and_drain(core, clock, env(text="fresh", heard_at=clock() - 100))) == 1


def test_item_that_goes_stale_in_the_queue_is_dropped_not_sent(clock):
    core = make_core(clock, tx_delay_s=10, tx_jitter_s=0)
    core.on_downlink(DOWN, env(heard_at=T0 - 115).to_bytes())   # 5 s left, 10 s wait
    assert transmits([a for _, a in drain(core, clock, T0 + 60)]) == []
    assert core.drops_down["stale"] == 1


def test_future_heard_at_still_expires_relative_to_receipt(clock):
    """A heard_at in the future cannot keep an item queued past 120 s after receipt:
    with no token for 300 s it is dropped at once as rate_limited."""
    core = make_core(clock, tx_delay_s=0, tx_jitter_s=0, tx_min_interval_s=0, tx_burst=1)
    core.on_downlink(DOWN, env(text="one").to_bytes())
    assert len(transmits(core.tick())) == 1
    core.on_downlink(DOWN, env(text="from the future", heard_at=T0 + 10_000).to_bytes())
    assert transmits([a for _, a in drain(core, clock, T0 + 3600)]) == []
    assert core.drops_down["rate_limited"] == 1


def test_duplicate_id_is_dropped_while_queued_and_after_sending(clock):
    core = make_core(clock)
    e = env()
    assert len(queue_and_drain(core, clock, e, e)) == 1
    assert queue_and_drain(core, clock, e) == []
    assert core.drops_down["duplicate"] == 2


def test_persistent_dedup_lasts_an_hour_and_survives_a_restart(clock):
    store = MemoryStore()
    core = make_core(clock, store=store)
    e = env(sent_at=T0 - 2, heard_at=T0)
    assert len(queue_and_drain(core, clock, e)) == 1
    clock.t = T0 + 1800
    again = env(sent_at=T0 - 2, heard_at=clock())            # redelivered later: same id, fresh
    assert again.id == e.id
    core2 = make_core(clock, store=store)                    # a restart, same store
    assert queue_and_drain(core2, clock, again) == []
    assert core2.drops_down["duplicate"] == 1
    clock.t = T0 + 3700                                      # downlink_dedup_s = 3600 has passed
    assert len(queue_and_drain(core2, clock, env(sent_at=T0 - 2, heard_at=clock()))) == 1


def test_same_content_from_another_origin_is_not_sent_twice(clock):
    core = make_core(clock)
    a = env(origin="bravo")
    b = env(origin="charlie")                    # same sender, time and text: same ckey
    assert a.ckey == b.ckey and a.id != b.id
    assert len(queue_and_drain(core, clock, a, b)) == 1
    assert core.drops_down["duplicate"] == 1


def test_overlap_drop_when_we_heard_the_ckey_on_air(clock):
    core = make_core(clock)
    core.on_heard(heard(sender="Bob", text="at the trailhead", ts=T0 - 2))
    assert queue_and_drain(core, clock, env(sender="Bob", text="at the trailhead", sent_at=T0 - 2)) == []
    assert core.drops_down["overlap"] == 1


def test_overlap_rechecked_after_the_wait(clock):
    core = make_core(clock)
    core.on_downlink(DOWN, env(sender="Bob", text="hi", sent_at=T0 - 2).to_bytes())
    clock.advance(1.0)                                        # our radio hears it 1 s later
    core.on_heard(heard(sender="Bob", text="hi", ts=T0 - 2, at=clock()))
    assert transmits([a for _, a in drain(core, clock, T0 + 60)]) == []
    assert core.drops_down["overlap"] == 1


def test_overlap_window_is_ten_minutes(clock):
    core = make_core(clock)
    core.on_heard(heard(sender="Bob", text="hi", ts=T0 - 2))
    clock.advance(601)
    e = env(sender="Bob", text="hi", sent_at=T0 - 2, heard_at=clock())
    assert len(queue_and_drain(core, clock, e)) == 1


def test_another_station_on_our_mesh_sending_the_same_line_first(clock):
    """Two base stations on one mesh both get the downlink: whoever's jitter ends
    first transmits, the other hears that line on air and drops its copy."""
    core = make_core(clock)
    core.on_downlink(DOWN, env().to_bytes())
    clock.advance(1.5)
    core.on_heard(heard(sender="OtherBase", text="[bravo] Bob: at the trailhead", at=clock()))
    assert transmits([a for _, a in drain(core, clock, T0 + 60)]) == []
    assert core.drops_down["overlap"] == 1 and core.drops_up["marker"] == 1


def test_other_station_truncated_differently_still_counts_as_the_same_line(clock):
    long = "word " * 40
    core = make_core(clock)
    theirs = wire.format_on_air(env(text=long), 100)          # a longer radio name: shorter budget
    core.on_heard(heard(sender="X" * 40, text=theirs))
    assert queue_and_drain(core, clock, env(text=long)) == []
    assert core.drops_down["overlap"] == 1


def test_same_on_air():
    assert same_on_air("[b] Bob: hi", "[b] Bob: hi")
    assert not same_on_air("[b] Bob: hi", "[b] Bob: hi there")       # neither truncated
    assert same_on_air("[b] Bob: a long line of text..", "[b] Bob: a long line of text that goes on")
    assert not same_on_air("[b] B..", "[b] Bob: hi")                   # too short to trust


def test_queue_holds_ten_and_drops_the_oldest(clock):
    core = make_core(clock, tx_delay_s=30, tx_jitter_s=0)
    envs = [env(text=f"m{i}") for i in range(12)]
    for e in envs:
        core.on_downlink(DOWN, e.to_bytes())
    assert core.queue_length == 10 and core.drops_down["queue_full"] == 2
    assert [q.env.text for q in core._queue][0] == "m2"


def test_unknown_bridge_invalid_payload_and_own_origin(clock):
    core = make_core(clock)
    core.on_downlink("dusty/v1/down/alpha/bridge/other", env(bridge="other").to_bytes())
    core.on_downlink(DOWN, b"not json")
    core.on_downlink(DOWN, env(bridge="other").to_bytes())             # payload bridge != topic
    bad = json.loads(env().to_bytes())
    bad["origin"] = "charlie"                                           # forged: id no longer matches
    core.on_downlink(DOWN, json.dumps(bad))
    core.on_downlink(DOWN, env(origin="alpha").to_bytes())
    core.on_downlink("dusty/v1/down/bravo/bridge/friends", env().to_bytes())
    assert dict(core.drops_down) == {"unknown_bridge": 1, "invalid": 4, "own_origin": 1}
    assert core.queue_length == 0


def test_radio_down_drops_downlinks_and_the_queue(clock):
    core = make_core(clock)
    core.on_downlink(DOWN, env(text="queued").to_bytes())
    actions = core.on_radio(False)
    assert [json.loads(a.payload)["radio"] for a in actions] == ["down"]
    assert core.queue_length == 0 and core.drops_down["radio_down"] == 1
    core.on_downlink(DOWN, env(text="later").to_bytes())
    assert core.drops_down["radio_down"] == 2
    up = core.on_radio(True, INFO)
    assert [json.loads(a.payload)["radio"] for a in up] == ["up"]
    assert core.on_radio(True, INFO) == []                   # no change, no status


def test_failed_send_is_counted_and_not_retried(clock):
    core = make_core(clock)
    (tx,) = queue_and_drain(core, clock, env())
    core.on_sent(tx, SendResult(False, "radio_error"))
    assert core.drops_down["send_radio_error"] == 1 and core.counters["transmitted"] == 0
    assert transmits([a for _, a in drain(core, clock, clock() + 600)]) == []


def test_transmitted_string_is_truncated_to_the_radio_budget(clock):
    long_name = "N" * 40                                          # budget 166-5-42 = 119
    info = dataclasses.replace(INFO, name=long_name)
    core = make_core(clock, info=info)
    (tx,) = queue_and_drain(core, clock, env(text="x" * 300))
    assert len(tx.text.encode()) == wire.on_air_budget(long_name) == 119
    assert tx.text.endswith("..")


def test_max_on_air_bytes_lowers_the_cap(clock):
    core = make_core(clock, max_on_air_bytes=60)
    (tx,) = queue_and_drain(core, clock, env(text="y" * 300))
    assert len(tx.text.encode()) == 60


def test_notices_are_counted_by_kind(clock):
    core = make_core(clock)
    n1 = wire.Notice("overlap", int(T0), bridge="friends", other="bravo", detail="same air")
    n2 = wire.Notice("rate_limited", int(T0), bridge="friends")
    for n in (n1, n2, n1):
        assert core.on_bus_message(NOTICE, n.to_bytes()) == []
    core.on_bus_message(NOTICE, b'{"v":1,"kind":"weird","at":1}')         # unknown kind -> info
    core.on_bus_message(NOTICE, b"junk")
    assert dict(core.notices) == {"overlap": 2, "rate_limited": 1, "info": 1}
    assert core.counters["notice_invalid"] == 1
    assert core.last_notices[-1]["kind"] == "info"


def test_status_publishes_are_retained_qos1_with_radio_state(clock):
    core = make_core(clock)
    (p,) = core.on_connected()
    assert (p.topic, p.retain, p.qos) == ("dusty/v1/status/alpha", True, 1)
    assert json.loads(p.payload) == {"state": "online", "at": int(T0), "radio": "up", "v": 1}
    (off,) = core.shutdown()
    assert json.loads(off.payload)["state"] == "offline"
    topic, will = core.will()
    assert topic == "dusty/v1/status/alpha" and json.loads(will) == {"state": "offline", "at": 0,
                                                                    "radio": "unknown", "v": 1}


def test_core_without_radio_info_reports_radio_unknown_then_up(clock):
    from dusty.station import StationCore
    core = StationCore(make_cfg(), None, clock)
    assert json.loads(core.on_connected()[0].payload)["radio"] == "unknown"
    core.on_downlink(DOWN, env().to_bytes())
    assert core.drops_down["radio_down"] == 1
    assert json.loads(core.on_radio(True, INFO)[0].payload)["radio"] == "up"


@pytest.mark.parametrize("seed", range(5))
def test_next_wakeup_never_spins(clock, seed):
    core = make_core(clock, seed=seed)
    for i in range(30):
        core.on_downlink(DOWN, env(text=f"m{i}", heard_at=clock()).to_bytes())
        drain(core, clock, clock() + 7)
    drain(core, clock, clock() + 7200)
    assert core.queue_length == 0
