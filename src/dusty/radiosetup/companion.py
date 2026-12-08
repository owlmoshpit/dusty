# owner: T5
"""Configure and read a MeshCore companion radio through the ``meshcore`` library (2.3.8).

Uses ``meshcore.MeshCore.create_serial`` and ``mc.commands``:
- ``set_name``, ``set_radio(freq, bw, sf, cr)``, ``set_tx_power``, ``set_time``;
- ``send_device_query`` (``max_channels``, ``ver``, ``model``);
- ``get_channel(idx)`` / ``set_channel(idx, name, secret)``;
- ``get_stats_packets``.

These were read from ``meshcore/commands/device.py`` and ``reader.py`` in the installed
library. Companion firmware applies ``set_radio`` at once, with no reboot
(``examples/companion_radio/MyMesh.cpp``, CMD_SET_RADIO_PARAMS). ``set_time`` is refused
when the radio's clock is already ahead (CMD_SET_DEVICE_TIME), so that is a warning.

Channels:
- A private channel has a random 16-byte secret.
- ``set_channel`` derives the key from the name for a name starting with ``#``, so those
  are refused here.
- The secret is shared as 32 hex characters or as
  ``meshcore://channel/add?name=<name>&secret=<hex>`` (MeshCore docs/qr_codes.md).
- Slot 0 holds Public and is never touched.

``meshcore`` is imported inside the functions (``dusty`` command modules must stay
light), and always as ``meshcore.MeshCore``, so tests can monkeypatch it.
"""

from __future__ import annotations

import secrets as _secrets
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

from .presets import Preset, same_settings

CHANNEL_SECRET_BYTES = 16
DEFAULT_MAX_CHANNELS = 8
NAME_MAX_BYTES = 31                  # firmware node_name[32] including the NUL
CHANNEL_NAME_MAX_BYTES = 31          # set_channel pads to 32 bytes; keep a NUL
BAD_NAME_CHARS = set('[]\\:,?*')     # rejected by the repeater's isValidName (CommonCLI.cpp)


class RadioError(RuntimeError):
    """The radio did not answer or refused a command."""


def validate_name(name: str) -> str:
    """A node name dusty can use: 1-31 UTF-8 bytes, no control characters, none of
    ``[ ] \\ : , ? *``. Repeater firmware refuses those characters, and ``:`` would also
    break the station's ``Name: text`` parsing."""
    if not name or not name.strip():
        raise ValueError("the name must not be empty")
    if len(name.encode("utf-8")) > NAME_MAX_BYTES:
        raise ValueError(f"the name is longer than {NAME_MAX_BYTES} bytes")
    bad = sorted({c for c in name if c in BAD_NAME_CHARS or ord(c) < 32 or ord(c) == 127})
    if bad:
        raise ValueError(f"the name must not contain {' '.join(repr(c) for c in bad)}")
    return name


def validate_channel_name(name: str) -> str:
    if not name:
        raise ValueError("the channel name must not be empty")
    if name.startswith("#"):
        raise ValueError("a channel name starting with '#' is a public hashtag channel (its key "
                         "comes from the name); use a plain name for a private channel")
    if name.casefold() == "public":
        raise ValueError("'Public' is MeshCore's open channel; pick a private name such as dusty")
    if len(name.encode("utf-8")) > CHANNEL_NAME_MAX_BYTES:
        raise ValueError(f"the channel name is longer than {CHANNEL_NAME_MAX_BYTES} bytes")
    if any(ord(c) < 32 for c in name):
        raise ValueError("the channel name must not contain control characters")
    return name


def new_channel_secret() -> bytes:
    return _secrets.token_bytes(CHANNEL_SECRET_BYTES)


def parse_channel_secret(text: str) -> bytes:
    """32 hex characters (spaces and colons ignored) -> 16 bytes."""
    t = "".join(ch for ch in text.strip() if ch not in " :-")
    try:
        b = bytes.fromhex(t)
    except ValueError:
        raise ValueError("the channel secret must be 32 hex characters") from None
    if len(b) != CHANNEL_SECRET_BYTES:
        raise ValueError("the channel secret must be 32 hex characters (16 bytes)")
    return b


