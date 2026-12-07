"""CLI plugins: other packages add top-level ``dusty`` commands through entry points.

In the plugin's pyproject.toml::

    [project.entry-points."dusty.plugins"]
    cam = "dusty_cam.plugin"            # a module with register(subparsers)
    # or: cam = "dusty_cam.plugin:register"

``register(subparsers)`` adds one parser per command and sets ``func`` (see
``dusty.commands``). A plugin that fails to load prints one warning and the
rest of the CLI keeps working. ``DUSTY_NO_PLUGINS=1`` skips plugins entirely.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Iterable

GROUP = "dusty.plugins"


@dataclass(frozen=True)
class PluginStatus:
    name: str
    value: str
    ok: bool
    error: str = ""


def discover() -> list[EntryPoint]:
    if os.environ.get("DUSTY_NO_PLUGINS"):
        return []
    return sorted(entry_points(group=GROUP), key=lambda ep: ep.name)


def load_plugins(subparsers, eps: Iterable[EntryPoint] | None = None,
                 warn=lambda msg: print(msg, file=sys.stderr)) -> list[PluginStatus]:
    """Call every plugin's ``register(subparsers)``. Never raises."""
    out = []
    for ep in discover() if eps is None else eps:
        try:
            obj = ep.load()
            register = obj if callable(obj) else getattr(obj, "register", None)
            if register is None:
                raise TypeError("entry point has no register(subparsers)")
            register(subparsers)
            out.append(PluginStatus(ep.name, ep.value, True))
        except Exception as e:  # noqa: BLE001 - one bad plugin must not break dusty
            warn(f"dusty: plugin {ep.name!r} ({ep.value}) failed to load: {type(e).__name__}: {e}")
            out.append(PluginStatus(ep.name, ep.value, False, f"{type(e).__name__}: {e}"))
    return out


__all__ = ["GROUP", "PluginStatus", "discover", "load_plugins"]
