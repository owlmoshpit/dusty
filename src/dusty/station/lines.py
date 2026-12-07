"""Camera lines (``contracts/mesh/lines.toml``): the station keeps them off the bridge.

A channel text that matches one of the ``uplink.*.pattern`` regexes is a dusty
camera reporting in. It is published view-only and never relayed (PLAN §3.5).
"""

from __future__ import annotations

import functools
import re
import tomllib
from pathlib import Path

from .. import contracts_dir


def load_uplink_patterns(path: str | Path | None = None) -> tuple[re.Pattern, ...]:
    """Compile every ``[uplink.<name>] pattern`` from lines.toml (default: the contract)."""
    p = Path(path) if path else contracts_dir() / "mesh" / "lines.toml"
    doc = tomllib.loads(p.read_text())
    out = []
    for name, entry in sorted(doc.get("uplink", {}).items()):
        pat = entry.get("pattern") if isinstance(entry, dict) else None
        if isinstance(pat, str) and pat:
            out.append(re.compile(pat))
    return tuple(out)


@functools.lru_cache(maxsize=1)
def default_patterns() -> tuple[re.Pattern, ...]:
    return load_uplink_patterns()


def is_camera_line(text: str, patterns: tuple[re.Pattern, ...] | None = None) -> bool:
    pats = default_patterns() if patterns is None else patterns
    return any(p.match(text) for p in pats)


__all__ = ["default_patterns", "is_camera_line", "load_uplink_patterns"]
