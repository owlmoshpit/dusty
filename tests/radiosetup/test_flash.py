# owner: T5
"""Flash command construction for every board and role, firmware verification, and the
`dusty radio flash` refusals. No command is ever really run."""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from dusty import cli
from dusty.catalog import CatalogError, KINDS_BY_METHOD, load_catalog, load_lock
from dusty.radiosetup import firmware, flash

CAT = load_catalog()
LOCK = load_lock()
ALL = [(b.id, r) for b in CAT.boards for r in b.roles]
PORT = "/dev/serial/by-id/usb-EXAMPLE-if00"
V4_NAME = "usb-EXAMPLE_Espressif_USB_JTAG_serial_debug_unit_0001-if00"
T114_NAME = "usb-EXAMPLE_Heltec_HT-n5262_0002-if00"
ODD_NAME = "usb-EXAMPLE_Some_Other_Gadget_0004-if00"


@pytest.mark.parametrize("board_id,role", ALL)
def test_plan_for_every_board_and_role(board_id, role):
    b = CAT.board(board_id)
    plan = flash.build_plan(b, role, lock=LOCK, tools=CAT.tools, port=PORT)
    assert plan.version == LOCK.default
    kinds = {f.kind for f in plan.files}
    assert kinds == set(KINDS_BY_METHOD[b.roles[role]])
    argv = [list(s.argv) for s in plan.steps]
    if b.roles[role] == "esptool":
        erase, write = argv
        assert erase == ["uvx", f"esptool@{CAT.tools['esptool']}", "--chip", b.esptool.chip,
                         "--port", PORT, "erase-flash"]
        merged = str(firmware.cached_path(LOCK.find(b.id, role, "merged-bin")))
        assert write == ["uvx", f"esptool@{CAT.tools['esptool']}", "--chip", b.esptool.chip,
                         "--port", PORT, "--after", b.esptool.after, "write-flash", "0x0", merged]
        assert merged.endswith("-merged.bin")
    else:
        (dfu,) = argv
        z = str(firmware.cached_path(LOCK.find(b.id, role, "dfu-zip")))
        assert dfu == ["uvx", f"adafruit-nrfutil@{CAT.tools['adafruit_nrfutil']}", "--verbose",
                       "dfu", "serial", "--package", z, "-p", PORT, "-b", "115200",
                       "--singlebank", "--touch", "1200"]
        uf2 = flash.build_plan(b, role, lock=LOCK, tools=CAT.tools, uf2=True)
        assert uf2.method == "uf2" and not uf2.steps and uf2.files[0].kind == "uf2"
        assert any(".uf2" in s for s in uf2.uf2_steps)


def test_native_usb_boards_use_watchdog_reset_and_bridges_hard_reset():
    assert CAT.board("heltec-v4").esptool.after == "watchdog-reset"
    assert CAT.board("t-deck").esptool.after == "watchdog-reset"
    assert CAT.board("heltec-v3").esptool.after == "hard-reset"
    assert CAT.board("t-beam").esptool.chip == "esp32"


def test_no_erase_keeps_settings():
    plan = flash.build_plan(CAT.board("heltec-v4"), "companion-usb", lock=LOCK, tools=CAT.tools,
                            port=PORT, erase=False)
    assert [s.argv[-3] for s in plan.steps] == ["write-flash"]
    assert any("keeps the node's settings" in n for n in plan.notes)


def test_nrfutil_gets_the_resolved_device(world):
    link = world.add(T114_NAME, "ttyACM3")
    plan = flash.build_plan(CAT.board("heltec-t114"), "companion-usb", lock=LOCK,
                            tools=CAT.tools, port=link)
    argv = list(plan.steps[0].argv)
    assert argv[argv.index("-p") + 1] == str(world.dev / "ttyACM3")
    assert any("not the by-id link" in n for n in plan.notes)


