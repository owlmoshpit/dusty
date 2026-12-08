# owner: T2
"""`dusty relay join|leave|status`: the station's side of a relay (client only)."""

from __future__ import annotations

import sys

from . import group


def register(subparsers) -> None:
    sub = group(subparsers, "relay", "join or leave a relay (the station side)")

    p = sub.add_parser("join", help="store a join token's secret and pick the bridged channel",
                       description="Join a relay with the one-line token from its operator: the "
                                   "secret goes to secrets.env (mode 0600), the host, network and "
                                   "bridge to station.toml.")
    p.add_argument("token", help="dusty1:<host>[:<port>]:<network>:<secret> from the relay operator, "
                                 "or - to read it from stdin (keeps the secret out of ps and "
                                 "shell history)")
    p.add_argument("--channel", help="local channel to bridge (default: dusty; asked on a terminal)")
    p.add_argument("--bridge", help="relay bridge name (default: friends; asked on a terminal)")
    p.add_argument("--allow-public", action="store_true",
                   help="allow bridging MeshCore's Public channel (only if your mesh agrees)")
    p.add_argument("--receive-only", action="store_true",
                   help="never transmit anything from the relay ([relay] transmit = false)")
    p.add_argument("--transport", choices=["websockets", "tcp"], help="override (local testing)")
    p.add_argument("--no-tls", action="store_true", help="plain connection (local testing only)")
    p.add_argument("--ca-file", help="CA certificate, only for a relay with a self-signed certificate")
    p.add_argument("--config", help="station.toml")
    p.set_defaults(func=run_join)

    p = sub.add_parser("leave", help="forget the relay and its secret")
    p.add_argument("--config", help="station.toml")
    p.set_defaults(func=run_leave)

    p = sub.add_parser("status", help="connection, limits and dropped-message counts")
    p.add_argument("--config", help="station.toml")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=run_status)


def _err(msg: str) -> int:
    print(f"dusty: {msg}", file=sys.stderr)
    return 2


def _config_path(args):
    from pathlib import Path

    from dusty import config as C
    return Path(args.config).expanduser() if args.config else C.station_config_path()


def _ask(prompt: str, default: str) -> str:
    if not sys.stdin.isatty():
        return default
    try:
        answer = input(f"{prompt} [{default}]: ").strip()
    except EOFError:
        answer = ""
    return answer or default


def _read_token() -> str:
    """The join token from stdin: a hidden prompt on a terminal, else the first line."""
    if sys.stdin.isatty():
        import getpass
        try:
            return getpass.getpass("Join token (input hidden): ").strip()
        except EOFError:
            return ""
    return sys.stdin.readline().strip()


def run_join(args) -> int:
    from dusty import config as C
    from dusty.station import admin

    raw = _read_token() if args.token == "-" else args.token
    if not raw:
        return _err("no join token on stdin")
    try:
        token = C.parse_join_token(raw)
    except C.ConfigError as e:
        return _err(str(e))          # never echoes the secret
    path = _config_path(args)
    existing = None
    if path.exists():
        try:
            existing = C.load(path)
        except C.ConfigError as e:
            return _err(str(e))
    channel = args.channel or _ask("Local channel to bridge", admin.DEFAULT_CHANNEL)
    bridge = args.bridge or _ask("Bridge name on the relay (ask your relay operator)", admin.DEFAULT_BRIDGE)
    try:
        cfg = admin.apply_join(token, existing=existing, channel=channel, bridge=bridge,
                               allow_public=args.allow_public, transport=args.transport,
                               tls=not args.no_tls, ca_file=args.ca_file,
                               receive_only=args.receive_only)
        admin.write_config(path, cfg)
    except C.ConfigError as e:
        return _err(str(e))
    secrets = C.write_secret(C.SECRET_RELAY, token.secret)
    if existing is not None and existing.network != token.network:
        print(f"Network name changed from {existing.network!r} to {token.network!r} (from the token).")
    r = cfg.relay
    print(f"Joined relay {r.host}:{r.port} ({r.transport}{', tls' if r.tls else ', no tls'}) "
          f"as network {cfg.network!r}.")
    print(f"Bridging local channel {channel!r} as bridge {bridge!r}.")
    print(f"Wrote {path} and the secret to {secrets} (mode 0600).")
    print("Limits this station enforces on messages from the relay:")
    for line in admin.limits_summary(cfg):
        print(f"  {line}")
    print("Start it with: dusty station run")
    print("The token is checked when the station connects: its log says \"connected to the relay\", "
          "or why not (see `dusty guide troubleshooting`).")
    return 0


def run_leave(args) -> int:
    from dusty import config as C
    from dusty.station import admin

    path = _config_path(args)
    removed = C.delete_secret(C.SECRET_RELAY)
    if path.exists():
        try:
            cfg = C.load(path)
        except C.ConfigError as e:
            return _err(str(e))
        if cfg.relay_enabled:
            admin.write_config(path, admin.leave_config(cfg))
            print(f"Left relay {cfg.relay.host}; the station now runs local only ({path}).")
        else:
            print("Not joined to a relay.")
    print("Removed the relay secret." if removed else "No relay secret was stored.")
    return 0


def run_status(args) -> int:
    import json
    import time

    from dusty import config as C
    from dusty.station import admin
    from dusty.station.state import is_live, read_state, state_path

    try:
        cfg = C.load(_config_path(args))
    except C.ConfigError as e:
        return _err(str(e))
    state = read_state(state_path(cfg))
    if args.json:
        now = time.time()
        r = cfg.relay
        print(json.dumps({
            "network": cfg.network,
            "relay": {"host": r.host, "port": r.port, "transport": r.transport, "tls": r.tls,
                      "transmit": r.transmit},
            "bridges": [{"name": b.name, "channel": b.channel} for b in cfg.bridges],
            "secret_stored": bool(C.get_secret(C.SECRET_RELAY)),
            "live": bool(state and is_live(state, now)),
            "connected": bool(state and is_live(state, now) and (state.get("bus") or {}).get("connected")),
            "tx_last_hour": admin.recent_transmissions(cfg, now),
            "limits": (state or {}).get("limits"),
            "counters": (state or {}).get("counters"),
            "drops_up": (state or {}).get("drops_up"),
            "drops_down": (state or {}).get("drops_down"),
            "notices": (state or {}).get("notices"),
            "last_notices": (state or {}).get("last_notices"),
        }, indent=1, sort_keys=True))
    else:
        print(admin.status_report(cfg, state, relay_only=True))
        if cfg.relay_enabled and not C.get_secret(C.SECRET_RELAY):
            print(f"  warning   no relay secret stored ({C.SECRET_RELAY}); run `dusty relay join` again")
    return 0
