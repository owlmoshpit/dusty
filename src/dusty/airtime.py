"""LoRa time on air, for the station's airtime budget and the simulator.

Formula: Semtech SX1276/77/78/79 datasheet, section 4.1.1.7 "Time on air"
(the same formula is in Semtech application note AN1200.13, "LoRa Modem
Designer's Guide"):

    T_sym      = 2^SF / BW
    T_preamble = (n_preamble + 4.25) * T_sym
    n_payload  = 8 + max(ceil((8*PL - 4*SF + 28 + 16*CRC - 20*IH) / (4*(SF - 2*DE))) * (CR + 4), 0)
    T_packet   = T_preamble + n_payload * T_sym

with PL the PHY payload in bytes, IH = 1 for an implicit header, CRC = 1 when
the payload CRC is on, DE = 1 when low-data-rate optimisation is on, and CR
1..4 for coding rates 4/5..4/8.

Units follow MeshCore's radio settings: bandwidth in kHz (62.5), coding rate
as the denominator 5..8 (5 means 4/5). Results are in seconds.
"""

from __future__ import annotations

import math

LDRO_SYMBOL_TIME_S = 0.016   # low-data-rate optimisation is on above this symbol time

def meshcore_preamble(sf: int) -> int:
    """Preamble symbols MeshCore transmits: 32 at SF5-8, 16 at SF9-12.

    ``preambleLengthForSF`` in MeshCore's RadioLibWrappers.h (companion-v1.19.0,
    interfaces.md §16). Older firmware used 16 everywhere; counting 32 at low SF
    only over-counts for it, which is the safe side of an airtime cap."""
    return 32 if sf <= 8 else 16


def symbol_time(sf: int, bw_khz: float) -> float:
    """Seconds per LoRa symbol."""
    _check(sf, bw_khz, 5)
    return (2 ** sf) / (bw_khz * 1000.0)


def needs_ldro(sf: int, bw_khz: float) -> bool:
    """Low-data-rate optimisation is auto-enabled when the symbol time exceeds 16 ms."""
    return symbol_time(sf, bw_khz) > LDRO_SYMBOL_TIME_S


def time_on_air(
    payload_len: int,
    *,
    sf: int,
    bw_khz: float,
    cr: int,
    preamble: int,
    explicit_header: bool = True,
    crc: bool = True,
    ldro: bool | None = None,
) -> float:
    """Seconds one LoRa packet with ``payload_len`` PHY payload bytes occupies the air.

    ``cr`` is 5..8 (coding rate 4/cr). ``ldro=None`` applies the automatic
    rule (:func:`needs_ldro`); pass True/False to force it.
    """
    _check(sf, bw_khz, cr)
    if payload_len < 0 or payload_len > 255:
        raise ValueError("payload_len must be 0-255 bytes")
    if preamble < 0:
        raise ValueError("preamble must be >= 0 symbols")
    t_sym = symbol_time(sf, bw_khz)
    de = 1 if (needs_ldro(sf, bw_khz) if ldro is None else ldro) else 0
    ih = 0 if explicit_header else 1
    crc_on = 1 if crc else 0
    num = 8 * payload_len - 4 * sf + 28 + 16 * crc_on - 20 * ih
    den = 4 * (sf - 2 * de)
    # Semtech's CR is 1..4, so (CR + 4) is MeshCore's denominator cr.
    n_payload = 8 + max(math.ceil(num / den) * cr, 0)
    t_preamble = (preamble + 4.25) * t_sym
    return t_preamble + n_payload * t_sym


def group_text_packet_len(sender: str, text: str, path_len: int = 0) -> int:
    """PHY payload bytes of a MeshCore flood channel ("group text") packet.

    header (1) + path length (1) + path (``path_len`` 1-byte hashes) +
    channel hash (1) + MAC (2) + AES-128 ciphertext of
    ``timestamp (4) + flags (1) + "<sender>: <text>"``, zero-padded up to the
    next 16-byte boundary. ``text`` is what a station passes to send_channel;
    the radio adds its own name as ``sender``.
    """
    plain = 4 + 1 + len(f"{sender}: ".encode("utf-8")) + len(text.encode("utf-8"))
    cipher = -(-plain // 16) * 16
    return 1 + 1 + path_len + 1 + 2 + cipher


def _check(sf: int, bw_khz: float, cr: int) -> None:
    if not 6 <= sf <= 12:
        raise ValueError("sf must be 6-12")
    if not bw_khz > 0:
        raise ValueError("bw_khz must be positive")
    if not 5 <= cr <= 8:
        raise ValueError("cr must be 5-8 (coding rate 4/5 .. 4/8)")


__all__ = [
    "LDRO_SYMBOL_TIME_S", "group_text_packet_len", "meshcore_preamble",
    "needs_ldro", "symbol_time", "time_on_air",
]
