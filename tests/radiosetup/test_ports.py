# owner: T5
from __future__ import annotations

import os

import pytest
from dusty.catalog import load_catalog
from dusty.radiosetup import ports as P

V4_NAME = "usb-EXAMPLE_Espressif_USB_JTAG_serial_debug_unit_0001-if00"
T114_NAME = "usb-EXAMPLE_Heltec_HT-n5262_0002-if00"
ODD_NAME = "usb-EXAMPLE_Some_Other_Gadget_0004-if00"


def test_list_ports_reads_links_and_sysfs(world):
    world.add(V4_NAME, "ttyACM0", "303a:1001")
    world.add(T114_NAME, "ttyACM1")
    ports = P.list_ports(world.by_id, world.sys)
    assert [p.name for p in ports] == sorted([V4_NAME, T114_NAME])
    v4 = next(p for p in ports if p.name == V4_NAME)
    assert v4.device == str(world.dev / "ttyACM0")
    assert v4.vid_pid == "303a:1001"
    assert next(p for p in ports if p.name == T114_NAME).vid_pid is None


def test_list_ports_without_by_id_dir_is_empty(tmp_path):
    assert P.list_ports(tmp_path / "nope") == []


def test_describe_plain_device_finds_its_by_id_name(world):
    world.add(V4_NAME, "ttyACM0", "303a:1001")
    sp = P.describe(str(world.dev / "ttyACM0"), world.by_id, world.sys)
    assert sp.name == V4_NAME and sp.vid_pid == "303a:1001"


def test_protected_from_env_and_radio_toml(world, isolated_dirs, monkeypatch):
    a = world.add(V4_NAME, "ttyACM0")
    b = world.add(T114_NAME, "ttyACM1")
    monkeypatch.setenv(P.PROTECTED_ENV, f"{a}:/dev/serial/by-id/usb-EXAMPLE-if00")
    isolated_dirs.mkdir(parents=True, exist_ok=True)
    (isolated_dirs / "radio.toml").write_text(f'protected_ports = ["{b}"]\n')
    got = P.protected_ports()
    assert a in got and b in got and "/dev/serial/by-id/usb-EXAMPLE-if00" in got


def test_radio_toml_rejects_unknown_keys(isolated_dirs):
    isolated_dirs.mkdir(parents=True, exist_ok=True)
    (isolated_dirs / "radio.toml").write_text('protected = ["x"]\n')
    with pytest.raises(P.PortConfigError):
        P.protected_ports(env={})


def test_protected_matches_by_resolved_device(world):
    link = world.add(V4_NAME, "ttyACM0")
    tty = str(world.dev / "ttyACM0")
    assert P.is_protected(tty, [link])          # protected by-id, user passes the tty
    assert P.is_protected(link, [tty])          # and the other way round
    assert not P.is_protected(link, [str(world.dev / "ttyACM9")])


def test_port_use_from_proc(world):
    link = world.add(V4_NAME, "ttyACM0")
    world.hold(str(world.dev / "ttyACM0"), pid=777, comm="station")
    use = P.port_use(str(world.dev / "ttyACM0"), world.proc, fuser=None, extra_paths=[link])
    assert use.in_use and use.pids == (777,) and use.commands == ("station",) and use.via == "proc"


def test_port_use_by_id_link_held(world):
    link = world.add(V4_NAME, "ttyACM0")
    world.hold(link, pid=55)       # a process that opened the by-id path
    assert P.port_use(str(world.dev / "ttyACM0"), world.proc, fuser=None).in_use


def test_port_use_from_fake_fuser(world, fake_fuser):
    world.add(V4_NAME, "ttyACM0")
    use = P.port_use(str(world.dev / "ttyACM0"), world.proc, fuser=fake_fuser([1234]))
    assert use.in_use and use.pids == (1234,) and use.via == "fuser"
    assert not P.port_use(str(world.dev / "ttyACM0"), world.proc, fuser=fake_fuser([])).in_use


def test_check_port_refuses_what_fuser_reports(world, fake_fuser):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    chk = P.check_port(link, env=world.env(fuser=fake_fuser([808])))
    assert not chk.ok and "in use by 808" in chk.errors[0]


def test_port_use_free(world):
    world.add(V4_NAME, "ttyACM0")
    assert not P.port_use(str(world.dev / "ttyACM0"), world.proc, fuser=None).in_use


# --- check_port: the order of refusals --------------------------------------------------

def _v4():
    return load_catalog().board("heltec-v4")


def test_check_missing_port(world):
    chk = P.check_port(str(world.by_id / "usb-EXAMPLE-if00"), board=_v4(), env=world.env())
    assert not chk.ok and "does not exist" in chk.errors[0]


def test_check_protected_refused_even_with_force(world):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    chk = P.check_port(link, board=_v4(), force=True, env=world.env(protected=[link]))
    assert not chk.ok and chk.protected and "protected" in chk.errors[0]
    # the plain tty of a protected by-id link is refused too
    chk = P.check_port(str(world.dev / "ttyACM0"), env=world.env(protected=[link]))
    assert not chk.ok and chk.protected


def test_check_in_use_refused_even_with_force(world):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    world.hold(str(world.dev / "ttyACM0"), pid=31, comm="python")
    chk = P.check_port(link, board=_v4(), force=True, env=world.env())
    assert not chk.ok and "in use by 31 (python)" in chk.errors[0]


def test_check_mismatched_board_refused_unless_force(world):
    link = world.add(ODD_NAME, "ttyACM0", "1234:5678")
    chk = P.check_port(link, board=_v4(), env=world.env())
    assert not chk.ok and "does not look like" in chk.errors[0] and "--force" in chk.errors[0]
    chk = P.check_port(link, board=_v4(), force=True, env=world.env())
    assert chk.ok and "--force given" in chk.warnings[0]


def test_check_match_by_name_or_vid_pid(world):
    by_name = world.add(V4_NAME, "ttyACM0")
    by_id = world.add(ODD_NAME, "ttyACM1", "303a:1001")
    assert P.check_port(by_name, board=_v4(), env=world.env()).ok
    assert P.check_port(by_id, board=_v4(), env=world.env()).ok


def test_check_without_board_skips_hints(world):
    link = world.add(ODD_NAME, "ttyACM0")
    assert P.check_port(link, env=world.env()).ok


def test_check_never_opens_the_device(world, no_device_open):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    free = world.add(T114_NAME, "ttyACM1")
    world.hold(str(world.dev / "ttyACM0"))
    board = _v4()
    no_device_open()
    assert not P.check_port(link, board=board, env=world.env()).ok
    assert P.check_port(free, env=world.env()).ok
    P.list_ports(world.by_id, world.sys)
    assert os.path.exists(link)


def test_guard_catches_an_open(world, no_device_open):
    link = world.add(V4_NAME, "ttyACM0")
    no_device_open()
    with pytest.raises(AssertionError, match="opened a serial device"):
        open(link, "rb")
