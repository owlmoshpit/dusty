"""The Radio interface: what the station (and the simulator) needs from a MeshCore radio.

Implementations: ``radio.fake.FakeRadio`` (scripted, here), ``radio.meshcore``
(the USB companion, T2) and ``sim.SimRadio`` (T4). Everything is async and runs
on the station's event loop.

Facts from the meshcore 2.3.8 library that shape this interface (read from its
reader.py / commands/):
- CHANNEL_MSG_RECV payloads carry ``channel_idx``, ``path_len`` (255 = direct),
  ``txt_type``, ``sender_timestamp``, ``text`` ("Name: message") and, for v3
  frames, ``SNR``.
- SELF_INFO carries ``name``, ``tx_power``, ``radio_freq`` (MHz),
  ``radio_bw`` (kHz), ``radio_sf``, ``radio_cr``.
- DEVICE_INFO (firmware protocol >= 3) carries ``max_channels``, ``ver``,
  ``fw_build`` and ``model``.
- STATS_PACKETS carries ``sent``, ``flood_tx``, ``direct_tx``, ``recv`` ...
- ``send_chan_msg(chan, msg)`` answers OK or ERROR; OK means "accepted by the
  radio", not "delivered".
Direct messages are deliberately not part of this interface: they are never
bridged or published.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Awaitable, Callable, Protocol, Union, runtime_checkable

# SendResult.reason values. "" when ok.
REASON_NOT_STARTED = "not_started"
REASON_NO_SUCH_CHANNEL = "no_such_channel"
REASON_TOO_LONG = "too_long"
REASON_RADIO_ERROR = "radio_error"
REASON_TIMEOUT = "timeout"
SEND_REASONS = (REASON_NOT_STARTED, REASON_NO_SUCH_CHANNEL, REASON_TOO_LONG,
                REASON_RADIO_ERROR, REASON_TIMEOUT)


@dataclass(frozen=True)
class ChannelMessage:
    """A group/channel text the radio heard (or reported back)."""

    channel_idx: int
    channel_name: str          # "" if the radio has no name for that slot
    sender: str                # from "Name: text"; "" if there was no prefix
    text: str                  # the message without the "Name: " prefix
    sender_timestamp: int      # sender's clock, unix seconds; 0 if unset
    path_len: int | None       # hops the flood took; None if unknown
    heard_at: float            # station clock when heard, unix seconds (injected clock)
    snr: float | None = None
    rssi: float | None = None


@dataclass(frozen=True)
class TelemetryReading:
    """Readings from one sensor node, polled (request_readings) or pushed."""

    node: str
    readings: list = field(default_factory=list)   # [{"channel": 1, "type": "temperature", "value": 21.5}]
    heard_at: float = 0.0


RadioEvent = Union[ChannelMessage, TelemetryReading]
OnEvent = Callable[[RadioEvent], Awaitable[None]]


@dataclass(frozen=True)
class SendResult:
    """Outcome of send_channel. ``ok`` means the radio accepted the packet.

    ``tx_count_before/after`` are the radio's packets-sent counter (MeshCore
    STATS_PACKETS ``sent``) read around the send, or None when not read.
    """

    ok: bool
    reason: str = ""
    tx_count_before: int | None = None
    tx_count_after: int | None = None


@dataclass(frozen=True)
class RadioInfo:
    name: str                  # the radio's own advertised node name
    freq: float                # MHz, e.g. 910.525
    bw: float                  # kHz, e.g. 62.5
    sf: int                    # spreading factor 7..12
    cr: int                    # coding-rate denominator 5..8 (5 = 4/5)
    tx_power: int              # dBm
    firmware: str              # e.g. "v1.19.0-a292187"; "" if unknown


@dataclass(frozen=True)
class ChannelInfo:
    idx: int
    name: str


@runtime_checkable
class Radio(Protocol):
    async def start(self, on_event: OnEvent) -> None:
        """Connect and begin delivering events to ``await on_event(ev)``.
        Returns once the radio is ready; events arrive afterwards."""
        ...

    async def stop(self) -> None:
        """Stop events and release the radio. Safe to call twice."""
        ...

    async def send_channel(self, channel: str, text: str) -> SendResult:
        """Transmit ``text`` on the channel named ``channel`` (see match_channel).

        ``text`` is sent as is; the radio prefixes its own name on air. Text
        over wire.MAX_ON_AIR_BYTES UTF-8 bytes is refused with reason
        ``too_long`` (callers truncate first). Never retries.
        """
        ...

    async def info(self) -> RadioInfo: ...

    async def channels(self) -> list[ChannelInfo]:
        """Configured channel slots with a non-empty name, in slot order."""
        ...

    async def request_readings(self, node: str, password: str = "") -> TelemetryReading | None:
        """Ask one sensor node for telemetry; None if it did not answer.
        The result is returned, not also delivered as an event."""
        ...


def channel_key(name: str) -> str:
    """Comparison key for channel names: case-insensitive, leading '#' ignored."""
    return name.lstrip("#").casefold()


def match_channel(name: str, channels: list[ChannelInfo]) -> ChannelInfo | None:
    """Find a channel by name: exact match first, then by :func:`channel_key`."""
    for ch in channels:
        if ch.name == name:
            return ch
    key = channel_key(name)
    for ch in channels:
        if channel_key(ch.name) == key:
            return ch
    return None


def is_public_channel(name: str) -> bool:
    """MeshCore's community channel, which is never bridged without allow_public."""
    return channel_key(name) == "public"


__all__ = [
    "ChannelInfo", "ChannelMessage", "OnEvent", "Radio", "RadioEvent", "RadioInfo",
    "REASON_NO_SUCH_CHANNEL", "REASON_NOT_STARTED", "REASON_RADIO_ERROR", "REASON_TIMEOUT",
    "REASON_TOO_LONG", "SEND_REASONS", "SendResult", "TelemetryReading", "channel_key",
    "is_public_channel", "match_channel",
]
