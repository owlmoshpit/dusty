"""``Station``: runs a :class:`~dusty.station.core.StationCore` on real time with a real
:class:`~dusty.radio.base.Radio` and :class:`~dusty.bus.Bus`.

Everything the core sees goes through one asyncio queue and one task, so the
core is only ever called from one place: radio events (on the loop), bus
messages and connects (from paho's thread, handed over with
``call_soon_threadsafe``), radio up/down changes and sensor answers. After each
input the runner calls ``core.tick()`` and carries out the actions; between
inputs it sleeps until ``core.next_wakeup()`` (at most ``max_idle_s``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from pathlib import Path
from typing import Callable

from ..bus import Bus, BusMessage
from ..config import StationConfig, get_secret
from ..radio.base import (
    REASON_RADIO_ERROR,
    REASON_TIMEOUT,
    ChannelMessage,
    Radio,
    SendResult,
    TelemetryReading,
    match_channel,
)
from .actions import Action, Publish, RequestReadings, Transmit
from .core import StationCore
from .state import state_path, write_state
from .store import SqliteStore, TxStore

log = logging.getLogger("dusty.station")


class LocalBus:
    """A :class:`~dusty.bus.Bus` without a broker, for a station with no relay
    configured: every publish is logged (and kept in ``published``)."""

    def __init__(self) -> None:
        self.published: list[tuple[str, bytes, bool]] = []
        self._connected = False
        self._listeners: list[Callable[[], None]] = []

    def set_will(self, topic, payload, retain=True, qos=1) -> None:
        pass

    def connect(self, timeout: float = 10.0) -> bool:
        if not self._connected:
            self._connected = True
            for cb in list(self._listeners):
                cb()
        return True

    def close(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def publish(self, topic, payload, retain=False, qos=0) -> bool:
        data = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        self.published.append((topic, data, retain))
        log.info("local only (no relay): %s %s", topic, data.decode("utf-8", "replace"))
        return True

    def subscribe(self, pattern, callback) -> None:
        pass

    def on_connect(self, callback) -> None:
        self._listeners.append(callback)


class Station:
    """The base station on real time. ``await station.run()`` until ``stop()``.

    ``bus=None`` runs without a relay (:class:`LocalBus`). ``store`` defaults to
    SQLite at ``config.db_path``; ``state_file`` to :func:`state_path`
    (``False`` disables it). ``secret(name)`` resolves sensor passwords.
    """

    def __init__(self, config: StationConfig, radio: Radio, bus: Bus | None = None, *,
                 store: TxStore | None = None, clock: Callable[[], float] = time.time,
                 rng: random.Random | None = None, state_file: str | Path | bool | None = None,
                 secret: Callable[[str], str] = get_secret, connect_timeout: float = 10.0,
                 radio_retry_s: float = 10.0, radio_restart_after_s: float = 60.0,
                 health_every_s: float = 2.0, probe_every_s: float = 30.0,
                 state_every_s: float = 5.0, max_idle_s: float = 1.0,
                 send_timeout_s: float = 30.0, readings_timeout_s: float = 120.0):
        self.cfg = config
        self.radio = radio
        self.bus: Bus = bus if bus is not None else LocalBus()
        self.store: TxStore = store if store is not None else SqliteStore(config.db_path)
        self.clock = clock
        self.secret = secret
        if state_file is None or state_file is True:
            self.state_file: Path | None = state_path(config)
        elif state_file is False:
            self.state_file = None
        else:
            self.state_file = Path(state_file)
        self.connect_timeout = connect_timeout
        self.radio_retry_s = radio_retry_s
        self.radio_restart_after_s = radio_restart_after_s
        self.health_every_s = health_every_s
        self.probe_every_s = probe_every_s
        self._last_probe = 0.0
        self.state_every_s = state_every_s
        self.max_idle_s = max_idle_s
        self.send_timeout_s = send_timeout_s
        self.readings_timeout_s = readings_timeout_s
        self.core = StationCore(config, None, clock, store=self.store, rng=rng)
        self.ready = asyncio.Event()          # set once the radio is up the first time
        self.stopped = asyncio.Event()
        self._stop_requested = False
        self._queue: asyncio.Queue | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task] = set()
        self._radio_started = False
        self._radio_up = False                # last state handed to the core
        self._radio_down_since: float | None = None
        self._last_state_write = 0.0
        self._started_at = clock()

    # ------------------------------------------------------------------ public
    async def run(self, stop: asyncio.Event | None = None) -> None:
        """Run until ``stop`` is set or :meth:`stop` is called."""
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        if stop is not None:
            self._spawn(self._watch(stop))
        try:
            await self._start_bus()
            self._spawn(self._radio_keeper())
            await self._main()
        finally:
            await self._shutdown()

    async def stop(self) -> None:
        """Ask :meth:`run` to finish, and wait until it has."""
        self._stop_requested = True
        if self._queue is not None:
            self._queue.put_nowait(("stop",))
        await self.stopped.wait()

    # ------------------------------------------------------------------ inputs
    def _post(self, item: tuple) -> None:
        """Hand an input to the main task; safe from any thread."""
        loop, q = self._loop, self._queue
        if loop is None or q is None:
            return
        try:
            loop.call_soon_threadsafe(q.put_nowait, item)
        except RuntimeError:   # loop closed: we are gone
            pass

    def _on_bus_message(self, msg: BusMessage) -> None:
        self._post(("bus", msg.topic, msg.payload))

    def _on_bus_connect(self) -> None:
        self._post(("connected",))

    async def _on_radio_event(self, ev) -> None:
        self._post(("event", ev))

    async def _watch(self, stop: asyncio.Event) -> None:
        await stop.wait()
        self._stop_requested = True
        self._post(("stop",))

    # ------------------------------------------------------------------ setup
    async def _start_bus(self) -> None:
        topic, payload = self.core.will()
        self.bus.set_will(topic, payload, retain=True, qos=1)
        for pattern in self.core.subscriptions():
            self.bus.subscribe(pattern, self._on_bus_message)
        self.bus.on_connect(self._on_bus_connect)
        ok = await asyncio.to_thread(self.bus.connect, self.connect_timeout)
        if not ok:
            why = getattr(self.bus, "last_error", "") or "no answer"
            if "authori" in why.lower():
                why += ("; the secret is wrong or this network was removed: get a new token "
                        "from the relay operator and run `dusty relay join -`")
            log.warning("relay not reachable yet (%s); retrying in the background", why)

    async def _radio_keeper(self) -> None:
        """Start the radio (retrying), then watch its connection and restart it if it
        stays down. Changes reach the core as ("radio", up, info) inputs."""
        while not self._stop_requested:
            if not self._radio_started:
                try:
                    await self.radio.start(self._on_radio_event)
                    info = await self.radio.info()
                    self._check_channels(await self.radio.channels())
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - any failure means "radio down, retry"
                    log.error("radio not available: %s; retrying in %.0f s", e, self.radio_retry_s)
                    self._post(("radio", False, None))
                    await self._stop_radio()
                    await asyncio.sleep(self.radio_retry_s)
                    continue
                self._radio_started = True
                log.info("radio %s ready: %.3f MHz, BW %g kHz, SF%d, CR 4/%d", info.name, info.freq,
                         info.bw, info.sf, info.cr)
                self._post(("radio", True, info))
            else:
                probe = getattr(self.radio, "probe", None)
                if probe is not None and self.clock() - self._last_probe >= self.probe_every_s:
                    self._last_probe = self.clock()
                    try:
                        await probe()       # notices a restart (clock) or a silent radio
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001
                        log.debug("radio probe failed", exc_info=True)
                up = bool(getattr(self.radio, "connected", True))
                if up != self._radio_up:
                    info = None
                    if up:
                        try:
                            info = await self.radio.info()
                        except Exception:  # noqa: BLE001
                            up = False
                    if up != self._radio_up:
                        self._post(("radio", up, info))
                if not up:
                    now = self.clock()
                    self._radio_down_since = self._radio_down_since or now
                    if now - self._radio_down_since >= self.radio_restart_after_s:
                        log.warning("radio down for %.0f s; restarting it", now - self._radio_down_since)
                        await self._stop_radio()
                        self._radio_started = False
                        self._radio_down_since = None
                        continue
                else:
                    self._radio_down_since = None
            await asyncio.sleep(self.health_every_s)

    async def _stop_radio(self) -> None:
        try:
            await self.radio.stop()
        except Exception:  # noqa: BLE001
            log.debug("radio stop failed", exc_info=True)

    def _check_channels(self, channels) -> None:
        names = [c.name for c in channels]
        for b in self.cfg.bridges:
            if match_channel(b.channel, channels) is None:
                log.warning("bridged channel %r is not set up on the radio (it has %s); "
                            "downlinks for bridge %r will fail", b.channel, names, b.name)
        for v in self.cfg.views:
            if match_channel(v.channel, channels) is None:
                log.warning("view channel %r is not set up on the radio (it has %s)", v.channel, names)

    # ------------------------------------------------------------------ main loop
    async def _main(self) -> None:
        assert self._queue is not None
        while True:
            wake = self.core.next_wakeup()
            if wake is None:
                timeout = self.max_idle_s
            else:
                timeout = min(max(wake - self.clock(), 0.01), self.max_idle_s)
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout)
            except asyncio.TimeoutError:
                item = None
            if item is not None and item[0] == "stop":
                return
            actions = self._handle(item) if item is not None else []
            actions += self.core.tick()
            await self._execute(actions)
            now = self.clock()
            if self.state_file and now - self._last_state_write >= self.state_every_s:
                self._write_state(running=True)

    def _handle(self, item: tuple) -> list[Action]:
        kind = item[0]
        if kind == "bus":
            return self.core.on_bus_message(item[1], item[2])
        if kind == "connected":
            if isinstance(self.bus, LocalBus):
                log.info("no relay configured: running local only (publishes are logged, not sent)")
            else:
                log.info("connected to the relay")
            return self.core.on_connected()
        if kind == "event":
            ev = item[1]
            if isinstance(ev, ChannelMessage):
                return self.core.on_heard(ev)
            if isinstance(ev, TelemetryReading):
                return self.core.on_telemetry(ev)
            return []
        if kind == "radio":
            up, info = item[1], item[2]
            self._radio_up = bool(up)
            out = self.core.on_radio(bool(up), info)
            if self.core.radio_state == "up":
                self.ready.set()
            return out
        if kind == "readings":
            return self.core.on_readings(item[1], item[2])
        return []

    async def _execute(self, actions: list[Action]) -> None:
        for a in actions:
            if isinstance(a, Publish):
                try:
                    ok = self.bus.publish(a.topic, a.payload, retain=a.retain, qos=a.qos)
                except Exception:  # noqa: BLE001
                    log.exception("publish failed")
                    ok = False
                if not ok:
                    self.core.on_publish_failed(a)
            elif isinstance(a, Transmit):
                try:
                    result = await asyncio.wait_for(self.radio.send_channel(a.channel, a.text),
                                                    self.send_timeout_s)
                except asyncio.TimeoutError:
                    result = SendResult(False, REASON_TIMEOUT)
                except Exception:  # noqa: BLE001
                    log.exception("send_channel failed")
                    result = SendResult(False, REASON_RADIO_ERROR)
                await self._execute(self.core.on_sent(a, result))
            elif isinstance(a, RequestReadings):
                self._spawn(self._poll(a))

    async def _poll(self, a: RequestReadings) -> None:
        password = self.secret(a.password_env) if a.password_env else ""
        try:
            reading = await asyncio.wait_for(self.radio.request_readings(a.node, password),
                                             self.readings_timeout_s)
        except Exception as e:  # noqa: BLE001 - includes timeout
            log.info("sensor %s: no readings (%s)", a.node, type(e).__name__)
            reading = None
        self._post(("readings", a.node, reading))

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    # ------------------------------------------------------------------ shutdown and state
    async def _shutdown(self) -> None:
        self._stop_requested = True
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        try:
            if self.bus.is_connected():
                for a in self.core.shutdown():
                    if isinstance(a, Publish):
                        self.bus.publish(a.topic, a.payload, retain=a.retain, qos=a.qos)
            await asyncio.to_thread(self.bus.close)
        except Exception:  # noqa: BLE001
            log.exception("closing the bus failed")
        await self._stop_radio()
        if self.state_file:
            self._write_state(running=False)
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            log.debug("store close failed", exc_info=True)
        self.stopped.set()

    def _write_state(self, running: bool) -> None:
        now = self.clock()
        self._last_state_write = now
        r = self.cfg.relay
        data = self.core.snapshot()
        data.update({
            "running": running,
            "pid": os.getpid(),
            "updated_at": now,
            "process_started_at": self._started_at,
            "bus": {"connected": bool(self.bus.is_connected()),
                    "error": getattr(self.bus, "last_error", ""),
                    "relay": f"{r.host}:{r.port}" if r.host else "",
                    "transport": r.transport if r.host else "local"},
            "config": str(self.cfg.source) if self.cfg.source else "",
        })
        try:
            write_state(self.state_file, data)
        except OSError:
            log.warning("could not write the state file %s", self.state_file, exc_info=True)


__all__ = ["LocalBus", "Station"]
