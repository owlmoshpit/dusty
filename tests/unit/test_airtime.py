"""LoRa time on air.

Source of the expected numbers: the Semtech SX1276/77/78/79 datasheet, section
4.1.1.7 "Time on air" (also Semtech AN1200.13, "LoRa Modem Designer's Guide").
The two 51-byte figures (BW 125 kHz, CR 4/5, 8-symbol preamble, explicit
header, CRC on: SF7 102.656 ms, SF12 2465.792 ms) agree with the LoRaWAN
airtime tables commonly published for a 51-byte PHY payload; they were not
re-fetched from such a calculator for this test. Every value here, including
those two, is also worked by hand from the formula in the comments.
"""

from __future__ import annotations

import pytest
from dusty import airtime


def ms(**kw):
    return airtime.time_on_air(**kw) * 1000


def test_published_lorawan_values():
    assert ms(payload_len=51, sf=7, bw_khz=125, cr=5, preamble=8) == pytest.approx(102.656, abs=1e-6)
    # SF12/BW125: symbol 32.768 ms > 16 ms, so low-data-rate optimisation is on.
    assert ms(payload_len=51, sf=12, bw_khz=125, cr=5, preamble=8) == pytest.approx(2465.792, abs=1e-6)


def test_hand_worked_values():
    # SF7 BW125 10 B: T_sym 1.024 ms; ceil((80-28+28+16)/28)=4 -> 8+4*5=28 symbols;
    # (8+4.25)*1.024 + 28*1.024 = 41.216 ms
    assert ms(payload_len=10, sf=7, bw_khz=125, cr=5, preamble=8) == pytest.approx(41.216)
    # The home preset, SF7 BW62.5 CR4/5, 100 B: T_sym 2.048 ms; ceil(816/28)=30 -> 158 symbols;
    # 12.25*2.048 + 158*2.048 = 348.672 ms (PLAN §3.7 estimated "about 0.35 s")
    assert ms(payload_len=100, sf=7, bw_khz=62.5, cr=5, preamble=8) == pytest.approx(348.672)
    # Same with CR 4/8: ceil(816/28)=30 -> 8+30*8=248 symbols; (12.25+248)*2.048 = 533.0 ms
    assert ms(payload_len=100, sf=7, bw_khz=62.5, cr=8, preamble=8) == pytest.approx(532.992)
    # Implicit header, no CRC, SF9 BW125 20 B: T_sym 4.096 ms; (160-36+28-20)/36 -> ceil(3.67)=4
    # -> 8+4*5=28 symbols; (8+4.25+28)*4.096 = 164.864 ms
    assert ms(payload_len=20, sf=9, bw_khz=125, cr=5, preamble=8, explicit_header=False,
              crc=False) == pytest.approx(164.864)


def test_ldro_threshold_is_strictly_above_16ms():
    assert airtime.needs_ldro(11, 125)          # 16.384 ms
    assert airtime.needs_ldro(10, 62.5)         # 16.384 ms
    assert not airtime.needs_ldro(11, 250)      # 8.192 ms
    assert not airtime.needs_ldro(7, 62.5)
    forced_off = ms(payload_len=51, sf=12, bw_khz=125, cr=5, preamble=8, ldro=False)
    assert forced_off < 2465.792                # LDRO costs airtime


def test_preamble_is_required_and_counts():
    with pytest.raises(TypeError):
        airtime.time_on_air(10, sf=7, bw_khz=125, cr=5)  # type: ignore[call-arg]
    a = ms(payload_len=10, sf=7, bw_khz=125, cr=5, preamble=8)
    b = ms(payload_len=10, sf=7, bw_khz=125, cr=5, preamble=16)
    assert b - a == pytest.approx(8 * 1.024)


@pytest.mark.parametrize("kw", [dict(sf=5), dict(sf=13), dict(cr=4), dict(cr=9), dict(bw_khz=0),
                                dict(payload_len=256), dict(payload_len=-1), dict(preamble=-1)])
def test_bad_inputs(kw):
    args = dict(payload_len=10, sf=7, bw_khz=125, cr=5, preamble=8)
    args.update(kw)
    with pytest.raises(ValueError):
        airtime.time_on_air(**args)


def test_group_text_packet_len():
    # "Base: " (6) + 5 + 13 = 24 -> 32 bytes of ciphertext; + 1+1+0+1+2 = 37
    assert airtime.group_text_packet_len("Base", "[a] x: hello!") == 37
    # exactly one 16-byte block: 5 + "B: " (3) + 8 = 16 -> no padding block added
    assert airtime.group_text_packet_len("B", "12345678") == 5 + 16
    assert airtime.group_text_packet_len("B", "12345678", path_len=3) == 5 + 3 + 16


def test_on_air_budget_keeps_a_downlink_inside_one_meshcore_packet():
    from dusty.wire import on_air_budget
    assert on_air_budget("BaseStation") == 130
    assert on_air_budget("N" * 28) == 130     # 160 - len("N"*28 + ": ")
    assert on_air_budget("N" * 29) == 129
    assert on_air_budget("N" * 32) == 126
    for name in ("BaseStation", "N" * 32, "Ünïcödé" * 4):
        text = "x" * on_air_budget(name)
        # header (1) + path_len (1) + 184-byte payload limit
        assert airtime.group_text_packet_len(name, text) <= 2 + 184
