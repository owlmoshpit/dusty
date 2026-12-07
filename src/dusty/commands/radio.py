# owner: T5
"""`dusty radio flash|config|info`: firmware and settings over USB serial."""

from __future__ import annotations

from . import group, stub


def register(subparsers) -> None:
    sub = group(subparsers, "radio", "flash MeshCore firmware and configure a radio over USB")

    p = sub.add_parser("flash", help="flash the pinned MeshCore firmware")
    p.add_argument("--board", required=True, help="board id from `dusty boards`")
    p.add_argument("--role", required=True, help="companion-usb, companion-ble or repeater")
    p.add_argument("--port", help="/dev/serial/by-id/... (asked for if omitted)")
    p.set_defaults(func=stub("radio flash"))

    p = sub.add_parser("config", help="set name, radio preset and the bridged channel")
    p.add_argument("--port", required=True, help="/dev/serial/by-id/...")
    p.add_argument("--name", required=True, help="the radio's node name")
    p.add_argument("--preset", default="us", help="radio preset (default: us)")
    p.add_argument("--channel", default="dusty", help="private channel to create (default: dusty)")
    p.set_defaults(func=stub("radio config"))

    p = sub.add_parser("info", help="read name, firmware and radio settings")
    p.add_argument("--port", required=True, help="/dev/serial/by-id/...")
    p.set_defaults(func=stub("radio info"))
