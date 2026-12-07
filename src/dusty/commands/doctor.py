# owner: T5
"""`dusty doctor`: serial permissions, ModemManager, brltty, uv, ports in use.

It never opens a serial port: it reads groups, systemd state, PATH,
/dev/serial/by-id, sysfs and /proc.
"""

from __future__ import annotations

import argparse
import json


def register(subparsers) -> None:
    p = subparsers.add_parser("doctor", help="check this machine: serial access, ModemManager, uv, ports")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    from ..radiosetup import doctor as D
    checks = D.run_checks()
    if args.json:
        print(json.dumps(D.to_json(checks), indent=2))
    else:
        D.render(checks)
    return D.exit_code(checks)
