# owner: T5
"""Serial ports: discovery and the safety checks run before dusty touches one.

Nothing in this module opens a device. It reads ``/dev/serial/by-id`` symlinks,
sysfs attributes (VID:PID) and ``/proc/<pid>/fd`` links, and may run ``fuser``.
Every location is a parameter, so tests use temp directories.

Protected ports, which dusty never flashes, configures or opens:
- ``DUSTY_PROTECTED_PORTS``: colon-separated paths;
- ``protected_ports = ["/dev/serial/by-id/usb-EXAMPLE-if00"]`` in
  ``~/.config/dusty/radio.toml`` (``config_dir()/radio.toml``).

They are compared by exact path and by resolved device. A by-id link and the
``/dev/ttyACM0`` it points to are the same port.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from ..config import config_dir

BY_ID_DIR = Path("/dev/serial/by-id")
PROC_ROOT = Path("/proc")
SYS_ROOT = Path("/sys")
PROTECTED_ENV = "DUSTY_PROTECTED_PORTS"
RADIO_CONFIG = "radio.toml"


class PortConfigError(ValueError):
    """radio.toml is malformed."""


@dataclass(frozen=True)
class SerialPort:
    path: str                 # what to show and pass on: the by-id path when there is one
    name: str                 # by-id basename ("" when the port has no by-id link)
    device: str               # resolved device, e.g. /dev/ttyACM0
    vid_pid: str | None = None


@dataclass(frozen=True)
class PortUse:
    in_use: bool
    pids: tuple[int, ...] = ()
    commands: tuple[str, ...] = ()
    via: str = ""             # "proc", "fuser" or ""


@dataclass
class PortCheck:
    port: SerialPort | None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    protected: bool = False
    use: PortUse | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


# --- discovery ----------------------------------------------------------------------

def _realpath(p: str | Path) -> str:
    return os.path.realpath(str(p))


def usb_vid_pid(device: str | Path, sys_root: str | Path = SYS_ROOT) -> str | None:
    """VID:PID of a tty's USB device, read from sysfs (``/sys/class/tty/<tty>/device``,
    walking up to the directory holding ``idVendor``). None if unknown."""
    tty = Path(device).name
    node = Path(sys_root) / "class" / "tty" / tty / "device"
    if not node.exists():
        return None
    d = Path(_realpath(node))
    for _ in range(6):
        v, p = d / "idVendor", d / "idProduct"
        if v.is_file() and p.is_file():
            try:
                return f"{v.read_text().strip().lower()}:{p.read_text().strip().lower()}"
            except OSError:
                return None
        if d.parent == d:
            break
        d = d.parent
    return None


# USB-to-UART bridge chips (CP210x, CH34x/CH9102, FTDI, PL2303). On ESP32 boards they
# drive the auto-reset circuit. Seen on a Heltec V3 (CP2102), 2026-12-07: when the
# repeater console opens the port with DTR and RTS lowered, the board reboots, and a
# command sent during the ~3 s boot log is lost. (The meshcore library leaves DTR up
# and the same board does not reset; its ``cx_dly`` argument is unused in 2.3.8.) But DTR
# up with RTS down holds GPIO0 (the V3's PRG button) low while the port is open, which a
# booting companion reads as "CLI Rescue": dusty.radio.meshcore.open_serial lowers DTR on
# these ports. Native-USB boards (ESP32-S3 USB-JTAG, nRF52) do not reset on open.
BRIDGE_VIDS = frozenset({"10c4", "1a86", "0403", "067b"})
BRIDGE_BOOT_WAIT_S = 4.0
DEFAULT_OPEN_WAIT_S = 0.1     # meshcore's own default cx_dly


def is_uart_bridge(port: str | Path, sys_root: str | Path = SYS_ROOT) -> bool:
    """True if ``port`` is a USB-to-UART bridge chip (see BRIDGE_VIDS)."""
    vid = usb_vid_pid(_realpath(port), sys_root)
    return bool(vid) and vid.split(":")[0] in BRIDGE_VIDS


def boot_wait_s(port: str | Path, sys_root: str | Path = SYS_ROOT, env: dict | None = None) -> float:
    """Seconds to wait after opening ``port`` before talking to the firmware.

    ``DUSTY_BOOT_WAIT`` (seconds) overrides the guess."""
    env = os.environ if env is None else env
    if env.get("DUSTY_BOOT_WAIT"):
        try:
            return max(0.0, float(env["DUSTY_BOOT_WAIT"]))
        except ValueError:
            pass
    vid = usb_vid_pid(_realpath(port), sys_root)
    if vid and vid.split(":")[0] in BRIDGE_VIDS:
        return BRIDGE_BOOT_WAIT_S
    return DEFAULT_OPEN_WAIT_S


def list_ports(by_id_dir: str | Path = BY_ID_DIR, sys_root: str | Path = SYS_ROOT) -> list[SerialPort]:
    """Every ``/dev/serial/by-id`` entry, sorted by name. Missing directory -> []."""
    d = Path(by_id_dir)
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return []
    out = []
    for name in entries:
        p = d / name
        dev = _realpath(p)
        out.append(SerialPort(str(p), name, dev, usb_vid_pid(dev, sys_root)))
    return out


def describe(port: str, by_id_dir: str | Path = BY_ID_DIR,
             sys_root: str | Path = SYS_ROOT) -> SerialPort:
    """A SerialPort for a user-given path: a by-id link or a plain device. The by-id
    name is found by matching resolved devices, so ``/dev/ttyACM0`` gets its name too."""
    dev = _realpath(port)
    name = ""
    if Path(port).parent == Path(by_id_dir):
        name = Path(port).name
    else:
        for sp in list_ports(by_id_dir, sys_root):
            if sp.device == dev:
                name = sp.name
                break
    return SerialPort(str(port), name, dev, usb_vid_pid(dev, sys_root))


# --- protection ---------------------------------------------------------------------

def radio_config_path() -> Path:
    return config_dir() / RADIO_CONFIG


def load_radio_config(path: str | Path | None = None) -> dict:
    """``radio.toml``: currently only ``protected_ports``. Missing file -> {}."""
    p = Path(path) if path else radio_config_path()
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise PortConfigError(f"{p}: {e}") from None
    unknown = set(d) - {"protected_ports"}
    if unknown:
        raise PortConfigError(f"{p}: unknown key(s) {', '.join(sorted(unknown))}")
    pp = d.get("protected_ports", [])
    if not isinstance(pp, list) or not all(isinstance(x, str) for x in pp):
        raise PortConfigError(f"{p}: protected_ports must be a list of strings")
    return d


def protected_ports(env: dict | None = None, config_path: str | Path | None = None) -> list[str]:
    env = os.environ if env is None else env
    out = [x for x in env.get(PROTECTED_ENV, "").split(":") if x.strip()]
    out += load_radio_config(config_path).get("protected_ports", [])
    return out


def is_protected(port: str, protected: Iterable[str]) -> bool:
    dev = _realpath(port)
    for p in protected:
        if p == port or _realpath(p) == dev:
            return True
    return False


# --- in use ---------------------------------------------------------------------------

def _proc_users(targets: set[str], proc_root: Path) -> tuple[list[int], list[str]]:
    pids, cmds = [], []
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return pids, cmds
    for e in entries:
        if not e.isdigit():
            continue
        fd_dir = proc_root / e / "fd"
        try:
            fds = os.listdir(fd_dir)
        except OSError:            # not ours (permission), or gone
            continue
        for fd in fds:
            try:
                link = os.readlink(fd_dir / fd)
            except OSError:
                continue
            if link in targets or _realpath(link) in targets:
                pids.append(int(e))
                try:
                    cmds.append((proc_root / e / "comm").read_text().strip())
                except OSError:
                    cmds.append("?")
                break
    return pids, cmds


def _fuser_users(device: str, fuser: str | None) -> list[int] | None:
    """PIDs ``fuser`` reports, [] if none, None if fuser is unavailable or failed."""
    exe = shutil.which(fuser) if fuser else None
    if not exe:
        return None
    try:
        r = subprocess.run([exe, device], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode == 0:
        pids = []
        for tok in r.stdout.split():
            digits = "".join(ch for ch in tok if ch.isdigit())
            if digits:
                pids.append(int(digits))
        return pids or [0]
    if r.returncode == 1:
        return []
    return None


def port_use(device: str, proc_root: str | Path = PROC_ROOT, fuser: str | None = "fuser",
             extra_paths: Iterable[str] = ()) -> PortUse:
    """Whether any process has the device open: ``/proc`` scan first, then ``fuser``
    (which may see more when it runs with privileges). Never opens the device."""
    targets = {device, _realpath(device), *extra_paths}
    pids, cmds = _proc_users(targets, Path(proc_root))
    if pids:
        return PortUse(True, tuple(pids), tuple(cmds), "proc")
    fp = _fuser_users(device, fuser)
    if fp:
        return PortUse(True, tuple(p for p in fp if p), (), "fuser")
    return PortUse(False)


# --- the check every command runs ------------------------------------------------------

FUSER = "fuser"


@dataclass
class PortEnv:
    """Where to look. Defaults are read from the module constants when the PortEnv is
    made, so tests can monkeypatch ``BY_ID_DIR`` and friends or pass their own."""
    by_id_dir: str | Path = field(default_factory=lambda: BY_ID_DIR)
    sys_root: str | Path = field(default_factory=lambda: SYS_ROOT)
    proc_root: str | Path = field(default_factory=lambda: PROC_ROOT)
    fuser: str | None = field(default_factory=lambda: FUSER)
    protected: list[str] | None = None     # None: read env + radio.toml


def check_port(port: str, *, board=None, force: bool = False, env: PortEnv | None = None) -> PortCheck:
    """Decide whether dusty may use ``port``. Refusals (in order): missing, protected,
    in use, and, when ``board`` is given, USB hints that do not match (``force`` turns
    only that last one into a warning). Never opens the device."""
    env = env or PortEnv()
    if not port:
        return PortCheck(None, errors=["no port given"])
    if not os.path.exists(port):
        return PortCheck(None, errors=[
            f"{port} does not exist. Is the board plugged in with a data cable? "
            "`dusty doctor` lists the serial ports it can see."])
    sp = describe(port, env.by_id_dir, env.sys_root)
    chk = PortCheck(sp)
    try:
        protected = env.protected if env.protected is not None else protected_ports()
    except PortConfigError as e:
        chk.errors.append(f"cannot read the protected-port list: {e}")
        return chk
    if is_protected(port, protected):
        chk.protected = True
        chk.errors.append(f"{port} is a protected port ({PROTECTED_ENV} or protected_ports in "
                          f"{radio_config_path()}); dusty will not touch it")
        return chk
    use = port_use(sp.device, env.proc_root, env.fuser, extra_paths=[port])
    chk.use = use
    if use.in_use:
        who = ", ".join(f"{p} ({c})" for p, c in zip(use.pids, use.commands)) or \
            ", ".join(str(p) for p in use.pids) or "another process"
        chk.errors.append(f"{port} is in use by {who}. Stop that program first "
                          "(a running station, meshcore-cli, a serial monitor).")
        return chk
    if board is not None and not board.matches_port(sp.name, sp.vid_pid):
        seen = sp.name or sp.device
        msg = (f"{port} does not look like a {board.name}: saw {seen!r}"
               f"{' (' + sp.vid_pid + ')' if sp.vid_pid else ''}, expected a name containing "
               f"{' or '.join(board.usb.by_id) or '-'} or USB id {' or '.join(board.usb.vid_pid) or '-'}")
        if force:
            chk.warnings.append(msg + " (--force given)")
        else:
            chk.errors.append(msg + ". A factory-fresh board or one in its bootloader can show a "
                              "different name; if you are sure, add --force.")
    return chk
