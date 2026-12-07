"""Radios. ``base`` (the interface) and ``fake`` are frozen by T1; the rest of this
package (the MeshCore companion adapter) belongs to T2.

Importing this package must stay cheap: never import ``meshcore`` here.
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
