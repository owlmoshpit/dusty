# owner: T5
"""`dusty boards`: the board catalog (catalog/boards.toml)."""

from __future__ import annotations

from . import stub


def register(subparsers) -> None:
    p = subparsers.add_parser("boards", help="list supported boards and what each can do")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=stub("boards"))
