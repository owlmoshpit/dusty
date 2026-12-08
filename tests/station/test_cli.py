"""`dusty station ...`, `dusty relay ...` and `dusty watch` without a radio or a broker."""

from __future__ import annotations

import io
import json
import stat
from pathlib import Path

import pytest
from dusty import cli, config
from dusty.bus import InMemoryBroker
from dusty.commands import watch
from dusty.station import admin
from station.kit import T0

EXAMPLE_PORT = "/dev/serial/by-id/usb-EXAMPLE-if00"
SECRET = "S3cretTokenPart_0123456789"
TOKEN = f"dusty1:hub.example.org:alpha:{SECRET}"


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


@pytest.fixture
def serial_dir(tmp_path):
    d = tmp_path / "by-id"
    d.mkdir()
    return d


# --- station init ------------------------------------------------------------------

def test_list_serial_ports_lists_names_only(serial_dir):
    (serial_dir / "usb-EXAMPLE-if00").write_text("")          # a plain file: nothing to open
    (serial_dir / ".hidden").write_text("")
    assert admin.list_serial_ports(serial_dir) == [str(serial_dir / "usb-EXAMPLE-if00")]
    assert admin.list_serial_ports(serial_dir / "missing") == []


def test_init_writes_a_private_config(isolated_dirs, serial_dir, capsys):
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT,
                     "--view", "Family", "--serial-dir", str(serial_dir)]) == 0
    path = config.station_config_path()
    assert path.parent == isolated_dirs and mode(path) == 0o600
    cfg = config.load(path)
    assert (cfg.network, cfg.radio.serial_port, [v.channel for v in cfg.views]) == \
        ("alpha", EXAMPLE_PORT, ["Family"])
    err = capsys.readouterr().err
    assert "public" in err.lower() and "alpha" in err


def test_init_never_picks_the_lone_serial_device(serial_dir, capsys):
    (serial_dir / "usb-EXAMPLE-if00").write_text("")
    assert cli.main(["station", "init", "--network", "alpha", "--serial-dir", str(serial_dir)]) == 0
    assert config.load(config.station_config_path()).radio.serial_port == ""
    err = capsys.readouterr().err
    assert "usb-EXAMPLE-if00" in err and "--port" in err


def test_init_validates_the_network_name(capsys):
    for bad in ("Alpha", "a b", "x" * 40, "dusty/v1"):
        assert cli.main(["station", "init", "--network", bad, "--port", EXAMPLE_PORT]) == 2
    assert not config.station_config_path().exists()
    assert cli.main(["station", "init", "--port", EXAMPLE_PORT]) == 2          # no name, no tty
    assert "--network" in capsys.readouterr().err


def test_init_updates_an_existing_config_and_keeps_the_relay(serial_dir):
    assert cli.main(["relay", "join", TOKEN]) == 0
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT,
                     "--view", "Family", "--serial-dir", str(serial_dir)]) == 0
    cfg = config.load(config.station_config_path())
    assert cfg.relay.host == "hub.example.org" and cfg.radio.serial_port == EXAMPLE_PORT
    assert cli.main(["station", "init", "--network", "alpha", "--force", "--port", EXAMPLE_PORT,
                     "--serial-dir", str(serial_dir)]) == 0
    assert not config.load(config.station_config_path()).relay_enabled


def test_init_warns_about_unstable_port_names(serial_dir, capsys):
    assert cli.main(["station", "init", "--network", "alpha", "--port", "/dev/ttyACM0",
                     "--serial-dir", str(serial_dir)]) == 0
    assert "not a /dev/serial/by-id path" in capsys.readouterr().err


def test_init_with_a_fake_radio_stores_an_absolute_path(tmp_path, serial_dir, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "demo.json").write_text("{}")
    assert cli.main(["station", "init", "--network", "alpha", "--fake", "demo.json",
                     "--serial-dir", str(serial_dir)]) == 0
    assert config.load(config.station_config_path()).radio.fake == str(tmp_path / "demo.json")


# --- relay join / leave ------------------------------------------------------------

