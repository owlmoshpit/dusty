"""MeshcoreRadio against a mocked meshcore.MeshCore object. No serial port is ever
opened: conftest.no_serial makes the library's serial paths raise."""

from __future__ import annotations

import asyncio

import pytest
from dusty.radio import Radio
from dusty.radio.base import ChannelInfo, ChannelMessage, TelemetryReading
from dusty.radio.meshcore import RECONNECT_ATTEMPTS, MeshcoreRadio, RadioUnavailable
from meshcore import EventType
from meshcore.events import Event

PORT = "/dev/serial/by-id/usb-EXAMPLE-if00"
SELF_INFO = {"name": "BaseStation", "tx_power": 22, "radio_freq": 910.525, "radio_bw": 62.5,
             "radio_sf": 7, "radio_cr": 5, "public_key": "00" * 32}


class FakeCommands:
    def __init__(self, mc):
        self.mc = mc

    async def send_device_query(self):
        self.mc.calls.append(("device_query",))
        if self.mc.device_info is None:
            return Event(EventType.ERROR, {"reason": "unsupported"})
        return Event(EventType.DEVICE_INFO, dict(self.mc.device_info))

    async def send_appstart(self):
        self.mc.calls.append(("appstart",))
        self.mc.self_info = dict(SELF_INFO)
        return Event(EventType.SELF_INFO, dict(SELF_INFO))

    async def get_channel(self, idx):
        self.mc.calls.append(("get_channel", idx))
        if idx in self.mc.slots:
            return Event(EventType.CHANNEL_INFO, {"channel_idx": idx, "channel_name": self.mc.slots[idx]})
        return Event(EventType.ERROR, {"reason": "ERR_CODE_NOT_FOUND"})

    async def set_time(self, val):
        self.mc.calls.append(("set_time", val))
        return Event(EventType.OK, {})

    async def get_stats_core(self):
        self.mc.calls.append(("stats_core",))
        if self.mc.uptime is None:
            return Event(EventType.ERROR, {"reason": "no_event_received"})
        return Event(EventType.STATS_CORE, {"uptime_secs": self.mc.uptime, "battery_mv": 0})

    async def get_stats_packets(self):
        self.mc.calls.append(("stats",))
        return Event(EventType.STATS_PACKETS, {"recv": 5, "sent": self.mc.sent, "flood_tx": 0,
                                               "direct_tx": 0})

    async def send_chan_msg(self, chan, msg, timestamp=None):
        self.mc.calls.append(("send_chan_msg", chan, msg, timestamp))
        if self.mc.send_answer is not None:
            return self.mc.send_answer
        self.mc.sent += 1
        return Event(EventType.OK, {})

    async def send_login_sync(self, contact, pwd, timeout=0, min_timeout=0):
        self.mc.calls.append(("login", contact["adv_name"], pwd))
        return Event(EventType.LOGIN_SUCCESS, {})

    async def req_telemetry_sync(self, contact, timeout=0, min_timeout=0):
        self.mc.calls.append(("telemetry", contact["adv_name"]))
        return [{"channel": 1, "type": "temperature", "value": 20.0}]


class FakeMC:
    """Stands in for a connected meshcore.MeshCore (2.3.8 attribute names)."""

    def __init__(self, slots=None, device_info=None, self_info=None):
        self.calls: list = []
        self.slots = {0: "Public", 1: "", 2: "dusty", 3: "Family"} if slots is None else slots
        self.device_info = {"fw ver": 9, "max_channels": 8, "ver": "v1.19.0", "fw_build": "x"} \
            if device_info is None else device_info
        self.self_info = dict(SELF_INFO) if self_info is None else self_info
        self.sent = 10
        self.uptime: int | None = 100
        self.send_answer = None
        self.is_connected = True
        self.subs: dict = {}
        self.commands = FakeCommands(self)
        self._contacts = {"GardenSensor": {"adv_name": "GardenSensor", "public_key": "ab" * 32}}

    def subscribe(self, event_type, cb, attribute_filters=None):
        self.subs.setdefault(event_type, []).append(cb)
        return (event_type, cb)

    def unsubscribe(self, sub):
        et, cb = sub
        self.subs.get(et, []).remove(cb)

    async def emit(self, event_type, payload):
        for cb in list(self.subs.get(event_type, [])):
            await cb(Event(event_type, payload))

    async def start_auto_message_fetching(self):
        self.calls.append(("auto_fetch",))

    async def stop_auto_message_fetching(self):
        self.calls.append(("stop_fetch",))

    async def disconnect(self):
        self.calls.append(("disconnect",))
        self.is_connected = False

    async def ensure_contacts(self, follow=False):
        return False

    def get_contact_by_name(self, name):
        return self._contacts.get(name)


