# owner: T2
"""`dusty watch`: read-only view of a relay with the `viewer` login."""

from __future__ import annotations

from . import stub


def register(subparsers) -> None:
    p = subparsers.add_parser("watch", help="read-only view of every network on a relay")
    p.add_argument("--host", help="relay host (default: from station.toml)")
    p.add_argument("--port", type=int, help="default 443")
    p.add_argument("--transport", choices=["websockets", "tcp"], help="default websockets")
    p.add_argument("--no-tls", action="store_true", help="plain connection (local testing only)")
    p.add_argument("--network", help="only this network")
    p.add_argument("--json", action="store_true", help="one JSON object per line")
    p.set_defaults(func=stub("watch"))
