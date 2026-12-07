"""``SimRadio``: a MeshCore radio on a :class:`~dusty.sim.air.SimAir`.

It implements the frozen :class:`dusty.radio.base.Radio` protocol, so a real
``StationCore`` (in ``SimWorld``) or a real ``Station`` runner (in ``dusty sim
up``) drives it exactly as it drives a USB companion. The same class is also a
simulated handheld: a person types with :meth:`SimRadio.say` and
:meth:`SimRadio.dm`, and everything the radio decodes is kept in ``heard`` and
``direct``.

As with ``MeshcoreRadio``, direct messages are never handed to the station:
the ``Radio`` interface has no event for them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..radio.base import (
    REASON_NO_SUCH_CHANNEL,
    REASON_NOT_STARTED,
    REASON_TOO_LONG,
    ChannelInfo,
    ChannelMessage,
    OnEvent,
    RadioInfo,
    SendResult,
    TelemetryReading,
    match_channel,
)
from ..wire import MAX_ON_AIR_BYTES, MAX_SENDER_CHARS, on_air_budget, parse_channel_text
from .air import SimAir

DEFAULT_CHANNELS = ("Public", "dusty", "Family")
ROLES = ("handheld", "station")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def check_radio_name(name: str) -> str:
    """A node name a simulated radio may use: 1-32 characters, no control
    characters and no ``": "`` (it would split the on-air ``Name: text``)."""
    if not isinstance(name, str) or not name or len(name) > MAX_SENDER_CHARS:
        raise ValueError(f"radio name must be 1-{MAX_SENDER_CHARS} characters")
    if _CONTROL.search(name) or ": " in name or name != name.strip():
        raise ValueError("radio name must not contain control characters, ': ' or outer spaces")
    return name


@dataclass(frozen=True)
class SentRecord:
    channel: str
    channel_idx: int
    text: str
    at: float
    airtime: float


@dataclass(frozen=True)
class DirectRecord:
    sender: str
    text: str
    at: float


class SimRadio:
    """A radio on ``air``. ``role`` is ``"station"`` for a base station's radio
    (its sends are recorded as station transmissions) or ``"handheld"``.

    ``network`` labels a station radio's events. ``echo_own`` makes it report
    its own channel sends back as heard messages (a chatty companion: the
    station's own-transmission guard must catch them). ``readings`` answers
    :meth:`request_readings` like ``FakeRadio``. ``fail_reason`` makes every
    send fail with that reason.
    """

    def __init__(self, air: SimAir, name: str, *, role: str = "handheld",
                 channels=DEFAULT_CHANNELS, network: str = "", echo_own: bool = False,
                 readings: dict | None = None, firmware: str = "sim"):
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        self.air = air
        self.name = check_radio_name(name)
        self.role = role
        self.network = network
        self.echo_own = echo_own
        self.firmware = firmware
        self.readings = dict(readings or {})
        self._channels = [ChannelInfo(i, str(c)) for i, c in enumerate(channels)]
        self.heard: list[ChannelMessage] = []
        self.direct: list[DirectRecord] = []
        self.sent: list[SentRecord] = []
        self.requests: list[tuple[str, str]] = []
        self.tx_count = 0
        self.fail_reason: str | None = None
        self.started = False
        self._on_event: OnEvent | None = None
        air.attach(self)

    # ------------------------------------------------------------------ helpers
    def info_now(self) -> RadioInfo:
        return self.air.settings.info(self.name, self.firmware)

    @property
    def connected(self) -> bool:
        """Polled by the ``Station`` runner's radio keeper; a simulated radio never drops."""
        return True

    def has_channel(self, name: str) -> bool:
        return match_channel(name, self._channels) is not None

    def channel_names(self) -> list[str]:
        return [c.name for c in self._channels]

    def heard_lines(self) -> list[str]:
        """What this radio's screen shows: ``"Sender: text"`` per heard channel message."""
        return [f"{m.sender}: {m.text}" if m.sender else m.text for m in self.heard]

    # ------------------------------------------------------------------ Radio protocol
    async def start(self, on_event: OnEvent) -> None:
        self._on_event = on_event
        self.started = True

    async def stop(self) -> None:
        self.started = False
        self._on_event = None

    async def send_channel(self, channel: str, text: str) -> SendResult:
        if not self.started:
            return SendResult(False, REASON_NOT_STARTED, self.tx_count, self.tx_count)
        ch = match_channel(channel, self._channels)
        if ch is None:
            return SendResult(False, REASON_NO_SUCH_CHANNEL, self.tx_count, self.tx_count)
        if len(text.encode("utf-8")) > MAX_ON_AIR_BYTES:
            return SendResult(False, REASON_TOO_LONG, self.tx_count, self.tx_count)
        if self.fail_reason:
            return SendResult(False, self.fail_reason, self.tx_count, self.tx_count)
        before = self.tx_count
        self._transmit(ch, text)
        return SendResult(True, "", before, self.tx_count)

    async def info(self) -> RadioInfo:
        return self.info_now()

    async def channels(self) -> list[ChannelInfo]:
        return list(self._channels)

    async def request_readings(self, node: str, password: str = "") -> TelemetryReading | None:
        self.requests.append((node, password))
        if node not in self.readings:
            return None
        return TelemetryReading(node, list(self.readings[node]), self.air.scheduler.now())

    # ------------------------------------------------------------------ a person using it
    def say(self, channel: str, text: str) -> float:
        """Type ``text`` on ``channel`` and send it. Returns the seconds on air."""
        ch = match_channel(channel, self._channels)
        if ch is None:
            raise ValueError(f"{self.name} has no channel {channel!r} (has {self.channel_names()})")
        self._check_text(text)
        return self._transmit(ch, text)

    def dm(self, to: str, text: str) -> float:
        """Send a direct message to the radio named ``to`` on this mesh."""
        self._check_text(text)
        seconds = self.air.transmit_direct(self, to, text)
        self.tx_count += 1
        self.sent.append(SentRecord("", -1, text, self.air.scheduler.now(), seconds))
        return seconds

    def _check_text(self, text: str) -> None:
        if not text or _CONTROL.search(text):
            raise ValueError("message text must be non-empty without control characters")
        budget = on_air_budget(self.name)
        if len(text.encode("utf-8")) > budget:
            raise ValueError(f"message too long for one packet ({budget} bytes at most)")

    def _transmit(self, ch: ChannelInfo, text: str) -> float:
        seconds = self.air.transmit(self, ch.name, text)
        self.tx_count += 1
        self.sent.append(SentRecord(ch.name, ch.idx, text, self.air.scheduler.now(), seconds))
        return seconds

    # ------------------------------------------------------------------ called by SimAir
    def _receive_channel(self, sender_name: str, channel: str, text: str, sent_at: int,
                         path_len: int | None, at: float) -> None:
        ch = match_channel(channel, self._channels)
        if ch is None:      # pragma: no cover - SimAir only delivers decodable packets
            return
        sender, body = parse_channel_text(f"{sender_name}: {text}")
        msg = ChannelMessage(channel_idx=ch.idx, channel_name=ch.name, sender=sender, text=body,
                             sender_timestamp=int(sent_at), path_len=path_len, heard_at=at)
        self.heard.append(msg)
        if self.started and self._on_event is not None:
            self.air.scheduler.run_coro(self._on_event(msg))

    def _receive_direct(self, sender: str, text: str, at: float) -> None:
        # kept for the person holding this radio; never an event (Radio has no DMs)
        self.direct.append(DirectRecord(sender, text, at))


__all__ = ["DEFAULT_CHANNELS", "DirectRecord", "SentRecord", "SimRadio", "check_radio_name"]