def share_url(channel: str, secret: bytes) -> str:
    return (f"meshcore://channel/add?name={urllib.parse.quote_plus(channel)}"
            f"&secret={secret.hex()}")


async def connect(port: str, baudrate: int = 115200, timeout: float = 10.0, wait: float = 0.0):
    """Open the companion. The caller must have run ``ports.check_port`` first.
    ``wait``: keep trying for this many seconds; the first start after an erase takes
    about 25 s on a Heltec V3."""
    import asyncio
    import logging

    import meshcore
    deadline = time.monotonic() + wait
    while True:
        if wait:
            logging.disable(logging.ERROR)   # the library logs an ERROR per unanswered try
        try:
            mc = await meshcore.MeshCore.create_serial(port, baudrate, only_error=True,
                                                       default_timeout=timeout)
        finally:
            if wait:
                logging.disable(logging.NOTSET)
        if mc is not None or time.monotonic() >= deadline:
            break
        await asyncio.sleep(2)
    if mc is None:
        raise RadioError(f"no answer from a MeshCore companion on {port}. Is it a companion "
                         "(not a repeater), and is the firmware running?")
    return mc


def _ok(ev: Any) -> bool:
    from meshcore.events import EventType
    return ev is not None and getattr(ev, "type", None) != EventType.ERROR


def _why(ev: Any) -> str:
    if ev is None:
        return "no reply"
    p = getattr(ev, "payload", None)
    return f"{p}" if p else "error"


async def device_info(mc) -> dict:
    ev = await mc.commands.send_device_query()
    return dict(ev.payload) if _ok(ev) and isinstance(ev.payload, dict) else {}


@dataclass
class Channel:
    idx: int
    name: str
    secret: bytes

    @property
    def empty(self) -> bool:
        return not self.name


async def read_channels(mc, max_channels: int) -> list[Channel]:
    out = []
    for idx in range(max_channels):
        ev = await mc.commands.get_channel(idx)
        if not _ok(ev):
            break
        p = ev.payload or {}
        out.append(Channel(int(p.get("channel_idx", idx)), str(p.get("channel_name", "")),
                           bytes(p.get("channel_secret", b""))))
    return out


@dataclass
class ConfigResult:
    done: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    channel_idx: int | None = None
    new_secret: bytes | None = None      # only when dusty generated it: print it once
    secret: bytes | None = None          # the channel's secret after configuring (never printed)


