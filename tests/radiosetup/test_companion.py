# owner: T5
"""Companion configuration against a mocked ``meshcore.MeshCore`` (no serial port)."""

from __future__ import annotations

import asyncio
from hashlib import sha256

import meshcore
import pytest
from dusty import cli
from dusty.radiosetup import companion as C
from dusty.radiosetup import configure as CFG
from dusty.radiosetup import console as K
from dusty.radiosetup.presets import PRESETS, get_preset
from meshcore.events import Event, EventType

US = PRESETS["us"]
NOW = 1_765_100_000
V4_NAME = "usb-EXAMPLE_Espressif_USB_JTAG_serial_debug_unit_0001-if00"


class FakeCommands:
    def __init__(self, mc: "FakeMeshCore"):
        self.mc = mc

    def _ok(self, name, *args):
        self.mc.calls.append((name, *args))
        if name in self.mc.fail:
            return Event(EventType.ERROR, {"reason": "illegal_arg"})
        return Event(EventType.OK, {})

    async def set_name(self, name):
        ev = self._ok("set_name", name)
        if ev.type == EventType.OK:
            self.mc.state["name"] = name
        return ev

    async def set_radio(self, freq, bw, sf, cr, repeat=None):
        ev = self._ok("set_radio", freq, bw, sf, cr)
        if ev.type == EventType.OK:
            self.mc.state.update(radio_freq=freq, radio_bw=bw, radio_sf=sf, radio_cr=cr)
        return ev

    async def set_tx_power(self, val):
        ev = self._ok("set_tx_power", val)
        self.mc.state["tx_power"] = val
        return ev

    async def set_time(self, val):
        self.mc.calls.append(("set_time", val))
        if val < self.mc.radio_clock:
            return Event(EventType.ERROR, {"reason": "illegal_arg"})
        return Event(EventType.OK, {})

    async def send_device_query(self):
        return Event(EventType.DEVICE_INFO, {"fw ver": 10, "max_channels": self.mc.max_channels,
                                             "ver": "v1.19.0", "fw_build": "03 Dec 2026",
                                             "model": "Fake Board"})

    async def get_channel(self, idx):
        if idx >= self.mc.max_channels:
            return Event(EventType.ERROR, {"reason": "not_found"})
        name, secret = self.mc.channels.get(idx, ("", bytes(16)))
        return Event(EventType.CHANNEL_INFO, {"channel_idx": idx, "channel_name": name,
                                              "channel_secret": secret})

    async def set_channel(self, idx, name, secret=None):
        self.mc.calls.append(("set_channel", idx, name, secret))
        if name.startswith("#") or secret is None:     # what the real library does
            secret = sha256(name.encode()).digest()[:16]
        assert len(secret) == 16
        self.mc.channels[idx] = (name, secret)
        return Event(EventType.OK, {})

    async def send_appstart(self):
        return Event(EventType.SELF_INFO, dict(self.mc.state))

    async def get_stats_packets(self):
        return Event(EventType.STATS_PACKETS, {"recv": 5, "sent": self.mc.sent, "flood_tx": 1,
                                               "direct_tx": 0})


