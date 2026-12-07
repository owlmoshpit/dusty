from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from dusty import config
from dusty.config import ConfigError

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "station.example.toml"


def cfg(text: str):
    return config.loads(text)


def test_example_loads_and_round_trips():
    c = config.load(EXAMPLE)
    assert c.network == "alpha" and c.relay.host == "hub.example.org" and c.relay.transmit
    assert c.bridges[0].name == "friends" and c.bridge_for_channel("DUSTY") == c.bridges[0]
    assert c.view_for_channel("family").channel == "Family"
    assert c.limits.tx_per_hour == 12 and c.limits.airtime_pct == 1.0
    again = config.loads(config.to_toml(c))
    assert again == config.StationConfig(**{**c.__dict__, "source": None})


def test_defaults_minimal():
    c = cfg('network = "alpha"')
    assert not c.relay_enabled and c.relay.port == 443 and c.relay.transport == "websockets"
    assert c.relay.tls and c.relay.transmit and c.bridges == () and c.limits == config.LimitsConfig()
    assert c.db_path == config.state_dir() / "station-alpha.db"


@pytest.mark.parametrize("text,needle", [
    ("", "missing 'network'"),
    ('network = "Alpha"', "network"),
    ('network = "viewer"', "reserved"),
    ('network = "alpha"\nextra = 1', "unknown top-level key"),
    ('network = "alpha"\n[relay]\nhots = "x"', "unknown key 'hots'"),
    ('network = "alpha"\n[relay]\nport = "443"', "expected int"),
    ('network = "alpha"\n[relay]\ntransmit = 1', "expected bool"),
    ('network = "alpha"\n[relay]\ntransport = "udp"', "transport"),
    ('network = "alpha"\n[relay]\nhost = "https://x"', "host"),
    ('network = "alpha"\n[relay]\npassword = "x"', "secrets never go"),
    ('network = "alpha"\n[[bridge]]\nname = "f"\nchannel = "dusty"\nsecret = "x"', "secrets never go"),
    ('network = "alpha"\n[[bridge]]\nname = "f"', "missing 'channel'"),
    ('network = "alpha"\n[[bridge]]\nname = "F"\nchannel = "dusty"', "bridge name"),
    ('network = "alpha"\n[[bridge]]\nname = "f"\nchannel = "Public"', "allow_public"),
    ('network = "alpha"\n[[bridge]]\nname = "f"\nchannel = "#public"', "allow_public"),
    ('network = "alpha"\n[[bridge]]\nname = "f"\nchannel = "a"\n[[bridge]]\nname = "f"\nchannel = "b"', "twice"),
    ('network = "alpha"\n[[bridge]]\nname = "f"\nchannel = "a"\n[[bridge]]\nname = "g"\nchannel = "A"', "already"),
    ('network = "alpha"\n[[bridge]]\nname = "f"\nchannel = "a"\n[[view]]\nchannel = "a"', "already"),
    ('network = "alpha"\n[[sensor]]\nname = "s"\nevery_minutes = 1', "at least 5"),
    ('network = "alpha"\n[limits]\nairtime_pct = 0', "airtime_pct"),
    ('network = "alpha"\n[limits]\ntx_per_hour = 0', "transmit = false"),
    ('network = "alpha"\n[limits]\nmax_on_air_bytes = 200', "max_on_air_bytes"),
    ('network = "alpha"\nbridge = 3', "array of tables"),
    ("network = ", "not valid TOML"),
])
def test_config_errors(text, needle):
    with pytest.raises(ConfigError) as e:
        cfg(text)
    assert needle in str(e.value)


def test_public_bridge_with_allow_public():
    c = cfg('network = "alpha"\n[[bridge]]\nname = "f"\nchannel = "Public"\nallow_public = true')
    assert c.bridges[0].allow_public


def test_view_of_public_is_allowed():
    assert cfg('network = "alpha"\n[[view]]\nchannel = "Public"').views[0].channel == "Public"


def test_fake_path_is_relative_to_the_config_file(tmp_path):
    p = tmp_path / "s.toml"
    p.write_text('network = "alpha"\n[radio]\nfake = "demo.json"')
    assert config.load(p).radio.fake == str(tmp_path / "demo.json")


def test_missing_file_message(tmp_path):
    with pytest.raises(ConfigError, match="dusty station init"):
        config.load(tmp_path / "nope.toml")


def test_paths_follow_env(isolated_dirs, monkeypatch, tmp_path):
    assert config.config_dir() == isolated_dirs
    assert config.station_config_path() == isolated_dirs / "station.toml"
    monkeypatch.delenv("DUSTY_CONFIG_DIR")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert config.config_dir() == tmp_path / "xdg" / "dusty"


def test_secrets_env_then_file(monkeypatch):
    assert config.get_secret(config.SECRET_RELAY) == ""
    p = config.write_secret(config.SECRET_RELAY, "from-file")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600 and config.secrets_file_is_private()
    config.write_secret("OTHER", "x")
    config.write_secret(config.SECRET_RELAY, "replaced")
    assert config.read_secrets_file() == {"OTHER": "x", config.SECRET_RELAY: "replaced"}
    monkeypatch.setenv(config.SECRET_RELAY, "from-env")
    assert config.get_secret(config.SECRET_RELAY) == "from-env"
    assert config.delete_secret("OTHER") and not config.delete_secret("OTHER")
    with pytest.raises(ValueError):
        config.write_secret("lower", "x")


def test_join_token():
    t = config.parse_join_token("dusty1:hub.example.org:alpha:" + "A" * 43)
    assert (t.host, t.port, t.network) == ("hub.example.org", None, "alpha")
    t2 = config.parse_join_token("dusty1:127.0.0.1:18883:bravo:abc_DEF-1234567890")
    assert t2.port == 18883 and str(t2) == "dusty1:127.0.0.1:18883:bravo:abc_DEF-1234567890"
    assert config.parse_join_token(str(t)) == t


@pytest.mark.parametrize("bad", ["dusty2:h:alpha:" + "a" * 20, "dusty1:h:alpha", "dusty1:h:Alpha:" + "a" * 20,
                                 "dusty1:h:alpha:short", "dusty1:h:99999:alpha:" + "a" * 20,
                                 "dusty1:h/x:alpha:" + "a" * 20, "dusty1:h:viewer:" + "a" * 20,
                                 "dusty1:h:alpha:" + "a" * 19 + "!"])
def test_bad_join_tokens_never_echo_the_secret(bad):
    with pytest.raises(ConfigError) as e:
        config.parse_join_token(bad)
    assert bad.rsplit(":", 1)[-1] not in str(e.value)


@pytest.fixture(scope="module")
def module_scoped_config_dir():
    return config.config_dir()


def test_module_scoped_fixtures_are_isolated_too(module_scoped_config_dir):
    real = Path.home() / ".config" / "dusty"
    assert module_scoped_config_dir != real and real not in module_scoped_config_dir.parents
    assert os.environ.get("DUSTY_NO_PLUGINS") == "1"
