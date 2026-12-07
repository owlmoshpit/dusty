# owner: T6
"""`dusty add cam`: install an optional plugin."""

from __future__ import annotations

from . import stub


def register(subparsers) -> None:
    p = subparsers.add_parser("add", help="install an optional part (cam: the camera plugin)")
    p.add_argument("what", choices=["cam"])
    p.set_defaults(func=stub("add"))
