"""Top-level ``dusty`` commands, one module each. Owner of this file: T1.

Contract for a command module (and for a plugin's register):

    def register(subparsers) -> None:
        p = subparsers.add_parser("name", help="one line for `dusty --help`")
        p.add_argument(...)
        p.set_defaults(func=run)        # run(args: argparse.Namespace) -> int | None

- ``register`` must be cheap: no network, no hardware, and no heavy imports
  (import meshcore, paho, etc. inside ``run``).
- ``run`` returns the exit code (None means 0). Async work uses ``asyncio.run``
  inside ``run``.
- Commands with sub-commands use :func:`group`; ``dusty <name>`` alone then
  prints that group's help.
"""

from __future__ import annotations

import argparse
import sys
from typing import Callable

NOT_IMPLEMENTED_EXIT = 2


def stub(command: str) -> Callable[[argparse.Namespace], int]:
    """A ``func`` that says the command is not built yet and exits 2."""

    def run(args: argparse.Namespace) -> int:
        print(f"dusty {command}: not implemented yet", file=sys.stderr)
        return NOT_IMPLEMENTED_EXIT

    return run


def group(subparsers, name: str, help: str, description: str | None = None):
    """Add a command with its own sub-commands; returns the new subparsers object."""
    p = subparsers.add_parser(name, help=help, description=description or help)

    def show_help(args: argparse.Namespace) -> int:
        p.print_help()
        return 0

    p.set_defaults(func=show_help)
    return p.add_subparsers(title="commands", metavar="<command>", dest=f"{name}_command")
