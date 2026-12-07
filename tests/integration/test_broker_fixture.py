"""The podman mosquitto fixture and MqttBus against a real broker (PLAN §3.1, §5.1).

test_websocket_round_trip is the proof that the stock eclipse-mosquitto:2 image
serves MQTT over WebSocket (PLAN §3.1 marked it [A]).
"""

from __future__ import annotations

import threading
import time
import uuid

import pytest
from dusty import wire
from dusty.bus import BusMessage, MqttBus

pytestmark = pytest.mark.integration

USERS = {"alpha": "pw-alpha", "viewer": "pw-viewer"}


class Inbox:
    def __init__(self):
        self.items: list[BusMessage] = []
        self.cv = threading.Condition()

    def __call__(self, msg):
        with self.cv:
            self.items.append(msg)
            self.cv.notify_all()

    def wait_for(self, pred, timeout=8.0):
        deadline = time.monotonic() + timeout
        with self.cv:
            while not any(pred(m) for m in self.items):
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.cv.wait(left)
            return True


@pytest.fixture(scope="module")
def broker(mosquitto):
    return mosquitto(users=USERS)


def bus(broker, user, transport="tcp", **kw):
    port = broker.ws_port if transport == "websockets" else broker.tcp_port
    return MqttBus(broker.host, port, client_id=f"{user}-{uuid.uuid4().hex[:6]}", username=user,
                   password=USERS.get(user, "nope"), transport=transport, **kw)


@pytest.mark.parametrize("transport", ["tcp", "websockets"])
def test_round_trip(broker, transport):
    a, v = bus(broker, "alpha", transport), bus(broker, "viewer", transport)
    inbox = Inbox()
    v.subscribe("dusty/v1/#", inbox)
    try:
        assert a.connect() and v.connect(), (a.last_error, v.last_error)
        time.sleep(0.2)
        payload = f"hello over {transport}"
        assert a.publish("dusty/v1/up/alpha/chan/x", payload, qos=1)
        assert inbox.wait_for(lambda m: m.payload == payload.encode() and not m.retain)
    finally:
        a.close(), v.close()


def test_websocket_listener_is_the_stock_image(broker):
    assert broker.ws_port is not None
    assert "Websockets support available" in broker.logs()


def test_wrong_password_is_refused(broker):
    b = MqttBus(broker.host, broker.tcp_port, client_id="intruder", username="alpha", password="wrong",
                reconnect_min=5, reconnect_max=5)
    try:
        assert not b.connect(timeout=2.0)
        assert "authori" in b.last_error.lower()
        assert b.publish("dusty/v1/up/alpha/chan/x", b"x") is False
    finally:
        b.close()


def test_retained_status_and_last_will(broker):
    st = bus(broker, "alpha")
    st.set_will("dusty/v1/status/alpha", wire.Status.will().to_bytes())
    onlines = []
    st.on_connect(lambda: onlines.append(st.publish("dusty/v1/status/alpha",
                                                    wire.Status("online", 1, "up").to_bytes(), retain=True, qos=1)))
    assert st.connect()
    late = bus(broker, "viewer")
    inbox = Inbox()
    late.subscribe("dusty/v1/status/+", inbox)
    try:
        assert late.connect()
        assert inbox.wait_for(lambda m: m.retain and wire.Status.from_json(m.payload).state == "online")
        st._client.socket().close()      # an unclean drop: the broker must publish the will
        assert inbox.wait_for(lambda m: wire.Status.from_json(m.payload).state == "offline")
        assert inbox.wait_for(lambda m: not m.retain and wire.Status.from_json(m.payload).state == "online"
                              and len(onlines) >= 2), "the station should come back and republish"
    finally:
        st.close(), late.close()
        cleaner = bus(broker, "alpha")
        cleaner.connect()
        cleaner.publish("dusty/v1/status/alpha", b"", retain=True, qos=1)
        cleaner.close()


def test_payload_size_limit(broker):
    a, v = bus(broker, "alpha"), bus(broker, "viewer")
    inbox = Inbox()
    v.subscribe("dusty/v1/up/alpha/#", inbox)
    try:
        assert a.connect() and v.connect()
        time.sleep(0.2)
        a.publish("dusty/v1/up/alpha/chan/big", b"x" * 1025, qos=1)
        a.publish("dusty/v1/up/alpha/chan/ok", b"x" * 1024, qos=1)
        assert inbox.wait_for(lambda m: m.topic.endswith("/ok"))
        time.sleep(0.3)
        assert not any(m.topic.endswith("/big") for m in inbox.items)
    finally:
        a.close(), v.close()


@pytest.mark.slow
def test_restart_reconnects_and_restores_subscriptions(mosquitto):
    b = mosquitto(users=USERS)
    a, v = bus(b, "alpha", reconnect_min=1, reconnect_max=2), bus(b, "viewer", reconnect_min=1, reconnect_max=2)
    inbox, connects = Inbox(), []
    v.subscribe("dusty/v1/#", inbox)
    v.on_connect(lambda: connects.append(time.monotonic()))
    try:
        assert a.connect() and v.connect()
        b.restart()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (a.is_connected() and v.is_connected() and len(connects) >= 2):
            time.sleep(0.1)
        assert len(connects) >= 2 and a.is_connected()
        time.sleep(0.3)
        a.publish("dusty/v1/up/alpha/chan/x", b"after restart", qos=1)
        assert inbox.wait_for(lambda m: m.payload == b"after restart")
    finally:
        a.close(), v.close()
