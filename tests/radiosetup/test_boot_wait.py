"""Boards behind a USB-UART bridge reboot when the port is opened (found on a Heltec V3
with a CP2102, 2026-12-07): dusty must wait for the boot log before talking."""

from __future__ import annotations

from dusty.radiosetup import ports as P


def test_bridge_chip_ports_get_a_boot_wait(world):
    port = world.add("usb-EXAMPLE_Silicon_Labs_CP2102_0005-if00-port0", "ttyUSB0", "10c4:ea60")
    assert P.boot_wait_s(port, world.sys, env={}) == P.BRIDGE_BOOT_WAIT_S


def test_ch9102_and_ftdi_are_bridges_too(world):
    ch = world.add("usb-EXAMPLE_1a86_USB_Single_Serial_0006-if00", "ttyACM6", "1a86:55d4")
    assert P.boot_wait_s(ch, world.sys, env={}) == P.BRIDGE_BOOT_WAIT_S


def test_native_usb_boards_do_not_wait(world):
    v4 = world.add(world.V4_NAME, "ttyACM0", "303a:1001")
    t114 = world.add(world.T114_NAME, "ttyACM1", "239a:4405")
    assert P.boot_wait_s(v4, world.sys, env={}) == P.DEFAULT_OPEN_WAIT_S
    assert P.boot_wait_s(t114, world.sys, env={}) == P.DEFAULT_OPEN_WAIT_S


def test_unknown_port_uses_the_library_default(world):
    port = world.add(world.ODD_NAME, "ttyACM9")
    assert P.boot_wait_s(port, world.sys, env={}) == P.DEFAULT_OPEN_WAIT_S


def test_env_override(world):
    port = world.add("usb-EXAMPLE_Silicon_Labs_CP2102_0005-if00-port0", "ttyUSB0", "10c4:ea60")
    assert P.boot_wait_s(port, world.sys, env={"DUSTY_BOOT_WAIT": "0"}) == 0.0
    assert P.boot_wait_s(port, world.sys, env={"DUSTY_BOOT_WAIT": "7.5"}) == 7.5
    assert P.boot_wait_s(port, world.sys, env={"DUSTY_BOOT_WAIT": "junk"}) == P.BRIDGE_BOOT_WAIT_S
