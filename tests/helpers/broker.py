"""pytest wrapper around dusty.testing.broker (which other repos import directly).

    @pytest.mark.integration
    def test_x(mosquitto):
        b = mosquitto(users={"alpha": "pw-a"}, acl=ACL_TEXT)
        ... b.host, b.tcp_port, b.ws_port ...

``mosquitto`` is a module-scoped factory: each call starts a new broker and every
broker it started is removed when the module's tests finish. To share one broker
across a module, call it from a module-scoped fixture of your own.
"""

from __future__ import annotations

import pytest
from dusty.testing.broker import (  # noqa: F401  (re-exported for tests)
    DEFAULT_CONF,
    IMAGE,
    Broker,
    BrokerUnavailable,
    free_port,
    permissive_acl,
    running_broker,
    start_broker,
    why_unavailable,
)


@pytest.fixture(scope="module")
def mosquitto(tmp_path_factory):
    started: list[Broker] = []

    def make(**kwargs) -> Broker:
        reason = why_unavailable()
        if reason:
            pytest.skip(reason)
        b = start_broker(tmp_path_factory.mktemp("mosquitto"), **kwargs)
        started.append(b)
        return b

    yield make
    for b in started:
        try:
            logs = b.logs()
        finally:
            b.stop()
        if logs:
            print(f"--- {b.name} (last lines) ---\n{logs[-1500:]}")