def test_join_writes_config_and_a_0600_secret(isolated_dirs, capsys):
    assert cli.main(["relay", "join", TOKEN]) == 0
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err                     # never echoed
    cfg = config.load(config.station_config_path())
    assert cfg.network == "alpha"
    assert (cfg.relay.host, cfg.relay.port, cfg.relay.transport, cfg.relay.tls, cfg.relay.transmit) == \
        ("hub.example.org", 443, "websockets", True, True)
    assert [(b.name, b.channel) for b in cfg.bridges] == [("friends", "dusty")]
    secrets = config.secrets_path()
    assert mode(secrets) == 0o600 and mode(config.station_config_path()) == 0o600
    assert config.get_secret(config.SECRET_RELAY) == SECRET
    assert SECRET not in config.station_config_path().read_text()
    assert "at most 12 transmissions per hour" in out.out


def test_join_reads_the_token_from_stdin(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN + "\n"))
    assert cli.main(["relay", "join", "-", "--channel", "dusty"]) == 0
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err
    assert config.get_secret(config.SECRET_RELAY) == SECRET
    assert config.load(config.station_config_path()).network == "alpha"


@pytest.mark.parametrize("stdin", ["", "\n", f"dusty1:hub.example.org:Bad Net:{SECRET}\n"])
def test_join_from_stdin_refuses_empty_or_bad_input_without_echoing(monkeypatch, capsys, stdin):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    assert cli.main(["relay", "join", "-"]) == 2
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err
    assert not config.station_config_path().exists()
    assert config.get_secret(config.SECRET_RELAY) == ""


def test_join_options(capsys):
    token = f"dusty1:127.0.0.1:18883:bravo:{SECRET}"
    assert cli.main(["relay", "join", token, "--channel", "hikers", "--bridge", "trail",
                     "--transport", "tcp", "--no-tls", "--receive-only"]) == 0
    cfg = config.load(config.station_config_path())
    r = cfg.relay
    assert (cfg.network, r.host, r.port, r.transport, r.tls, r.transmit) == \
        ("bravo", "127.0.0.1", 18883, "tcp", False, False)
    assert [(b.name, b.channel) for b in cfg.bridges] == [("trail", "hikers")]
    assert "receive-only" in capsys.readouterr().out


def test_join_turns_a_view_channel_into_the_bridge():
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT,
                     "--view", "dusty", "--view", "Family"]) == 0
    assert cli.main(["relay", "join", TOKEN]) == 0
    cfg = config.load(config.station_config_path())
    assert [v.channel for v in cfg.views] == ["Family"]
    assert [b.channel for b in cfg.bridges] == ["dusty"]


@pytest.mark.parametrize("channel", ["Public", "public", "#Public"])
def test_join_refuses_public_without_allow_public(channel, capsys):
    assert cli.main(["relay", "join", TOKEN, "--channel", channel]) == 2
    assert "--allow-public" in capsys.readouterr().err
    assert not config.station_config_path().exists()
    assert not config.get_secret(config.SECRET_RELAY)


@pytest.mark.parametrize("token", [
    "dusty2:hub.example.org:alpha:" + SECRET,
    "dusty1:hub.example.org:alpha",
    "dusty1:hub.example.org:99999:alpha:" + SECRET,
    "dusty1:hub example.org:alpha:" + SECRET,
    "dusty1:hub.example.org:Alpha:" + SECRET,
    "dusty1:hub.example.org:alpha:short",
    "dusty1:hub.example.org:alpha:" + SECRET + "!",
])
def test_bad_tokens_are_refused_without_echoing_the_secret(token, capsys):
    assert cli.main(["relay", "join", token]) == 2
    err = capsys.readouterr().err
    assert err.startswith("dusty:") and SECRET not in err
    assert not config.station_config_path().exists()


def test_token_parsing():
    t = config.parse_join_token(f"dusty1:hub.example.org:8883:alpha:{SECRET}")
    assert (t.host, t.port, t.network, t.secret) == ("hub.example.org", 8883, "alpha", SECRET)
    assert config.parse_join_token(TOKEN).port is None


