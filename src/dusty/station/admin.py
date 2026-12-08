"""Helpers behind ``dusty station ...`` and ``dusty relay ...``: config files, serial
port listing, the systemd unit text, the join edit and the status reports.

Plain functions without argparse, so tests and the setup wizard can call them.
Nothing here opens a serial port or touches the network.
"""

from __future__ import annotations

import os
import shlex
import time
from dataclasses import replace
from pathlib import Path

from .. import config as C
from ..radio.base import channel_key, is_public_channel
from .limits import HOUR_S
from .state import is_live
from .store import read_recent

SERIAL_BY_ID = "/dev/serial/by-id"
DEFAULT_BRIDGE = "friends"
DEFAULT_CHANNEL = "dusty"
SERVICE_NAME = "dusty-station.service"


# --- serial ports -----------------------------------------------------------------

def list_serial_ports(directory: str | Path = SERIAL_BY_ID) -> list[str]:
    """Stable serial device paths: the *names* in ``directory`` (no device is opened)."""
    d = Path(directory)
    try:
        names = os.listdir(d)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return []
    return [str(d / n) for n in sorted(names) if not n.startswith(".")]


# --- config files -----------------------------------------------------------------

def write_config(path: str | Path, cfg: C.StationConfig) -> Path:
    """Validate ``cfg`` and write it as TOML (mode 0600, directory 0700)."""
    text = C.to_toml(cfg)
    C.loads(text)                       # raises ConfigError if the result would not load
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return p


def init_config(network: str, *, existing: C.StationConfig | None = None, serial_port: str | None = None,
                fake: str | None = None, views: list[str] | tuple[str, ...] = ()) -> C.StationConfig:
    """The config ``dusty station init`` writes: a new one, or ``existing`` updated."""
    from ..topics import TopicError, check_network_name
    try:
        check_network_name(network)
    except TopicError as e:
        raise C.ConfigError(f"network: {e}") from None
    cfg = existing if existing is not None else C.StationConfig(network=network)
    radio = cfg.radio
    if serial_port is not None:
        radio = replace(radio, serial_port=serial_port)
    if fake is not None:
        radio = replace(radio, fake=fake)
    have = {channel_key(v.channel) for v in cfg.views} | {channel_key(b.channel) for b in cfg.bridges}
    new_views = list(cfg.views)
    for v in views:
        if channel_key(v) not in have:
            new_views.append(C.ViewConfig(channel=v))
            have.add(channel_key(v))
    return replace(cfg, network=network, radio=radio, views=tuple(new_views))


def apply_join(token: C.JoinToken, *, existing: C.StationConfig | None = None,
               channel: str = DEFAULT_CHANNEL, bridge: str = DEFAULT_BRIDGE,
               allow_public: bool = False, transport: str | None = None, tls: bool = True,
               ca_file: str | None = None, receive_only: bool = False) -> C.StationConfig:
    """The config after ``dusty relay join``: [relay] from the token, the network from
    the token, and one [[bridge]] for ``channel`` (replacing one with the same name or
    channel). Raises ConfigError for ``Public`` without ``allow_public``."""
    if is_public_channel(channel) and not allow_public:
        raise C.ConfigError(
            f"refusing to bridge {channel!r}: it is MeshCore's community channel, and putting "
            "Internet traffic on it needs the mesh's agreement. Use a private channel such as "
            f"{DEFAULT_CHANNEL!r}, or pass --allow-public if your mesh agrees.")
    cfg = existing if existing is not None else C.StationConfig(network=token.network)
    old = cfg.relay
    relay = C.RelayConfig(
        host=token.host,
        port=token.port if token.port is not None else 443,
        transport=transport or "websockets",
        tls=tls,
        path=old.path,
        ca_file=ca_file if ca_file is not None else old.ca_file,
        transmit=False if receive_only else (old.transmit if old.host else True),
    )
    key = channel_key(channel)
    bridges = tuple(b for b in cfg.bridges if b.name != bridge and channel_key(b.channel) != key)
    bridges += (C.BridgeConfig(name=bridge, channel=channel,
                               allow_public=bool(allow_public and is_public_channel(channel))),)
    views = tuple(v for v in cfg.views if channel_key(v.channel) != key)
    new = replace(cfg, network=token.network, relay=relay, bridges=bridges, views=views)
    return C.loads(C.to_toml(new))      # full validation (names, duplicates, Public)


