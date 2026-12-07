"""Rate and airtime limits on a virtual clock (PLAN §3.7)."""

from __future__ import annotations

import math

import pytest
from dusty import airtime, wire
from dusty.station import AirtimeWindow, MemoryStore, SqliteStore, TokenBucket
from station.kit import DOWN, SF12, T0, drain, env, make_core, transmits


def test_token_bucket_burst_then_refill():
    b = TokenBucket(capacity=4, per_hour=12, start=T0)
    assert [b.take(T0) for _ in range(5)] == [True] * 4 + [False]
    assert b.ready_at(T0) == pytest.approx(T0 + 300)
    assert not b.take(T0 + 299)
    assert b.take(T0 + 300.001)
    assert b.available(T0 + 10 * 3600) == 4          # never above the burst


def test_airtime_window_rolls_over_an_hour():
    w = AirtimeWindow(budget_s=36.0)
    w.add(T0, 20.0)
    w.add(T0 + 100, 12.0)
    assert w.fits(T0 + 200, 4.0) and not w.fits(T0 + 200, 4.5)
    assert w.ready_at(T0 + 200, 10.0) == pytest.approx(T0 + 3600, abs=1e-6)
    assert w.used(T0 + 3600.5) == 12.0
    assert w.ready_at(T0, 37.0) == math.inf          # larger than the whole budget: never


def feed(core, clock, every_s: float, until_s: float):
    """One fresh downlink every ``every_s`` seconds; returns transmit times."""
    times = []
    k = 0
    while T0 + k * every_s < T0 + until_s:
        clock.t = max(clock.t, T0 + k * every_s)
        core.on_downlink(DOWN, env(text=f"m{k}", heard_at=clock()).to_bytes())
        times += [t for t, a in drain(core, clock, T0 + (k + 1) * every_s - 1e-6) if transmits([a])]
        k += 1
    return times


def test_burst_of_4_then_12_per_hour(clock):
    core = make_core(clock)
    times = feed(core, clock, every_s=10, until_s=3600)
    first_minute = [t for t in times if t < T0 + 60]
    assert len(first_minute) == 4                              # the burst
    assert len(times) <= 4 + 12                                # plus the refill over one hour
    assert len([t for t in times if t >= T0 + 60]) <= 12
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= 5.0                                    # tx_min_interval_s
    assert times[4] >= T0 + 300                                # first refilled token: 3600/12 s
    assert all(g >= 299 for g in gaps[4:])                     # after the burst: one per 300 s
    assert core.drops_down["rate_limited"] > 300
    assert core.counters["released"] == len(times)


def test_minimum_gap_between_transmissions(clock):
    core = make_core(clock)
    for i in range(4):
        core.on_downlink(DOWN, env(text=f"b{i}").to_bytes())
    times = [t for t, a in drain(core, clock, T0 + 60) if transmits([a])]
    assert len(times) == 4
    assert all(b - a >= 5.0 for a, b in zip(times, times[1:]))


def full_line_text() -> str:
    # 117 characters of text: "[bravo] Bob: " + 117 = 130 bytes on air, no truncation
    return "z" * 117


def test_airtime_cap_bites_before_the_count_limit_at_sf12(clock):
    """PLAN §5.3 case 8: at SF12 / BW 62.5 the 1 % budget (36 s an hour) runs out
    after two full-length lines, while the token bucket would still allow four."""
    text = full_line_text()
    line = wire.format_on_air(env(text=text))
    assert len(line.encode()) == 130
    per_line = airtime.time_on_air(airtime.group_text_packet_len(SF12.name, line), sf=12, bw_khz=62.5,
                                   cr=5, preamble=airtime.MESHCORE_PREAMBLE_ASSUMED)
    fit = int(36.0 // per_line)
    assert fit == 2 < 4

    core = make_core(clock, info=SF12)
    for i in range(4):
        core.on_downlink(DOWN, env(text=text[:-1] + str(i)).to_bytes())
    sent = transmits([a for _, a in drain(core, clock, T0 + 600)])
    assert len(sent) == fit
    assert sent[0].airtime_s == pytest.approx(per_line)
    assert core.drops_down["airtime"] == 4 - fit
    assert core.drops_down["rate_limited"] == 0
    snap = core.snapshot()["limits"]
    assert snap["airtime_used_s"] == pytest.approx(fit * per_line, abs=1e-3)
    assert snap["tokens"]["friends"] >= 1                     # tokens were not the limit


def test_short_lines_at_sf7_hit_the_count_limit_not_airtime(clock):
    core = make_core(clock)
    for i in range(6):
        core.on_downlink(DOWN, env(text=f"short {i}").to_bytes())
    sent = transmits([a for _, a in drain(core, clock, T0 + 600)])
    assert len(sent) == 4
    assert core.drops_down["rate_limited"] == 2 and core.drops_down["airtime"] == 0


def test_airtime_pct_is_configurable(clock):
    core = make_core(clock, info=SF12, airtime_pct=0.1)            # 3.6 s: not even one long line
    core.on_downlink(DOWN, env(text=full_line_text()).to_bytes())
    assert core.drops_down["airtime"] == 1 and core.queue_length == 0


def test_limits_survive_a_restart(tmp_path, clock):
    db = tmp_path / "station.db"
    core = make_core(clock, store=SqliteStore(db))
    for i in range(4):
        core.on_downlink(DOWN, env(text=f"b{i}").to_bytes())
    assert len(transmits([a for _, a in drain(core, clock, T0 + 60)])) == 4
    core.store.close()

    clock.t = T0 + 90
    restarted = make_core(clock, store=SqliteStore(db))
    assert restarted.snapshot()["limits"]["tokens"]["friends"] < 1
    restarted.on_downlink(DOWN, env(text="after restart", heard_at=clock()).to_bytes())
    assert transmits([a for _, a in drain(restarted, clock, T0 + 300)]) == []
    assert restarted.drops_down["rate_limited"] == 1


def test_fresh_store_gives_a_fresh_burst(clock):
    core = make_core(clock, store=MemoryStore())
    assert core.snapshot()["limits"]["tokens"]["friends"] == 4
