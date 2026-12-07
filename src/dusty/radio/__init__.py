"""Radios. ``base`` (the interface) and ``fake`` are frozen by T1; the rest of this
package (the MeshCore companion adapter, ``radio.meshcore``) belongs to T2.

Importing this package must stay cheap: never import ``meshcore`` here.
``MeshcoreRadio`` is loaded on first access, and it imports the library only
inside its methods.
"""

from .base import (
    ChannelInfo,
    ChannelMessage,
    OnEvent,
    Radio,
    RadioEvent,
    RadioInfo,
    SendResult,
    TelemetryReading,
    is_public_channel,
    match_channel,
)

__all__ = [
    "ChannelInfo", "ChannelMessage", "OnEvent", "Radio", "RadioEvent", "RadioInfo",
    "SendResult", "TelemetryReading", "is_public_channel", "match_channel",
]


def __getattr__(name: str):
    """``from dusty.radio import MeshcoreRadio`` without importing it up front."""
    if name in ("MeshcoreRadio", "RadioUnavailable"):
        from . import meshcore as _adapter

        return getattr(_adapter, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
