"""SimAir, SimRadio and the virtual clock (owner: T4)."""

from __future__ import annotations

import asyncio
import random

import pytest
from dusty import airtime
from dusty.radio.base import ChannelInfo, Radio, SendResult
from dusty.sim import MeshSettings, SimAir, SimRadio, VirtualClock, run_now
from dusty.sim import timeline as tl
from dusty.sim.air import direct_packet_len
from dusty.sim.clock import SuspendedError


def air(**kw):
    clock = VirtualClock()
    return clock, SimAir("alpha", clock, **kw)


def run_all(clock: VirtualClock) -> None:
    while clock.next_due() is not None:
        clock.advance_to(clock.next_due())
        clock.pop()()


def test_airtime_is_charged_with_the_radios_own_settings():
    clock, a = air(settings=MeshSettings(sf=9, bw=125.0, cr=6))
    ann, base = SimRadio(a, "Ann"), SimRadio(a, "BaseStation", role="station", network="alpha")
    seconds = ann.say("dusty", "hello there")
    expected = airtime.time_on_air(airtime.group_text_packet_len("Ann", "hello there"), sf=9,
                                   bw_khz=125.0, cr=6, preamble=airtime.MESHCORE_PREAMBLE_ASSUMED)
    assert seconds == pytest.approx(expected)
    assert a.airtime == {"Ann": pytest.approx(expected)} and a.tx_count == {"Ann": 1}
    run_all(clock)
    msg = base.heard[0]
    assert (msg.sender, msg.text, msg.channel_name, msg.path_len) == ("Ann", "hello there", "dusty", 0)
    assert msg.heard_at == pytest.approx(clock.start + expected + a.delay_s)
    assert ann.heard == []                                   # never its own packet


def test_a_radio_without_the_channel_does_not_decode_it():
    clock, a = air()
    ann = SimRadio(a, "Ann")
    other = SimRadio(a, "Other", channels=("Public",))
    ann.say("dusty", "hi")
    run_all(clock)
    assert other.heard == []
    with pytest.raises(ValueError):
        other.say("dusty", "I have no such channel")


def test_total_loss_records_who_missed_it():
    clock, a = air(loss=1.0)
    ann, cat = SimRadio(a, "Ann"), SimRadio(a, "Cat")
    ann.say("dusty", "anyone?")
    run_all(clock)
    assert cat.heard == []
    missed = a.timeline.of(tl.MISSED)
    assert len(missed) == 1 and missed[0].to == ("Cat",)


def test_repeaters_re_flood_once_each_and_nobody_hears_twice():
    clock, a = air(loss=0.5, repeaters=3, rng=random.Random(4))
    ann = SimRadio(a, "Ann")
    others = [SimRadio(a, f"R{i}") for i in range(8)]
    ann.say("dusty", "flood me")
    run_all(clock)
    for r in others:
        assert len(r.heard) <= 1
    repeats = a.timeline.of(tl.REPEAT)
    assert len(repeats) == 3                                 # with this seed all three heard it
    assert all(a.airtime[e.who] > 0 for e in repeats)
    late = [r.heard[0] for r in others if r.heard and r.heard[0].path_len == 1]
    assert late, "with this seed some radios only got it from a repeater"
    rep_len = airtime.group_text_packet_len("Ann", "flood me", path_len=1)
    assert repeats[0].airtime == pytest.approx(a.time_on_air(rep_len))


def test_echo_own_reports_a_radios_own_send_back():
    clock, a = air()
    base = SimRadio(a, "BaseStation", role="station", network="alpha", echo_own=True)
    got = []

    async def on_event(ev):
        got.append(ev)

    run_now(base.start(on_event))
    assert run_now(base.send_channel("dusty", "[bravo] Bob: hi")).ok
    run_all(clock)
    assert [(m.sender, m.text) for m in got] == [("BaseStation", "[bravo] Bob: hi")]
    assert a.timeline.of(tl.TX)[0].network == "alpha"


