"""Station configuration (``station.toml``), secrets, standard paths and the join token.

The TOML file never holds a secret. Secrets come from the environment first,
then from ``secrets.env`` (KEY=value lines, mode 0600) in the config dir.
Every key is documented in examples/station.example.toml and
docs/design/interfaces.md.
"""

from __future__ import annotations

import os
import re
import stat
import tomllib
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path
from typing import Any

from . import topics
from .radio.base import channel_key, is_public_channel

# --- paths ----------------------------------------------------------------------

SECRET_RELAY = "DUSTY_RELAY_SECRET"        # the station's broker password (username = network)
SECRET_VIEWER = "DUSTY_VIEWER_PASSWORD"    # the read-only `viewer` login, for `dusty watch`
VIEWER_USERNAME = "viewer"


def _xdg(env: str, xdg: str, fallback: str) -> Path:
    if os.environ.get(env):
        return Path(os.environ[env]).expanduser()
    base = os.environ.get(xdg)
    return (Path(base).expanduser() if base else Path.home() / fallback) / "dusty"


def config_dir() -> Path:
    """$DUSTY_CONFIG_DIR, else $XDG_CONFIG_HOME/dusty, else ~/.config/dusty."""
    return _xdg("DUSTY_CONFIG_DIR", "XDG_CONFIG_HOME", ".config")


def state_dir() -> Path:
    """$DUSTY_STATE_DIR, else $XDG_STATE_HOME/dusty, else ~/.local/state/dusty."""
    return _xdg("DUSTY_STATE_DIR", "XDG_STATE_HOME", ".local/state")


def cache_dir() -> Path:
    """$DUSTY_CACHE_DIR, else $XDG_CACHE_HOME/dusty, else ~/.cache/dusty."""
    return _xdg("DUSTY_CACHE_DIR", "XDG_CACHE_HOME", ".cache")


def station_config_path() -> Path:
    return config_dir() / "station.toml"


def secrets_path() -> Path:
    return config_dir() / "secrets.env"


# --- config dataclasses ------------------------------------------------------------

class ConfigError(ValueError):
    """The station config is invalid. The message names the key."""


@dataclass(frozen=True)
class StationSection:
    db: str = ""                    # SQLite path; "" -> state_dir()/station-<network>.db


@dataclass(frozen=True)
class RadioConfig:
    serial_port: str = ""           # /dev/serial/by-id/... of the USB companion
    baudrate: int = 115200
    fake: str = ""                  # FakeRadio script; when set no hardware is used


@dataclass(frozen=True)
class RelayConfig:
    host: str = ""                  # "" -> no relay: the station runs local only
    port: int = 443
    transport: str = "websockets"   # "websockets" | "tcp"
    tls: bool = True
    path: str = "/mqtt"             # WebSocket path
    ca_file: str = ""               # only for a self-signed relay
    transmit: bool = True           # false: receive-only, downlinks are never transmitted


@dataclass(frozen=True)
class BridgeConfig:
    name: str                       # relay-side bridge name (topic level)
    channel: str                    # local MeshCore channel name
    allow_public: bool = False      # required to bridge the "Public" channel


@dataclass(frozen=True)
class ViewConfig:
    channel: str                    # published view-only to up/<net>/chan/<slug>


@dataclass(frozen=True)
class SensorConfig:
    name: str                       # the node's advertised name
    every_minutes: float = 30.0     # at least 5 (airtime)
    password_env: str = ""          # env var / secrets.env key holding its login password


