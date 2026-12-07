# owner: T5
"""Hardware-in-the-loop tests against one companion radio.

Skipped unless DUSTY_HIL_PORT is set (tests/conftest.py). Use a spare radio flashed
with companion firmware and configured with `dusty radio config`, never a radio
another program uses:

    DUSTY_HIL_PORT=/dev/serial/by-id/usb-EXAMPLE-if00 .venv/bin/python -m pytest -m hil tests/hil

Safety: the port is refused (the test fails, nothing is opened) when it is in use by
any process, or protected through DUSTY_PROTECTED_PORTS or ``protected_ports`` in the
real ~/.config/dusty/radio.toml (``$XDG_CONFIG_HOME/dusty`` when set). The test session
points DUSTY_CONFIG_DIR at a temp dir, so that file is read directly here.

Other settings:
  DUSTY_HIL_CHANNEL        private channel to send on (default: dusty); it must already
                           exist on the radio
  DUSTY_HIL_ALLOW_PUBLIC=1 allow sending on the Public channel (off by default: a test
                           message on Public reaches everyone in range)
  DUSTY_HIL_RECEIVE_S      how long test_hil_receive waits (default: 60)
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.hil


def _real_radio_toml() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "dusty" / "radio.toml"


@pytest.fixture
def hil_port() -> str:
    from dusty.radiosetup import ports as P
    port = os.environ["DUSTY_HIL_PORT"]
    try:
        protected = P.protected_ports(config_path=_real_radio_toml())
    except P.PortConfigError as e:
        pytest.fail(f"cannot read the protected port list: {e}")
    chk = P.check_port(port, env=P.PortEnv(protected=protected))
    if not chk.ok:
        pytest.fail("refusing DUSTY_HIL_PORT: " + "; ".join(chk.errors))
    return port


def _channel_name() -> str:
    return os.environ.get("DUSTY_HIL_CHANNEL", "dusty")


async def _connect(port: str):
    from dusty.radiosetup import companion as C
    return await C.connect(port)


async def _find_channel(mc, name: str) -> int:
    from dusty.radiosetup import companion as C
    info = await C.device_info(mc)
    chans = await C.read_channels(mc, int(info.get("max_channels") or 8))
    for ch in chans:
        if ch.name.casefold() == name.casefold():
            public = ch.idx == 0 or ch.name.casefold() == "public"
            if public and os.environ.get("DUSTY_HIL_ALLOW_PUBLIC") != "1":
                pytest.fail(f"channel {name!r} is the Public channel; set DUSTY_HIL_ALLOW_PUBLIC=1 "
                            "if you really mean to send there")
            return ch.idx
    pytest.skip(f"channel {name!r} is not on the radio; run `dusty radio config --channel {name}` "
                "or set DUSTY_HIL_CHANNEL")


def test_hil_info(hil_port):
    from dusty.radiosetup.configure import radio_info
    info = radio_info(hil_port, kind="companion")
    assert info["kind"] == "companion"
    assert info["name"] and info["max_channels"] >= 1
    assert info["radio"]["freq"] > 100
    print(f"\nradio: {info['name']}, firmware {info['firmware']}, {info['radio']}")


def test_hil_send_channel(hil_port):
    from meshcore.events import EventType

    async def go() -> tuple[int, int]:
        mc = await _connect(hil_port)
        try:
            idx = await _find_channel(mc, _channel_name())
            before = (await mc.commands.get_stats_packets()).payload["sent"]
            ev = await mc.commands.send_chan_msg(idx, f"dusty hil test {int(time.time())}")
            assert ev.type != EventType.ERROR, ev.payload
            after = before
            for _ in range(20):
                await asyncio.sleep(0.5)
                after = (await mc.commands.get_stats_packets()).payload["sent"]
                if after > before:
                    break
            return before, after
        finally:
            await mc.disconnect()

    before, after = asyncio.run(go())
    assert after > before, f"sent counter did not rise ({before} -> {after})"


@pytest.mark.slow
def test_hil_receive(hil_port):
    from meshcore.events import EventType
    wait = float(os.environ.get("DUSTY_HIL_RECEIVE_S", "60"))

    async def go():
        mc = await _connect(hil_port)
        try:
            idx = await _find_channel(mc, _channel_name())
            print(f"\nSend a message on channel {_channel_name()!r} from another node within "
                  f"{wait:.0f} s ...", flush=True)
            got: asyncio.Queue = asyncio.Queue()
            sub = mc.subscribe(EventType.CHANNEL_MSG_RECV, got.put_nowait,
                               attribute_filters={"channel_idx": idx})
            await mc.start_auto_message_fetching()
            try:
                return await asyncio.wait_for(got.get(), timeout=wait)
            except asyncio.TimeoutError:
                return None
            finally:
                mc.unsubscribe(sub)
                await mc.stop_auto_message_fetching()
        finally:
            await mc.disconnect()

    ev = asyncio.run(go())
    assert ev is not None, "no channel message arrived"
    assert ev.payload.get("text")
