# owner: T5
"""`dusty setup`: the wizard that runs doctor, boards, guide, radio flash/config and station init in order."""

from __future__ import annotations

from . import stub


def register(subparsers) -> None:
    p = subparsers.add_parser("setup", help="wizard: pick boards, flash, configure, set up the station")
    p.set_defaults(func=stub("setup"))