async def configure(mc, *, name: str, preset: Preset, tx_power: int | None = None,
                    channel: str | None = "dusty", channel_secret: bytes | None = None,
                    clock: Callable[[], float] = time.time) -> ConfigResult:
    """Name, radio preset, optional TX power, clock, and the private channel."""
    validate_name(name)
    if channel:
        validate_channel_name(channel)
    res = ConfigResult()
    c = mc.commands

    ev = await c.set_name(name)
    if not _ok(ev):
        raise RadioError(f"set_name refused: {_why(ev)}")
    res.done.append(f"name {name}")

    ev = await c.set_radio(preset.freq, preset.bw, preset.sf, preset.cr)
    if not _ok(ev):
        raise RadioError(f"set_radio refused: {_why(ev)}")
    res.done.append(f"radio {preset.console_args()} ({preset.name})")

    if tx_power is not None:
        max_tx = (getattr(mc, "self_info", None) or {}).get("max_tx_power")
        if max_tx and tx_power > int(max_tx):
            raise RadioError(f"--tx-power {tx_power} is above this radio's maximum of {max_tx} dBm")
        ev = await c.set_tx_power(int(tx_power))
        if not _ok(ev):
            raise RadioError(f"set_tx_power refused: {_why(ev)}")
        res.done.append(f"tx power {tx_power} dBm")

    ev = await c.set_time(int(clock()))
    if _ok(ev):
        res.done.append("clock set")
    else:
        res.warnings.append("the radio refused the clock (it only moves forward; its clock may "
                            "be ahead of this computer's)")

    if channel:
        dev = await device_info(mc)
        max_ch = int(dev.get("max_channels") or DEFAULT_MAX_CHANNELS)
        chans = await read_channels(mc, max_ch)
        existing = next((ch for ch in chans if ch.name.casefold() == channel.casefold()), None)
        if existing is not None and existing.idx == 0:
            raise RadioError(f"slot 0 is named {existing.name!r}; slot 0 is reserved for Public. "
                             "Use another channel name.")
        if existing is not None:
            res.channel_idx = existing.idx
            res.secret = channel_secret if channel_secret is not None else existing.secret
            if channel_secret is None:
                res.done.append(f"channel {channel!r} already in slot {existing.idx}; kept its "
                                "secret (pass --channel-secret to replace it)")
            elif existing.secret == channel_secret:
                res.done.append(f"channel {channel!r} in slot {existing.idx} already has that secret")
            else:
                ev = await c.set_channel(existing.idx, channel, channel_secret)
                if not _ok(ev):
                    raise RadioError(f"set_channel refused: {_why(ev)}")
                res.done.append(f"channel {channel!r} in slot {existing.idx}: secret replaced")
        else:
            free = next((ch.idx for ch in chans if ch.idx > 0 and ch.empty), None)
            if free is None:
                raise RadioError(f"no free channel slot (the radio has {len(chans)}); remove one "
                                 "in the MeshCore app first")
            secret = channel_secret if channel_secret is not None else new_channel_secret()
            ev = await c.set_channel(free, channel, secret)
            if not _ok(ev):
                raise RadioError(f"set_channel refused: {_why(ev)}")
            res.channel_idx = free
            res.secret = secret
            if channel_secret is None:
                res.new_secret = secret
            res.done.append(f"channel {channel!r} created in slot {free}")

    # Read back what the radio now reports.
    ev = await c.send_appstart()
    si = ev.payload if _ok(ev) and isinstance(ev.payload, dict) else {}
    if si:
        if si.get("name") != name:
            res.warnings.append(f"the radio reports name {si.get('name')!r}")
        if not same_settings(preset, float(si.get("radio_freq", 0)), float(si.get("radio_bw", 0)),
                             int(si.get("radio_sf", 0)), int(si.get("radio_cr", 0))):
            res.warnings.append("the radio reports different radio settings: "
                                f"{si.get('radio_freq')},{si.get('radio_bw')},"
                                f"{si.get('radio_sf')},{si.get('radio_cr')}")
    return res


async def read_info(mc) -> dict:
    """Name, radio settings, firmware, channels (names only) and packet counters."""
    si = dict(getattr(mc, "self_info", None) or {})
    dev = await device_info(mc)
    max_ch = int(dev.get("max_channels") or DEFAULT_MAX_CHANNELS)
    chans = await read_channels(mc, max_ch)
    ev = await mc.commands.get_stats_packets()
    stats = dict(ev.payload) if _ok(ev) and isinstance(ev.payload, dict) else {}
    return {
        "kind": "companion",
        "name": si.get("name", ""),
        "public_key": si.get("public_key", ""),
        "radio": {"freq": si.get("radio_freq"), "bw": si.get("radio_bw"),
                  "sf": si.get("radio_sf"), "cr": si.get("radio_cr")},
        "tx_power": si.get("tx_power"), "max_tx_power": si.get("max_tx_power"),
        "firmware": dev.get("ver", ""), "build": dev.get("fw_build", ""),
        "model": dev.get("model", ""), "max_channels": max_ch,
        "channels": [{"idx": ch.idx, "name": ch.name} for ch in chans if not ch.empty],
        "packets": {k: stats.get(k) for k in ("sent", "recv", "flood_tx", "direct_tx") if k in stats},
    }
