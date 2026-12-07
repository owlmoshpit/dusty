"""Transmitted-id stores: SQLite for real runs, memory for the simulator."""

from __future__ import annotations

import os

import pytest
from dusty.station import MemoryStore, SqliteStore, TxRecord, TxStore
from dusty.station.store import read_recent
from station.kit import DOWN, T0, drain, env, make_core, transmits


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    s = MemoryStore() if request.param == "memory" else SqliteStore(tmp_path / "s.db")
    yield s
    s.close()


def test_store_contract(store):
    assert isinstance(store, TxStore)
    store.record(TxRecord("a" * 16, "c" * 16, "friends", T0, 0.3))
    store.record(TxRecord("b" * 16, "d" * 16, "friends", T0 + 10, 0.4))
    assert store.has_id("a" * 16, T0) and not store.has_id("a" * 16, T0 + 1)
    assert store.has_ckey("d" * 16, T0 + 5) and not store.has_ckey("e" * 16, 0)
    assert [r.id for r in store.since(T0 + 1)] == ["b" * 16]
    assert store.prune(T0 + 5) == 1
    assert [r.id for r in store.since(0)] == ["b" * 16]


def test_restart_dedup_with_sqlite(tmp_path, clock):
    """A redelivered envelope is not transmitted again after the station restarts."""
    db = tmp_path / "station-alpha.db"
    e = env(sent_at=T0 - 2, heard_at=T0)
    core = make_core(clock, store=SqliteStore(db))
    core.on_downlink(DOWN, e.to_bytes())
    assert len(transmits([a for _, a in drain(core, clock, T0 + 30)])) == 1
    core.store.close()

    clock.t = T0 + 60
    again = make_core(clock, store=SqliteStore(db))
    again.on_downlink(DOWN, env(sent_at=T0 - 2, heard_at=clock()).to_bytes())   # same id
    assert transmits([a for _, a in drain(again, clock, T0 + 120)]) == []
    assert again.drops_down["duplicate"] == 1


def test_sqlite_store_keeps_no_message_text(tmp_path, clock):
    db = tmp_path / "station-alpha.db"
    core = make_core(clock, store=SqliteStore(db))
    core.on_downlink(DOWN, env(text="a secret picnic spot").to_bytes())
    drain(core, clock, T0 + 30)
    core.store.close()
    assert b"picnic" not in db.read_bytes()


def test_read_recent_is_read_only(tmp_path):
    db = tmp_path / "x.db"
    assert read_recent(db, 0) is None
    s = SqliteStore(db)
    s.record(TxRecord("a" * 16, "c" * 16, "friends", T0, 0.3))
    s.close()
    os.chmod(db, 0o400)
    try:
        assert [r.id for r in read_recent(db, 0)] == ["a" * 16]
    finally:
        os.chmod(db, 0o600)
