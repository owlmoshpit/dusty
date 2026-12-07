# owner: T5
"""The repeater's USB text console: configure and read a repeater.

Protocol, read from MeshCore 1.19.0 ``examples/simple_repeater/main.cpp``:
- the firmware reads characters until ``\\r`` and echoes them;
- it then prints ``\\n`` and, when the command has a reply, ``  -> <reply>`` and a newline;
- ``get`` replies start with ``> ``.
MeshCore's FAQ (5.13) suggests ``picocom -b 115200 --imap lfcrlf`` for the same console.

Commands used, all from MeshCore ``docs/cli_commands.md``
(https://github.com/meshcore-dev/MeshCore/blob/repeater-v1.19.0/docs/cli_commands.md):

| Command | Doc section |
|---|---|
| ``ver`` | Info > Get the Version |
| ``board`` | Info > Show the hardware name |
| ``get role`` | Configuration > System > View this node's configured role |
| ``get name`` / ``set name <name>`` | Configuration > System > View or change this node's name |
| ``get radio`` / ``set radio <freq>,<bw>,<sf>,<cr>`` | Configuration > Radio > View or change this node's radio parameters ("Requires reboot to apply") |
| ``get tx`` / ``set tx <dbm>`` | Configuration > Radio > View or change this node's transmit power |
| ``time <epoch_seconds>`` | Operational > Set the time to a specific timestamp |
| ``clock`` | Operational > Display current time in UTC |
| ``password <new_password>`` | Configuration > System > Change this node's admin password (the reply echoes it) |
| ``reboot`` | Operational > Reboot the node ("No reply is sent") |

The ports are opened with DTR and RTS off. Asserting them can reset an ESP32-S3 into
download mode (Heltec V4 bring-up notes).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .presets import Preset, same_settings

REPLY_RE = re.compile(rb"\n  -> ([^\r\n]*)\r?\n")


class ConsoleError(RuntimeError):
    """No console answered, or it refused a command."""


class Link(Protocol):
    def write(self, data: bytes) -> None: ...
    def read(self, timeout: float) -> bytes: ...
    def close(self) -> None: ...


class PySerialLink:
    """A real serial port. Only constructed after ``ports.check_port`` passed."""

    def __init__(self, port: str, baudrate: int = 115200):
        import serial  # pyserial, a dependency of meshcore
        s = serial.Serial()
        s.port = port
        s.baudrate = baudrate
        s.timeout = 0.05
        s.dtr = False          # set before open(): no reset pulse
        s.rts = False
        s.open()
        self._s = s
        from .ports import boot_wait_s
        wait = boot_wait_s(port)
        if wait > 0.5:
            self._wait_for_boot(wait)

    def _wait_for_boot(self, wait: float, quiet: float = 1.0) -> None:
        """The board rebooted when we opened it: read its boot log until it has been
        quiet for ``quiet`` seconds (at least ``wait`` s, at most ``wait + 4`` s)."""
        start = last = time.monotonic()
        while True:
            now = time.monotonic()
            if self._s.read(4096):
                last = now
            if now - start >= wait and now - last >= quiet:
                return
            if now - start >= wait + 4:
                return

    def write(self, data: bytes) -> None:
        self._s.write(data)
        self._s.flush()

    def read(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        buf = b""
        while time.monotonic() < end:
            n = self._s.in_waiting
            buf += self._s.read(n or 1)
        return buf

    def close(self) -> None:
        self._s.close()


class Console:
    def __init__(self, link: Link, reply_timeout: float = 3.0,
                 clock: Callable[[], float] = time.monotonic):
        self.link = link
        self.reply_timeout = reply_timeout
        self.clock = clock

    def drain(self, timeout: float = 0.3) -> bytes:
        return self.link.read(timeout)

    def command(self, cmd: str, *, expect_reply: bool = True, timeout: float | None = None) -> str | None:
        """Send one line; return the reply text (after ``  -> ``) or None."""
        if "\r" in cmd or "\n" in cmd:
            raise ValueError("one command per line")
        self.link.write(cmd.encode("utf-8") + b"\r")
        if not expect_reply:
            self.drain(0.2)
            return None
        buf = b""
        end = self.clock() + (timeout if timeout is not None else self.reply_timeout)
        while self.clock() < end:
            buf += self.link.read(0.1)
            m = REPLY_RE.search(buf)
            if m:
                return m.group(1).decode("utf-8", "replace")
        return None

    def probe(self, timeout: float = 2.0) -> str | None:
        """``ver`` after an empty line. Returns the version text, or None if no console
        answered. Safe on a companion: its frame parser ignores bytes until ``<``."""
        self.drain(0.2)
        self.link.write(b"\r")
        self.drain(0.3)
        return self.command("ver", timeout=timeout)


def _value(reply: str | None) -> str | None:
    if reply is None:
        return None
    return reply[2:].strip() if reply.startswith("> ") else reply.strip()


def _parse_radio(text: str | None) -> tuple[float, float, int, int] | None:
    try:
        f, b, s, c = (text or "").split(",")
        return float(f), float(b), int(s), int(c)
    except ValueError:
        return None


@dataclass
class ConsoleResult:
    firmware: str = ""
    done: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def configure(con: Console, *, name: str, preset: Preset, tx_power: int | None = None,
              admin_password: str | None = None, clock: Callable[[], float] = time.time,
              reboot: bool = True) -> ConsoleResult:
    """Name, radio, TX power, clock and (optionally) admin password, then reboot so the
    radio settings take effect."""
    from .companion import validate_name
    validate_name(name)
    res = ConsoleResult()
    ver = con.probe()
    if ver is None:
        raise ConsoleError("no repeater console answered (no reply to `ver`)")
    res.firmware = ver

    def need_ok(cmd: str, what: str) -> str:
        r = con.command(cmd)
        if r is None:
            raise ConsoleError(f"no reply to {what}")
        if not r.startswith("OK"):
            raise ConsoleError(f"{what} refused: {r}")
        return r

    need_ok(f"set name {name}", "set name")
    res.done.append(f"name {name}")
    need_ok(f"set radio {preset.console_args()}", "set radio")
    res.done.append(f"radio {preset.console_args()} ({preset.name}), applied at reboot")
    if tx_power is not None:
        need_ok(f"set tx {int(tx_power)}", "set tx")
        res.done.append(f"tx power {int(tx_power)} dBm")
    r = con.command(f"time {int(clock())}")
    if r and r.startswith("OK"):
        res.done.append("clock set")
    else:
        res.warnings.append(f"clock not set ({r or 'no reply'}); the repeater's clock only moves "
                            "forward")
    if admin_password is not None:
        if not admin_password or any(c in admin_password for c in "\r\n"):
            raise ValueError("the admin password must be one non-empty line")
        r = con.command(f"password {admin_password}")
        if r is None or not r.startswith("password now:"):
            raise ConsoleError("password change refused" + (
                f": {r}" if r and admin_password not in r else ""))
        res.done.append("admin password changed")
    else:
        res.warnings.append("the admin password is unchanged; MeshCore's default is `password`. "
                            "Change it with --set-admin-password.")

    got_name = _value(con.command("get name"))
    if got_name != name:
        res.warnings.append(f"the repeater reports name {got_name!r}")
    radio = _parse_radio(_value(con.command("get radio")))
    if radio is None or not same_settings(preset, *radio):
        res.warnings.append(f"the repeater reports radio {radio}")
    if reboot:
        con.command("reboot", expect_reply=False)
        res.done.append("rebooted to apply the radio settings")
    else:
        res.warnings.append("not rebooted: the radio settings apply at the next reboot")
    return res


def read_info(con: Console) -> dict:
    ver = con.probe()
    if ver is None:
        raise ConsoleError("no repeater console answered (no reply to `ver`)")
    radio = _parse_radio(_value(con.command("get radio")))
    tx = _value(con.command("get tx"))
    return {
        "kind": "console",
        "firmware": ver,
        "board": _value(con.command("board")) or "",
        "role": _value(con.command("get role")) or "",
        "name": _value(con.command("get name")) or "",
        "radio": dict(zip(("freq", "bw", "sf", "cr"), radio)) if radio else {},
        "tx_power": int(tx) if tx and tx.lstrip("-").isdigit() else tx,
        "clock": _value(con.command("clock")) or "",
    }
