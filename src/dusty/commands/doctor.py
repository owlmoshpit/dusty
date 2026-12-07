# owner: T5
"""`dusty doctor`: serial permissions, ModemManager, uv, ports in use."""

from __future__ import annotations

from . import stub


def register(subparsers) -> None:
    p = subparsers.add_parser("doctor", help="check this machine: serial access, ModemManager, uv, ports")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=stub("doctor"))