@dataclass(frozen=True)
class LimitsConfig:
    """Station-side protection (PLAN §3.6-3.7). Units are in the names."""

    tx_per_hour: int = 12           # downlink transmissions per bridge per hour
    tx_burst: int = 4               # token-bucket burst
    tx_min_interval_s: float = 5.0  # minimum gap between transmissions
    airtime_pct: float = 1.0        # share of each hour the Internet may use, percent
    queue_max: int = 10             # transmit queue length; oldest dropped
    max_age_s: float = 120.0        # drop a downlink older than this (relay heard_at)
    tx_delay_s: float = 2.0         # wait before transmitting a downlink (overlap check)
    tx_jitter_s: float = 1.0        # plus up to this much random jitter
    heard_dedup_size: int = 1000    # LRU of heard message ids
    own_tx_memory: int = 200        # remembered own transmissions
    own_tx_ttl_s: float = 600.0     # ... for this long
    downlink_dedup_s: float = 3600.0  # transmitted ids kept in SQLite this long
    overlap_window_s: float = 600.0   # a downlink whose ckey was heard on air within this is dropped
    max_on_air_bytes: int = 130     # transmitted string cap (wire.MAX_ON_AIR_BYTES)


@dataclass(frozen=True)
class StationConfig:
    network: str
    station: StationSection = field(default_factory=StationSection)
    radio: RadioConfig = field(default_factory=RadioConfig)
    relay: RelayConfig = field(default_factory=RelayConfig)
    bridges: tuple[BridgeConfig, ...] = ()
    views: tuple[ViewConfig, ...] = ()
    sensors: tuple[SensorConfig, ...] = ()
    limits: LimitsConfig = field(default_factory=LimitsConfig)
    source: Path | None = None      # the file it was loaded from, if any

    @property
    def relay_enabled(self) -> bool:
        return bool(self.relay.host)

    @property
    def db_path(self) -> Path:
        if self.station.db:
            return Path(self.station.db).expanduser()
        return state_dir() / f"station-{self.network}.db"

    def bridge_for_channel(self, channel_name: str) -> BridgeConfig | None:
        """The bridge for a channel the radio reported (case-insensitive, '#' ignored)."""
        key = channel_key(channel_name)
        return next((b for b in self.bridges if channel_key(b.channel) == key), None)

    def bridge_named(self, name: str) -> BridgeConfig | None:
        return next((b for b in self.bridges if b.name == name), None)

    def view_for_channel(self, channel_name: str) -> ViewConfig | None:
        key = channel_key(channel_name)
        return next((v for v in self.views if channel_key(v.channel) == key), None)


# --- loading ---------------------------------------------------------------------

_SECRET_KEY = re.compile(r"(password|secret|token|passwd|psk)", re.I)
_TOP_KEYS = {"network", "station", "radio", "relay", "bridge", "view", "sensor", "limits"}


def _reject_secret_keys(d: Any, where: str) -> None:
    if isinstance(d, dict):
        for k, v in d.items():
            if _SECRET_KEY.search(k) and not k.endswith("_env"):
                raise ConfigError(f"{where}{k}: secrets never go in station.toml; "
                                  f"put them in {secrets_path()} or the environment")
            _reject_secret_keys(v, f"{where}{k}.")
    elif isinstance(d, list):
        for i, v in enumerate(d):
            _reject_secret_keys(v, f"{where[:-1]}[{i}].")


