"""wire.py behaviour beyond the golden vectors."""

from __future__ import annotations

import json

import pytest
from dusty import wire


def env(**kw):
    args = dict(origin="bravo", bridge="friends", sender="Bob", text="at the trailhead",
                sent_at=1765100000, heard_at=1765100002, hops=1)
    args.update(kw)
    return wire.Envelope.create(**args)


def test_to_json_is_compact_in_field_order_and_keeps_utf8():
    s = wire.to_json(env(sender="Jörg", text="grüß 👋"))
    assert s.startswith('{"v":1,"id":"') and '"sender":"Jörg"' in s and "👋" in s
    assert list(json.loads(s)) == ["v", "id", "ckey", "origin", "bridge", "sender", "text",
                                   "sent_at", "heard_at", "hops"]


def test_zero_sent_at_is_kept_raw_in_the_envelope():
    e = env(sent_at=0, heard_at=1765100017)
    assert e.sent_at == 0
    assert e.id == wire.message_id("bravo", "friends", "Bob", 1765100010, "at the trailhead", 1765100017)


def test_relay_origin_check_detects_a_forged_origin():
    e = env()
    assert e.with_origin("bravo").expected_id() == e.id
    forged = e.with_origin("alpha")          # what the relay does with topic up/alpha/...
    assert forged.expected_id() != forged.id
    with pytest.raises(wire.WireError):
        wire.validate(forged)


def test_from_json_rejects_lone_surrogates_and_oversize():
    good = json.loads(wire.to_json(env()))
    good["text"] = "\ud800"
    with pytest.raises(wire.WireError):
        wire.from_json(json.dumps(good), verify_ids=False)
    with pytest.raises(wire.WireError):
        wire.from_json(b"{" + b" " * 1100 + b"}")
    with pytest.raises(wire.WireError):
        wire.from_json(b"\xff\xfe")


def test_text_limit_is_in_bytes():
    env(text="é" * 200)  # 400 bytes: fine
    with pytest.raises(wire.WireError):
        env(text="é" * 201)


def test_format_on_air_truncates_and_keeps_marker():
    s = wire.format_on_air(env(text="x" * 300))
    assert len(s.encode()) == 130 and s.startswith("[bravo] Bob: ") and s.endswith("..")
    assert wire.format_on_air(env(sender="")) == "[bravo] at the trailhead"


def test_truncate_rejects_tiny_limits():
    with pytest.raises(ValueError):
        wire.truncate_utf8("abc", 1)


def test_status_round_trip_and_will():
    s = wire.Status("online", 1765100000, "up")
    assert wire.Status.from_json(s.to_json()) == s
    assert json.loads(wire.Status.will().to_json()) == {"state": "offline", "at": 0, "radio": "unknown", "v": 1}
    with pytest.raises(wire.WireError):
        wire.Status("sleeping", 1).to_json()
    assert wire.Status.from_json('{"v":1,"state":"online","at":5}').radio == "unknown"


def test_notice_unknown_kind_reads_as_info_but_cannot_be_sent():
    n = wire.Notice.from_json('{"v":1,"kind":"future_kind","at":1,"detail":"x","new_key":2}')
    assert n.kind == "info"
    with pytest.raises(wire.WireError):
        wire.Notice("future_kind", 1).to_json()
    n = wire.Notice("overlap", 1765100100, bridge="friends", other="bravo")
    assert wire.Notice.from_json(n.to_bytes()) == n
    with pytest.raises(wire.WireError):
        wire.Notice("info", 1, detail="x" * 201).to_json()


def test_view_and_sensor_messages():
    v = wire.ViewMessage("alpha", "Family", "Ann", "hi", 1765100000, 1765100001, 0)
    assert wire.ViewMessage.from_json(v.to_json()) == v
    s = wire.SensorMessage("alpha", "GardenSensor", [{"channel": 1, "type": "temperature", "value": 21.5}],
                           1765100000)
    assert wire.SensorMessage.from_json(s.to_bytes()) == s
    with pytest.raises(wire.WireError):
        wire.SensorMessage("alpha", "x", [{"value": 1}], 1).to_json()
    with pytest.raises(wire.WireError):
        wire.ViewMessage("viewer", "Family", "Ann", "hi", 1, 1).to_json()
