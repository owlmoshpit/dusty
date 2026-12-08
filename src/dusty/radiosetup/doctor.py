# owner: T5
"""``dusty doctor``: checks this machine without opening any serial port.

It reads group membership, ``systemctl is-active``, PATH, ``/dev/serial/by-id``, sysfs
and ``/proc``. Every check gives OK, WARN or FAIL and, when it is not OK, a fix.
"""

from __future__ import annotations

import grp
import os
import platform
import pwd
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from typing import Callable

from . import ports as P

OK, WARN, FAIL = "OK", "WARN", "FAIL"
SERIAL_GROUPS = ("dialout", "uucp")     # Debian/Ubuntu/Raspberry Pi OS, Arch/Fedora


@dataclass
class Check:
    status: str
    what: str
    detail: str = ""
    fix: str = ""


def service_active(name: str, systemctl: str = "systemctl") -> bool | None:
    """True/False from ``systemctl is-active``; None when systemd is not there."""
    exe = shutil.which(systemctl)
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "is-active", "--quiet", name], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0


def check_python() -> Check:
    v = sys.version_info
    s = f"Python {v.major}.{v.minor}.{v.micro}"
    if v < (3, 11):
        return Check(FAIL, s, "dusty needs Python 3.11 or newer", "reinstall with install.sh")
    return Check(OK, s)


def check_serial_group(user: str | None = None, groups: list[str] | None = None,
                       members: Callable[[str], list[str] | None] | None = None) -> Check:
    if platform.system() != "Linux":
        return Check(OK, "serial access", "not Linux: no group needed")
    user = user or pwd.getpwuid(os.getuid()).pw_name
    if groups is None:
        groups = []
        for g in os.getgroups():
            try:
                groups.append(grp.getgrgid(g).gr_name)
            except KeyError:
                pass

    def _members(name: str) -> list[str] | None:
        try:
            return list(grp.getgrnam(name).gr_mem)
        except KeyError:
            return None
    members = members or _members
    have = [g for g in SERIAL_GROUPS if g in groups]
    if have:
        return Check(OK, "serial access", f"you are in the {have[0]} group")
    existing = [g for g in SERIAL_GROUPS if members(g) is not None]
    for g in existing:
        if user in (members(g) or []):
            return Check(WARN, "serial access", f"you were added to {g}, but this session predates it",
                         "log out and back in (or run `newgrp " + g + "`)")
    g = existing[0] if existing else "dialout"
    return Check(FAIL, "serial access", f"you are not in the {g} group, so you cannot open "
                 "USB serial ports", f"sudo usermod -aG {g} $USER, then log out and back in")


def check_service(name: str, why: str, fix: str, active: bool | None) -> Check:
    if active is None:
        return Check(OK, name, "no systemd here")
    if active:
        return Check(WARN, f"{name} is running", why, fix)
    return Check(OK, name, "not running")


def find_uv_tool(name: str) -> str | None:
    """``uv``/``uvx`` on PATH, else where uv's installer puts them (as install.sh does):
    right after the install, ~/.local/bin is often not on PATH until a new terminal."""
    found = shutil.which(name)
    if found:
        return found
    home = os.path.expanduser("~")
    for d in (os.environ.get("XDG_BIN_HOME"), os.path.join(home, ".local", "bin"),
              os.path.join(home, ".cargo", "bin")):
        p = os.path.join(d, name) if d else ""
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def check_tools(which: Callable[[str], str | None] = find_uv_tool) -> list[Check]:
    out = []
    for tool in ("uv", "uvx"):
        p = which(tool)
        if p:
            out.append(Check(OK, tool, p))
        else:
            out.append(Check(FAIL, tool, f"{tool} not found; dusty runs esptool and adafruit-nrfutil "
                             "through uvx", "curl -LsSf https://astral.sh/uv/install.sh | sh"))
    return out


def check_catalog() -> Check:
    try:
        from ..catalog import load_catalog, load_lock
        cat, lock = load_catalog(), load_lock()
    except Exception as e:  # noqa: BLE001 - report any broken install
        return Check(FAIL, "board catalog", str(e), "reinstall dusty")
    return Check(OK, "board catalog", f"{len(cat.boards)} boards, MeshCore {lock.default} pinned"
                 + (f" (fallback {lock.fallback})" if lock.fallback else ""))


