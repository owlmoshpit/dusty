# owner: T4
"""`dusty sim demo|up|down|say`: simulated meshes, no hardware."""

from __future__ import annotations

from . import group, stub


def register(subparsers) -> None:
    sub = group(subparsers, "sim", "simulated meshes talking through a relay (no hardware)")

    p = sub.add_parser("demo", help="two simulated meshes and a scripted conversation")
    p.set_defaults(func=stub("sim demo"))

    p = sub.add_parser("up", help="start a simulated mesh with its own station")
    p.add_argument("--network", required=True, help="network name, e.g. bravo")
    p.add_argument("--relay", required=True, help="host:port of the relay broker")
    p.set_defaults(func=stub("sim up"))

    p = sub.add_parser("down", help="stop simulated meshes started with `sim up`")
    p.add_argument("--network", help="only this one")
    p.set_defaults(func=stub("sim down"))

    p = sub.add_parser("say", help="a node in a simulated mesh sends a channel message")
    p.add_argument("network")
    p.add_argument("text")
    p.add_argument("--sender", default="SimUser")
    p.add_argument("--channel", default="dusty")
    p.set_defaults(func=stub("sim say"))
