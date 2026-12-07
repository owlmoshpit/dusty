"""`dusty sim up|say|down` as real processes against podman mosquitto (owner: T4).

The broker runs the reference ACL with real logins. There is no relay server
in this repo, so the ``relay`` login is played by the test (publishing a
downlink directly) or by the public ``LoopbackForwarder`` on an ``MqttBus``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from dusty import contracts_dir, wire
from dusty.bus import MqttBus
from dusty.sim import ForwarderAgent, LoopbackForwarder, control

pytestmark = pytest.mark.integration

DUSTY = Path(sys.executable).parent / "dusty"
USERS = {"alpha": "pw-alpha-0123", "bravo": "pw-bravo-0123", "relay": "pw-relay-0123"}


@pytest.fixture(scope="module")
def broker(mosquitto):
    return mosquitto(users=USERS, acl=contracts_dir() / "relay" / "acl")


@pytest.fixture
def state(monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="ds-"))      # short: unix socket paths are limited
    monkeypatch.setenv("DUSTY_STATE_DIR", str(d))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def wait(pred, timeout=15.0, step=0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return bool(pred())


def relay_client(b, inbox=None):
    bus = MqttBus(b.host, b.tcp_port, client_id=f"relay-test-{os.getpid()}", username="relay",
                  password=USERS["relay"])
    if inbox is not None:
        bus.subscribe("dusty/v1/#", inbox.append)
    assert bus.connect(), bus.last_error
    return bus


class SimUp:
    """A `dusty sim up` subprocess; output goes to a file (a full pipe would block it)."""

    def __init__(self, b, network, state_dir, transport="tcp"):
        port = b.tcp_port if transport == "tcp" else b.ws_port
        self.network = network
        self.log = state_dir / f"sim-up-{network}.log"
        env = {**os.environ, "DUSTY_STATE_DIR": str(state_dir), "DUSTY_SIM_TOKEN": USERS[network]}
        self.env = env
        with open(self.log, "w") as out:
            self.proc = subprocess.Popen(
                [str(DUSTY), "sim", "up", "--network", network, "--relay", f"127.0.0.1:{port}",
                 "--transport", transport, "--no-tls"],
                stdout=out, stderr=subprocess.STDOUT, env=env)
        self.sock = control.socket_path(network)

    def status(self) -> dict:
        try:
            return control.request(self.sock, {"cmd": "status"}, timeout=3)
        except control.ControlError:
            return {}

    def wait_online(self):
        ok = wait(lambda: self.status().get("bus_connected") and self.status().get("radio_state") == "up")
        assert ok, self.output()

    def output(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def dusty(self, *argv) -> subprocess.CompletedProcess:
        return subprocess.run([str(DUSTY), *argv], capture_output=True, text=True, env=self.env, timeout=30)

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)


@pytest.mark.parametrize("transport", ["tcp", "websockets"])
def test_sim_up_say_downlink_and_down_against_a_real_broker(broker, state, transport):
    inbox: list = []
    relay = relay_client(broker, inbox)
    sim = SimUp(broker, "bravo", state, transport)
    try:
        sim.wait_online()
        assert wait(lambda: any(m.topic == "dusty/v1/status/bravo" and b'"online"' in m.payload for m in inbox))

        r = sim.dusty("sim", "say", "bravo", "hello from bravo", "--sender", "Bob")
        assert r.returncode == 0, r.stderr
        assert 'Bob on #dusty in bravo: "hello from bravo"' in r.stdout
        assert wait(lambda: any(m.topic == "dusty/v1/up/bravo/bridge/friends" for m in inbox)), sim.output()
        up = wire.from_json(next(m.payload for m in inbox if m.topic == "dusty/v1/up/bravo/bridge/friends"))
        assert (up.origin, up.sender, up.text) == ("bravo", "Bob", "hello from bravo")

        now = int(time.time())
        env = wire.Envelope.create("alpha", "friends", "Ann", "hi bravo", now - 1, now)
        relay.publish("dusty/v1/down/bravo/bridge/friends", env.to_bytes(), qos=1)
        assert wait(lambda: sim.status().get("station_sent") == ["[alpha] Ann: hi bravo"]), sim.output()
        assert wait(lambda: sim.status().get("heard", {}).get("Bob") == ["BaseStation: [alpha] Ann: hi bravo"])

        r = sim.dusty("sim", "down", "--network", "bravo")
        assert r.returncode == 0 and "bravo: stopped" in r.stdout, r.stdout + r.stderr
        assert sim.proc.wait(15) == 0
        assert not sim.sock.exists()
        assert wait(lambda: any(m.topic == "dusty/v1/status/bravo" and b'"offline"' in m.payload for m in inbox))
        out = sim.output()
        assert 'station bravo transmits on #dusty: "[alpha] Ann: hi bravo"' in out
        assert "dusty sim up: bravo stopped." in out
    finally:
        sim.kill()
        relay.close()


def test_two_sim_meshes_talk_through_the_loopback_forwarder_on_a_real_broker(broker, state):
    fw_bus = MqttBus(broker.host, broker.tcp_port, client_id="relay", username="relay",
                     password=USERS["relay"])
    agent = ForwarderAgent(LoopbackForwarder({"friends": ["alpha", "bravo"]}), fw_bus)
    assert agent.start(), fw_bus.last_error
    alpha = SimUp(broker, "alpha", state)
    bravo = SimUp(broker, "bravo", state)
    try:
        alpha.wait_online()
        bravo.wait_online()
        r = alpha.dusty("sim", "say", "alpha", "anyone on bravo?", "--sender", "Ann")
        assert r.returncode == 0, r.stderr
        assert wait(lambda: bravo.status().get("station_sent") == ["[alpha] Ann: anyone on bravo?"]), \
            alpha.output() + bravo.output()
        r = bravo.dusty("sim", "say", "bravo", "yes, here", "--sender", "Bob")
        assert r.returncode == 0, r.stderr
        assert wait(lambda: alpha.status().get("station_sent") == ["[bravo] Bob: yes, here"])
        time.sleep(1.0)                                   # nothing echoes back and forth
        assert bravo.status()["station_sent"] == ["[alpha] Ann: anyone on bravo?"]
        assert alpha.status()["heard"]["Ann"] == ["BaseStation: [bravo] Bob: yes, here"]
        r = alpha.dusty("sim", "down")                    # stops both
        assert r.returncode == 0 and "alpha: stopped" in r.stdout and "bravo: stopped" in r.stdout
        assert alpha.proc.wait(15) == 0 and bravo.proc.wait(15) == 0
        assert agent.published == 2
    finally:
        alpha.kill()
        bravo.kill()
        agent.stop()
