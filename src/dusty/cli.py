"""The ``dusty`` command line. Owner: T1 (frozen).

Top-level commands come from ``dusty.commands.<name>`` modules (fixed list
below) and from ``dusty.plugins`` entry points (``dusty cam``, ``dusty relayd``
...). Each module exposes ``register(subparsers)``; see docs/design/interfaces.md.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import sys

from . import __version__
from .plugins import load_plugins

# Order here is the order in `dusty --help`.
COMMANDS = ("setup", "doctor", "boards", "guide", "radio", "station", "relay", "watch", "sim", "add")

DESCRIPTION = """\
dusty links MeshCore LoRa meshes over the Internet: pick and flash radios,
run a base station, and bridge one channel with other meshes through a relay.

Start with `dusty setup`, or try it without hardware: `dusty sim demo`."""


def build_parser(plugins: bool = True) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dusty", description=DESCRIPTION,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"dusty {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(title="commands", metavar="<command>", dest="command")
    for name in COMMANDS:
        importlib.import_module(f"dusty.commands.{name}").register(sub)
    if plugins:
        load_plugins(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 0
    try:
        rc = func(args)
    except KeyboardInterrupt:
        return 130
    return 0 if rc is None else int(rc)


if __name__ == "__main__":
    sys.exit(main())
