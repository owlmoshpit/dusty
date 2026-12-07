"""``SimAir``: the radio air of one simulated mesh.

A transmission from one :class:`~dusty.sim.radio.SimRadio` reaches the other
radios on the same mesh that can decode it (they have the channel, or a direct
message is addressed to them). The model, in order:

1. The packet occupies the air for ``time_on_air`` seconds, computed with
   :func:`dusty.airtime.time_on_air` from the transmitting radio's own settings
   and :func:`dusty.airtime.group_text_packet_len` (the same function the station
   uses for its airtime budget), and is charged to that radio in ``airtime``.
2. Each receiver decodes it ``delay_s`` after the transmission ends, unless it is
   lost (probability ``loss``, drawn per receiver).
3. Each of ``repeaters`` repeaters (``Repeater1``...) that heard the original
   re-floods it once, one after another. A re-flood carries one path byte more,
   costs that repeater its own airtime, and gives the receivers that missed the
   packet so far another chance (``path_len`` 1).
4. A radio decodes a packet at most once, and never its own (MeshCore keeps a
   table of packets it has seen, its own included) unless it was built with
   ``echo_own=True`` (a companion that reports its own sends back).

All random draws happen when a packet is sent, in a fixed order, so a seeded
run is repeatable. Direct messages use an approximate packet length [A]: the
group-text layout without the ``Name: `` prefix.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .. import airtime as _airtime
from ..radio.base import RadioInfo
from . import timeline as tl
from .clock import Scheduler

if TYPE_CHECKING:  # pragma: no cover
    from .radio import SimRadio


@dataclass(frozen=True)
class MeshSettings:
    """The LoRa settings every radio on one mesh shares (MeshCore units)."""

    freq: float = 910.525      # MHz
    bw: float = 62.5           # kHz
    sf: int = 7
    cr: int = 5                # 4/5
    tx_power: int = 22         # dBm

    def info(self, name: str, firmware: str = "sim") -> RadioInfo:
        return RadioInfo(name=name, freq=self.freq, bw=self.bw, sf=self.sf, cr=self.cr,
                         tx_power=self.tx_power, firmware=firmware)


def direct_packet_len(text: str, path_len: int = 0) -> int:
    """PHY bytes of a direct text message [A]: header, path, destination and
    source hashes, MAC, and the AES-padded ``timestamp + flags + text``."""
    plain = 4 + 1 + len(text.encode("utf-8"))
    return 1 + 1 + path_len + 1 + 1 + 2 + -(-plain // 16) * 16


class SimAir:
    """The air of one mesh. ``airtime`` and ``tx_count`` are per transmitting radio
    name (repeaters included); events go to ``timeline``."""

    def __init__(self, name: str, scheduler: Scheduler, *, settings: MeshSettings | None = None,
                 rng: random.Random | None = None, timeline: tl.Timeline | None = None,
                 delay_s: float = 0.05, loss: float = 0.0, repeaters: int = 0):
        if delay_s < 0:
            raise ValueError("delay_s must not be negative")
        if not 0.0 <= loss <= 1.0:
            raise ValueError("loss must be between 0 and 1")
        if repeaters < 0:
            raise ValueError("repeaters must not be negative")
        self.name = name
        self.scheduler = scheduler
        self.settings = settings or MeshSettings()
        self.rng = rng if rng is not None else random.Random(f"air:{name}")
        self.timeline = timeline if timeline is not None else tl.Timeline()
        self.delay_s = float(delay_s)
        self.loss = float(loss)
        self.repeaters = int(repeaters)
        self.radios: list[SimRadio] = []
        self.airtime: dict[str, float] = {}
        self.tx_count: dict[str, int] = {}
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------ radios
    def attach(self, radio: "SimRadio") -> None:
        if any(r.name == radio.name for r in self.radios):
            raise ValueError(f"mesh {self.name} already has a radio named {radio.name!r}")
        self.radios.append(radio)

    def radio(self, name: str) -> "SimRadio | None":
        return next((r for r in self.radios if r.name == name), None)

    # ------------------------------------------------------------------ airtime
    def time_on_air(self, packet_len: int, settings: RadioInfo | MeshSettings | None = None) -> float:
        s = settings or self.settings
        return _airtime.time_on_air(packet_len, sf=s.sf, bw_khz=s.bw, cr=s.cr,
                                    preamble=_airtime.MESHCORE_PREAMBLE_ASSUMED)

    def _packet_len(self, kind: str, sender: str, text: str, path_len: int) -> int:
        if kind == "direct":
            return direct_packet_len(text, path_len)
        return _airtime.group_text_packet_len(sender, text, path_len)

    def _charge(self, name: str, seconds: float) -> None:
        self.airtime[name] = self.airtime.get(name, 0.0) + seconds
        self.tx_count[name] = self.tx_count.get(name, 0) + 1

    # ------------------------------------------------------------------ transmissions
    def transmit(self, radio: "SimRadio", channel: str, text: str) -> float:
        """``radio`` sends ``text`` on ``channel`` (the air carries ``"<name>: <text>"``).
        Returns the seconds on air."""
        return self._send(radio, "channel", channel, text, "")

    def transmit_direct(self, radio: "SimRadio", to: str, text: str) -> float:
        """``radio`` sends a direct message to the radio named ``to``."""
        return self._send(radio, "direct", "", text, to)

    def _lost(self) -> bool:
        return self.loss > 0 and self.rng.random() < self.loss

    def _send(self, radio: "SimRadio", kind: str, channel: str, text: str, to: str) -> float:
        now = self.scheduler.now()
        info = radio.info_now()
        seconds = self.time_on_air(self._packet_len(kind, radio.name, text, 0), info)
        self._charge(radio.name, seconds)
        sent_at = int(now)
        if kind == "direct":
            ev_kind = tl.DIRECT
        else:
            ev_kind = tl.TX if radio.role == "station" else tl.SAY
        self.timeline.add(tl.Event(now, self.name, ev_kind, who=radio.name, text=text,
                                   sender=radio.name, channel=channel, to=(to,) if to else (),
                                   network=radio.network, airtime=seconds))
        if kind == "direct":
            pending = [r for r in self.radios if r is not radio and r.name == to]
        else:
            pending = [r for r in self.radios if r is not radio and r.has_channel(channel)]
        targets = list(pending)

        # every random draw happens now, in a fixed order (repeatable runs)
        waves: list[tuple[float, str, list, int, float]] = []   # (at, via, radios, path_len, rep airtime)
        t = now + seconds + self.delay_s
        got = [r for r in pending if not self._lost()]
        waves.append((t, "", got, 0, 0.0))
        pending = [r for r in pending if r not in got]
        start = t
        for k in range(1, self.repeaters + 1):
            if self._lost():                       # this repeater missed the original
                continue
            rep_s = self.time_on_air(self._packet_len(kind, radio.name, text, 1))
            arrive = start + rep_s + self.delay_s
            got = [r for r in pending if not self._lost()]
            waves.append((arrive, f"Repeater{k}", got, 1, rep_s))
            pending = [r for r in pending if r not in got]
            start = arrive

        for at, via, got, path_len, rep_s in waves:
            if via:
                self.scheduler.call_at(at - rep_s - self.delay_s,
                                       self._repeat_cb(via, rep_s, text, radio.name, channel))
            if got:
                self.scheduler.call_at(at, self._deliver_cb(kind, radio, channel, text, sent_at,
                                                            got, path_len, via))
        if pending and targets:
            last = waves[-1][0]
            names = tuple(r.name for r in pending)
            self.scheduler.call_at(last, lambda: self.timeline.add(tl.Event(
                self.scheduler.now(), self.name, tl.MISSED, who=radio.name, text=text,
                sender=radio.name, channel=channel, to=names)))
        if radio.echo_own and kind == "channel":
            self.scheduler.call_at(now + seconds + self.delay_s, lambda: radio._receive_channel(
                radio.name, channel, text, sent_at, 0, self.scheduler.now()))
        return seconds

    def _repeat_cb(self, name: str, seconds: float, text: str, sender: str, channel: str):
        def cb() -> None:
            self._charge(name, seconds)
            self.timeline.add(tl.Event(self.scheduler.now(), self.name, tl.REPEAT, who=name,
                                       text=text, sender=sender, channel=channel, airtime=seconds))
        return cb

    def _deliver_cb(self, kind: str, radio: "SimRadio", channel: str, text: str, sent_at: int,
                    got: list, path_len: int, via: str):
        def cb() -> None:
            at = self.scheduler.now()
            names = tuple(r.name for r in got)
            if kind == "direct":
                self.timeline.add(tl.Event(at, self.name, tl.DIRECT_HEARD, who=radio.name, text=text,
                                           sender=radio.name, to=names, reason=via))
                for r in got:
                    r._receive_direct(radio.name, text, at)
                return
            self.timeline.add(tl.Event(at, self.name, tl.HEARD, who=radio.name, text=text,
                                       sender=radio.name, channel=channel, to=names, reason=via,
                                       network=radio.network))
            for r in got:
                r._receive_channel(radio.name, channel, text, sent_at, path_len, at)
        return cb


__all__ = ["MeshSettings", "SimAir", "direct_packet_len"]
