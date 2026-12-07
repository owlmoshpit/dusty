"""Replay contracts/vectors/relay_*.json against dusty's code (PLAN §5.1 "contract vectors")."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from dusty import contracts_dir, topics, wire

VEC = contracts_dir() / "vectors"


def load(name):
    return json.loads((VEC / name).read_text(encoding="utf-8"))


def test_vectors_are_current():
    """generate.py --check: the JSON files are exactly what the generator writes."""
    r = subprocess.run([sys.executable, str(VEC / "generate.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("case", load("relay_ids.json")["cases"], ids=lambda c: c["description"])
def test_ids(case):
    i, e = case["input"], case["expect"]
    assert wire.effective_sent_at(i["sent_at"], i["heard_at"]) == e["ts"]
    assert wire.message_id(i["origin"], i["bridge"], i["sender"], i["sent_at"], i["text"], i["heard_at"]) == e["id"]
    assert wire.content_key(i["sender"], i["sent_at"], i["text"], i["heard_at"]) == e["ckey"]
    env = wire.Envelope.create(i["origin"], i["bridge"], i["sender"], i["text"], i["sent_at"], i["heard_at"])
    assert (env.id, env.ckey) == (e["id"], e["ckey"])


@pytest.mark.parametrize("case", load("relay_marker.json")["cases"], ids=lambda c: repr(c["text"])[:40])
def test_marker(case):
    assert wire.has_marker(case["text"]) is case["marker"]


def test_marker_regex_is_the_contract_regex():
    assert wire.MARKER_RE.pattern == load("relay_marker.json")["regex"]


@pytest.mark.parametrize("case", load("relay_truncate.json")["cases"],
                         ids=lambda c: f"{len(c['input'])}ch-{c['max_bytes']}")
def test_truncate(case):
    got = wire.truncate_utf8(case["input"], case["max_bytes"])
    assert got == case["expect"]
    assert len(got.encode("utf-8")) == case["expect_bytes"] <= case["max_bytes"]


@pytest.mark.parametrize("case", load("relay_on_air.json")["cases"], ids=lambda c: c["description"])
def test_on_air(case):
    i = case["input"]
    env = wire.Envelope.create(i["origin"], "friends", i["sender"], i["text"], 1765100000, 1765100001)
    got = wire.format_on_air(env)
    assert got == case["expect"]
    assert len(got.encode("utf-8")) == case["expect_bytes"] <= wire.MAX_ON_AIR_BYTES
    assert wire.has_marker(got)


@pytest.mark.parametrize("case", load("relay_parse_channel_text.json")["cases"], ids=lambda c: repr(c["raw"])[:30])
def test_parse_channel_text(case):
    assert wire.parse_channel_text(case["raw"]) == (case["sender"], case["text"])


ENVELOPES = load("relay_envelopes.json")


@pytest.mark.parametrize("case", ENVELOPES["valid"] + ENVELOPES["tolerated"], ids=lambda c: c["description"])
def test_valid_envelopes_round_trip_byte_exact(case):
    env = wire.from_json(json.dumps(case["payload"], ensure_ascii=False))
    assert wire.to_json(env) == case["canonical"]
    assert wire.from_json(case["canonical"].encode("utf-8")) == env


@pytest.mark.parametrize("case", ENVELOPES["invalid"], ids=lambda c: c["description"])
def test_invalid_envelopes_are_rejected(case):
    with pytest.raises(wire.WireError):
        wire.from_json(json.dumps(case["payload"], ensure_ascii=False))


TOPICS = load("relay_topics.json")
BUILDERS = {"status": lambda n, _: topics.status(n), "up_bridge": topics.up_bridge, "up_chan": topics.up_chan,
            "up_sensor": topics.up_sensor, "down_bridge": topics.down_bridge, "notice": lambda n, _: topics.notice(n)}


@pytest.mark.parametrize("case", TOPICS["build"], ids=lambda c: c["kind"])
def test_topic_builders_and_parse(case):
    t = BUILDERS[case["kind"]](case["network"], case["name"])
    assert t == case["topic"]
    parsed = topics.parse(t)
    assert (parsed.kind, parsed.network) == (case["kind"], case["network"])
    assert parsed.name == (topics.slug(case["name"]) if case["kind"] in ("up_chan", "up_sensor") else case["name"])


@pytest.mark.parametrize("name", TOPICS["bad_network_names"])
def test_bad_network_names(name):
    with pytest.raises(topics.TopicError):
        topics.check_network_name(name)


@pytest.mark.parametrize("name", TOPICS["good_network_names"])
def test_good_network_names(name):
    assert topics.check_network_name(name) == name


@pytest.mark.parametrize("topic", TOPICS["parse_invalid"])
def test_parse_invalid(topic):
    with pytest.raises(topics.TopicError):
        topics.parse(topic)


@pytest.mark.parametrize("case", TOPICS["matches"], ids=lambda c: f"{c['pattern']} ~ {c['topic']}")
def test_wildcard_matching(case):
    assert topics.matches(case["pattern"], case["topic"]) is case["match"]