class FakeMeshCore:
    instances: list["FakeMeshCore"] = []
    answer = True

    def __init__(self, port):
        self.port = port
        self.calls: list[tuple] = []
        self.fail: set[str] = set()
        self.max_channels = 8
        self.channels = {0: ("Public", bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72"))}
        self.radio_clock = NOW - 100
        self.sent = 3
        self.state = {"name": "MeshCore-xyz", "radio_freq": 869.618, "radio_bw": 62.5,
                      "radio_sf": 8, "radio_cr": 5, "tx_power": 20, "max_tx_power": 22,
                      "public_key": "ab" * 32}
        self.commands = FakeCommands(self)
        self.closed = False

    @property
    def self_info(self):
        return dict(self.state)

    @classmethod
    async def create_serial(cls, port, baudrate=115200, **kw):
        if not cls.answer:
            return None
        inst = cls(port)
        cls.instances.append(inst)
        return inst

    async def disconnect(self):
        self.closed = True


@pytest.fixture
def fake_mc(monkeypatch):
    FakeMeshCore.instances = []
    FakeMeshCore.answer = True
    monkeypatch.setattr(meshcore, "MeshCore", FakeMeshCore)
    return FakeMeshCore


def run(coro):
    return asyncio.run(coro)


def test_configure_new_channel(fake_mc):
    mc = FakeMeshCore("p")
    res = run(C.configure(mc, name="BaseStation", preset=US, tx_power=20, clock=lambda: NOW))
    names = [c[0] for c in mc.calls]
    assert names == ["set_name", "set_radio", "set_tx_power", "set_time", "set_channel"]
    assert ("set_radio", 910.525, 62.5, 7, 5) in mc.calls
    assert ("set_time", NOW) in mc.calls
    _, idx, chname, secret = mc.calls[-1]
    assert idx == 1 and chname == "dusty" and len(secret) == 16
    assert res.new_secret == secret and res.channel_idx == 1 and not res.warnings
    assert res.secret == secret
    assert mc.channels[0][0] == "Public"          # slot 0 untouched


def test_configure_keeps_existing_channel_secret(fake_mc):
    mc = FakeMeshCore("p")
    old = bytes(range(16))
    mc.channels[3] = ("dusty", old)
    res = run(C.configure(mc, name="B", preset=US, clock=lambda: NOW))
    assert not any(c[0] == "set_channel" for c in mc.calls)
    assert res.new_secret is None and res.channel_idx == 3 and mc.channels[3][1] == old
    assert res.secret == old                      # the wizard shares this with other companions


def test_configure_joins_with_given_secret(fake_mc):
    mc = FakeMeshCore("p")
    mc.channels[2] = ("dusty", bytes(16 * [1]))
    given = C.parse_channel_secret("00112233445566778899aabbccddeeff")
    res = run(C.configure(mc, name="B", preset=US, channel_secret=given, clock=lambda: NOW))
    assert mc.channels[2] == ("dusty", given) and res.new_secret is None
    mc2 = FakeMeshCore("p")
    res = run(C.configure(mc2, name="B", preset=US, channel_secret=given, clock=lambda: NOW))
    assert mc2.channels[1] == ("dusty", given) and res.new_secret is None


def test_hashtag_channel_is_not_our_private_channel(fake_mc):
    mc = FakeMeshCore("p")
    mc.channels[1] = ("#dusty", bytes(16))
    run(C.configure(mc, name="B", preset=US, clock=lambda: NOW))
    assert mc.channels[2][0] == "dusty"


def test_channel_errors(fake_mc):
    mc = FakeMeshCore("p")
    mc.channels = {0: ("dusty", bytes(16))}
    with pytest.raises(C.RadioError, match="slot 0"):
        run(C.configure(mc, name="B", preset=US, clock=lambda: NOW))
    full = FakeMeshCore("p")
    full.max_channels = 2
    full.channels[1] = ("Other", bytes(16))
    with pytest.raises(C.RadioError, match="no free channel slot"):
        run(C.configure(full, name="B", preset=US, clock=lambda: NOW))


def test_clock_behind_is_a_warning(fake_mc):
    mc = FakeMeshCore("p")
    mc.radio_clock = NOW + 1000
    res = run(C.configure(mc, name="B", preset=US, channel=None, clock=lambda: NOW))
    assert any("clock" in w for w in res.warnings)


def test_refusals_raise(fake_mc):
    mc = FakeMeshCore("p")
    mc.fail = {"set_radio"}
    with pytest.raises(C.RadioError, match="set_radio"):
        run(C.configure(mc, name="B", preset=US, clock=lambda: NOW))
    with pytest.raises(C.RadioError, match="maximum of 22"):
        run(C.configure(FakeMeshCore("p"), name="B", preset=US, tx_power=30, clock=lambda: NOW))


@pytest.mark.parametrize("bad", ["", "a:b", "[x]", "x,y", "q?", "s*", "back\\slash", "x" * 32,
                                 "tab\there"])
def test_bad_names(bad):
    with pytest.raises(ValueError):
        C.validate_name(bad)


def test_good_names():
    for good in ("BaseStation", "Repeater1", "Base Station", "Älpha-2_x"):
        C.validate_name(good)


@pytest.mark.parametrize("bad", ["#dusty", "Public", "public", "", "x" * 32])
def test_bad_channel_names(bad):
    with pytest.raises(ValueError):
        C.validate_channel_name(bad)


def test_secret_format_and_share_url():
    s = C.new_channel_secret()
    assert len(s) == C.CHANNEL_SECRET_BYTES == 16
    assert C.parse_channel_secret(s.hex().upper()) == s
    assert C.parse_channel_secret(" " + s.hex()[:8] + ":" + s.hex()[8:]) == s
    for bad in ("abcd", "zz" * 16, s.hex() + "00"):
        with pytest.raises(ValueError):
            C.parse_channel_secret(bad)
    url = C.share_url("dusty net", s)
    assert url == f"meshcore://channel/add?name=dusty+net&secret={s.hex()}"


def test_read_info(fake_mc):
    mc = FakeMeshCore("p")
    mc.channels[1] = ("dusty", bytes(16))
    info = run(C.read_info(mc))
    assert info["kind"] == "companion" and info["firmware"] == "v1.19.0"
    assert info["channels"] == [{"idx": 0, "name": "Public"}, {"idx": 1, "name": "dusty"}]
    assert info["packets"]["sent"] == 3 and "secret" not in str(info["channels"])


def test_presets():
    assert get_preset("US") == US and US.console_args() == "910.525,62.5,7,5"
    assert get_preset("869.618,62.5,8,5").sf == 8
    for bad in ("eu-moon", "100,62.5,7,5", "910,62.5,13,5"):
        with pytest.raises(ValueError):
            get_preset(bad)


# --- through configure_radio and the CLI ---------------------------------------------------

class SilentLink:
    """A companion: never answers the text console."""
    def __init__(self):
        self.written = b""
        self.t = 0.0
        self.closed = False

    def write(self, data):
        self.written += data

    def read(self, timeout):
        self.t += timeout
        return b""

    def close(self):
        self.closed = True


def silent_console(links):
    def open_console(port):
        link = SilentLink()
        links.append(link)
        return K.Console(link, clock=lambda: link.t)
    return open_console


def test_auto_detect_falls_back_to_companion(fake_mc):
    links = []
    res = CFG.configure_radio("/dev/fake", name="BaseStation", preset=US,
                              open_console=silent_console(links), clock=lambda: NOW)
    assert res["kind"] == "companion" and res["new_secret"]
    assert links[0].closed and b"<" not in links[0].written      # the probe sends no frame start
    assert fake_mc.instances[0].closed


def test_companion_kind_skips_the_probe(fake_mc):
    res = CFG.configure_radio("/dev/fake", name="B", preset=US, kind="companion",
                              open_console=lambda p: pytest.fail("probed"), clock=lambda: NOW)
    assert res["kind"] == "companion"


def test_no_answer_is_an_error(fake_mc):
    fake_mc.answer = False
    with pytest.raises(C.RadioError, match="no answer"):
        CFG.configure_radio("/dev/fake", name="B", preset=US, kind="companion")


def test_cli_config_companion(world, fake_mc, monkeypatch, capsys):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    links = []
    monkeypatch.setattr(CFG, "default_open_console", silent_console(links))
    rc = cli.main(["radio", "config", "--port", link, "--name", "BaseStation", "--tx-power", "20"])
    out = capsys.readouterr().out
    assert rc == 0, out
    secret = fake_mc.instances[0].channels[1][1]
    assert out.count(secret.hex()) == 2          # hex line and share link, printed once each
    assert "meshcore://channel/add?name=dusty&secret=" in out


def test_cli_config_refuses_protected_and_busy(world, fake_mc, monkeypatch, capsys):
    link = world.add(V4_NAME, "ttyACM0", "303a:1001")
    monkeypatch.setattr(CFG, "default_open_console", lambda p: pytest.fail("opened"))
    monkeypatch.setenv("DUSTY_PROTECTED_PORTS", link)
    assert cli.main(["radio", "config", "--port", link, "--name", "B"]) == 1
    assert cli.main(["radio", "info", "--port", link]) == 1
    monkeypatch.delenv("DUSTY_PROTECTED_PORTS")
    world.hold(link, pid=12, comm="python")
    assert cli.main(["radio", "config", "--port", link, "--name", "B"]) == 1
    assert "in use" in capsys.readouterr().err
    assert not fake_mc.instances


def test_cli_config_validates_before_touching_the_port(world, monkeypatch, capsys):
    link = world.add(V4_NAME, "ttyACM0")
    monkeypatch.setattr(CFG, "default_open_console", lambda p: pytest.fail("opened"))
    assert cli.main(["radio", "config", "--port", link, "--name", "a:b"]) == 2
    assert cli.main(["radio", "config", "--port", link, "--name", "B", "--channel", "#x"]) == 2
    assert cli.main(["radio", "config", "--port", link, "--name", "B", "--channel-secret", "zz"]) == 2
    assert cli.main(["radio", "config", "--port", link, "--name", "B", "--preset", "mars"]) == 2


def test_cli_info_companion_json(world, fake_mc, monkeypatch, capsys):
    import json
    link = world.add(V4_NAME, "ttyACM0")
    monkeypatch.setattr(CFG, "default_open_console", silent_console([]))
    assert cli.main(["radio", "info", "--port", link, "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["kind"] == "companion" and info["radio"]["freq"] == 869.618


def test_connect_wait_retries_until_the_radio_answers(fake_mc, monkeypatch):
    import asyncio
    tries = []
    real = FakeMeshCore.create_serial.__func__

    async def slow_boot(cls, port, baudrate=115200, **kw):
        tries.append(port)
        return None if len(tries) < 3 else await real(cls, port, baudrate, **kw)
    monkeypatch.setattr(FakeMeshCore, "create_serial", classmethod(slow_boot))
    slept = []

    async def no_sleep(s):
        slept.append(s)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    mc = run(C.connect("/dev/ttyUSB9", wait=60))
    assert mc is FakeMeshCore.instances[0] and len(tries) == 3 and len(slept) == 2


def test_connect_without_wait_tries_once(fake_mc):
    FakeMeshCore.answer = False
    with pytest.raises(C.RadioError, match="no answer"):
        run(C.connect("/dev/ttyUSB9"))
