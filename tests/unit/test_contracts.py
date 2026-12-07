"""The JSON schemas, the reference ACL and lines.toml agree with the code."""

from __future__ import annotations

import json
import re
import tomllib

import jsonschema
import pytest
from dusty import contracts_dir, wire
from dusty.bus import Acl

C = contracts_dir()


def schema(name):
    s = json.loads((C / "relay" / name).read_text())
    jsonschema.Draft202012Validator.check_schema(s)
    return jsonschema.Draft202012Validator(s)


VEC = json.loads((C / "vectors" / "relay_envelopes.json").read_text(encoding="utf-8"))


def test_contracts_version_is_an_integer():
    assert (C / "VERSION").read_text().strip().isdigit()


@pytest.mark.parametrize("case", VEC["valid"] + VEC["tolerated"], ids=lambda c: c["description"])
def test_schema_accepts_valid_envelopes(case):
    schema("envelope.schema.json").validate(case["payload"])


@pytest.mark.parametrize("case", [c for c in VEC["invalid"] if c["schema_detects"]], ids=lambda c: c["description"])
def test_schema_rejects_what_it_can(case):
    assert not schema("envelope.schema.json").is_valid(case["payload"])


@pytest.mark.parametrize("case", [c for c in VEC["invalid"] if not c["schema_detects"]], ids=lambda c: c["description"])
def test_schema_blind_spots_are_caught_by_code(case):
    assert schema("envelope.schema.json").is_valid(case["payload"])
    with pytest.raises(wire.WireError):
        wire.from_json(case["payload"])


def test_other_payload_schemas_match_the_code():
    schema("status.schema.json").validate(json.loads(wire.Status("online", 1, "up").to_json()))
    schema("status.schema.json").validate(json.loads(wire.Status.will().to_json()))
    schema("notice.schema.json").validate(json.loads(wire.Notice("overlap", 1, bridge="friends",
                                                                 other="bravo").to_json()))
    schema("view.schema.json").validate(json.loads(
        wire.ViewMessage("alpha", "Family", "Ann", "hi", 1, 2, 0).to_json()))
    schema("sensor.schema.json").validate(json.loads(
        wire.SensorMessage("alpha", "Garden", [{"channel": 1, "type": "t", "value": 1.5}], 2).to_json()))


def test_reference_acl_parses_and_gives_the_documented_rights():
    acl = Acl.load(C / "relay" / "acl")
    assert acl.allows("alpha", "alpha", "dusty/v1/up/alpha/bridge/friends", "write")
    assert not acl.allows("alpha", "alpha", "dusty/v1/up/bravo/bridge/friends", "write")
    assert acl.allows("alpha", "alpha", "dusty/v1/down/alpha/bridge/friends", "read")
    assert not acl.allows("viewer", "viewer", "dusty/v1/up/viewer/bridge/x", "write")
    assert acl.allows("viewer", "viewer", "dusty/v1/up/alpha/bridge/friends", "read")
    assert acl.allows("relay", "relay", "dusty/v1/down/bravo/bridge/friends", "write")


def test_lines_toml_patterns_compile_and_match_their_examples():
    lines = tomllib.loads((C / "mesh" / "lines.toml").read_text())
    for name, spec in lines["uplink"].items():
        assert re.match(spec["pattern"], spec["example"]), name
    assert re.match(lines["downlink"]["pattern"], "@cam1 shoot")
