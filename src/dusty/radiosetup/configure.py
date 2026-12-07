# owner: T5
"""``dusty radio config`` and ``dusty radio info``: pick the right path for the radio
on a port, after the port safety check.

Kinds:
- ``companion``: USB/BLE companion firmware, through the meshcore library;
- ``console``: repeater (or room server) firmware, through its text console;
- ``auto``: send ``ver`` on the text console first, and if nothing answers treat it as a
  companion. Companion firmware ignores bytes until a ``<`` frame start
  (``src/helpers/ArduinoSerialInterface.cpp``), so the probe is harmless there.
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable

from . import companion as C
from . import console as K
from .presets import Preset

KINDS = ("auto", "companion", "repeater")


def default_open_console(port: str) -> K.Console:
    return K.Console(K.PySerialLink(port))


def _detect(port: str, open_console: Callable[[str], K.Console]) -> tuple[str, K.Console | None]:
    con = open_console(port)
    try:
        ver = con.probe()
    except Exception:
        _close(con)
        raise
    if ver is not None:
        return "console", con
    _close(con)
    return "companion", None


def _close(con: K.Console | None) -> None:
    if con is not None:
        try:
            con.link.close()
        except Exception:  # noqa: BLE001
            pass


def configure_radio(port: str, *, name: str, preset: Preset, kind: str = "auto",
                    channel: str | None = "dusty", channel_secret: bytes | None = None,
                    tx_power: int | None = None, admin_password: str | None = None,
                    reboot: bool = True, out: Callable[[str], None] = print,
                    open_console: Callable[[str], K.Console] | None = None,
                    connect=None, clock: Callable[[], float] = time.time) -> dict:
    """Configure the radio on ``port`` (already checked). Returns a summary dict with
    ``kind``, ``done``, ``warnings`` and, for a new channel, ``new_secret``."""
    open_console = open_console or default_open_console
    connect = connect or C.connect
    con = None
    if kind in ("auto", "repeater"):
        found, con = _detect(port, open_console)
        if kind == "repeater" and found != "console":
            raise K.ConsoleError(f"no repeater console answered on {port}")
        kind = "console" if found == "console" else "companion"
    if kind == "console":
        try:
            if channel and channel_secret is not None:
                out("note: repeaters have no channels; --channel-secret is ignored")
            r = K.configure(con, name=name, preset=preset, tx_power=tx_power,
                            admin_password=admin_password, clock=clock, reboot=reboot)
        finally:
            _close(con)
        return {"kind": "repeater", "firmware": r.firmware, "done": r.done,
                "warnings": r.warnings, "new_secret": None, "secret": None, "channel_idx": None}

    if admin_password is not None:
        out("note: --set-admin-password is for repeaters; ignored for a companion")

    async def go() -> dict:
        mc = await connect(port)
        try:
            r = await C.configure(mc, name=name, preset=preset, tx_power=tx_power, channel=channel,
                                  channel_secret=channel_secret, clock=clock)
        finally:
            await mc.disconnect()
        return {"kind": "companion", "done": r.done, "warnings": r.warnings,
                "new_secret": r.new_secret, "secret": r.secret, "channel_idx": r.channel_idx}
    return asyncio.run(go())


def radio_info(port: str, *, kind: str = "auto",
               open_console: Callable[[str], K.Console] | None = None,
               connect=None) -> dict:
    open_console = open_console or default_open_console
    connect = connect or C.connect
    con = None
    if kind in ("auto", "repeater"):
        found, con = _detect(port, open_console)
        if kind == "repeater" and found != "console":
            raise K.ConsoleError(f"no repeater console answered on {port}")
        kind = "console" if found == "console" else "companion"
    if kind == "console":
        try:
            return K.read_info(con)
        finally:
            _close(con)

    async def go() -> dict:
        mc = await connect(port)
        try:
            return await C.read_info(mc)
        finally:
            await mc.disconnect()
    return asyncio.run(go())