def test_fallback_version_plan():
    plan = flash.build_plan(CAT.board("heltec-t114"), "companion-usb", lock=LOCK,
                            tools=CAT.tools, port=PORT, version="fallback")
    assert plan.version == LOCK.fallback
    assert all(f.version == LOCK.fallback for f in plan.files)
    with pytest.raises(CatalogError):
        flash.build_plan(CAT.board("rak4631"), "repeater", lock=LOCK, tools=CAT.tools,
                         version="fallback")
    with pytest.raises(CatalogError):
        flash.build_plan(CAT.board("rak4631"), "repeater", lock=LOCK, tools=CAT.tools,
                         version="0.0.1")


def test_uf2_refused_for_esp32():
    with pytest.raises(CatalogError):
        flash.build_plan(CAT.board("heltec-v4"), "repeater", lock=LOCK, tools=CAT.tools, uf2=True)


def test_unknown_role_and_placeholder_port():
    with pytest.raises(CatalogError):
        flash.build_plan(CAT.board("t-beam"), "companion-usb", lock=LOCK, tools=CAT.tools)
    plan = flash.build_plan(CAT.board("heltec-v4"), "repeater", lock=LOCK, tools=CAT.tools)
    assert not plan.runnable and flash.PLACEHOLDER_PORT in plan.steps[0].argv


def test_run_plan_stops_at_first_failure():
    plan = flash.build_plan(CAT.board("heltec-v4"), "repeater", lock=LOCK, tools=CAT.tools,
                            port=PORT)
    calls = []

    def runner(argv, env=None):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 2)

    assert flash.run_plan(plan, runner=runner, out=lambda s: None) == 2
    assert len(calls) == 1 and calls[0][-1] == "erase-flash"


def test_copy_uf2_needs_a_uf2_drive(tmp_path):
    src = tmp_path / "fw.uf2"
    src.write_bytes(b"UF2\n")
    drive = tmp_path / "drive"
    drive.mkdir()
    with pytest.raises(ValueError):
        flash.copy_uf2(src, drive)
    (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader\n")
    assert flash.copy_uf2(src, drive).read_bytes() == b"UF2\n"


# --- firmware download and verification ---------------------------------------------------

def _fake_file(data: bytes, **kw):
    f = LOCK.find("heltec-v4", "companion-usb", "merged-bin")
    return replace(f, size=len(data), sha256=hashlib.sha256(data).hexdigest(), **kw)


def test_ensure_downloads_and_verifies():
    data = b"\xe9firmware"
    f = _fake_file(data)
    got = firmware.ensure(f, fetch=lambda url, dest: Path(dest).write_bytes(data), log=lambda s: None)
    assert got.read_bytes() == data and firmware.is_cached(f)
    # second time: no fetch
    assert firmware.ensure(f, fetch=lambda u, d: pytest.fail("fetched again"), log=lambda s: None) == got


def test_sha_mismatch_is_refused_and_deleted():
    f = _fake_file(b"the real thing")
    with pytest.raises(firmware.FirmwareError, match="does not match the lock"):
        firmware.ensure(f, fetch=lambda u, d: Path(d).write_bytes(b"tampered thing"), log=lambda s: None)
    assert not firmware.cached_path(f).exists()
    assert not list(firmware.firmware_dir().glob("*.part"))


def test_corrupt_cache_is_replaced():
    data = b"good image"
    f = _fake_file(data)
    p = firmware.cached_path(f)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"bad image!")
    firmware.ensure(f, fetch=lambda u, d: Path(d).write_bytes(data), log=lambda s: None)
    assert p.read_bytes() == data


def test_download_error_is_a_firmware_error():
    def boom(url, dest):
        raise OSError("network down")
    with pytest.raises(firmware.FirmwareError, match="network down"):
        firmware.ensure(_fake_file(b"x"), fetch=boom, log=lambda s: None)


# --- the CLI: refusals happen before any download ----------------------------------------