def _section(cls, raw: Any, where: str, required: tuple[str, ...] = ()):
    """Build dataclass ``cls`` from a TOML table, rejecting unknown keys and wrong types.
    The expected type of each key is the type of its default (str when required)."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: must be a table")
    known = {f.name: f for f in fields(cls)}
    for k in raw:
        if k not in known:
            raise ConfigError(f"{where}: unknown key {k!r} (known: {', '.join(known)})")
    for k in required:
        if k not in raw:
            raise ConfigError(f"{where}: missing {k!r}")
    out = {}
    for k, v in raw.items():
        default = known[k].default
        typ = str if default is MISSING else type(default)
        if typ is bool:
            ok = isinstance(v, bool)
        elif typ is int:
            ok = isinstance(v, int) and not isinstance(v, bool)
        elif typ is float:
            ok = isinstance(v, (int, float)) and not isinstance(v, bool)
            if ok:
                v = float(v)
        else:
            ok = isinstance(v, typ)
        if not ok:
            raise ConfigError(f"{where}.{k}: expected {typ.__name__}, got {type(v).__name__}")
        out[k] = v
    return cls(**out)


def from_dict(d: dict, base_dir: Path | None = None, source: Path | None = None) -> StationConfig:
    """Validate a parsed TOML document. ``base_dir`` resolves a relative ``[radio] fake``."""
    if not isinstance(d, dict):
        raise ConfigError("config must be a table")
    _reject_secret_keys(d, "")
    for k in d:
        if k not in _TOP_KEYS:
            raise ConfigError(f"unknown top-level key {k!r} (known: {', '.join(sorted(_TOP_KEYS))})")
    if "network" not in d:
        raise ConfigError("missing 'network' (your network's public name, e.g. \"alpha\")")
    if not isinstance(d["network"], str):
        raise ConfigError("network: expected a string")
    try:
        network = topics.check_network_name(d["network"])
    except topics.TopicError as e:
        raise ConfigError(f"network: {e}") from None

    station = _section(StationSection, d.get("station", {}), "[station]")
    radio = _section(RadioConfig, d.get("radio", {}), "[radio]")
    if radio.baudrate <= 0:
        raise ConfigError("[radio].baudrate: must be positive")
    if radio.fake and base_dir is not None and not Path(radio.fake).expanduser().is_absolute():
        radio = RadioConfig(radio.serial_port, radio.baudrate, str(base_dir / radio.fake))

    relay = _section(RelayConfig, d.get("relay", {}), "[relay]")
    from .bus import TRANSPORTS
    if relay.transport not in TRANSPORTS:
        raise ConfigError(f"[relay].transport: must be one of {', '.join(TRANSPORTS)}")
    if not 1 <= relay.port <= 65535:
        raise ConfigError("[relay].port: must be 1-65535")
    if relay.host and not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", relay.host):
        raise ConfigError("[relay].host: a host name or IPv4 address, without scheme or port")
    if not relay.path.startswith("/"):
        raise ConfigError("[relay].path: must start with '/'")

    bridges = tuple(_section(BridgeConfig, b, f"[[bridge]] #{i + 1}", ("name", "channel"))
                    for i, b in enumerate(_array(d, "bridge")))
    views = tuple(_section(ViewConfig, v, f"[[view]] #{i + 1}", ("channel",))
                  for i, v in enumerate(_array(d, "view")))
    sensors = tuple(_section(SensorConfig, s, f"[[sensor]] #{i + 1}", ("name",))
                    for i, s in enumerate(_array(d, "sensor")))
    limits = _section(LimitsConfig, d.get("limits", {}), "[limits]")

    seen_names: set[str] = set()
    seen_channels: dict[str, str] = {}
    for i, b in enumerate(bridges):
        where = f"[[bridge]] #{i + 1}"
        try:
            topics.check_bridge_name(b.name)
        except topics.TopicError as e:
            raise ConfigError(f"{where}.name: {e}") from None
        if b.name in seen_names:
            raise ConfigError(f"{where}.name: bridge {b.name!r} is listed twice")
        seen_names.add(b.name)
        _check_channel_name(b.channel, f"{where}.channel")
        if is_public_channel(b.channel) and not b.allow_public:
            raise ConfigError(
                f"{where}: bridging the MeshCore 'Public' channel puts Internet traffic on a "
                "community channel; set allow_public = true only if your mesh agrees")
        key = channel_key(b.channel)
        if key in seen_channels:
            raise ConfigError(f"{where}.channel: {b.channel!r} is already in {seen_channels[key]}")
        seen_channels[key] = f"bridge {b.name!r}"
    for i, v in enumerate(views):
        where = f"[[view]] #{i + 1}"
        _check_channel_name(v.channel, f"{where}.channel")
        key = channel_key(v.channel)
        if key in seen_channels:
            raise ConfigError(f"{where}.channel: {v.channel!r} is already in {seen_channels[key]}")
        seen_channels[key] = "a [[view]]"
    sensor_names: set[str] = set()
    for i, s in enumerate(sensors):
        where = f"[[sensor]] #{i + 1}"
        if not s.name or s.name in sensor_names:
            raise ConfigError(f"{where}.name: empty or duplicate")
        sensor_names.add(s.name)
        if s.every_minutes < 5:
            raise ConfigError(f"{where}.every_minutes: at least 5 (airtime)")
    _check_limits(limits)
    return StationConfig(network=network, station=station, radio=radio, relay=relay,
                         bridges=bridges, views=views, sensors=sensors, limits=limits, source=source)


def _array(d: dict, key: str) -> list:
    v = d.get(key, [])
    if not isinstance(v, list):
        raise ConfigError(f"[[{key}]]: must be an array of tables ([[{key}]] blocks)")
    return v


def _check_channel_name(name: str, where: str) -> None:
    if not name or len(name) > 32 or re.search(r"[\x00-\x1f\x7f]", name):
        raise ConfigError(f"{where}: 1-32 characters")


def _check_limits(lim: LimitsConfig) -> None:
    for name in ("tx_per_hour", "tx_burst", "queue_max", "heard_dedup_size", "own_tx_memory"):
        if getattr(lim, name) < 1:
            raise ConfigError(f"[limits].{name}: must be at least 1 (use [relay] transmit = false to stop sending)")
    for name in ("tx_min_interval_s", "max_age_s", "tx_delay_s", "tx_jitter_s", "own_tx_ttl_s",
                 "downlink_dedup_s", "overlap_window_s"):
        if getattr(lim, name) < 0:
            raise ConfigError(f"[limits].{name}: must not be negative")
    if not 0 < lim.airtime_pct <= 100:
        raise ConfigError("[limits].airtime_pct: must be above 0 and at most 100")
    if not 40 <= lim.max_on_air_bytes <= 130:
        raise ConfigError("[limits].max_on_air_bytes: 40-130")


def loads(text: str, base_dir: Path | None = None) -> StationConfig:
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"not valid TOML: {e}") from None
    return from_dict(d, base_dir=base_dir)


def load(path: str | Path | None = None) -> StationConfig:
    """Load and validate ``path`` (default :func:`station_config_path`)."""
    p = Path(path).expanduser() if path else station_config_path()
    try:
        text = p.read_text()
    except FileNotFoundError:
        raise ConfigError(f"{p}: not found (run `dusty station init`)") from None
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p}: not valid TOML: {e}") from None
    return from_dict(d, base_dir=p.parent, source=p)


# --- writing -----------------------------------------------------------------------

def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def to_toml(cfg: StationConfig) -> str:
    """Serialise a config so that ``loads(to_toml(cfg)) == cfg`` (source aside).
    Values equal to the defaults are written too, so the file is self-describing."""
    out = [f"network = {_toml_value(cfg.network)}", ""]
    for name, obj in (("station", cfg.station), ("radio", cfg.radio), ("relay", cfg.relay)):
        out.append(f"[{name}]")
        out += [f"{f.name} = {_toml_value(getattr(obj, f.name))}" for f in fields(obj)]
        out.append("")
    for name, items in (("bridge", cfg.bridges), ("view", cfg.views), ("sensor", cfg.sensors)):
        for obj in items:
            out.append(f"[[{name}]]")
            out += [f"{f.name} = {_toml_value(getattr(obj, f.name))}" for f in fields(obj)]
            out.append("")
    out.append("[limits]")
    out += [f"{f.name} = {_toml_value(getattr(cfg.limits, f.name))}" for f in fields(cfg.limits)]
    return "\n".join(out) + "\n"


# --- secrets -------------------------------------------------------------------------

def read_secrets_file(path: str | Path | None = None) -> dict[str, str]:
    """KEY=value lines; ``#`` comments; quotes around the value are removed. Missing file -> {}."""
    p = Path(path) if path else secrets_path()
    out: dict[str, str] = {}
    try:
        text = p.read_text()
    except FileNotFoundError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def get_secret(name: str, path: str | Path | None = None) -> str:
    """The environment wins; then secrets.env; "" if neither has it."""
    if os.environ.get(name):
        return os.environ[name]
    return read_secrets_file(path).get(name, "")


