"""`dusty sim up|say|down` without a container (owner: T4).

``LiveSim`` runs the real ``Station`` runner on real time against an
``InMemoryBroker`` with the reference ACL; the control socket is real.
tests/sim/test_live_integration.py does the same against podman mosquitto.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import stat
import tempfile
import time
from pathlib import Path

import pytest
from dusty import cli, config, contracts_dir, wire
from dusty.bus import InMemoryBroker
from dusty.commands import sim as simcmd
from dusty.sim import control
from dusty.sim.live import LiveSim, mesh_channels

USERS = {"bravo": "pw-bravo", "relay": "pw-relay"}
DOWN = "dusty/v1/down/bravo/bridge/friends"
FAST_STATION = {"health_every_s": 0.05, "max_idle_s": 0.05}


@pytest.fixture
def short_state(monkeypatch):
    """A short DUSTY_STATE_DIR: AF_UNIX paths are limited to about 107 bytes."""
    d = tempfile.mkdtemp(prefix="ds-")
    monkeypatch.setenv("DUSTY_STATE_DIR", d)
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


def make_cfg(**limits):
    return config.from_dict({
        "network": "bravo",
        "relay": {"host": "127.0.0.1", "port": 18883, "transport": "tcp", "tls": False},
        "bridge": [{"name": "friends", "channel": "dusty"}],
        "limits": {"tx_delay_s": 0.0, "tx_jitter_s": 0.0, **limits},
    })


async def until(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return bool(pred())


def ask(sock, **req):
    return asyncio.to_thread(control.request, sock, req)


def test_live_sim_say_uplink_downlink_status_and_stop(short_state):
    broker = InMemoryBroker(acl=contracts_dir() / "relay" / "acl", users=USERS)
    relay = broker.client("relay", "relay", USERS["relay"])
    inbox = []
    relay.subscribe("dusty/v1/#", inbox.append)
    assert relay.connect()
    bus = broker.client("bravo", "bravo", USERS["bravo"])
    sock = control.socket_path("bravo")
    lines: list[str] = []
    sim = LiveSim(make_cfg(), bus, socket=sock, out=lines.append, station_kwargs=FAST_STATION)
    seen = {}

    async def main():
        task = asyncio.create_task(sim.run())
        await asyncio.wait_for(sim.serving.wait(), 5)
        assert await until(lambda: sim.station.core.radio_state == "up")
        seen["sock_mode"] = stat.S_IMODE(os.stat(sock).st_mode)
        seen["dir_mode"] = stat.S_IMODE(os.stat(sock.parent).st_mode)
        assert (await ask(sock, cmd="ping"))["network"] == "bravo"

        ans = await ask(sock, cmd="say", text="hello from bravo", sender="Bob")
        assert ans["ok"] and ans["channel"] == "dusty" and ans["airtime_s"] > 0
        assert await until(lambda: any(m.topic == "dusty/v1/up/bravo/bridge/friends" for m in inbox))
        seen["up"] = wire.from_json(next(m.payload for m in inbox if "/up/bravo/bridge/" in m.topic))

        now = int(time.time())
        env = wire.Envelope.create("alpha", "friends", "Ann", "hi bravo", now - 1, now)
        relay.publish(DOWN, env.to_bytes(), qos=1)
        assert await until(lambda: sim.radio.sent and sim.users["Bob"].heard)
        # drops, notices and local channels come from the core's hooks, not its counters
        relay.publish(DOWN, env.to_bytes(), qos=1)                        # a redelivery
        relay.publish("dusty/v1/notice/bravo", wire.Notice("overlap", now, other="charlie").to_bytes())
        assert (await ask(sock, cmd="say", text="dinner at six", sender="Bob", channel="Family"))["ok"]
        assert await until(lambda: any("stays in bravo" in x for x in lines)
                           and any("drops" in x for x in lines) and any("notice" in x for x in lines))
        status = await ask(sock, cmd="status")
        seen["status"] = status
        for bad in ({"cmd": "say", "text": "x", "sender": "BaseStation"},
                    {"cmd": "say", "text": "x", "sender": "Bad: name"},
                    {"cmd": "say", "text": "x", "channel": "nope"},
                    {"cmd": "say", "text": "y" * 200},
                    {"cmd": "dance"}):
            ans = await ask(sock, **bad)
            assert ans["ok"] is False and ans["error"], bad
        assert (await ask(sock, cmd="stop"))["ok"]
        await asyncio.wait_for(task, 10)

    asyncio.run(main())
    assert seen["sock_mode"] == 0o600 and seen["dir_mode"] == 0o700
    assert (seen["up"].origin, seen["up"].sender, seen["up"].text) == ("bravo", "Bob", "hello from bravo")
    st = seen["status"]
    assert st["station_sent"] == ["[alpha] Ann: hi bravo"]
    assert st["heard"]["Bob"] == ["BaseStation: [alpha] Ann: hi bravo"]
    assert st["counters"]["transmitted"] == 1 and st["bus_connected"] is True
    assert not sock.exists()                                       # removed on the way out
    assert json.loads(broker.retained["dusty/v1/status/bravo"])["state"] == "offline"
    assert not broker.denied
    text = "\n".join(lines)
    assert 'Bob on #dusty: "hello from bravo"' in text
    assert "station bravo sends it to the relay (bridge friends)" in text
    assert 'station bravo transmits on #dusty: "[alpha] Ann: hi bravo"' in text
    assert 'station bravo drops "Ann: hi bravo": already sent or queued (duplicate)' in text
    assert "station bravo gets a relay notice: overlap with charlie" in text
    assert "stays in bravo: #Family is not a bridged channel" in text


def test_second_sim_up_for_the_same_network_is_refused(short_state):
    broker = InMemoryBroker(acl=contracts_dir() / "relay" / "acl", users=USERS)
    sock = control.socket_path("bravo")

    async def main():
        first = LiveSim(make_cfg(), broker.client("bravo", "bravo", USERS["bravo"]), socket=sock,
                        out=lambda s: None, station_kwargs=FAST_STATION)
        task = asyncio.create_task(first.run())
        await asyncio.wait_for(first.serving.wait(), 5)
        second = LiveSim(make_cfg(), broker.client("bravo2", "bravo", USERS["bravo"]), socket=sock,
                         out=lambda s: None)
        with pytest.raises(control.ControlError, match="already running"):
            await second.run()
        first.stop()
        await asyncio.wait_for(task, 10)

    asyncio.run(main())


def test_stale_socket_is_replaced_and_removed_by_down(short_state, capsys):
    sock = control.socket_path("bravo")
    sock.parent.mkdir(parents=True)
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(sock))
    s.close()                                     # the file stays, nobody listens
    assert control.ping(sock) is None
    assert cli.main(["sim", "down", "--network", "bravo"]) == 0
    assert "removed its stale control socket" in capsys.readouterr().out
    assert not sock.exists()


def test_say_and_down_with_nothing_running(short_state, capsys):
    assert cli.main(["sim", "say", "bravo", "hello"]) == 1
    err = capsys.readouterr().err
    assert "no simulated mesh bravo is running here" in err and "dusty sim up --network bravo" in err
    assert cli.main(["sim", "down"]) == 0
    assert "No `dusty sim up` is running here." in capsys.readouterr().out
    assert cli.main(["sim", "down", "--network", "bravo"]) == 1


def test_socket_path_too_long_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setenv("DUSTY_STATE_DIR", str(tmp_path / ("x" * 120)))
    with pytest.raises(control.ControlError, match="DUSTY_STATE_DIR"):
        control.check_socket_path(control.socket_path("bravo"))


def args(**kw):
    base = {"token": None, "relay": None, "network": None}
    return argparse.Namespace(**{**base, **kw})


SECRET = "s3cret-token-value-0123456789"


def test_resolve_up_from_a_join_token_flags_or_the_environment():
    r = simcmd.resolve_up(args(token=f"dusty1:127.0.0.1:18883:bravo:{SECRET}"), {})
    assert r == {"network": "bravo", "host": "127.0.0.1", "port": 18883, "secret": SECRET}
    r = simcmd.resolve_up(args(network="bravo", relay="127.0.0.1:18883"), {simcmd.TOKEN_ENV: "pw"})
    assert r == {"network": "bravo", "host": "127.0.0.1", "port": 18883, "secret": "pw"}
    r = simcmd.resolve_up(args(network="bravo", relay="hub.example.org", token="pw"), {})
    assert r["port"] == 443
    for bad, why in ((args(), "--token"),
                     (args(token="pw", relay="127.0.0.1:1"), "--network"),
                     (args(token="pw", network="bravo"), "--relay"),
                     (args(token="pw", network="relay", relay="h:1"), "network"),
                     (args(token="pw", network="bravo", relay="h:99999"), "port"),
                     (args(token=f"dusty1:127.0.0.1:18883:bravo:{SECRET}", network="alpha"), "match"),
                     (args(token=f"dusty1:127.0.0.1:18883:bravo:{SECRET}", relay="10.0.0.1:1"), "match"),
                     (args(token="dusty1:broken"), "token")):
        with pytest.raises(ValueError, match=why) as e:
            simcmd.resolve_up(bad, {})
        assert SECRET not in str(e.value)


def test_sim_up_without_a_token_is_a_usage_error(short_state, capsys):
    assert cli.main(["sim", "up", "--network", "bravo", "--relay", "127.0.0.1:18883"]) == 2
    assert "DUSTY_SIM_TOKEN" in capsys.readouterr().err


def test_mesh_channels_include_the_bridge_and_one_local_channel():
    assert mesh_channels(make_cfg()) == ["Public", "dusty", "Family"]
    cfg = config.from_dict({"network": "bravo", "bridge": [{"name": "friends", "channel": "#Family"}]})
    assert mesh_channels(cfg) == ["Public", "#Family"]
