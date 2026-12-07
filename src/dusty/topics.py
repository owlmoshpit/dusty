"""MQTT topic layout for the relay (contract: contracts/relay/topics.md).

    dusty/v1/status/<net>                 station status, retained, also the last will
    dusty/v1/up/<net>/bridge/<bridge>     station -> relay: heard on a bridged channel (Envelope)
    dusty/v1/up/<net>/chan/<slug>         station -> viewers: view-only channel (ViewMessage)
    dusty/v1/up/<net>/sensor/<slug>       station -> viewers: readings (SensorMessage)
    dusty/v1/down/<net>/bridge/<bridge>   relay -> station: transmit this (Envelope)
    dusty/v1/notice/<net>                 relay -> station: Notice

Network and bridge names are single topic levels matching ``^[a-z0-9_-]{1,32}$``.
``relay`` and ``viewer`` are logins on the broker, so they are reserved and can
never be network names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ROOT = "dusty/v1"

NAME_PATTERN = r"[a-z0-9_-]{1,32}"
NAME_RE = re.compile(rf"^{NAME_PATTERN}$")
RESERVED_NETWORK_NAMES = frozenset({"relay", "viewer"})

# Kinds returned by parse().
STATUS = "status"
UP_BRIDGE = "up_bridge"
UP_CHAN = "up_chan"
UP_SENSOR = "up_sensor"
DOWN_BRIDGE = "down_bridge"
NOTICE = "notice"

# Subscription patterns.
ALL = f"{ROOT}/#"
ALL_STATUS = f"{ROOT}/status/+"
ALL_UP = f"{ROOT}/up/#"
ALL_UP_BRIDGE = f"{ROOT}/up/+/bridge/+"


class TopicError(ValueError):
    """A name or topic that does not fit the layout."""


def check_name(name: str, what: str = "name") -> str:
    """Validate one topic level (network or bridge name). Returns it unchanged."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise TopicError(f"{what} {name!r} must be 1-32 characters from a-z, 0-9, '-' and '_'")
    return name


def check_network_name(name: str) -> str:
    """A network name: one topic level, not a reserved broker login."""
    check_name(name, "network name")
    if name in RESERVED_NETWORK_NAMES:
        raise TopicError(f"network name {name!r} is reserved (it is a broker login)")
    return name


def check_bridge_name(name: str) -> str:
    return check_name(name, "bridge name")


def slug(text: str) -> str:
    """One safe topic level from a channel or node name: '#Garden Pi/2' -> 'garden-pi-2'.

    Lowercase, runs of anything outside [a-z0-9_-] become '-', trimmed of '-',
    at most 48 characters, 'unnamed' if nothing is left.
    """
    s = re.sub(r"[^a-z0-9_-]+", "-", str(text).lower()).strip("-")
    return s[:48].strip("-") or "unnamed"


# --- builders ---------------------------------------------------------------

def status(net: str) -> str:
    return f"{ROOT}/status/{check_network_name(net)}"


def up_bridge(net: str, bridge: str) -> str:
    return f"{ROOT}/up/{check_network_name(net)}/bridge/{check_bridge_name(bridge)}"


def up_chan(net: str, channel_name: str) -> str:
    return f"{ROOT}/up/{check_network_name(net)}/chan/{slug(channel_name)}"


def up_sensor(net: str, node_name: str) -> str:
    return f"{ROOT}/up/{check_network_name(net)}/sensor/{slug(node_name)}"


def down_bridge(net: str, bridge: str) -> str:
    return f"{ROOT}/down/{check_network_name(net)}/bridge/{check_bridge_name(bridge)}"


def notice(net: str) -> str:
    return f"{ROOT}/notice/{check_network_name(net)}"


def station_subscriptions(net: str) -> list[str]:
    """What a station subscribes to: its downlinks and its notices."""
    return [f"{ROOT}/down/{check_network_name(net)}/bridge/+", notice(net)]


# --- parsing ----------------------------------------------------------------

@dataclass(frozen=True)
class Topic:
    """A parsed topic. ``name`` is the bridge, channel slug or node slug ("" for status/notice)."""

    kind: str
    network: str
    name: str = ""


_PARSERS = [
    (re.compile(rf"^{ROOT}/status/({NAME_PATTERN})$"), STATUS),
    (re.compile(rf"^{ROOT}/up/({NAME_PATTERN})/bridge/({NAME_PATTERN})$"), UP_BRIDGE),
    (re.compile(rf"^{ROOT}/up/({NAME_PATTERN})/chan/([a-z0-9_-]{{1,48}})$"), UP_CHAN),
    (re.compile(rf"^{ROOT}/up/({NAME_PATTERN})/sensor/([a-z0-9_-]{{1,48}})$"), UP_SENSOR),
    (re.compile(rf"^{ROOT}/down/({NAME_PATTERN})/bridge/({NAME_PATTERN})$"), DOWN_BRIDGE),
    (re.compile(rf"^{ROOT}/notice/({NAME_PATTERN})$"), NOTICE),
]


def parse(topic: str) -> Topic:
    """Parse a concrete topic; raises TopicError for anything outside the layout.

    Reserved names are rejected here too, so ``dusty/v1/up/viewer/...`` does
    not parse.
    """
    for rx, kind in _PARSERS:
        m = rx.match(topic)
        if m:
            net = m.group(1)
            if net in RESERVED_NETWORK_NAMES:
                raise TopicError(f"topic {topic!r} uses reserved network name {net!r}")
            name = m.group(2) if rx.groups > 1 else ""
            return Topic(kind, net, name)
    raise TopicError(f"topic {topic!r} is not part of the {ROOT} layout")


def station_may_publish(net: str, topic: str) -> bool:
    """True if a station logged in as ``net`` may publish ``topic`` (mirrors the ACL)."""
    try:
        t = parse(topic)
    except TopicError:
        return False
    return t.network == net and t.kind in (STATUS, UP_BRIDGE, UP_CHAN, UP_SENSOR)


# --- MQTT wildcard matching -------------------------------------------------

def is_valid_filter(pattern: str) -> bool:
    """MQTT topic filter rules: '+' fills a whole level, '#' is last and fills a whole level."""
    if not pattern:
        return False
    levels = pattern.split("/")
    for i, lvl in enumerate(levels):
        if "#" in lvl and (lvl != "#" or i != len(levels) - 1):
            return False
        if "+" in lvl and lvl != "+":
            return False
    return True


def is_valid_topic(topic: str) -> bool:
    """A concrete topic to publish to: non-empty, no wildcards, no NUL."""
    return bool(topic) and "+" not in topic and "#" not in topic and "\0" not in topic


def matches(pattern: str, topic: str) -> bool:
    """MQTT 3.1.1 matching of a concrete ``topic`` against a filter ``pattern``.

    '+' matches exactly one level, '#' matches the parent level and everything
    below it ('a/#' matches 'a'). Wildcards at the first level do not match
    topics starting with '$'.
    """
    if topic.startswith("$") and pattern[:1] in ("+", "#"):
        return False
    p = pattern.split("/")
    t = topic.split("/")
    for i, lvl in enumerate(p):
        if lvl == "#":
            return True
        if i >= len(t):
            return False
        if lvl != "+" and lvl != t[i]:
            return False
    if len(t) == len(p):
        return True
    return False
