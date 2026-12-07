# owner: T5
"""Repeater text console against a fake that behaves like MeshCore 1.19.0's
simple_repeater serial loop (echo, newline, ``  -> reply``)."""

from __future__ import annotations

import pytest
from dusty import cli
from dusty.radiosetup import configure as CFG
from dusty.radiosetup import console as K
from dusty.radiosetup.presets import PRESETS

US = PRESETS["us"]
NOW = 1_765_100_000
RAK_NAME = "usb-EXAMPLE_RAKwireless_WisCore_RAK4631_Board_0003-if00"


class FakeRepeater:
    """Line discipline of examples/simple_repeater/main.cpp plus a few CommonCLI replies."""

    def __init__(self, clock_now=NOW - 10**8):
        self.out = b""
        self.line = b""
        self.lines: list[str] = []
        self.t = 0.0
        self.closed = False
        self.rebooted = False
        self.name = "repeater"
        self.radio = "869.618,62.500,8,5"
        self.tx = 22
        self.clock = clock_now
        self.password = "password"

    def write(self, data: bytes) -> None:
        for b in data:
            c = bytes([b])
            if c == b"\n":
                continue
            self.line += c
            self.out += c                     # echo
            if c == b"\r":
                cmd = self.line[:-1].decode()
                self.line = b""
                self.out += b"\n"
                self.lines.append(cmd)
                reply = self.handle(cmd)
                if reply:
                    self.out += b"  -> " + reply.encode() + b"\r\n"

    def handle(self, cmd: str) -> str:
        if cmd == "":
            return ""
        if cmd == "ver":
            return "v1.19.0 (Build: 03-Dec-2026)"
        if cmd == "board":
            return "RAK 4631"
        if cmd == "get role":
            return "> repeater"
        if cmd == "get name":
            return f"> {self.name}"
        if cmd.startswith("set name "):
            n = cmd[9:]
            if any(ch in n for ch in "[]\\:,?*"):
                return "Error, bad chars"
            self.name = n
            return "OK"
        if cmd == "get radio":
            return f"> {self.radio}"
        if cmd.startswith("set radio "):
            f, b, s, c = cmd[10:].split(",")
            self.radio = f"{float(f):g},{float(b):.3f},{s},{c}"
            return "OK - reboot to apply"
        if cmd == "get tx":
            return f"> {self.tx}"
        if cmd.startswith("set tx "):
            self.tx = int(cmd[7:])
            return "OK"
        if cmd.startswith("time "):
            secs = int(cmd[5:])
            if secs > self.clock:
                self.clock = secs
                return "OK - clock set: 10:00 - 7/12/2026 UTC"
            return "(ERR: clock cannot go backwards)"
        if cmd == "clock":
            return "10:00 - 7/12/2026 UTC"
        if cmd.startswith("password "):
            self.password = cmd[9:]
            return f"password now: {self.password}"
        if cmd == "reboot":
            self.rebooted = True
            return ""
        return "Unknown command"

    def read(self, timeout: float) -> bytes:
        self.t += timeout
        data, self.out = self.out, b""
        return data

    def close(self) -> None:
        self.closed = True


def console(fake: FakeRepeater) -> K.Console:
    return K.Console(fake, clock=lambda: fake.t)


def test_configure_sends_documented_commands_in_order():
    fake = FakeRepeater()
    res = K.configure(console(fake), name="Repeater1", preset=US, tx_power=20, clock=lambda: NOW)
    sent = [c for c in fake.lines if c]
    assert sent == ["ver", "set name Repeater1", "set radio 910.525,62.5,7,5", "set tx 20",
                    f"time {NOW}", "get name", "get radio", "reboot"]
    assert fake.rebooted and fake.name == "Repeater1" and fake.tx == 20
    assert res.firmware.startswith("v1.19.0")
    assert any("admin password is unchanged" in w for w in res.warnings)
    assert not any("reports" in w for w in res.warnings)


def test_configure_with_admin_password_and_no_reboot():
    fake = FakeRepeater()
    res = K.configure(console(fake), name="R", preset=US, admin_password="s3cret-pw",
                      clock=lambda: NOW, reboot=False)
    assert fake.password == "s3cret-pw" and not fake.rebooted
    assert "admin password changed" in res.done
    assert not any("s3cret-pw" in x for x in res.done + res.warnings)


def test_clock_going_backwards_is_a_warning():
    fake = FakeRepeater(clock_now=NOW + 50)
    res = K.configure(console(fake), name="R", preset=US, clock=lambda: NOW)
    assert any("clock not set" in w for w in res.warnings)


def test_refused_command_raises():
    fake = FakeRepeater()
    fake.handle_orig = fake.handle
    fake.handle = lambda cmd: "Error, invalid radio params" if cmd.startswith("set radio") \
        else fake.handle_orig(cmd)
    with pytest.raises(K.ConsoleError, match="set radio refused"):
        K.configure(console(fake), name="R", preset=US, clock=lambda: NOW)


def test_bad_name_is_refused_before_sending():
    fake = FakeRepeater()
    with pytest.raises(ValueError):
        K.configure(console(fake), name="a,b", preset=US)
    assert fake.lines == []


def test_read_info():
    info = K.read_info(console(FakeRepeater()))
    assert info == {"kind": "console", "firmware": "v1.19.0 (Build: 03-Dec-2026)", "board": "RAK 4631",
                    "role": "repeater", "name": "repeater",
                    "radio": {"freq": 869.618, "bw": 62.5, "sf": 8, "cr": 5}, "tx_power": 22,
                    "clock": "10:00 - 7/12/2026 UTC"}


def test_command_rejects_multiple_lines():
    with pytest.raises(ValueError):
        console(FakeRepeater()).command("ver\rreboot")


def test_auto_detects_repeater_and_ignores_channel_secret():
    fake = FakeRepeater()
    notes = []
    res = CFG.configure_radio("/dev/fake", name="Repeater1", preset=US, channel_secret=bytes(16),
                              open_console=lambda p: console(fake), clock=lambda: NOW, out=notes.append,
                              connect=lambda p: pytest.fail("used meshcore"))
    assert res["kind"] == "repeater" and fake.closed and fake.rebooted
    assert any("no channels" in n for n in notes)


def test_repeater_kind_requires_a_console():
    class Silent(FakeRepeater):
        def handle(self, cmd):
            return ""
    with pytest.raises(K.ConsoleError):
        CFG.configure_radio("/dev/fake", name="R", preset=US, kind="repeater",
                            open_console=lambda p: console(Silent()))


def test_cli_config_and_info_repeater(world, monkeypatch, capsys):
    link = world.add(RAK_NAME, "ttyACM2", "239a:8029")
    fake = FakeRepeater()
    monkeypatch.setattr(CFG, "default_open_console", lambda p: console(fake))
    assert cli.main(["radio", "config", "--port", link, "--name", "Repeater1"]) == 0
    out = capsys.readouterr()
    assert "repeater" in out.out and "rebooted" in out.out and "admin password" in out.err
    assert cli.main(["radio", "info", "--port", link]) == 0
    assert "Repeater1" in capsys.readouterr().out