def test_direct_messages_reach_only_the_addressee_and_never_a_station_event():
    clock, a = air()
    ann, cat, dee = SimRadio(a, "Ann"), SimRadio(a, "Cat"), SimRadio(a, "Dee")
    base = SimRadio(a, "BaseStation", role="station")
    events = []

    async def on_event(ev):
        events.append(ev)

    run_now(base.start(on_event))
    seconds = ann.dm("Cat", "psst")
    ann.dm("BaseStation", "even to the station")
    run_all(clock)
    assert [(d.sender, d.text) for d in cat.direct] == [("Ann", "psst")]
    assert dee.direct == [] and dee.heard == [] and cat.heard == []
    assert [d.text for d in base.direct] == ["even to the station"]
    assert events == []                                      # the Radio interface has no DMs
    assert seconds == pytest.approx(a.time_on_air(direct_packet_len("psst")))


def test_sim_radio_implements_the_radio_protocol():
    clock, a = air()
    base = SimRadio(a, "BaseStation", role="station", firmware="sim-1")
    assert isinstance(base, Radio)
    assert run_now(base.send_channel("dusty", "x")) == SendResult(False, "not_started", 0, 0)

    async def on_event(ev):
        pass

    run_now(base.start(on_event))
    info = run_now(base.info())
    assert (info.name, info.sf, info.bw, info.cr, info.firmware) == ("BaseStation", 7, 62.5, 5, "sim-1")
    assert run_now(base.channels()) == [ChannelInfo(0, "Public"), ChannelInfo(1, "dusty"), ChannelInfo(2, "Family")]
    assert run_now(base.send_channel("#DUSTY", "ok")) == SendResult(True, "", 0, 1)   # match_channel rules
    assert run_now(base.send_channel("nope", "x")).reason == "no_such_channel"
    assert run_now(base.send_channel("dusty", "x" * 131)).reason == "too_long"
    base.fail_reason = "radio_error"
    assert run_now(base.send_channel("dusty", "x")) == SendResult(False, "radio_error", 1, 1)
    assert run_now(base.request_readings("GardenSensor")) is None
    run_now(base.stop())
    run_now(base.stop())                                     # idempotent
    assert run_now(base.send_channel("dusty", "x")).reason == "not_started"


@pytest.mark.parametrize("name", ["", "x" * 33, "A: B", " Ann", "Bad\nName"])
def test_bad_radio_names_are_refused(name):
    _, a = air()
    with pytest.raises(ValueError):
        SimRadio(a, name)


def test_radio_names_are_unique_per_mesh_and_texts_must_fit_one_packet():
    _, a = air()
    ann = SimRadio(a, "Ann")
    with pytest.raises(ValueError):
        SimRadio(a, "Ann")
    with pytest.raises(ValueError):
        ann.say("dusty", "x" * 131)
    with pytest.raises(ValueError):
        ann.say("dusty", "")


def test_virtual_clock_runs_ties_in_order_and_never_goes_back():
    clock = VirtualClock(100.0)
    out = []
    clock.call_at(105, lambda: out.append("b"))
    clock.call_at(103, lambda: out.append("a"))
    clock.call_at(105, lambda: out.append("c"))
    clock.call_at(50, lambda: out.append("past"))            # clamped to now
    run_all(clock)
    assert out == ["past", "a", "b", "c"] and clock() == 105
    clock.advance_to(90)
    assert clock() == 105 and clock.elapsed() == 5


def test_run_now_refuses_a_coroutine_that_would_wait():
    async def yields():
        await asyncio.sleep(0)           # gives way to the loop: there is none

    with pytest.raises(SuspendedError):
        run_now(yields())

    async def sleeps():
        await asyncio.sleep(0.01)        # needs a running loop: fails at once, never hangs

    with pytest.raises(RuntimeError):
        run_now(sleeps())

    async def returns():
        return 42

    assert run_now(returns()) == 42