def run(coro):
    return asyncio.run(coro)


async def started(mc=None, **kw):
    mc = mc or FakeMC()
    events = []

    async def on_event(ev):
        events.append(ev)

    radio = MeshcoreRadio(PORT, mc=mc, clock=lambda: 1765100000.5, **kw)
    await radio.start(on_event)
    return radio, mc, events


def test_it_is_a_radio():
    assert isinstance(MeshcoreRadio(PORT), Radio)


def test_start_probes_every_slot_up_to_max_channels_and_keeps_named_ones():
    async def go():
        radio, mc, _ = await started(FakeMC(slots={0: "Public", 1: "", 2: "dusty", 5: "#Family"},
                                            device_info={"max_channels": 6, "ver": "v1.19.0"}))
        return radio, mc, await radio.channels(), await radio.info()

    radio, mc, chans, info = run(go())
    assert chans == [ChannelInfo(0, "Public"), ChannelInfo(2, "dusty"), ChannelInfo(5, "#Family")]
    assert [c[1] for c in mc.calls if c[0] == "get_channel"] == [0, 1, 2, 3, 4, 5]   # no stop at a gap
    assert info.name == "BaseStation" and (info.freq, info.bw, info.sf, info.cr) == (910.525, 62.5, 7, 5)
    assert info.firmware == "v1.19.0" and info.tx_power == 22
    assert ("auto_fetch",) in mc.calls and radio.connected


def test_old_firmware_without_max_channels_probes_8_and_stops_at_the_first_error():
    async def go():
        radio, mc, _ = await started(FakeMC(slots={0: "Public", 1: "dusty"}, device_info={}))
        return mc, await radio.channels(), radio.max_channels

    mc, chans, maxch = run(go())
    assert maxch == 8 and [c.name for c in chans] == ["Public", "dusty"]
    assert [c[1] for c in mc.calls if c[0] == "get_channel"] == [0, 1, 2]


def test_missing_self_info_triggers_an_appstart():
    async def go():
        radio, mc, _ = await started(FakeMC(self_info={}))
        return mc, await radio.info()

    mc, info = run(go())
    assert ("appstart",) in mc.calls and info.name == "BaseStation"


def test_send_channel_maps_the_name_and_reads_the_sent_counter_around_it():
    async def go():
        radio, mc, _ = await started()
        return mc, await radio.send_channel("DUSTY", "[bravo] Bob: hi")

    mc, res = run(go())
    assert (res.ok, res.reason, res.tx_count_before, res.tx_count_after) == (True, "", 10, 11)
    sends = [c for c in mc.calls if c[0] == "send_chan_msg"]
    assert sends == [("send_chan_msg", 2, "[bravo] Bob: hi", 1765100000)]   # injected clock
    i = mc.calls.index(sends[0])
    assert mc.calls[i - 1] == ("stats",) and mc.calls[i + 1] == ("stats",)