def test_leave_forgets_the_secret_and_the_relay_but_keeps_bridges(capsys):
    assert cli.main(["relay", "join", TOKEN]) == 0
    assert cli.main(["relay", "leave"]) == 0
    cfg = config.load(config.station_config_path())
    assert not cfg.relay_enabled and [b.name for b in cfg.bridges] == ["friends"]
    assert not config.get_secret(config.SECRET_RELAY)
    assert cli.main(["relay", "leave"]) == 0
    assert "No relay secret" in capsys.readouterr().out


def test_relay_status_without_a_running_station(capsys):
    assert cli.main(["relay", "join", TOKEN]) == 0
    capsys.readouterr()
    assert cli.main(["relay", "status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["relay"]["host"] == "hub.example.org" and data["secret_stored"] is True
    assert data["live"] is False and data["counters"] is None
    assert cli.main(["relay", "status"]) == 0
    assert "no state yet" in capsys.readouterr().out


# --- station status / run errors ----------------------------------------------------

def test_status_without_state_exits_1(capsys):
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT]) == 0
    assert cli.main(["station", "status"]) == 1
    assert "no state yet" in capsys.readouterr().out


def test_status_without_a_config_is_an_error(capsys):
    assert cli.main(["station", "status"]) == 2
    assert capsys.readouterr().err.startswith("dusty:")


def test_run_refuses_without_a_port_or_fake(serial_dir, capsys):
    assert cli.main(["station", "init", "--network", "alpha", "--serial-dir", str(serial_dir)]) == 0
    assert cli.main(["station", "run"]) == 2
    assert "--fake" in capsys.readouterr().err


@pytest.mark.parametrize("argv,expected", [
    (["--fake"], "bundled"), (["--fake", "demo"], "bundled"), (["--fake", "PATH"], "path")])
def test_run_fake_demo_uses_the_bundled_script(serial_dir, tmp_path, monkeypatch, argv, expected):
    import dusty
    from dusty.radio.fake import FakeRadio
    script = tmp_path / "mine.fake.json"
    script.write_text((dusty.examples_dir() / "demo.fake.json").read_text())
    argv = [str(script) if a == "PATH" else a for a in argv]
    seen = []

    def from_file(path, **kw):
        seen.append(Path(path))
        raise ValueError("stop here")          # the radio choice is all this test needs

    monkeypatch.setattr(FakeRadio, "from_file", staticmethod(from_file))
    assert cli.main(["station", "init", "--network", "alpha", "--serial-dir", str(serial_dir)]) == 0
    assert cli.main(["station", "run", *argv]) == 2
    want = dusty.examples_dir() / "demo.fake.json" if expected == "bundled" else script
    assert seen == [want] and want.is_file()


def test_run_with_a_relay_needs_the_secret(capsys):
    assert cli.main(["relay", "join", TOKEN]) == 0
    config.delete_secret(config.SECRET_RELAY)
    assert cli.main(["station", "run", "--fake", "/nonexistent.json"]) == 2   # bad script first
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT]) == 0
    capsys.readouterr()
    assert cli.main(["station", "run"]) == 2
    assert "relay join" in capsys.readouterr().err


def test_run_and_init_refuse_a_protected_port(capsys, monkeypatch):
    """`station run` opened a protected port before (only the radio commands checked)."""
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT]) == 0
    monkeypatch.setenv("DUSTY_PROTECTED_PORTS", EXAMPLE_PORT)
    capsys.readouterr()
    assert cli.main(["station", "run"]) == 2
    assert "protected port" in capsys.readouterr().err
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT]) == 2
    assert "protected port" in capsys.readouterr().err


# --- install-service -----------------------------------------------------------------

def test_install_service_prints_the_unit_and_instructions(capsys):
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT]) == 0
    capsys.readouterr()
    assert cli.main(["station", "install-service"]) == 0
    out = capsys.readouterr()
    assert "[Service]" in out.out and "station run --config" in out.out
    assert str(config.station_config_path()) in out.out
    assert "Environment=DUSTY_CONFIG_DIR=" in out.out                # the test's isolated dirs
    assert "systemctl --user enable --now dusty-station.service" in out.err


