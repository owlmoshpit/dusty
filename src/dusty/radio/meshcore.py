"""The real radio: a MeshCore companion on USB serial, through the ``meshcore`` library.

Implements :class:`dusty.radio.base.Radio`. Facts it relies on, read from
meshcore 2.3.8 (see docs/design/station.md, "MeshCore facts"):

- ``MeshCore.create_serial(port, baudrate, auto_reconnect=..., max_reconnect_attempts=...,
  default_timeout=...)`` returns None when the device does not answer the app-start
  command, and ``connect()`` can raise ``ConnectionError``: both mean "no radio".
- The connection manager retries a lost link every 1 s, up to
  ``max_reconnect_attempts`` (default 3), then gives up with a DISCONNECTED event.
  This adapter passes a very large count; the station restarts a radio that stays down.
- ``commands.send_device_query()`` answers DEVICE_INFO with ``max_channels`` and
  ``ver`` only for firmware protocol >= 3; otherwise 8 slots are probed.
- ``commands.get_channel(idx)`` answers CHANNEL_INFO with ``channel_name`` (empty for
  an unused slot) or ERROR.
- ``commands.send_chan_msg(idx, text, timestamp)`` answers OK ("accepted by the
  radio", no delivery acknowledgement) or ERROR; its default timestamp is the wall
  clock, so the injected clock is passed instead.
- ``commands.get_stats_packets()`` answers STATS_PACKETS with ``sent``. A send that
  was accepted may not have moved the counter yet; that is not a failure.
- CHANNEL_MSG_RECV carries ``channel_idx``, ``path_len`` (255 = direct), ``text``
  ("Name: message"), ``sender_timestamp`` and sometimes ``SNR``/``RSSI``.

Direct messages are never delivered: this adapter does not subscribe to
CONTACT_MSG_RECV. Nothing in this module opens a port until :meth:`start`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

from ..wire import MAX_ON_AIR_BYTES, parse_channel_text
from .base import (
    REASON_NO_SUCH_CHANNEL,
    REASON_NOT_STARTED,
    REASON_RADIO_ERROR,
    REASON_TIMEOUT,
    REASON_TOO_LONG,
    ChannelInfo,
    ChannelMessage,
    OnEvent,
    RadioInfo,
    SendResult,
    TelemetryReading,
    match_channel,
)

log = logging.getLogger("dusty.radio")

DEFAULT_MAX_CHANNELS = 8          # probed when DEVICE_INFO has no max_channels
RECONNECT_ATTEMPTS = 1_000_000    # effectively "keep trying" (the library default is 3)
MAX_MISSED_PROBES = 2             # unanswered uptime probes before the radio counts as down
TIMEOUT_REASONS = ("timeout", "no_event_received")

McFactory = Callable[..., Awaitable[Any]]


class RadioUnavailable(RuntimeError):
    """The companion radio could not be opened or did not answer."""


async def open_serial(port: str, baudrate: int = 115200, **kwargs) -> Any:
    """The default factory: ``meshcore.MeshCore.create_serial``, except that on a USB-UART
    bridge (CP210x, CH34x, FTDI, PL2303) DTR is lowered right after the library lowers RTS.
    Opens the port.

    On ESP32 boards those two lines drive the auto-reset circuit, and DTR up with RTS down
    pulls GPIO0 low. Linux raises DTR when the port opens and meshcore 2.3.8 lowers RTS, so
    the port sits in that state for as long as it is open. GPIO0 is the PRG (user) button
    on a Heltec V3: a MeshCore 1.19 companion takes a press held 1.2 s within 8 s of its UI
    start as "CLI Rescue" and stops answering until it is reset (by the strapping rules, a
    reset with GPIO0 low would also start the ROM download mode). Seen 2026-12-08 on a V3:
    a session held open across the radio's start left it in CLI Rescue; `radio config
    --wait 60` right after a flash failed the same way. With both lines down there is no
    reset and GPIO0 stays high. Native-USB boards (ESP32-S3 USB-JTAG, nRF52) read DTR as
    "host connected", so they keep the library's behaviour."""
    from meshcore import MeshCore

    from ..radiosetup.ports import is_uart_bridge

    if not is_uart_bridge(port):
        return await MeshCore.create_serial(port, baudrate, **kwargs)
    cx_dly = kwargs.pop("cx_dly", 0.1)
    mc = MeshCore(_bridge_connection(port, baudrate, cx_dly), **kwargs)
    if await mc.connect() is None:       # what create_serial does when appstart fails
        await mc.disconnect()
        return None
    return mc


def _bridge_connection(port: str, baudrate: int, cx_dly: float) -> Any:
    """A meshcore SerialConnection that leaves DTR and RTS both down after every open,
    the library's own reconnects included."""
    from meshcore.serial_cx import SerialConnection

    class Protocol(SerialConnection.MCSerialClientProtocol):
        def connection_made(self, transport):
            super().connection_made(transport)
            ser = getattr(transport, "serial", None)
            if ser is not None:
                ser.rts = False      # first: DTR down while RTS is up would pull EN low (a reset)
                ser.dtr = False

    class Connection(SerialConnection):
        MCSerialClientProtocol = Protocol

    return Connection(port, baudrate, cx_dly=cx_dly)


class MeshcoreRadio:
    """A MeshCore USB companion. ``mc`` (an already connected ``meshcore.MeshCore``)
    or ``mc_factory`` replace the serial connection in tests."""

    def __init__(self, serial_port: str, *, baudrate: int = 115200,
                 clock: Callable[[], float] = time.time, mc: Any = None,
                 mc_factory: McFactory | None = None, command_timeout: float = 10.0,
                 readings_timeout: float = 30.0):
        self.serial_port = serial_port
        self.baudrate = baudrate
        self.clock = clock
        self.mc = mc
        self._factory = mc_factory or open_serial
        self.command_timeout = command_timeout
        self.readings_timeout = readings_timeout
        self.max_channels = DEFAULT_MAX_CHANNELS
        self.max_channels_known = False
        self.firmware = ""
        self._channels: list[ChannelInfo] = []
        self._on_event: OnEvent | None = None
        self._subs: list[Any] = []
        self._started = False
        self._opened = False                  # True when start() opened the port itself
        self._lock: asyncio.Lock | None = None
        self._tasks: set[asyncio.Task] = set()
        self._uptime: int | None = None       # companion uptime at the last probe
        self._missed = 0                      # probes in a row without an answer

    # ------------------------------------------------------------------ Radio
    async def start(self, on_event: OnEvent) -> None:
        from meshcore import EventType

        self._lock = asyncio.Lock()
        if self.mc is None:
            try:
                mc = await self._factory(self.serial_port, baudrate=self.baudrate, auto_reconnect=True,
                                         max_reconnect_attempts=RECONNECT_ATTEMPTS,
                                         default_timeout=self.command_timeout)
            except Exception as e:  # noqa: BLE001 - serial errors, ConnectionError, ...
                raise RadioUnavailable(f"cannot open the MeshCore companion on {self.serial_port}: {e}") from e
            if mc is None:
                raise RadioUnavailable(f"no MeshCore companion answered on {self.serial_port} "
                                       "(is it a USB companion, not a repeater?)")
            self.mc = mc
            self._opened = True
        self._on_event = on_event
        async with self._lock:
            await self._load_device_info()
            if not self.mc.self_info:
                await self.mc.commands.send_appstart()   # SELF_INFO lands in mc.self_info
            await self._load_channels()
        self._uptime, self._missed = None, 0
        self._subs = [
            self.mc.subscribe(EventType.CHANNEL_MSG_RECV, self._on_channel),
            self.mc.subscribe(EventType.CONNECTED, self._on_connected),
            self.mc.subscribe(EventType.DISCONNECTED, self._on_disconnected),
        ]
        await self.mc.start_auto_message_fetching()
        self._started = True
        log.info("MeshCore companion ready; channels %s", [(c.idx, c.name) for c in self._channels])

    async def stop(self) -> None:
        """Unsubscribe and disconnect. Safe to call twice or before start()."""
        self._started = False
        for t in list(self._tasks):
            t.cancel()
        mc = self.mc
        subs, self._subs = self._subs, []
        if mc is None:
            return
        try:
            for s in subs:
                mc.unsubscribe(s)
            await mc.stop_auto_message_fetching()
            await mc.disconnect()
        except Exception:  # noqa: BLE001 - stopping must not raise
            log.debug("meshcore disconnect failed", exc_info=True)
        if self._opened:
            self.mc = None          # a restart opens the port again

    async def send_channel(self, channel: str, text: str) -> SendResult:
        from meshcore import EventType

        if not self._started or self.mc is None or self._lock is None:
            return SendResult(False, REASON_NOT_STARTED)
        if len(text.encode("utf-8")) > MAX_ON_AIR_BYTES:
            return SendResult(False, REASON_TOO_LONG)
        async with self._lock:
            ch = match_channel(channel, self._channels)
            if ch is None:
                await self._load_channels()            # set up since we started?
                ch = match_channel(channel, self._channels)
            if ch is None:
                return SendResult(False, REASON_NO_SUCH_CHANNEL)
            before = await self._sent_count()
            try:
                ev = await self.mc.commands.send_chan_msg(ch.idx, text, timestamp=int(self.clock()))
            except Exception:  # noqa: BLE001
                log.exception("send_chan_msg failed")
                return SendResult(False, REASON_RADIO_ERROR, before, None)
            ok = ev is not None and ev.type == EventType.OK
            reason = ""
            if not ok:
                why = (ev.payload or {}).get("reason", "") if ev is not None else "timeout"
                reason = REASON_TIMEOUT if why in TIMEOUT_REASONS else REASON_RADIO_ERROR
                log.warning("radio refused channel send on %s: %s", ch.name, ev.payload if ev else None)
            after = await self._sent_count()
        return SendResult(ok, reason, before, after)

    async def info(self) -> RadioInfo:
        if self.mc is None:
            raise RadioUnavailable("radio not started")
        si = dict(self.mc.self_info or {})
        return RadioInfo(name=str(si.get("name", "")), freq=float(si.get("radio_freq", 0.0)),
                         bw=float(si.get("radio_bw", 0.0)), sf=int(si.get("radio_sf", 0)),
                         cr=int(si.get("radio_cr", 0)), tx_power=int(si.get("tx_power", 0)),
                         firmware=self.firmware)

    async def channels(self) -> list[ChannelInfo]:
        return list(self._channels)

    async def request_readings(self, node: str, password: str = "") -> TelemetryReading | None:
        from meshcore import EventType

        if not self._started or self.mc is None or self._lock is None:
            return None
        async with self._lock:
            try:
                await self.mc.ensure_contacts()
                contact = self.mc.get_contact_by_name(node)
                if contact is None:
                    log.warning("sensor node %r is not in the radio's contacts", node)
                    return None
                if password:
                    login = await asyncio.wait_for(self.mc.commands.send_login_sync(contact, password),
                                                   self.readings_timeout)
                    if login is None or login.type != EventType.LOGIN_SUCCESS:
                        log.warning("login to sensor node %r failed", node)
                        return None
                lpp = await asyncio.wait_for(self.mc.commands.req_telemetry_sync(contact),
                                             self.readings_timeout)
            except asyncio.TimeoutError:
                return None
        if not lpp:
            return None
        return TelemetryReading(node, [r for r in lpp if isinstance(r, dict)], self.clock())

    # ------------------------------------------------------------------ extras
    @property
    def connected(self) -> bool:
        """True while the serial link is up and the companion answers probes (the
        station's health check reads this)."""
        return bool(self._started and self.mc is not None and self.mc.is_connected
                    and self._missed < MAX_MISSED_PROBES)

    async def probe(self) -> bool | None:
        """Ask the companion for its uptime. A restart with the port still open (brownout,
        crash, the reset button on a USB-UART board) fires no DISCONNECTED event, so it is
        noticed here: a smaller uptime than last time means it restarted, and the clock
        (lost on an ESP32) and the channel list are loaded again. Returns False when it
        did not answer; after MAX_MISSED_PROBES of those `connected` turns False and the
        station restarts the radio. None when not started."""
        from meshcore import EventType

        if not self._started or self.mc is None or self._lock is None:
            return None
        async with self._lock:
            try:
                ev = await self.mc.commands.get_stats_core()
            except Exception:  # noqa: BLE001
                ev = None
            if ev is None or ev.type != EventType.STATS_CORE:
                self._missed += 1
                if self._missed == MAX_MISSED_PROBES:
                    log.warning("MeshCore companion stopped answering on %s", self.serial_port)
                return False
            if self._missed >= MAX_MISSED_PROBES:
                log.info("MeshCore companion answers again")
            self._missed = 0
            up = (ev.payload or {}).get("uptime_secs")
            if not isinstance(up, int):
                return True
            restarted = self._uptime is not None and up < self._uptime
            self._uptime = up
            if restarted:
                log.warning("MeshCore companion restarted (up %d s); setting its clock and "
                            "reading its channels again", up)
                await self._load_device_info()
                await self._load_channels()
            return True

    # ------------------------------------------------------------------ internals
    async def _load_device_info(self) -> None:
        from meshcore import EventType

        try:
            ev = await self.mc.commands.send_device_query()
        except Exception:  # noqa: BLE001
            ev = None
        if ev is not None and ev.type == EventType.DEVICE_INFO:
            p = ev.payload or {}
            if p.get("max_channels"):
                self.max_channels = int(p["max_channels"])
                self.max_channels_known = True
            self.firmware = str(p.get("ver") or p.get("fw_build") or "")
        # An ESP32 companion forgets the time when it restarts (seen after a `dusty radio
        # info` probe: ~282 days behind). Set it at start and on every reconnect.
        try:
            await self.mc.commands.set_time(int(self.clock()))
        except Exception:  # noqa: BLE001 - refused when the radio is ahead: fine
            pass

    async def _load_channels(self) -> None:
        """Probe channel slots 0..max_channels-1; keep the named ones, in slot order."""
        from meshcore import EventType

        found: list[ChannelInfo] = []
        for idx in range(self.max_channels):
            try:
                ev = await self.mc.commands.get_channel(idx)
            except Exception:  # noqa: BLE001
                ev = None
            if ev is None or ev.type != EventType.CHANNEL_INFO:
                if self.max_channels_known:
                    continue        # one slot failed; keep probing the known range
                break               # unknown range: the first error marks its end
            name = str((ev.payload or {}).get("channel_name") or "").strip()
            if name:
                found.append(ChannelInfo(idx, name))
        self._channels = found

    async def _sent_count(self) -> int | None:
        from meshcore import EventType

        try:
            ev = await self.mc.commands.get_stats_packets()
        except Exception:  # noqa: BLE001
            return None
        if ev is not None and ev.type == EventType.STATS_PACKETS:
            try:
                return int((ev.payload or {})["sent"])
            except (KeyError, TypeError, ValueError):
                return None
        return None

    async def _on_channel(self, ev) -> None:
        if self._on_event is None:
            return
        p = ev.payload or {}
        idx = int(p.get("channel_idx", -1))
        ch = next((c for c in self._channels if c.idx == idx), None)
        sender, text = parse_channel_text(str(p.get("text", "")))
        plen = p.get("path_len")
        path_len = None if not isinstance(plen, int) or plen < 0 or plen == 255 else plen
        msg = ChannelMessage(channel_idx=idx, channel_name=ch.name if ch else "", sender=sender,
                             text=text, sender_timestamp=int(p.get("sender_timestamp") or 0),
                             path_len=path_len, heard_at=self.clock(),
                             snr=_num(p.get("SNR")), rssi=_num(p.get("RSSI")))
        if ch is None:
            self._spawn(self._reload_channels())   # a slot set up while we run
        await self._on_event(msg)

    async def _on_connected(self, ev) -> None:
        if (ev.payload or {}).get("reconnected"):
            log.info("MeshCore companion reconnected")
            self._spawn(self._reload_channels())

    async def _on_disconnected(self, ev) -> None:
        log.warning("MeshCore companion disconnected: %s", (ev.payload or {}).get("reason", ""))

    async def _reload_channels(self) -> None:
        if self._lock is None or self.mc is None:
            return
        async with self._lock:
            await self._load_device_info()
            await self._load_channels()

    def _spawn(self, coro) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


__all__ = ["MeshcoreRadio", "RadioUnavailable", "open_serial"]
