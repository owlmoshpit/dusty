# owner: T6
"""`dusty guide <board>`: per-board instructions, the same text as the site."""

from __future__ import annotations

from . import stub


def register(subparsers) -> None:
    p = subparsers.add_parser("guide", help="show the guide for a board (same text as the site)")
    p.add_argument("board", nargs="?", help="board id from `dusty boards`; omit to list pages")
    p.set_defaults(func=stub("guide"))