def leave_config(cfg: C.StationConfig) -> C.StationConfig:
    """Forget the relay (the station runs local-only); bridges stay for a later join."""
    return replace(cfg, relay=C.RelayConfig())


def limits_summary(cfg: C.StationConfig) -> list[str]:
    lim = cfg.limits
    budget = lim.airtime_pct / 100.0 * HOUR_S
    lines = [
        f"at most {lim.tx_per_hour} transmissions per hour per bridge "
        f"(burst {lim.tx_burst}, at least {lim.tx_min_interval_s:g} s apart)",
        f"at most {lim.airtime_pct:g} % airtime per rolling hour ({budget:g} s), "
        "computed from your radio's own settings",
        f"a queue of {lim.queue_max}; anything older than {lim.max_age_s:g} s is dropped, never sent late",
        f"a {lim.tx_delay_s:g}-{lim.tx_delay_s + lim.tx_jitter_s:g} s wait before each transmission, "
        "to notice another station on your mesh",
        f"each line at most {lim.max_on_air_bytes} bytes, shown as \"[network] Name: text\"",
    ]
    if not cfg.relay.transmit:
        lines.insert(0, "receive-only: nothing from the relay is ever transmitted ([relay] transmit = false)")
    return lines


# --- systemd unit -------------------------------------------------------------------

def systemd_user_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".config") / "systemd"


def is_inside_systemd_dir(path: str | Path) -> bool:
    p = Path(path).expanduser().resolve()
    sd = systemd_user_dir().expanduser().resolve()
    return p == sd or sd in p.parents


def _quote(arg: str) -> str:
    return f'"{arg}"' if any(c.isspace() for c in arg) or '"' in arg else arg


def render_unit(cfg: C.StationConfig, config_path: str | Path, exec_cmd: list[str],
                env: dict[str, str] | None = None) -> str:
    """A systemd *user* unit that runs ``dusty station run --config <path>``."""
    cmd = " ".join(_quote(a) for a in [*exec_cmd, "station", "run", "--config", str(config_path)])
    env_lines = [f"Environment={_quote(f'{k}={v}')}" for k, v in sorted((env or {}).items())]
    return "\n".join([
        f"# dusty base station for network {cfg.network!r}.",
        "# Written by `dusty station install-service`; see `dusty station install-service --help`.",
        "[Unit]",
        f"Description=dusty base station ({cfg.network})",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={cmd}",
        "Restart=on-failure",
        "RestartSec=10",
        "Environment=PYTHONUNBUFFERED=1",
        *env_lines,
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def install_instructions(unit_file: str | None) -> list[str]:
    src = shlex.quote(unit_file) if unit_file else f"<the unit above, saved as {SERVICE_NAME}>"
    return [
        "To install it (dusty does not do this for you):",
        "  mkdir -p ~/.config/systemd/user",
        f"  cp {src} ~/.config/systemd/user/{SERVICE_NAME}",
        "  systemctl --user daemon-reload",
        f"  systemctl --user enable --now {SERVICE_NAME}",
        "  sudo loginctl enable-linger \"$USER\"     # keep it running after you log out",
        f"Logs: journalctl --user -u {SERVICE_NAME} -f",
    ]


# --- status reports -------------------------------------------------------------------

def _counts(d: dict | None) -> str:
    if not d:
        return "none"
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items()))