def test_send_channel_refusals():
    async def go():
        radio, mc, _ = await started()
        too_long = await radio.send_channel("dusty", "x" * 131)
        before = len([c for c in mc.calls if c[0] == "get_channel"])
        missing = await radio.send_channel("nope", "hi")
        reprobed = len([c for c in mc.calls if c[0] == "get_channel"]) > before
        mc.send_answer = Event(EventType.ERROR, {"reason": "ERR_CODE_BAD_STATE"})
        err = await radio.send_channel("dusty", "hi")
        mc.send_answer = Event(EventType.ERROR, {"reason": "timeout"})
        tmo = await radio.send_channel("dusty", "hi")
        await radio.stop()
        stopped = await radio.send_channel("dusty", "hi")
        return too_long, missing, reprobed, err, tmo, stopped, mc

    too_long, missing, reprobed, err, tmo, stopped, mc = run(go())
    assert (too_long.ok, too_long.reason) == (False, "too_long")
    assert (missing.ok, missing.reason, reprobed) == (False, "no_such_channel", True)
    assert (err.ok, err.reason) == (False, "radio_error")
    assert (tmo.ok, tmo.reason) == (False, "timeout")
    assert stopped.reason == "not_started"
    assert not [c for c in mc.calls if c[0] == "send_chan_msg" and c[2] == "x" * 131]


def test_send_before_start_is_not_started():
    assert run(MeshcoreRadio(PORT, mc=FakeMC()).send_channel("dusty", "hi")).reason == "not_started"


def test_channel_messages_become_channel_messages():
    async def go():
        radio, mc, events = await started()
        await mc.emit(EventType.CHANNEL_MSG_RECV, {
            "type": "CHAN", "channel_idx": 2, "path_len": 3, "txt_type": 0,
            "sender_timestamp": 1765000000, "text": "Bob: hello there", "SNR": 7.5})
        await mc.emit(EventType.CHANNEL_MSG_RECV, {
            "type": "CHAN", "channel_idx": 0, "path_len": 255, "txt_type": 0,
            "sender_timestamp": 0, "text": "no prefix here"})
        await mc.emit(EventType.CONTACT_MSG_RECV, {"pubkey_prefix": "a1b2c3d4e5f6", "text": "dm",
                                                   "path_len": 255, "sender_timestamp": 2})
        return events

    events = run(go())
    assert events == [
        ChannelMessage(2, "dusty", "Bob", "hello there", 1765000000, 3, 1765100000.5, 7.5, None),
        ChannelMessage(0, "Public", "", "no prefix here", 0, None, 1765100000.5, None, None),
    ]                                                        # the direct message never arrives


def test_message_on_an_unknown_slot_triggers_a_channel_reload():
    async def go():
        radio, mc, events = await started(FakeMC(slots={0: "Public"}, device_info={"max_channels": 2}))
        mc.slots[1] = "dusty"
        await mc.emit(EventType.CHANNEL_MSG_RECV, {"channel_idx": 1, "path_len": 0, "text": "A: x",
                                                   "sender_timestamp": 1})
        await asyncio.sleep(0.01)
        return events, await radio.channels()

    events, chans = run(go())
    assert events[0].channel_name == "" and [c.name for c in chans] == ["Public", "dusty"]


def test_request_readings_logs_in_and_asks_for_telemetry():
    async def go():
        radio, mc, _ = await started()
        got = await radio.request_readings("GardenSensor", "guest-pw")
        missing = await radio.request_readings("NoSuchNode")
        return mc, got, missing

    mc, got, missing = run(go())
    assert isinstance(got, TelemetryReading) and got.node == "GardenSensor"
    assert got.readings == [{"channel": 1, "type": "temperature", "value": 20.0}]
    assert got.heard_at == 1765100000.5 and missing is None
    assert ("login", "GardenSensor", "guest-pw") in mc.calls


def test_stop_unsubscribes_and_disconnects_and_is_idempotent():
    async def go():
        radio, mc, _ = await started()
        await radio.stop()
        await radio.stop()
        return radio, mc

    radio, mc = run(go())
    assert all(not cbs for cbs in mc.subs.values())
    assert ("stop_fetch",) in mc.calls and ("disconnect",) in mc.calls
    assert not radio.connected


def test_connected_follows_the_link():
    async def go():
        radio, mc, _ = await started()
        a = radio.connected
        mc.is_connected = False
        return a, radio.connected

    assert run(go()) == (True, False)


def test_reconnect_reloads_channels():
    async def go():
        radio, mc, _ = await started(FakeMC(slots={0: "Public"}, device_info={"max_channels": 2}))
        mc.slots[1] = "dusty"
        await mc.emit(EventType.CONNECTED, {"connection_info": PORT, "reconnected": True})
        await asyncio.sleep(0.01)
        return await radio.channels()

    assert [c.name for c in run(go())] == ["Public", "dusty"]


