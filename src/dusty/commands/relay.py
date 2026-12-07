# owner: T2
"""`dusty relay join|leave|status`: the station's side of a relay (client only)."""

from __future__ import annotations

from . import group, stub


def register(subparsers) -> None:
    sub = group(subparsers, "relay", "join or leave a relay (the station side)")

    p = sub.add_parser("join", help="store a join token's secret and pick the bridged channel")
    p.add_argument("token", help="dusty1:<host>[:<port>]:<network>:<secret> from the relay operator")
    p.add_argument("--channel", help="local channel to bridge (asked for if omitted)")
    p.add_argument("--bridge", help="relay bridge name (asked for if omitted)")
    p.add_argument("--transport", choices=["websockets", "tcp"], help="override (local testing)")
    p.add_argument("--no-tls", action="store_true", help="plain connection (local testing only)")
    p.add_argument("--config", help="station.toml")
    p.set_defaults(func=stub("relay join"))

    p = sub.add_parser("leave", help="forget the relay and its secret")
    p.add_argument("--config", help="station.toml")
    p.set_defaults(func=stub("relay leave"))

    p = sub.add_parser("status", help="connection, limits and dropped-message counts")
    p.add_argument("--config", help="station.toml")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=stub("relay status"))