def _ago(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s ago"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min ago"
    return f"{seconds / 3600:.1f} h ago"


def recent_transmissions(cfg: C.StationConfig, now: float | None = None) -> int | None:
    now = time.time() if now is None else now
    rows = read_recent(cfg.db_path, now - HOUR_S)
    return None if rows is None else len(rows)


def status_report(cfg: C.StationConfig, state: dict | None, now: float | None = None,
                  relay_only: bool = False) -> str:
    """Human-readable text for ``dusty station status`` / ``dusty relay status``."""
    now = time.time() if now is None else now
    r = cfg.relay
    lines: list[str] = []
    if state is None:
        lines.append(f"station {cfg.network}: no state yet (it has not run with this config)")
    else:
        live = is_live(state, now)
        upd = now - float(state.get("updated_at", 0))
        what = f"running (pid {state.get('pid')})" if live else "not running"
        lines.append(f"station {cfg.network}: {what}, state updated {_ago(upd)}")
    if r.host:
        conn = ""
        if state is not None:
            bus = state.get("bus") or {}
            conn = ", connected" if bus.get("connected") and is_live(state, now) \
                else ", not connected" + (f" ({bus['error']})" if bus.get("error") and is_live(state, now) else "")
        lines.append(f"  relay     {r.host}:{r.port} {r.transport}{' tls' if r.tls else ' (no tls)'}{conn}; "
                     f"transmit {'on' if r.transmit else 'off (receive-only)'}")
    else:
        lines.append("  relay     none (local only; `dusty relay join <token>` to join one)")
    for b in cfg.bridges:
        lines.append(f"  bridge    {b.name}: local channel {b.channel!r}")
    if not relay_only:
        for v in cfg.views:
            lines.append(f"  view      {v.channel!r} (published read-only)")
    if state is not None:
        radio = state.get("radio") or {}
        info = radio.get("info") or {}
        if not relay_only:
            if info:
                lines.append(f"  radio     {info.get('name')} {radio.get('state')}, {info.get('freq')} MHz, "
                             f"BW {info.get('bw')} kHz, SF{info.get('sf')}, CR 4/{info.get('cr')}")
            else:
                lines.append(f"  radio     {radio.get('state', 'unknown')}")
        c = state.get("counters") or {}
        if not relay_only:
            lines.append(f"  heard     {c.get('heard', 0)} (kept home {c.get('kept_home', 0)}, "
                         f"camera lines {c.get('camera_line', 0)})")
        lines.append(f"  sent up   bridge {c.get('up_bridge', 0)}, view {c.get('up_chan', 0)}, "
                     f"sensor {c.get('up_sensor', 0)}")
        lines.append(f"  downlinks {c.get('downlinks', 0)} received, {c.get('queued', 0)} queued, "
                     f"{c.get('transmitted', 0)} transmitted")
        lines.append(f"  dropped   up: {_counts(state.get('drops_up'))}")
        lines.append(f"            down: {_counts(state.get('drops_down'))}")
        lines.append(f"  notices   {_counts(state.get('notices'))}")
        for n in (state.get("last_notices") or [])[-3:]:
            lines.append(f"            {n.get('kind')}: bridge {n.get('bridge') or '-'} "
                         f"other {n.get('other') or '-'} {n.get('detail') or ''}".rstrip())
        lim = state.get("limits") or {}
        tokens = ", ".join(f"{k} {v:.1f}/{lim.get('tx_burst')}" for k, v in (lim.get("tokens") or {}).items())
        lines.append(f"  limits    tokens {tokens or '-'}; airtime {lim.get('airtime_used_s', 0)}/"
                     f"{lim.get('airtime_budget_s', 0):g} s this hour; queue {lim.get('queue', 0)}/"
                     f"{lim.get('queue_max', cfg.limits.queue_max)}")
    tx = recent_transmissions(cfg, now)
    if tx is not None:
        lines.append(f"  last hour {tx} transmission(s) from the relay")
    lines.append("  enforced:")
    lines += [f"    {s}" for s in limits_summary(cfg)]
    return "\n".join(lines)


__all__ = [
    "DEFAULT_BRIDGE", "DEFAULT_CHANNEL", "SERIAL_BY_ID", "SERVICE_NAME", "apply_join", "init_config",
    "install_instructions", "is_inside_systemd_dir", "leave_config", "limits_summary",
    "list_serial_ports", "recent_transmissions", "render_unit", "status_report",
    "systemd_user_dir", "write_config",
]