@pytest.fixture
def no_download(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("downloaded firmware")
    monkeypatch.setattr(firmware, "urllib_fetch", boom)
    monkeypatch.setattr(firmware, "ensure", boom)


@pytest.fixture
def no_run(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("ran a flash command")
    monkeypatch.setattr(subprocess, "run", boom)


def test_cli_dry_run_missing_port(world, no_download, no_run, capsys):
    rc = cli.main(["radio", "flash", "--board", "heltec-v4", "--role", "companion-usb",
                   "--port", str(world.by_id / "usb-EXAMPLE-if00"), "--dry-run"])
    out = capsys.readouterr()
    assert rc == 1 and "does not exist" in out.err and "write-flash" in out.out


def test_cli_refuses_protected(world, no_download, no_run, monkeypatch, capsys):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    monkeypatch.setenv("DUSTY_PROTECTED_PORTS", link)
    rc = cli.main(["radio", "flash", "--board", "heltec-v4", "--role", "repeater", "--port", link,
                   "--yes", "--force"])
    assert rc == 1 and "protected" in capsys.readouterr().err


def test_cli_refuses_in_use(world, no_download, no_run, capsys):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    world.hold(link, pid=99, comm="meshcore-cli")
    rc = cli.main(["radio", "flash", "--board", "heltec-v4", "--role", "repeater", "--port", link,
                   "--yes", "--force"])
    assert rc == 1 and "in use by 99 (meshcore-cli)" in capsys.readouterr().err


def test_cli_refuses_mismatch_without_force(world, no_download, no_run, capsys):
    link = world.add(ODD_NAME, "ttyACM0", "1234:5678")
    rc = cli.main(["radio", "flash", "--board", "heltec-t114", "--role", "repeater", "--port", link,
                   "--yes"])
    assert rc == 1 and "does not look like" in capsys.readouterr().err


def test_cli_force_dry_run_ok(world, no_download, no_run, capsys):
    link = world.add(ODD_NAME, "ttyACM0", "1234:5678")
    rc = cli.main(["radio", "flash", "--board", "heltec-t114", "--role", "repeater", "--port", link,
                   "--dry-run", "--force"])
    out = capsys.readouterr()
    assert rc == 0 and "--force given" in out.err and "adafruit-nrfutil" in out.out


def test_cli_without_yes_downloads_but_runs_nothing(world, no_run, monkeypatch, capsys):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    got = []
    monkeypatch.setattr(firmware, "ensure", lambda f, **k: got.append(f) or firmware.cached_path(f))
    rc = cli.main(["radio", "flash", "--board", "heltec-v4", "--role", "repeater", "--port", link])
    assert rc == 0 and len(got) == 1 and "add --yes" in capsys.readouterr().out


def test_cli_yes_runs_the_commands(world, monkeypatch, capsys):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    monkeypatch.setattr(firmware, "ensure", lambda f, **k: firmware.cached_path(f))
    from dusty.radiosetup import doctor
    monkeypatch.setattr(doctor, "service_active", lambda name, **k: False)
    ran = []
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, env=None, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0))
    rc = cli.main(["radio", "flash", "--board", "heltec-v4", "--role", "repeater", "--port", link,
                   "--yes"])
    assert rc == 0
    assert [a[a.index("--port") + 1] for a in ran] == [link, link]
    assert ran[0][-1] == "erase-flash" and "write-flash" in ran[1]


def test_cli_unknown_board_and_role(capsys):
    assert cli.main(["radio", "flash", "--board", "heltec-v9", "--role", "repeater", "--dry-run"]) == 2
    assert "did you mean" in capsys.readouterr().err
    assert cli.main(["radio", "flash", "--board", "t-beam", "--role", "companion-usb", "--dry-run"]) == 2


def test_cli_dry_run_without_port_shows_placeholder(no_download, capsys):
    assert cli.main(["radio", "flash", "--board", "rak4631", "--role", "repeater", "--dry-run"]) == 0
    assert "placeholder" in capsys.readouterr().out
