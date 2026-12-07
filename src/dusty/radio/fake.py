"""A scripted radio for tests and ``dusty station run --fake script.json``. No hardware.

Script format (every key optional; see examples/demo.fake.json)::

    {
      "info": {"name": "BaseStation", "freq": 910.525, "bw": 62.5, "sf": 7, "cr": 5,
               "tx_power": 22, "firmware": "fake"},
      "channels": ["Public", "dusty"],                 # or [{"idx": 0, "name": "Public"}, ...]
      "events": [
        {"type": "channel", "channel": "dusty", "sender": "Bob", "text": "hello",
         "sender_timestamp": 1765000000, "path_len": 1, "after": 1.0},
        {"type": "telemetry", "node": "GardenSensor",
         "readings": [{"channel": 1, "type": "temperature", "value": 21.5}]}
      ],
      "readings": {"GardenSensor": [{"channel": 1, "type": "temperature", "value": 21.5}]}
    }

``events`` are played in order after start(); ``after`` is the pause before an
event in seconds (default: the ``delay`` argument). ``readings`` answer
request_readings(). Every send is recorded in ``sent``.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from ..wire import MAX_ON_AIR_BYTES
from .base import (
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

DEFAULT_INFO = {"name": "BaseStation", "freq": 910.525, "bw": 62.5, "sf": 7, "cr": 5,
                "tx_power": 22, "firmware": "fake"}


@dataclass(frozen=True)
class SentRecord:
    channel: str       # the channel name it was sent on
    channel_idx: int
    text: str
    at: float          # clock() when sent


class FakeRadio:
    """Implements :class:`dusty.radio.base.Radio` from a script."""

    def __init__(self, script: dict | None = None, *, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, delay: float = 0.0,
                 echo_sends: bool = False):
        script = dict(script or {})
        self.clock = clock
        self.sleep = sleep
        self.delay = delay
        self.echo_sends = echo_sends          # report own sends back, like a chatty companion
        self.fail_reason: str | None = None   # set to make every send fail with this reason
        info = {**DEFAULT_INFO, **script.get("info", {})}
        self._info = RadioInfo(name=str(info["name"]), freq=float(info["freq"]), bw=float(info["bw"]),
                               sf=int(info["sf"]), cr=int(info["cr"]), tx_power=int(info["tx_power"]),
                               firmware=str(info["firmware"]))
        self._channels = _parse_channels(script.get("channels", ["Public"]))
        self.events: list[dict] = list(script.get("events", []))
        self.readings: dict[str, list] = dict(script.get("readings", {}))
        self.sent: list[SentRecord] = []
        self.requests: list[tuple[str, str]] = []
        self.tx_count = 0
        self.started = False
        self.stopped = False
        self._on_event: OnEvent | None = None
        self._task: asyncio.Task | None = None

    @classmethod
    def from_file(cls, path: str | Path, **kwargs) -> "FakeRadio":
        return cls(json.loads(Path(path).read_text()), **kwargs)

    # --- Radio ---------------------------------------------------------------
    async def start(self, on_event: OnEvent) -> None:
        self._on_event = on_event
        self.started, self.stopped = True, False
        self._task = asyncio.create_task(self._play())

    async def stop(self) -> None:
        self.stopped = True
        self.started = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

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
        self.tx_count += 1
        self.sent.append(SentRecord(ch.name, ch.idx, text, self.clock()))
        if self.echo_sends and self._on_event:
            await self._on_event(ChannelMessage(ch.idx, ch.name, self._info.name, text,
                                                int(self.clock()), 0, self.clock()))
        return SendResult(True, "", before, self.tx_count)

    async def info(self) -> RadioInfo:
        return self._info

    async def channels(self) -> list[ChannelInfo]:
        return list(self._channels)

    async def request_readings(self, node: str, password: str = "") -> TelemetryReading | None:
        self.requests.append((node, password))
        if node not in self.readings:
            return None
        return TelemetryReading(node, list(self.readings[node]), self.clock())

    # --- test helpers ----------------------------------------------------------
    async def wait_played(self) -> None:
        """Wait until every scripted event has been delivered."""
        if self._task:
            await self._task

    async def hear(self, channel: str, sender: str, text: str, sender_timestamp: int = 0,
                   path_len: int | None = 0) -> ChannelMessage:
        """Deliver one channel message now, as if heard on air."""
        msg = self._channel_message({"channel": channel, "sender": sender, "text": text,
                                     "sender_timestamp": sender_timestamp, "path_len": path_len})
        if self._on_event is None:
            raise RuntimeError("FakeRadio.hear() before start()")
        await self._on_event(msg)
        return msg

    # --- internals ---------------------------------------------------------------
    async def _play(self) -> None:
        for item in self.events:
            pause = float(item.get("after", self.delay))
            if pause:
                await self.sleep(pause)
            kind = item.get("type", "channel")
            if kind == "channel":
                ev = self._channel_message(item)
            elif kind == "telemetry":
                ev = TelemetryReading(str(item["node"]), list(item.get("readings", [])), self.clock())
            else:
                raise ValueError(f"FakeRadio script: unknown event type {kind!r}")
            assert self._on_event is not None
            await self._on_event(ev)

    def _channel_message(self, item: dict) -> ChannelMessage:
        name = str(item.get("channel", ""))
        ch = match_channel(name, self._channels)
        return ChannelMessage(
            channel_idx=ch.idx if ch else int(item.get("channel_idx", -1)),
            channel_name=ch.name if ch else name,
            sender=str(item.get("sender", "")),
            text=str(item["text"]),
            sender_timestamp=int(item.get("sender_timestamp", 0)),
            path_len=item.get("path_len", 0),
            heard_at=self.clock(),
            snr=item.get("snr"),
            rssi=item.get("rssi"),
        )


def _parse_channels(raw: list) -> list[ChannelInfo]:
    out = []
    for i, ch in enumerate(raw):
        if isinstance(ch, str):
            out.append(ChannelInfo(i, ch))
        else:
            out.append(ChannelInfo(int(ch["idx"]), str(ch["name"])))
    return out


__all__ = ["DEFAULT_INFO", "FakeRadio", "SentRecord"]