def permission_fix(device: str) -> str:
    """What to do about a port we cannot open, naming the group that owns it.

    Some machines give USB-UART bridges (CP2102 ...) to ``plugdev`` rather than
    ``dialout``, e.g. through a hardware-wallet udev rule (seen 2026-12-07)."""
    try:
        group = grp.getgrgid(os.stat(device).st_gid).gr_name
    except (OSError, KeyError):
        return "join the dialout group (see serial access above)"
    user = pwd.getpwuid(os.getuid()).pw_name
    try:
        members = grp.getgrnam(group).gr_mem
    except KeyError:
        members = []
    if user in members:
        return (f"the port belongs to group {group!r}; you are in it, but this session "
                f"started before you joined: log in again, or run dusty under `sg {group} -c ...`")
    return (f"the port belongs to group {group!r}: sudo usermod -aG {group} {user}, "
            "then log in again")


def check_ports(env: P.PortEnv | None = None, catalog=None) -> list[Check]:
    env = env or P.PortEnv()
    found = P.list_ports(env.by_id_dir, env.sys_root)
    out: list[Check] = []
    try:
        protected = env.protected if env.protected is not None else P.protected_ports()
    except P.PortConfigError as e:
        out.append(Check(FAIL, "protected ports", str(e), f"fix {P.radio_config_path()}"))
        protected = []
    if not found:
        out.append(Check(WARN, "serial ports", f"nothing in {env.by_id_dir}",
                         "plug a board in with a USB data cable, then watch `dmesg -w`"))
    for sp in found:
        guess = ""
        if catalog is not None:
            names = [b.name for b in catalog.guesses(sp.name, sp.vid_pid)]
            guess = f"; could be: {', '.join(names)}" if names else "; no catalog board matches"
        ident = f"{sp.device}" + (f", {sp.vid_pid}" if sp.vid_pid else "") + guess
        if P.is_protected(sp.path, protected):
            out.append(Check(OK, f"port {sp.path}", f"protected: dusty will not touch it ({ident})"))
            continue
        use = P.port_use(sp.device, env.proc_root, env.fuser, extra_paths=[sp.path])
        if use.in_use:
            who = ", ".join(f"{p} ({c})" for p, c in zip(use.pids, use.commands)) or \
                ", ".join(map(str, use.pids)) or "another process"
            out.append(Check(WARN, f"port {sp.path}", f"in use by {who} ({ident})",
                             "dusty refuses ports in use. If this is your live base station, add it "
                             f"to protected_ports in {P.radio_config_path()}"))
            continue
        if not os.access(sp.device, os.R_OK | os.W_OK):
            out.append(Check(FAIL, f"port {sp.path}", f"no read/write permission on {sp.device} "
                             f"({ident})", permission_fix(sp.device)))
            continue
        out.append(Check(OK, f"port {sp.path}", f"free ({ident})"))
    for p in protected:
        if not os.path.exists(p):
            out.append(Check(WARN, "protected port missing", f"{p} is listed as protected but is "
                             "not plugged in", "fine if that radio is unplugged; otherwise fix the path"))
    return out


def run_checks(env: P.PortEnv | None = None, active: Callable[[str], bool | None] | None = None,
               which: Callable[[str], str | None] | None = None) -> list[Check]:
    active = active or service_active
    which = which or find_uv_tool
    checks = [check_python(), check_serial_group()]
    checks.append(check_service(
        "ModemManager", "it probes new serial ports and can disturb flashing and the station",
        "sudo systemctl stop ModemManager (or `sudo systemctl disable --now ModemManager` if you "
        "have no mobile modem)", active("ModemManager")))
    brl = [active("brltty"), active("brltty-udev")]
    checks.append(check_service(
        "brltty", "it grabs USB serial adapters (CP210x, CH340/CH9102) on Ubuntu",
        "sudo systemctl stop brltty brltty-udev, or `sudo apt remove brltty` if you do not use a "
        "braille display", None if all(a is None for a in brl) else any(bool(a) for a in brl)))
    checks += check_tools(which)
    cat_check = check_catalog()
    checks.append(cat_check)
    catalog = None
    if cat_check.status == OK:
        from ..catalog import load_catalog
        catalog = load_catalog()
    checks += check_ports(env, catalog)
    return checks


def render(checks: list[Check], out: Callable[[str], None] = print) -> None:
    for c in checks:
        line = f"{c.status:<5} {c.what}"
        if c.detail:
            line += f": {c.detail}"
        out(line)
        if c.fix and c.status != OK:
            out(f"      fix: {c.fix}")


def to_json(checks: list[Check]) -> list[dict]:
    return [asdict(c) for c in checks]


def exit_code(checks: list[Check]) -> int:
    return 1 if any(c.status == FAIL for c in checks) else 0
