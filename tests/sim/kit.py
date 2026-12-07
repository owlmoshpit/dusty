"""Helpers for the simulator tests: ``from sim.kit import ...`` (owner: T4).

``tests/`` is on sys.path and this directory has no ``__init__.py``, so it
imports as the namespace package ``sim`` (not to be confused with ``dusty.sim``).
"""

from __future__ import annotations

from dusty import topics
from dusty.sim import SimWorld
from dusty.sim import timeline as tl

USERS = {"alpha": ("Ann", "Cat"), "bravo": ("Bob", "Dee"), "charlie": ("Eve", "Fay")}


def world_with(meshes=("alpha", "bravo"), seed: int | str = 1, *, mesh_kw: dict | None = None,
               station_kw: dict | None = None, per_station: dict | None = None,
               forwarder=None) -> SimWorld:
    """Meshes with one station (network = mesh name) and two users each.

    ``mesh_kw`` goes to every ``add_mesh``; ``station_kw`` to every ``add_station``;
    ``per_station[name]`` adds keyword arguments for one station."""
    world = SimWorld(seed=seed, forwarder=forwarder)
    for name in meshes:
        mesh = world.add_mesh(name, **(mesh_kw or {}))
        world.add_station(mesh, **{**(station_kw or {}), **((per_station or {}).get(name, {}))})
        for user in USERS[name]:
            world.add_user(mesh, user)
    return world


def tx_texts(world: SimWorld, network: str | None = None) -> list[str]:
    """Lines the stations put on the air (optionally one network's)."""
    return [e.text for e in world.transmissions(network)]


def bridge_topics(world: SimWorld, kind: str) -> list[str]:
    """Topics of ``kind`` (``topics.UP_BRIDGE`` / ``topics.DOWN_BRIDGE``) the broker accepted."""
    out = []
    for r in world.broker.log:
        if not r.allowed:
            continue
        try:
            if topics.parse(r.topic).kind == kind:
                out.append(r.topic)
        except topics.TopicError:
            pass
    return out


def heard_relayed(radio) -> list[str]:
    """Relayed lines a handheld's screen shows (``BaseStation: [net] ...``)."""
    return [line for line in radio.heard_lines() if "] " in line and ": [" in line]


class FixedJitter:
    """An ``rng`` for ``StationCore`` whose transmit jitter is ``fraction`` of the maximum."""

    def __init__(self, fraction: float):
        self.fraction = fraction

    def uniform(self, a: float, b: float) -> float:
        return a + self.fraction * (b - a)


__all__ = ["FixedJitter", "USERS", "bridge_topics", "heard_relayed", "tl", "tx_texts", "world_with"]