def test_factory_gets_the_port_and_auto_reconnect():
    seen = {}

    async def factory(port, **kw):
        seen.update(kw, port=port)
        return FakeMC()

    async def go():
        radio = MeshcoreRadio(PORT, baudrate=115200, mc_factory=factory)
        await radio.start(lambda ev: asyncio.sleep(0))
        await radio.stop()
        return radio

    radio = run(go())
    assert seen["port"] == PORT and seen["auto_reconnect"] is True
    assert seen["max_reconnect_attempts"] == RECONNECT_ATTEMPTS > 1000
    assert radio.mc is None                       # it opened the link, so stop forgets it


@pytest.mark.parametrize("outcome", ["none", "raise"])
def test_no_radio_raises_radio_unavailable(outcome):
    async def factory(port, **kw):
        if outcome == "raise":
            raise ConnectionError("Failed to connect to device")
        return None                               # create_serial's answer when appstart fails

    with pytest.raises(RadioUnavailable):
        run(MeshcoreRadio(PORT, mc_factory=factory).start(lambda ev: asyncio.sleep(0)))


def test_default_factory_is_meshcore_create_serial_which_tests_refuse():
    """The default path really calls MeshCore.create_serial; conftest makes that raise,
    so this proves no test can open a port by accident."""
    with pytest.raises(RadioUnavailable, match="cannot open"):
        run(MeshcoreRadio(PORT).start(lambda ev: asyncio.sleep(0)))


def test_start_and_reconnect_set_the_radio_clock():
    """An ESP32 companion loses its clock when it restarts (seen on a Heltec V3)."""
    async def go():
        radio, mc, _ = await started(FakeMC(slots={0: "Public"}, device_info={"max_channels": 2}))
        await mc.emit(EventType.CONNECTED, {"connection_info": PORT, "reconnected": True})
        await asyncio.sleep(0.01)
        return mc

    assert [c for c in run(go()).calls if c[0] == "set_time"] == [("set_time", 1765100000)] * 2


def test_probe_notices_a_restart_with_the_port_open_and_sets_the_clock_again():
    """A brownout or the reset button restarts an ESP32 companion without closing the
    USB-UART port: no DISCONNECTED event, and its clock is lost (Heltec V3, 2026-12-08)."""
    async def go():
        radio, mc, _ = await started(FakeMC(slots={0: "Public"}, device_info={"max_channels": 2}))
        assert await radio.probe() is True          # first probe: remembers the uptime
        mc.uptime = 130
        assert await radio.probe() is True          # still running: nothing to do
        mc.uptime = 12                              # it restarted
        assert await radio.probe() is True
        return mc

    calls = run(go()).calls
    assert [c for c in calls if c[0] == "set_time"] == [("set_time", 1765100000)] * 2


def test_a_companion_that_stops_answering_counts_as_down():
    async def go():
        radio, mc, _ = await started(FakeMC(slots={0: "Public"}, device_info={"max_channels": 2}))
        mc.uptime = None                            # e.g. stuck in CLI Rescue: no answers
        assert await radio.probe() is False
        assert radio.connected                      # one miss is not enough
        assert await radio.probe() is False
        assert not radio.connected
        mc.uptime = 300
        assert await radio.probe() is True
        assert radio.connected

    run(go())


def test_bridge_ports_lower_rts_then_dtr_after_every_open(monkeypatch):
    """On a USB-UART bridge, DTR up with RTS down holds an ESP32's GPIO0 (the V3's PRG
    button) low. The connection lowers RTS first (DTR down with RTS up would be a reset)."""
    import dusty.radio.meshcore as M

    order = []

    class Ser:
        def __setattr__(self, name, value):
            order.append((name, value))

    class Transport:
        serial = Ser()

    cx = M._bridge_connection(PORT, 115200, 0.1)
    cx.MCSerialClientProtocol(cx).connection_made(Transport())
    assert order[-2:] == [("rts", False), ("dtr", False)]
