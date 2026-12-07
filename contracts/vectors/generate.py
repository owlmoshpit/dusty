#!/usr/bin/env python3
"""Regenerate contracts/vectors/relay_*.json from the contract text, NOT from dusty's code.

Stdlib only and deliberately independent of src/dusty: ids are computed
straight from the formula in contracts/relay/topics.md, truncation by walking
characters (dusty slices bytes), and several expectations are literals checked
by hand. The tests replay the JSON files against dusty, so a bug would have to
be made twice, in two different ways, to slip through.

    python3 contracts/vectors/generate.py          # rewrite the files
    python3 contracts/vectors/generate.py --check  # exit 1 if they are stale
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIMIT = 130


def ts(sent_at: int, heard_at: int) -> int:
    return sent_at if sent_at > 0 else heard_at - heard_at % 30


def h16(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def ids(origin, bridge, sender, text, sent_at, heard_at):
    t = ts(sent_at, heard_at)
    return {"ts": t, "id": h16(f"{origin}|{bridge}|{sender}|{t}|{text}"), "ckey": h16(f"{sender}|{t}|{text}")}


def truncate_by_chars(s: str, max_bytes: int = LIMIT) -> str:
    if len(s.encode("utf-8")) <= max_bytes:
        return s
    out, used = [], 0
    for ch in s:
        n = len(ch.encode("utf-8"))
        if used + n > max_bytes - 2:
            break
        out.append(ch)
        used += n
    return "".join(out) + ".."


def blen(s: str) -> int:
    return len(s.encode("utf-8"))


# --- relay_ids ------------------------------------------------------------------
LONG_MIXED = ("Grüße vom Pass 🏔 — wir sind um 14 Uhr am Sattel, Wasser reicht, "
              "Wetter hält. ") * 3
ID_CASES = [
    ("the plan's example", "bravo", "friends", "Bob", "at the trailhead", 1765100000, 1765100002),
    ("same message heard by alpha: same ckey, different id",
     "alpha", "friends", "Bob", "at the trailhead", 1765100000, 1765100005),
    ("sender clock unset: ts = heard_at floored to 30 s", "alpha", "friends", "Ann", "clock unset", 0, 1765100017),
    ("sender clock unset, heard 22 s later in the same bucket: same ids",
     "alpha", "friends", "Ann", "clock unset", 0, 1765100039),
    ("sender clock unset, next bucket: different ids", "alpha", "friends", "Ann", "clock unset", 0, 1765100040),
    ("empty sender", "alpha", "friends", "", "no prefix on this one", 1765100100, 1765100101),
    ("multi-byte sender and text", "alpha", "friends", "Jörg", "grüß dich 👋", 1765100200, 1765100201),
    ("text with the separator character", "alpha", "friends", "Bob", "a|b|c", 1765100300, 1765100301),
    ("long multi-byte text", "bravo", "friends", "Bob", LONG_MIXED.strip(), 1765100400, 1765100400),
]


def relay_ids():
    cases = []
    for desc, origin, bridge, sender, text, sent_at, heard_at in ID_CASES:
        cases.append({"description": desc,
                      "input": {"origin": origin, "bridge": bridge, "sender": sender, "text": text,
                                "sent_at": sent_at, "heard_at": heard_at},
                      "expect": ids(origin, bridge, sender, text, sent_at, heard_at)})
    # Hand-checked facts the generator itself must agree with.
    assert cases[2]["expect"]["ts"] == 1765100010
    assert cases[2]["expect"] == cases[3]["expect"]
    assert cases[4]["expect"]["ts"] == 1765100040 and cases[4]["expect"]["id"] != cases[2]["expect"]["id"]
    assert cases[0]["expect"]["ckey"] == cases[1]["expect"]["ckey"]
    assert cases[0]["expect"]["id"] != cases[1]["expect"]["id"]
    return {"description": "ts = sent_at, or heard_at - heard_at % 30 when sent_at == 0; "
                           "id = sha256(origin|bridge|sender|ts|text)[:16]; "
                           "ckey = sha256(sender|ts|text)[:16]; UTF-8, lowercase hex",
            "cases": cases}


# --- relay_marker ----------------------------------------------------------------
def relay_marker():
    rows = [
        ("[bravo] Bob: hi", True), ("[a] x", True), ("[a-b_c9] x", True), ("[bravo] ", True),
        ("[" + "a" * 32 + "] x", True), ("[" + "a" * 33 + "] x", False),
        ("[Bravo] x", False), ("[] x", False), ("[bravo]x", False), (" [bravo] x", False),
        ("x [bravo] y", False), ("[bra vo] x", False), ("[bravo]", False), ("bravo] x", False),
        ("[bravo.x] y", False), ("hello", False),
    ]
    return {"description": "marker regex ^\\[[a-z0-9_-]{1,32}\\] (note the trailing space)",
            "regex": r"^\[[a-z0-9_-]{1,32}\] ",
            "cases": [{"text": t, "marker": m} for t, m in rows]}


# --- relay_truncate -----------------------------------------------------------------
def relay_truncate():
    literal = [  # (input, max_bytes, expected) written out by hand
        ("hello", 130, "hello"),
        ("a" * 130, 130, "a" * 130),
        ("a" * 131, 130, "a" * 128 + ".."),
        ("é" * 70, 130, "é" * 64 + ".."),
        ("a" + "é" * 70, 130, "a" + "é" * 63 + ".."),
        ("€" * 50, 130, "€" * 42 + ".."),
        ("😀" * 40, 130, "😀" * 32 + ".."),
        ("ab😀", 5, "ab.."),
        ("abc", 2, ".."),
        ("é" * 50, 130, "é" * 42 + "e" + ".."),
    ]
    cases = []
    for s, n, want in literal:
        assert truncate_by_chars(s, n) == want, (s, n)
        cases.append({"input": s, "max_bytes": n, "expect": want, "expect_bytes": blen(want)})
    big = LONG_MIXED * 2   # about 300+ bytes, multi-byte throughout (PLAN §5.3 case 15)
    assert blen(big) >= 300
    want = truncate_by_chars(big, 130)
    cases.append({"input": big, "max_bytes": 130, "expect": want, "expect_bytes": blen(want)})
    for c in cases:
        assert c["expect_bytes"] <= c["max_bytes"]
    return {"description": "truncate_utf8(s, max_bytes): unchanged if it fits; else cut on a code-point "
                           "boundary (not a grapheme boundary) and append '..'; result <= max_bytes bytes",
            "cases": cases}


# --- relay_on_air -------------------------------------------------------------------
def relay_on_air():
    rows = [
        ("the plan's example", "bravo", "Bob", "at the trailhead"),
        ("empty sender", "bravo", "", "at the trailhead"),
        ("long multi-byte text is truncated and keeps the marker", "bravo", "Bob", LONG_MIXED.strip()),
        ("32-character origin", "a" * 32, "Bob", "x" * 200),
        ("text that already carries a marker is formatted as is", "alpha", "Base", "[bravo] Bob: hi"),
    ]
    cases = []
    for desc, origin, sender, text in rows:
        full = f"[{origin}] {sender}: {text}" if sender else f"[{origin}] {text}"
        want = truncate_by_chars(full, LIMIT)
        assert want.startswith(f"[{origin}] ")
        cases.append({"description": desc, "input": {"origin": origin, "sender": sender, "text": text},
                      "expect": want, "expect_bytes": blen(want)})
    assert cases[0]["expect"] == "[bravo] Bob: at the trailhead"
    assert cases[1]["expect"] == "[bravo] at the trailhead"
    return {"description": "format_on_air(env) = truncate_utf8('[origin] sender: text', 130); "
                           "'[origin] text' when sender is empty", "max_bytes": LIMIT, "cases": cases}


# --- relay_parse_channel_text ----------------------------------------------------------
def relay_parse_channel_text():
    rows = [
        ("Bob: hi there", "Bob", "hi there"),
        ("no sender here", "", "no sender here"),
        ("Bob:no space", "", "Bob:no space"),
        (": empty name", "", ": empty name"),
        ("A" * 32 + ": x", "A" * 32, "x"),
        ("A" * 33 + ": x", "", "A" * 33 + ": x"),
        ("Base: [bravo] Bob: hi", "Base", "[bravo] Bob: hi"),
        ("Bob: ", "Bob", ""),
        ("Jörg: grüß dich", "Jörg", "grüß dich"),
        ("Bo\tb: x", "", "Bo\tb: x"),
        ("Bob: a: b", "Bob", "a: b"),
    ]
    return {"description": "MeshCore channel text 'Name: message' -> (sender, text); the sender is the text "
                           "before the first ': ' if it is 1-32 characters without control characters",
            "cases": [{"raw": r, "sender": s, "text": t} for r, s, t in rows]}


# --- relay_envelopes ---------------------------------------------------------------------
def envelope(origin, bridge, sender, text, sent_at, heard_at, hops):
    e = ids(origin, bridge, sender, text, sent_at, heard_at)
    return {"v": 1, "id": e["id"], "ckey": e["ckey"], "origin": origin, "bridge": bridge, "sender": sender,
            "text": text, "sent_at": sent_at, "heard_at": heard_at, "hops": hops}


def canonical(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))


def relay_envelopes():
    base = envelope("bravo", "friends", "Bob", "at the trailhead", 1765100000, 1765100002, 1)
    valid = [
        ("the plan's example", base),
        ("clock unset", envelope("alpha", "friends", "Ann", "clock unset", 0, 1765100017, 0)),
        ("multi-byte", envelope("alpha", "friends", "Jörg", "grüß dich 👋", 1765100200, 1765100201, 3)),
        ("empty sender", envelope("alpha", "friends", "", "no prefix", 1765100100, 1765100101, 0)),
    ]

    def mut(**kw):
        d = dict(base)
        for k, v in kw.items():
            if v is None:
                d.pop(k)
            else:
                d[k] = v
        return d

    invalid = [
        ("missing key", mut(hops=None), True),
        ("wrong version", mut(v=2), True),
        ("id not 16 hex", mut(id="XYZ"), True),
        ("uppercase hex id", mut(id=base["id"].upper()), True),
        ("id does not match the fields (forged origin)", mut(origin="alpha"), False),
        ("ckey does not match", mut(ckey="0" * 16), False),
        ("reserved origin", mut(origin="viewer"), False),
        ("uppercase origin", mut(origin="Bravo"), True),
        ("bridge with a slash", mut(bridge="a/b"), True),
        ("negative sent_at", mut(sent_at=-1), True),
        ("heard_at zero", mut(heard_at=0), True),
        ("hops as boolean", mut(hops=True), True),
        ("hops too large", mut(hops=256), True),
        ("empty text", mut(text=""), True),
        ("sender longer than 32 characters", mut(sender="B" * 33), True),
        ("sender with a newline", mut(sender="Bo\nb"), True),
        ("text as a number", mut(text=5), True),
        ("not an object", [1, 2], True),
    ]
    tolerant = dict(base, extra_key="ignored", ttl=1)
    return {
        "description": "Envelope JSON. 'canonical' is the exact to_json output (compact, field order, "
                       "UTF-8 not escaped). 'schema_detects' says whether envelope.schema.json alone "
                       "rejects the payload (id checks and reserved names need code).",
        "valid": [{"description": d, "payload": e, "canonical": canonical(e)} for d, e in valid],
        "tolerated": [{"description": "unknown keys are ignored (N-1 rule)", "payload": tolerant,
                       "canonical": canonical(base)}],
        "invalid": [{"description": d, "payload": p, "schema_detects": s} for d, p, s in invalid],
    }


# --- relay_topics -------------------------------------------------------------------------------
def relay_topics():
    return {
        "description": "topic builders, parser and MQTT wildcard matching",
        "build": [
            {"kind": "status", "network": "alpha", "name": "", "topic": "dusty/v1/status/alpha"},
            {"kind": "up_bridge", "network": "alpha", "name": "friends", "topic": "dusty/v1/up/alpha/bridge/friends"},
            {"kind": "up_chan", "network": "alpha", "name": "#Garden Pi/2", "topic": "dusty/v1/up/alpha/chan/garden-pi-2"},
            {"kind": "up_sensor", "network": "alpha", "name": "GardenSensor", "topic": "dusty/v1/up/alpha/sensor/gardensensor"},
            {"kind": "down_bridge", "network": "bravo", "name": "friends", "topic": "dusty/v1/down/bravo/bridge/friends"},
            {"kind": "notice", "network": "bravo", "name": "", "topic": "dusty/v1/notice/bravo"},
        ],
        "bad_network_names": ["Alpha", "a/b", "+", "#", "", "a" * 33, "relay", "viewer", "al pha", "ä"],
        "good_network_names": ["alpha", "a", "a" * 32, "net-1", "under_score", "0"],
        "parse_invalid": ["dusty/v1/up/alpha/bridge/Friends", "dusty/v2/status/alpha",
                          "dusty/v1/up/viewer/bridge/x", "dusty/v1/status/alpha/x", "dusty/v1/up/alpha",
                          "lora/alpha/status", "dusty/v1/down/alpha/chan/x"],
        "matches": [
            {"pattern": "a/#", "topic": "a", "match": True},
            {"pattern": "a/#", "topic": "a/b/c", "match": True},
            {"pattern": "a/+", "topic": "a", "match": False},
            {"pattern": "+/b", "topic": "a/b", "match": True},
            {"pattern": "#", "topic": "$SYS/x", "match": False},
            {"pattern": "dusty/v1/down/+/bridge/+", "topic": "dusty/v1/down/alpha/bridge/friends", "match": True},
            {"pattern": "dusty/v1/up/#", "topic": "dusty/v1/upx/a", "match": False},
            {"pattern": "dusty/v1/status/+", "topic": "dusty/v1/status/alpha/x", "match": False},
        ],
    }


FILES = {
    "relay_ids.json": relay_ids,
    "relay_marker.json": relay_marker,
    "relay_truncate.json": relay_truncate,
    "relay_on_air.json": relay_on_air,
    "relay_parse_channel_text.json": relay_parse_channel_text,
    "relay_envelopes.json": relay_envelopes,
    "relay_topics.json": relay_topics,
}


def main(argv: list[str]) -> int:
    stale = []
    for name, fn in FILES.items():
        text = json.dumps(fn(), ensure_ascii=False, indent=1) + "\n"
        path = HERE / name
        if "--check" in argv:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            path.write_text(text, encoding="utf-8")
    if stale:
        print("stale vectors: " + ", ".join(stale), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