def write_secret(name: str, value: str, path: str | Path | None = None) -> Path:
    """Set ``name=value`` in secrets.env (created 0600, other lines kept)."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
        raise ValueError("secret names are UPPER_SNAKE_CASE")
    if "\n" in value:
        raise ValueError("secret values are one line")
    p = Path(path) if path else secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = p.read_text().splitlines() if p.exists() else []
    lines = [ln for ln in lines if ln.partition("=")[0].strip() != name] + [f"{name}={value}"]
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(p, 0o600)
    return p


def secrets_file_is_private(path: str | Path | None = None) -> bool:
    """True if the file is missing or readable by its owner only."""
    p = Path(path) if path else secrets_path()
    try:
        mode = p.stat().st_mode
    except FileNotFoundError:
        return True
    return not (mode & (stat.S_IRWXG | stat.S_IRWXO))


def delete_secret(name: str, path: str | Path | None = None) -> bool:
    """Remove ``name`` from secrets.env; True if it was there."""
    p = Path(path) if path else secrets_path()
    if not p.exists():
        return False
    lines = p.read_text().splitlines()
    kept = [ln for ln in lines if ln.partition("=")[0].strip() != name]
    if len(kept) == len(lines):
        return False
    p.write_text("\n".join(kept) + ("\n" if kept else ""))
    os.chmod(p, 0o600)
    return True


# --- join token -------------------------------------------------------------------------

TOKEN_PREFIX = "dusty1"
_TOKEN_SECRET = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_TOKEN_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


@dataclass(frozen=True)
class JoinToken:
    """``dusty1:<host>[:<port>]:<network>:<secret>``, made by the relay operator.

    No port means 443 over WebSocket with TLS (the hosted relay). The secret
    is the network's broker password: URL-safe base64 characters, 16-128 long.
    """

    host: str
    network: str
    secret: str
    port: int | None = None

    def __str__(self) -> str:
        hostport = self.host if self.port is None else f"{self.host}:{self.port}"
        return f"{TOKEN_PREFIX}:{hostport}:{self.network}:{self.secret}"


def parse_join_token(token: str) -> JoinToken:
    """Parse a join token; raises ConfigError (without echoing the secret)."""
    parts = token.strip().split(":")
    if len(parts) not in (4, 5) or parts[0] != TOKEN_PREFIX:
        raise ConfigError(f"a join token looks like {TOKEN_PREFIX}:<host>:<network>:<secret>")
    host = parts[1]
    port: int | None = None
    if len(parts) == 5:
        if not parts[2].isdigit() or not 1 <= int(parts[2]) <= 65535:
            raise ConfigError("join token: port must be 1-65535")
        port = int(parts[2])
    network, secret = parts[-2], parts[-1]
    if not _TOKEN_HOST.match(host):
        raise ConfigError("join token: bad host")
    try:
        topics.check_network_name(network)
    except topics.TopicError as e:
        raise ConfigError(f"join token: {e}") from None
    if not _TOKEN_SECRET.match(secret):
        raise ConfigError("join token: the secret must be 16-128 characters from A-Z a-z 0-9 - _")
    return JoinToken(host=host, network=network, secret=secret, port=port)


__all__ = [
    "BridgeConfig", "ConfigError", "JoinToken", "LimitsConfig", "RadioConfig", "RelayConfig",
    "SECRET_RELAY", "SECRET_VIEWER", "SensorConfig", "StationConfig", "StationSection",
    "TOKEN_PREFIX", "VIEWER_USERNAME", "ViewConfig", "cache_dir", "config_dir", "delete_secret",
    "from_dict", "get_secret", "load", "loads", "parse_join_token", "read_secrets_file",
    "secrets_file_is_private", "secrets_path", "state_dir", "station_config_path", "to_toml",
    "write_secret",
]
