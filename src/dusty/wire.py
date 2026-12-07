"""Payloads on the relay topics, message ids, the on-air format and the loop marker.

Contract: contracts/relay/ (topics.md, *.schema.json) and the golden vectors in
contracts/vectors/relay_*.json, which tests replay. docs/design/interfaces.md
explains every rule here with examples.

Hashing rule (ids are stable across implementations):
    ts   = sent_at if sent_at > 0 else heard_at - heard_at % 30
    id   = sha256(f"{origin}|{bridge}|{sender}|{ts}|{text}".encode("utf-8")).hexdigest()[:16]
    ckey = sha256(f"{sender}|{ts}|{text}".encode("utf-8")).hexdigest()[:16]
Integers are decimal without padding; the hex digest is lowercase.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any

from . import topics

ENVELOPE_VERSION = 1
MAX_ON_AIR_BYTES = 130       # the whole transmitted string, marker and ".." included
ELLIPSIS = ".."
SENT_AT_BUCKET_S = 30        # zero-sent_at fallback: heard_at rounded down to this
MAX_SENDER_CHARS = 32
MAX_TEXT_BYTES = 400         # envelope text limit (MeshCore itself carries < 170)
MAX_PAYLOAD_BYTES = 1024     # broker message_size_limit
MAX_DETAIL_CHARS = 200
UINT32_MAX = 2**32 - 1

# MeshCore group text: a 184-byte packet payload minus channel hash and MAC (3)
# minus worst-case AES padding (15) leaves 166 bytes of plaintext, which holds
# a 5-byte header (timestamp, flags) and "<radio name>: " before the text.
MESHCORE_MAX_PLAINTEXT = 166
GROUP_TEXT_HEADER = 5

MARKER_RE = re.compile(r"^\[[a-z0-9_-]{1,32}\] ")

STATUS_STATES = ("online", "offline")
RADIO_STATES = ("up", "down", "unknown")
NOTICE_KINDS = ("rate_limited", "overlap", "rejected", "info")

_HEX16 = re.compile(r"^[0-9a-f]{16}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class WireError(ValueError):
    """A payload that does not follow the contract."""


EnvelopeError = WireError  # the name used in docs and by the relay


# --- ids --------------------------------------------------------------------

def effective_sent_at(sent_at: int, heard_at: int) -> int:
    """The timestamp used in ids: ``sent_at``, or ``heard_at`` floored to 30 s when it is 0."""
    if sent_at > 0:
        return int(sent_at)
    return int(heard_at) - int(heard_at) % SENT_AT_BUCKET_S


def _h16(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def message_id(origin: str, bridge: str, sender: str, sent_at: int, text: str, heard_at: int) -> str:
    """Per-network message id: the same text heard by two networks gets two ids."""
    ts = effective_sent_at(sent_at, heard_at)
    return _h16(f"{origin}|{bridge}|{sender}|{ts}|{text}")


def content_key(sender: str, sent_at: int, text: str, heard_at: int) -> str:
    """Network-independent key: the same message heard by two networks gets one ckey."""
    ts = effective_sent_at(sent_at, heard_at)
    return _h16(f"{sender}|{ts}|{text}")


# --- on-air text ------------------------------------------------------------

def has_marker(text: str) -> bool:
    """True if ``text`` starts with a ``[net] `` marker: it came from (or imitates) the relay."""
    return bool(MARKER_RE.match(text))


def truncate_utf8(s: str, max_bytes: int = MAX_ON_AIR_BYTES) -> str:
    """Return ``s`` if it fits in ``max_bytes`` UTF-8 bytes, else cut it on a code-point
    boundary and append ``..`` so the result is at most ``max_bytes`` bytes."""
    if max_bytes < len(ELLIPSIS):
        raise ValueError("max_bytes must be at least 2")
    b = s.encode("utf-8")
    if len(b) <= max_bytes:
        return s
    cut = b[: max_bytes - len(ELLIPSIS)].decode("utf-8", "ignore")
    return cut + ELLIPSIS


def on_air_budget(radio_name: str) -> int:
    """Most bytes a station may pass to send_channel: 130, or less when the
    transmitting radio's own name is longer than 29 bytes (the radio prefixes it)."""
    room = MESHCORE_MAX_PLAINTEXT - GROUP_TEXT_HEADER - len(f"{radio_name}: ".encode("utf-8"))
    return max(0, min(MAX_ON_AIR_BYTES, room))


def parse_channel_text(raw: str) -> tuple[str, str]:
    """Split MeshCore channel text ``"Name: message"`` into ``(sender, text)``.

    The sender is everything before the first ``": "`` if that is 1-32
    characters without control characters; otherwise ``("", raw)``.
    """
    name, sep, rest = raw.partition(": ")
    if sep and name and len(name) <= MAX_SENDER_CHARS and not _CONTROL.search(name):
        return name, rest
    return "", raw


