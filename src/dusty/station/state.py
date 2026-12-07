"""The station's state file: what ``dusty station status`` and ``dusty relay status`` read.

The runner rewrites it atomically every few seconds and once more on a clean stop
(``running: false``). It sits next to the station database:
``station-<network>.db`` -> ``station-<network>.state.json``. Reading it never
touches the radio or the broker.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from ..config import StationConfig

STATE_VERSION = 1
STALE_AFTER_S = 60.0   # a "running" state older than this means the station died


def state_path(cfg: StationConfig) -> Path:
    db = cfg.db_path
    return db.with_name(db.stem + ".state.json")


def write_state(path: str | Path, data: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump({"v": STATE_VERSION, **data}, fh, indent=1, sort_keys=True, default=str)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def read_state(path: str | Path) -> dict | None:
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, ValueError):
        return None


def is_live(state: dict, now: float) -> bool:
    """True if the state says the station is running and was updated recently."""
    return bool(state.get("running")) and now - float(state.get("updated_at", 0)) <= STALE_AFTER_S


__all__ = ["STALE_AFTER_S", "is_live", "read_state", "state_path", "write_state"]
