"""Shared pytest setup. Owner: T1 (other tasks: ask before changing).

Markers (registered in pyproject.toml):
  integration  needs podman and the local eclipse-mosquitto:2 image; skipped otherwise,
               unless DUSTY_REQUIRE_INTEGRATION=1 (CI), which turns a skip into an error
  hil          needs a radio; skipped unless DUSTY_HIL_PORT is set
  slow         takes more than a few seconds

Isolation: pytest_configure points DUSTY_CONFIG_DIR / DUSTY_STATE_DIR / DUSTY_CACHE_DIR at a
session temp dir and sets DUSTY_NO_PLUGINS=1 before anything runs; the autouse
``isolated_dirs`` fixture then gives each test its own dirs under tmp_path.

Fixtures: ``mosquitto`` (tests/helpers/broker.py), ``isolated_dirs`` (below).
"""

from __future__ import annotations

import os
import shutil
import tempfile

import pytest
from dusty.testing.broker import why_unavailable
from helpers.broker import mosquitto  # noqa: F401  (registers the fixture)

_SESSION_DIR: str | None = None


def pytest_configure(config):
    """Isolate the whole session before any fixture (of any scope) or import-time code runs:
    dusty's config, state and cache dirs point into a throwaway directory, plugins are off,
    and no relay or viewer secret leaks in from the environment."""
    global _SESSION_DIR
    _SESSION_DIR = tempfile.mkdtemp(prefix="dusty-pytest-")
    for var, sub in (("DUSTY_CONFIG_DIR", "config"), ("DUSTY_STATE_DIR", "state"),
                     ("DUSTY_CACHE_DIR", "cache")):
        os.environ[var] = os.path.join(_SESSION_DIR, sub)
    os.environ["DUSTY_NO_PLUGINS"] = "1"
    for var in ("DUSTY_RELAY_SECRET", "DUSTY_VIEWER_PASSWORD"):
        os.environ.pop(var, None)


def pytest_unconfigure(config):
    if _SESSION_DIR:
        shutil.rmtree(_SESSION_DIR, ignore_errors=True)


def pytest_collection_modifyitems(config, items):
    hil_port = os.environ.get("DUSTY_HIL_PORT")
    needs_broker = any(item.get_closest_marker("integration") for item in items)
    broker_reason = why_unavailable() if needs_broker else None
    if broker_reason and os.environ.get("DUSTY_REQUIRE_INTEGRATION"):
        raise pytest.UsageError(f"DUSTY_REQUIRE_INTEGRATION is set but {broker_reason}")
    for item in items:
        if item.get_closest_marker("hil") and not hil_port:
            item.add_marker(pytest.mark.skip(reason="hardware test: set DUSTY_HIL_PORT to run"))
        if item.get_closest_marker("integration") and broker_reason:
            item.add_marker(pytest.mark.skip(reason=broker_reason))


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Point every dusty path (config, secrets, state, cache) into tmp_path, so no test
    can read or write the real ~/.config/dusty. Returns the config dir."""
    cfg = tmp_path / "dusty-config"
    monkeypatch.setenv("DUSTY_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("DUSTY_STATE_DIR", str(tmp_path / "dusty-state"))
    monkeypatch.setenv("DUSTY_CACHE_DIR", str(tmp_path / "dusty-cache"))
    monkeypatch.setenv("DUSTY_NO_PLUGINS", "1")
    for var in ("DUSTY_RELAY_SECRET", "DUSTY_VIEWER_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    return cfg