def format_on_air(env: "Envelope", max_bytes: int = MAX_ON_AIR_BYTES) -> str:
    """The string a station transmits for a downlink: ``[origin] sender: text``.

    ``[origin] text`` when the sender is empty. Truncated with
    :func:`truncate_utf8` to ``max_bytes`` (default 130), so the result always
    starts with the marker (an origin is at most 32 ASCII characters).
    """
    head = f"[{env.origin}] "
    body = f"{env.sender}: {env.text}" if env.sender else env.text
    return truncate_utf8(head + body, max_bytes)


# --- validation helpers ------------------------------------------------------

def _int(d: dict, key: str, lo: int, hi: int) -> int:
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, int):
        raise WireError(f"{key!r} must be an integer")
    if not lo <= v <= hi:
        raise WireError(f"{key!r} must be between {lo} and {hi}")
    return v


def _str(d: dict, key: str) -> str:
    v = d.get(key)
    if not isinstance(v, str):
        raise WireError(f"{key!r} must be a string")
    return v


def _utf8_len(s: str, key: str) -> int:
    try:
        return len(s.encode("utf-8"))
    except UnicodeEncodeError:
        raise WireError(f"{key!r} is not valid UTF-8") from None


def _check_sender(s: str) -> None:
    _utf8_len(s, "sender")
    if len(s) > MAX_SENDER_CHARS or _CONTROL.search(s):
        raise WireError(f"'sender' must be at most {MAX_SENDER_CHARS} characters without control characters")


def _check_text(s: str) -> None:
    n = _utf8_len(s, "text")
    if n == 0 or n > MAX_TEXT_BYTES or "\x00" in s:
        raise WireError(f"'text' must be 1-{MAX_TEXT_BYTES} UTF-8 bytes without NUL")


def _name(d: dict, key: str, check) -> str:
    v = _str(d, key)
    try:
        return check(v)
    except topics.TopicError as e:
        raise WireError(str(e)) from None


def _load(data: str | bytes | dict) -> dict:
    if isinstance(data, dict):
        return data
    if isinstance(data, (bytes, bytearray)):
        if len(data) > MAX_PAYLOAD_BYTES:
            raise WireError("payload larger than 1024 bytes")
        try:
            data = bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            raise WireError("payload is not UTF-8") from None
    try:
        d = json.loads(data)
    except ValueError:
        raise WireError("payload is not JSON") from None
    if not isinstance(d, dict):
        raise WireError("payload must be a JSON object")
    return d


