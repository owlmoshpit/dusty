"""The station's persistent memory of transmitted downlinks.

One small interface, two implementations:

- :class:`SqliteStore` for real runs (``cfg.db_path``), so a restart or a
  redelivery can never transmit the same envelope twice, and the rate and
  airtime limits carry over a restart;
- :class:`MemoryStore` for the simulator and unit tests.

The core calls these synchronously; every call is a single small query.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class TxRecord:
    """One released downlink transmission."""

    id: str
    ckey: str
    bridge: str
    at: float          # station clock when released, unix seconds
    airtime_s: float   # estimated time on air charged to the budget


@runtime_checkable
class TxStore(Protocol):
    def record(self, rec: TxRecord) -> None:
        """Remember a transmission (replaces a record with the same id)."""
        ...

    def has_id(self, id: str, since: float) -> bool:
        """True if ``id`` was transmitted at or after ``since``."""
        ...

    def has_ckey(self, ckey: str, since: float) -> bool:
        """True if a message with this content key was transmitted at or after ``since``."""
        ...

    def since(self, since: float) -> list[TxRecord]:
        """Every record at or after ``since``, oldest first."""
        ...

    def prune(self, before: float) -> int:
        """Forget records older than ``before``; returns how many."""
        ...

    def close(self) -> None: ...


class MemoryStore:
    """In-memory :class:`TxStore` (simulator, tests). Lost when the object goes."""

    def __init__(self) -> None:
        self._by_id: dict[str, TxRecord] = {}

    def record(self, rec: TxRecord) -> None:
        self._by_id.pop(rec.id, None)
        self._by_id[rec.id] = rec

    def has_id(self, id: str, since: float) -> bool:
        r = self._by_id.get(id)
        return r is not None and r.at >= since

    def has_ckey(self, ckey: str, since: float) -> bool:
        return any(r.ckey == ckey and r.at >= since for r in self._by_id.values())

    def since(self, since: float) -> list[TxRecord]:
        return sorted((r for r in self._by_id.values() if r.at >= since), key=lambda r: r.at)

    def prune(self, before: float) -> int:
        old = [k for k, r in self._by_id.items() if r.at < before]
        for k in old:
            del self._by_id[k]
        return len(old)

    def close(self) -> None:
        pass


_SCHEMA = """
CREATE TABLE IF NOT EXISTS transmitted (
    id        TEXT PRIMARY KEY,
    ckey      TEXT NOT NULL,
    bridge    TEXT NOT NULL,
    at        REAL NOT NULL,
    airtime_s REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS transmitted_at ON transmitted (at);
CREATE INDEX IF NOT EXISTS transmitted_ckey ON transmitted (ckey);
"""


class SqliteStore:
    """:class:`TxStore` in a SQLite file. Message text is not stored."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.executescript(_SCHEMA)
        self.db.commit()

    def record(self, rec: TxRecord) -> None:
        self.db.execute("INSERT OR REPLACE INTO transmitted (id, ckey, bridge, at, airtime_s) "
                        "VALUES (?,?,?,?,?)", (rec.id, rec.ckey, rec.bridge, rec.at, rec.airtime_s))
        self.db.commit()

    def has_id(self, id: str, since: float) -> bool:
        return self.db.execute("SELECT 1 FROM transmitted WHERE id = ? AND at >= ?",
                               (id, since)).fetchone() is not None

    def has_ckey(self, ckey: str, since: float) -> bool:
        return self.db.execute("SELECT 1 FROM transmitted WHERE ckey = ? AND at >= ? LIMIT 1",
                               (ckey, since)).fetchone() is not None

    def since(self, since: float) -> list[TxRecord]:
        rows = self.db.execute("SELECT id, ckey, bridge, at, airtime_s FROM transmitted "
                               "WHERE at >= ? ORDER BY at", (since,)).fetchall()
        return [TxRecord(*r) for r in rows]

    def prune(self, before: float) -> int:
        n = self.db.execute("DELETE FROM transmitted WHERE at < ?", (before,)).rowcount
        self.db.commit()
        return n

    def close(self) -> None:
        self.db.close()


def read_recent(path: str | Path, since: float) -> list[TxRecord] | None:
    """Read-only look at a station database (for ``dusty station status``).
    None if the file does not exist or is not a station database."""
    p = Path(path)
    if not p.exists():
        return None
    try:
        db = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            rows = db.execute("SELECT id, ckey, bridge, at, airtime_s FROM transmitted "
                              "WHERE at >= ? ORDER BY at", (since,)).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    return [TxRecord(*r) for r in rows]


__all__ = ["MemoryStore", "SqliteStore", "TxRecord", "TxStore", "read_recent"]
