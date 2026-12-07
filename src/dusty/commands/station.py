# owner: T2
"""`dusty station init|run|status|install-service`: the base station."""

from __future__ import annotations

from . import group, stub


def register(subparsers) -> None:
    sub = group(subparsers, "station", "the base station: radio <-> relay")

    p = sub.add_parser("init", help="write station.toml (network name, serial port, channels)")
    p.add_argument("--network", help="your network's public name, e.g. alpha")
    p.add_argument("--port", help="/dev/serial/by-id/... of the base radio")
    p.add_argument("--config", help="where to write it (default: ~/.config/dusty/station.toml)")
    p.set_defaults(func=stub("station init"))

    p = sub.add_parser("run", help="run the station in the foreground")
    p.add_argument("--config", help="station.toml (default: ~/.config/dusty/station.toml)")
    p.add_argument("--fake", help="FakeRadio script (JSON) instead of the USB radio")
    p.set_defaults(func=stub("station run"))

    p = sub.add_parser("status", help="what the station heard, sent and dropped")
    p.add_argument("--config", help="station.toml")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=stub("station status"))

    p = sub.add_parser("install-service", help="write a systemd user unit for the station")
    p.add_argument("--config", help="station.toml")
    p.set_defaults(func=stub("station install-service"))
