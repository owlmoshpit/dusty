# owner: T5
"""Fake serial-port worlds for the radiosetup tests: a by-id directory of symlinks to
plain files standing in for /dev/ttyACM*, a sysfs tree with idVendor/idProduct, a
/proc tree with fd links, and a fake ``fuser``. Nothing here touches a real device.

By-id names start with ``usb-EXAMPLE_`` so the privacy checker accepts them."""

from __future__ import annotations

import builtins
import io
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from dusty.radiosetup import ports as P

V4_NAME = "usb-EXAMPLE_Espressif_USB_JTAG_serial_debug_unit_0001-if00"
T114_NAME = "usb-EXAMPLE_Heltec_HT-n5262_0002-if00"
RAK_NAME = "usb-EXAMPLE_RAKwireless_WisCore_RAK4631_Board_0003-if00"
ODD_NAME = "usb-EXAMPLE_Some_Other_Gadget_0004-if00"


@dataclass
class SerialWorld:
    V4_NAME = V4_NAME
    T114_NAME = T114_NAME
    RAK_NAME = RAK_NAME
    ODD_NAME = ODD_NAME

    root: Path
    by_id: Path
    dev: Path
    sys: Path
    proc: Path
    fuser: str | None = None
    protected: list[str] = field(default_factory=list)

    def add(self, name: str, tty: str, vid_pid: str | None = None) -> str:
        """A by-id link ``name`` -> fake device ``tty``; returns the by-id path."""
        devfile = self.dev / tty
        devfile.write_text("")
        link = self.by_id / name
        link.symlink_to(devfile)
        if vid_pid:
            vid, pid = vid_pid.split(":")
            usbdev = self.sys / "devices" / "usb1" / f"1-{tty[-1]}"
            iface = usbdev / f"1-{tty[-1]}:1.0"
            iface.mkdir(parents=True)
            (usbdev / "idVendor").write_text(vid + "\n")
            (usbdev / "idProduct").write_text(pid + "\n")
            node = self.sys / "class" / "tty" / tty
            node.mkdir(parents=True)
            (node / "device").symlink_to(iface)
        return str(link)

    def hold(self, path: str, pid: int = 4242, comm: str = "station") -> None:
        """Make fake process ``pid`` hold ``path`` open (an fd link in /proc)."""
        fd = self.proc / str(pid) / "fd"
        fd.mkdir(parents=True, exist_ok=True)
        (fd / "3").symlink_to(path)
        (self.proc / str(pid) / "comm").write_text(comm + "\n")

    def env(self, **kw) -> P.PortEnv:
        return P.PortEnv(by_id_dir=self.by_id, sys_root=self.sys, proc_root=self.proc,
                         fuser=kw.get("fuser", self.fuser),
                         protected=kw.get("protected", self.protected))


@pytest.fixture
def world(tmp_path, monkeypatch) -> SerialWorld:
    root = tmp_path / "serial-world"
    w = SerialWorld(root, root / "by-id", root / "dev", root / "sys", root / "proc")
    for d in (w.by_id, w.dev, w.sys, w.proc):
        d.mkdir(parents=True)
    # Module defaults point into the fake world, so CLI code paths use it too.
    monkeypatch.setattr(P, "BY_ID_DIR", w.by_id)
    monkeypatch.setattr(P, "SYS_ROOT", w.sys)
    monkeypatch.setattr(P, "PROC_ROOT", w.proc)
    monkeypatch.setattr(P, "FUSER", None)
    monkeypatch.delenv(P.PROTECTED_ENV, raising=False)
    return w


def make_fuser(tmp_path: Path, pids: list[int]) -> str:
    """A fake fuser: prints the pids and exits 0, or exits 1 when there are none."""
    script = tmp_path / f"fake-fuser-{'-'.join(map(str, pids)) or 'free'}"
    if pids:
        body = f"#!/bin/sh\necho ' {' '.join(str(p) for p in pids)}'\nexit 0\n"
    else:
        body = "#!/bin/sh\nexit 1\n"
    script.write_text(body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.fixture
def no_device_open(world, monkeypatch):
    """Returns ``arm()``: after it is called, opening any fake device file fails the test.
    Set the world up first (creating the fake devices is itself an open)."""
    dev = str(world.dev)
    real_open, real_os_open = builtins.open, os.open

    def guard(path):
        p = os.fspath(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
        if isinstance(p, bytes):
            p = p.decode()
        if p and os.path.realpath(p).startswith(dev):
            raise AssertionError(f"opened a serial device: {p}")

    def g_open(file, *a, **k):
        guard(file)
        return real_open(file, *a, **k)

    def g_os_open(path, *a, **k):
        guard(path)
        return real_os_open(path, *a, **k)

    def arm() -> None:
        monkeypatch.setattr(builtins, "open", g_open)
        monkeypatch.setattr(io, "open", g_open)
        monkeypatch.setattr(os, "open", g_os_open)
    return arm


@pytest.fixture
def fake_fuser(tmp_path):
    """Factory: fake_fuser([pids]) -> path of a fake fuser script."""
    return lambda pids: make_fuser(tmp_path, pids)
