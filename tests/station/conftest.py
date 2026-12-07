"""Fixtures for the station tests (owner: T2). Helpers live in ``station.kit``.

``no_serial`` (autouse) makes every way the meshcore library could open a serial
port raise, so no station test can ever touch a real radio.
"""

from __future__ import annotations

import pytest
from station.kit import Clock


@pytest.fixture(autouse=True)
def no_serial(monkeypatch):
    import meshcore
    import serial
    import serial_asyncio_fast

    def refuse(*args, **kwargs):
        raise AssertionError("a station test tried to open a serial port")

    async def refuse_async(*args, **kwargs):
        refuse()

    monkeypatch.setattr(meshcore.MeshCore, "create_serial", classmethod(refuse_async))
    monkeypatch.setattr(serial_asyncio_fast, "create_serial_connection", refuse_async)
    monkeypatch.setattr(serial, "Serial", refuse)
    monkeypatch.setattr(serial, "serial_for_url", refuse)


@pytest.fixture
def clock():
    return Clock()