def _dump(obj: Any) -> str:
    s = json.dumps(asdict(obj), ensure_ascii=False, separators=(",", ":"))
    if len(s.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise WireError("payload larger than 1024 bytes")
    return s


def _version(d: dict) -> None:
    if _int(d, "v", 0, 2**31) != ENVELOPE_VERSION:
        raise WireError(f"unsupported version {d.get('v')!r} (this is v{ENVELOPE_VERSION})")


# --- envelope -----------------------------------------------------------------

@dataclass(frozen=True)
class Envelope:
    """One bridged message, on ``up/<net>/bridge/<b>`` and ``down/<net>/bridge/<b>``.

    ``origin`` is the network whose radio heard it (on downlinks too).
    ``sent_at`` is the sender's clock as heard (0 if unset), ``heard_at`` the
    origin station's clock, both unix seconds. ``hops`` is the mesh path
    length when heard (0 if unknown).
    """

    v: int
    id: str
    ckey: str
    origin: str
    bridge: str
    sender: str
    text: str
    sent_at: int
    heard_at: int
    hops: int

    @classmethod
    def create(cls, origin: str, bridge: str, sender: str, text: str, sent_at: int,
               heard_at: int, hops: int = 0) -> "Envelope":
        """Build a valid envelope, computing ``id`` and ``ckey``. Raises WireError."""
        env = cls(
            v=ENVELOPE_VERSION,
            id=message_id(origin, bridge, sender, int(sent_at), text, int(heard_at)),
            ckey=content_key(sender, int(sent_at), text, int(heard_at)),
            origin=origin, bridge=bridge, sender=sender, text=text,
            sent_at=int(sent_at), heard_at=int(heard_at), hops=int(hops),
        )
        validate(env)
        return env

    def expected_id(self) -> str:
        return message_id(self.origin, self.bridge, self.sender, self.sent_at, self.text, self.heard_at)

    def expected_ckey(self) -> str:
        return content_key(self.sender, self.sent_at, self.text, self.heard_at)

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return to_json(self)

    def to_bytes(self) -> bytes:
        return to_json(self).encode("utf-8")

    def with_origin(self, origin: str) -> "Envelope":
        """Copy with ``origin`` replaced and the id NOT recomputed (the relay's check)."""
        return replace(self, origin=origin)


def validate(env: Envelope, verify_ids: bool = True) -> Envelope:
    """Check every field; with ``verify_ids`` also that ``id`` and ``ckey`` match the fields."""
    d = asdict(env)
    _version(d)
    for key in ("id", "ckey"):
        if not _HEX16.match(_str(d, key)):
            raise WireError(f"{key!r} must be 16 lowercase hex digits")
    _name(d, "origin", topics.check_network_name)
    _name(d, "bridge", topics.check_bridge_name)
    _check_sender(_str(d, "sender"))
    _check_text(_str(d, "text"))
    _int(d, "sent_at", 0, UINT32_MAX)
    _int(d, "heard_at", 1, UINT32_MAX)
    _int(d, "hops", 0, 255)
    if verify_ids:
        if env.id != env.expected_id():
            raise WireError("'id' does not match origin|bridge|sender|ts|text")
        if env.ckey != env.expected_ckey():
            raise WireError("'ckey' does not match sender|ts|text")
    return env


def to_json(env: Envelope) -> str:
    """Compact JSON, keys in field order, UTF-8 kept as is (``ensure_ascii=False``)."""
    validate(env, verify_ids=False)
    return _dump(env)


def from_json(data: str | bytes | dict, verify_ids: bool = True) -> Envelope:
    """Parse and validate an envelope. Unknown keys are ignored (N-1 tolerance).

    Raises WireError on anything invalid, including (by default) an ``id`` or
    ``ckey`` that does not match the fields.
    """
    d = _load(data)
    missing = [f.name for f in fields(Envelope) if f.name not in d]
    if missing:
        raise WireError(f"missing keys: {', '.join(missing)}")
    env = Envelope(**{f.name: d[f.name] for f in fields(Envelope)})
    return validate(env, verify_ids=verify_ids)


# --- status ---------------------------------------------------------------------

@dataclass(frozen=True)
class Status:
    """Retained on ``status/<net>``; the station's last will is ``Status.will()``."""

    state: str               # "online" | "offline"
    at: int                  # unix seconds when published; 0 in the last will
    radio: str = "unknown"   # "up" | "down" | "unknown"
    v: int = ENVELOPE_VERSION

    @classmethod
    def will(cls) -> "Status":
        return cls(state="offline", at=0, radio="unknown")

    def to_json(self) -> str:
        _check_status(asdict(self))
        return _dump(self)

    def to_bytes(self) -> bytes:
        return self.to_json().encode("utf-8")

    @classmethod
    def from_json(cls, data: str | bytes | dict) -> "Status":
        d = _load(data)
        _check_status(d)
        return cls(state=d["state"], at=d["at"], radio=d.get("radio", "unknown"), v=d["v"])


def _check_status(d: dict) -> None:
    _version(d)
    if _str(d, "state") not in STATUS_STATES:
        raise WireError(f"'state' must be one of {STATUS_STATES}")
    _int(d, "at", 0, UINT32_MAX)
    radio = d.get("radio", "unknown")
    if radio not in RADIO_STATES:
        raise WireError(f"'radio' must be one of {RADIO_STATES}")


# --- notice -------------------------------------------------------------------

@dataclass(frozen=True)
class Notice:
    """Relay -> station on ``notice/<net>``. Receivers treat an unknown ``kind`` as ``info``."""

    kind: str                # "rate_limited" | "overlap" | "rejected" | "info"
    at: int                  # relay clock, unix seconds
    bridge: str = ""         # the bridge concerned, if any
    other: str = ""          # the other network (overlap), if any
    id: str = ""             # the envelope id concerned, if any
    detail: str = ""         # short human-readable text, at most 200 characters
    v: int = ENVELOPE_VERSION

    def to_json(self) -> str:
        _check_notice(asdict(self), strict_kind=True)
        return _dump(self)

    def to_bytes(self) -> bytes:
        return self.to_json().encode("utf-8")

    @classmethod
    def from_json(cls, data: str | bytes | dict) -> "Notice":
        d = _load(data)
        _check_notice(d, strict_kind=False)
        kind = d["kind"] if d["kind"] in NOTICE_KINDS else "info"
        return cls(kind=kind, at=d["at"], bridge=d.get("bridge", ""), other=d.get("other", ""),
                   id=d.get("id", ""), detail=d.get("detail", ""), v=d["v"])


def _check_notice(d: dict, strict_kind: bool) -> None:
    _version(d)
    kind = _str(d, "kind")
    if strict_kind and kind not in NOTICE_KINDS:
        raise WireError(f"'kind' must be one of {NOTICE_KINDS}")
    _int(d, "at", 0, UINT32_MAX)
    for key, check in (("bridge", topics.check_bridge_name), ("other", topics.check_name)):
        val = d.get(key, "")
        if not isinstance(val, str):
            raise WireError(f"{key!r} must be a string")
        if val:
            _name(d, key, check)
    nid = d.get("id", "")
    if not isinstance(nid, str) or (nid and not _HEX16.match(nid)):
        raise WireError("'id' must be empty or 16 lowercase hex digits")
    detail = d.get("detail", "")
    if not isinstance(detail, str) or len(detail) > MAX_DETAIL_CHARS:
        raise WireError(f"'detail' must be a string of at most {MAX_DETAIL_CHARS} characters")


# --- view-only payloads ---------------------------------------------------------

@dataclass(frozen=True)
class ViewMessage:
    """Station -> viewers on ``up/<net>/chan/<slug>``. Never relayed."""

    origin: str
    channel: str             # the channel name as the radio reports it
    sender: str
    text: str
    sent_at: int
    heard_at: int
    hops: int = 0
    v: int = ENVELOPE_VERSION

    def to_json(self) -> str:
        _check_view(asdict(self))
        return _dump(self)

    def to_bytes(self) -> bytes:
        return self.to_json().encode("utf-8")

    @classmethod
    def from_json(cls, data: str | bytes | dict) -> "ViewMessage":
        d = _load(data)
        _check_view(d)
        return cls(**{f.name: d[f.name] for f in fields(cls) if f.name in d})


def _check_view(d: dict) -> None:
    _version(d)
    _name(d, "origin", topics.check_network_name)
    ch = _str(d, "channel")
    if not ch or len(ch) > 32 or _CONTROL.search(ch):
        raise WireError("'channel' must be 1-32 characters without control characters")
    _check_sender(_str(d, "sender"))
    _check_text(_str(d, "text"))
    _int(d, "sent_at", 0, UINT32_MAX)
    _int(d, "heard_at", 1, UINT32_MAX)
    if "hops" in d:
        _int(d, "hops", 0, 255)


@dataclass(frozen=True)
class SensorMessage:
    """Station -> viewers on ``up/<net>/sensor/<slug>``.

    ``readings`` are passed through from the radio: a list of objects with at
    least ``type`` (str) and ``value``; MeshCore also gives ``channel`` (int).
    """

    origin: str
    node: str
    readings: list = field(default_factory=list)
    heard_at: int = 0
    v: int = ENVELOPE_VERSION

    def to_json(self) -> str:
        _check_sensor(asdict(self))
        return _dump(self)

    def to_bytes(self) -> bytes:
        return self.to_json().encode("utf-8")

    @classmethod
    def from_json(cls, data: str | bytes | dict) -> "SensorMessage":
        d = _load(data)
        _check_sensor(d)
        return cls(origin=d["origin"], node=d["node"], readings=list(d["readings"]),
                   heard_at=d["heard_at"], v=d["v"])


def _check_sensor(d: dict) -> None:
    _version(d)
    _name(d, "origin", topics.check_network_name)
    node = _str(d, "node")
    if not node or len(node) > MAX_SENDER_CHARS or _CONTROL.search(node):
        raise WireError("'node' must be 1-32 characters without control characters")
    readings = d.get("readings")
    if not isinstance(readings, list):
        raise WireError("'readings' must be a list")
    for r in readings:
        if not isinstance(r, dict) or not isinstance(r.get("type"), str) or "value" not in r:
            raise WireError("each reading needs a string 'type' and a 'value'")
    _int(d, "heard_at", 1, UINT32_MAX)


__all__ = [
    "ELLIPSIS", "ENVELOPE_VERSION", "MARKER_RE", "MAX_ON_AIR_BYTES", "MAX_PAYLOAD_BYTES",
    "MAX_SENDER_CHARS", "MAX_TEXT_BYTES", "NOTICE_KINDS", "RADIO_STATES", "SENT_AT_BUCKET_S",
    "STATUS_STATES", "GROUP_TEXT_HEADER", "MESHCORE_MAX_PLAINTEXT", "Envelope", "EnvelopeError", "Notice", "SensorMessage", "Status",
    "ViewMessage", "WireError", "content_key", "effective_sent_at", "format_on_air",
    "from_json", "has_marker", "message_id", "on_air_budget", "parse_channel_text", "to_json",
    "truncate_utf8", "validate",
]