def test_install_service_writes_only_where_told(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert cli.main(["station", "init", "--network", "alpha", "--port", EXAMPLE_PORT]) == 0
    out = tmp_path / "unit" / "dusty-station.service"
    assert cli.main(["station", "install-service", "--output", str(out)]) == 0
    assert "ExecStart=" in out.read_text()
    inside = tmp_path / "xdg" / "systemd" / "user" / "dusty-station.service"
    assert cli.main(["station", "install-service", "--output", str(inside)]) == 2
    assert not inside.exists() and not (tmp_path / "xdg").exists()
    assert "not writing into" in capsys.readouterr().err


def test_admin_never_runs_systemctl():
    import inspect

    from dusty.commands import station as cmd
    for mod in (admin, cmd):
        src = inspect.getsource(mod)
        assert "subprocess" not in src and "os.system" not in src


# --- watch -----------------------------------------------------------------------------

def test_format_message_for_each_kind():
    from dusty import wire
    e = wire.Envelope.create("bravo", "friends", "Bob", "hi", int(T0), int(T0), 1)
    v = wire.ViewMessage(origin="bravo", channel="Family", sender="Ann", text="view", sent_at=0,
                         heard_at=int(T0), hops=0)
    s = wire.SensorMessage(origin="bravo", node="GardenSensor", heard_at=int(T0),
                           readings=[{"channel": 1, "type": "temperature", "value": 21.5}])
    st = wire.Status("online", int(T0), "up")
    assert "bridge friends  Bob: hi" in watch.format_message("dusty/v1/up/bravo/bridge/friends", e.to_bytes())
    assert "#Family  Ann: view" in watch.format_message("dusty/v1/up/bravo/chan/family", v.to_bytes())
    assert "sensor GardenSensor  temperature=21.5" in watch.format_message(
        "dusty/v1/up/bravo/sensor/gardensensor", s.to_bytes())
    assert "online (radio up)" in watch.format_message("dusty/v1/status/bravo", st.to_bytes())
    assert "invalid" in watch.format_message("dusty/v1/up/bravo/bridge/friends", b"{}")
    assert watch.format_message("dusty/v1/down/bravo/bridge/friends", e.to_bytes()) is None
    assert watch.format_message("other/topic", b"") is None
    assert json.loads(watch.json_line("t", b'{"a":1}')) == {"topic": "t", "payload": {"a": 1}}


def test_watcher_with_the_viewer_login_and_the_reference_acl():
    from dusty import contracts_dir, wire
    users = {"alpha": "pw-a", "viewer": "pw-v"}
    b = InMemoryBroker(acl=contracts_dir() / "relay" / "acl", users=users)
    out = io.StringIO()
    viewer = b.client("viewer-1", "viewer", "pw-v")
    w = watch.Watcher(viewer, out)
    w.start()
    assert viewer.connect()
    alpha = b.client("alpha", "alpha", "pw-a")
    assert alpha.connect()
    alpha.publish("dusty/v1/status/alpha", wire.Status("online", int(T0), "up").to_bytes(), retain=True)
    alpha.publish("dusty/v1/up/alpha/bridge/friends",
                  wire.Envelope.create("alpha", "friends", "Bob", "hi", int(T0), int(T0), 0).to_bytes())
    lines = out.getvalue().splitlines()
    assert len(lines) == 2 and w.lines == 2 and "Bob: hi" in lines[1]
    assert not b.denied


def test_watch_needs_a_host_a_password_and_a_valid_network(capsys, monkeypatch):
    assert cli.main(["watch"]) == 2
    assert "--host" in capsys.readouterr().err
    assert cli.main(["watch", "--host", "hub.example.org"]) == 2
    assert config.SECRET_VIEWER in capsys.readouterr().err
    monkeypatch.setenv(config.SECRET_VIEWER, "pw-viewer")
    assert cli.main(["watch", "--host", "hub.example.org", "--network", "Bad Name"]) == 2
    assert "--network" in capsys.readouterr().err


def test_watch_network_filter():
    assert watch.filters("alpha") == ["dusty/v1/up/alpha/#", "dusty/v1/status/alpha"]
    assert watch.filters(None) == ["dusty/v1/up/#", "dusty/v1/status/#"]
    with pytest.raises(Exception):
        watch.filters("Bad Name")
