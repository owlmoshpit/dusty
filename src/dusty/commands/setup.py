# owner: T5
"""`dusty setup`: the wizard that runs doctor, boards, guide, radio flash/config and station init in order."""

from __future__ import annotations

import argparse
import getpass
import sys

EPILOG = """\
examples:
  dusty setup                      ask step by step
  dusty setup --plan               show the steps for a typical setup, do nothing
  dusty setup --plan --radio board=heltec-v4,role=companion-usb,port=/dev/serial/by-id/usb-EXAMPLE-if00 \\
              --radio board=heltec-t114,role=companion-ble --network alpha
  dusty setup --yes --radio ... --network alpha --token -     run everything without questions"""


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "setup", help="wizard: pick boards, flash, configure, set up the station",
        description="Walk through picking boards, flashing, configuring, the station and the "
                    "relay. Every step shows the dusty command it runs.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--plan", action="store_true", help="print the steps and do nothing")
    p.add_argument("--radio", action="append", metavar="SPEC", default=[],
                   help="board=ID[,role=ROLE][,port=PATH][,name=NAME]; once per radio "
                        "(skips the questions)")
    p.add_argument("--network", default="", help="your network's public name, e.g. alpha")
    p.add_argument("--token", default="", help="join token from the relay operator ('-' reads stdin)")
    p.add_argument("--channel", default="dusty", help="private channel to bridge (default: dusty)")
    p.add_argument("--channel-secret", default="", metavar="HEX",
                   help="use this channel secret on every companion (replaces a different "
                        "one already there). Default: the first companion creates the channel "
                        "or keeps its existing one, and the others get the same secret")
    p.add_argument("--preset", default="us", help="radio preset (default: us)")
    p.add_argument("--yes", action="store_true", help="run every step without asking")
    p.set_defaults(func=run)


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def run(args: argparse.Namespace) -> int:
    from ..catalog import CatalogError, load_catalog
    from ..radiosetup import wizard as W
    from ..radiosetup.companion import parse_channel_secret, validate_channel_name
    from ..radiosetup.presets import get_preset

    try:
        cat = load_catalog()
        radios = [W.parse_radio_spec(s) for s in args.radio]
        get_preset(args.preset)
        validate_channel_name(args.channel)
        if args.channel_secret:
            parse_channel_secret(args.channel_secret)
    except (CatalogError, ValueError) as e:
        print(f"dusty setup: {e}", file=sys.stderr)
        return 2
    token = sys.stdin.readline().strip() if args.token == "-" else args.token
    network = args.network
    ask_mode = not radios and not args.plan and not args.yes and _interactive()

    if ask_mode:
        from .radio import choose_port
        print("dusty setup. Each step shows its command; you can stop at any time with q.\n")
        print("Checking this machine first (dusty doctor):")
        if W.run_inprocess(["doctor"]) != 0:
            print("\nFix the FAIL lines above, then run `dusty setup` again.")
            return 1
        print()
        radios = W.ask_radios(cat, input, print, choose_port=choose_port)
        if not radios:
            print("No boards picked. `dusty boards` lists them.")
            return 1
        if any(r.role == "companion-usb" for r in W.complete(radios, cat)):
            network = network or input("Network name (public; lowercase letters, digits, - and _): ").strip()
            token = token or getpass.getpass("Join token from the relay operator (Enter to skip): ").strip()

    if network:
        from ..topics import TopicError, check_network_name
        try:
            check_network_name(network)
        except TopicError as e:
            print(f"dusty setup: {e}", file=sys.stderr)
            return 2
    try:
        steps = W.collect_and_build(
            cat=cat, radios=radios, network=network, token=token, channel=args.channel,
            preset=args.preset, channel_secret=args.channel_secret) if radios else \
            W.build_steps([], cat=cat, network=network, token=token, channel=args.channel,
                          preset=args.preset)
    except (CatalogError, ValueError) as e:
        print(f"dusty setup: {e}", file=sys.stderr)
        return 2

    if ask_mode:
        steps = [s for s in steps if s.key != "doctor"]     # it already ran
    if args.plan or not (ask_mode or args.yes):
        W.print_plan(steps)
        if not args.plan:
            print("\nNothing was run. Run `dusty setup` in a terminal to be asked step by step, "
                  "or add --yes.")
        return 0
    return W.run_steps(steps, W.Runner(yes=args.yes))
