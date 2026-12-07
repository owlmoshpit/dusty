# owner: T5
"""`dusty doctor` with injected groups, services, PATH and a fake serial world."""

from __future__ import annotations

import json

import pytest
from dusty import cli
from dusty.catalog import load_catalog
from dusty.radiosetup import doctor as D

V4_NAME = "usb-EXAMPLE_Espressif_USB_JTAG_serial_debug_unit_0001-if00"
T114_NAME = "usb-EXAMPLE_Heltec_HT-n5262_0002-if00"
ODD_NAME = "usb-EXAMPLE_Some_Other_Gadget_0004-if00"


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr(D.platform, "system", lambda: "Linux")


def test_serial_group_ok():
    c = D.check_serial_group("alpha", ["alpha", "dialout"], lambda g: [])
    assert c.status == D.OK and "dialout" in c.detail


def test_serial_group_uucp_counts():
    assert D.check_serial_group("alpha", ["uucp"], lambda g: []).status == D.OK


def test_serial_group_added_but_stale_session():
    c = D.check_serial_group("alpha", ["alpha"], lambda g: ["alpha"] if g == "dialout" else None)
    assert c.status == D.WARN and "newgrp dialout" in c.fix


def test_serial_group_missing():
    c = D.check_serial_group("alpha", ["alpha"], lambda g: [] if g == "uucp" else None)
    assert c.status == D.FAIL and "usermod -aG uucp" in c.fix


def test_services():
    assert D.check_service("ModemManager", "why", "fix", True).status == D.WARN
    assert D.check_service("ModemManager", "why", "fix", False).status == D.OK
    assert D.check_service("ModemManager", "why", "fix", None).detail == "no systemd here"


def test_service_active_without_systemctl():
    assert D.service_active("ModemManager", systemctl="no-such-systemctl-here") is None


def test_tools():
    got = D.check_tools(lambda t: f"/usr/bin/{t}" if t == "uv" else None)
    assert [c.status for c in got] == [D.OK, D.FAIL]
    assert "astral.sh" in got[1].fix


def test_ports(world, fake_fuser):
    free = world.add(T114_NAME, "ttyACM1", "239a:8029")
    busy = world.add(V4_NAME, "ttyACM0", "303a:1001")
    prot = world.add(ODD_NAME, "ttyACM2")
    world.hold(busy, pid=500, comm="station")
    checks = D.check_ports(world.env(protected=[prot, "/dev/serial/by-id/usb-EXAMPLE-if00"]),
                           load_catalog())
    by = {c.what: c for c in checks}
    assert by[f"port {free}"].status == D.OK and "Heltec Mesh Node T114" in by[f"port {free}"].detail
    assert by[f"port {busy}"].status == D.WARN and "500 (station)" in by[f"port {busy}"].detail
    assert "protected_ports" in by[f"port {busy}"].fix
    assert "Heltec WiFi LoRa 32 V4" in by[f"port {busy}"].detail
    assert by[f"port {prot}"].status == D.OK and "protected" in by[f"port {prot}"].detail
    assert by["protected port missing"].status == D.WARN


def test_no_ports(world):
    (c,) = D.check_ports(world.env(), None)
    assert c.status == D.WARN and "dmesg" in c.fix


def test_bad_radio_toml_is_a_fail(world, isolated_dirs):
    isolated_dirs.mkdir(parents=True, exist_ok=True)
    (isolated_dirs / "radio.toml").write_text("ports = 1\n")
    checks = D.check_ports(world.env(protected=None), None)
    assert checks[0].status == D.FAIL and checks[0].what == "protected ports"


def test_run_checks_and_exit_code(world):
    checks = D.run_checks(world.env(), active=lambda n: n == "ModemManager",
                          which=lambda t: f"/usr/bin/{t}")
    whats = [c.what for c in checks]
    assert "ModemManager is running" in whats and "brltty" in whats and "board catalog" in whats
    assert next(c for c in checks if c.what == "board catalog").status == D.OK
    assert D.exit_code([D.Check(D.OK, "a"), D.Check(D.WARN, "b")]) == 0
    assert D.exit_code([D.Check(D.FAIL, "c")]) == 1


def test_cli_doctor_opens_nothing(world, no_device_open, monkeypatch, capsys):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    world.hold(link, pid=77, comm="station")
    monkeypatch.setattr(D, "service_active", lambda name, **k: False)
    monkeypatch.setattr(D.shutil, "which", lambda t: f"/usr/bin/{t}")
    no_device_open()
    rc = cli.main(["doctor", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rc in (0, 1)
    port = next(r for r in rows if r["what"] == f"port {link}")
    assert port["status"] == "WARN" and "77 (station)" in port["detail"]
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert f"WARN  port {link}" in out and "fix: dusty refuses ports in use" in out


def test_permission_fix_names_the_ports_own_group(monkeypatch, tmp_path):
    """A CP2102 port owned by plugdev (hardware-wallet udev rule), not dialout."""
    import grp as _grp
    import os as _os
    import pwd as _pwd
    from types import SimpleNamespace

    from dusty.radiosetup import doctor as D

    dev = tmp_path / "ttyUSB0"
    dev.write_text("")
    real_stat = _os.stat
    monkeypatch.setattr(D.os, "stat", lambda p, *a, **k: SimpleNamespace(st_gid=46) if str(p) == str(dev) else real_stat(p, *a, **k))
    monkeypatch.setattr(D.os, "getuid", lambda: 1234)
    monkeypatch.setattr(D.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="me"))
    monkeypatch.setattr(D.grp, "getgrgid", lambda gid: SimpleNamespace(gr_name="plugdev"))
    monkeypatch.setattr(D.grp, "getgrnam", lambda name: SimpleNamespace(gr_mem=["someone"]))
    assert "sudo usermod -aG plugdev me" in D.permission_fix(str(dev))
    monkeypatch.setattr(D.grp, "getgrnam", lambda name: SimpleNamespace(gr_mem=["me"]))
    assert "log in again, or run dusty under `sg plugdev" in D.permission_fix(str(dev))
    del _grp, _os, _pwd
