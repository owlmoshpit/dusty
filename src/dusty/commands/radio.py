# owner: T5
"""`dusty radio flash|config|info`: firmware and settings over USB serial."""

from __future__ import annotations

import argparse
import getpass
import json
import sys

from . import group

PROTECT_HELP = """\
safety: dusty refuses a port that another program has open, and any port listed in
DUSTY_PROTECTED_PORTS (colon-separated) or in ~/.config/dusty/radio.toml:
    protected_ports = ["/dev/serial/by-id/usb-EXAMPLE-if00"]
List your live base station there."""


def register(subparsers) -> None:
    sub = group(subparsers, "radio", "flash MeshCore firmware and configure a radio over USB")

    p = sub.add_parser(
        "flash", help="flash the pinned MeshCore firmware",
        description="Download the pinned MeshCore firmware for a board and role, check its "
                    "sha256, and print the exact flash commands. They run only with --yes.",
        epilog=PROTECT_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--board", required=True, help="board id from `dusty boards`")
    p.add_argument("--role", required=True, help="companion-usb, companion-ble or repeater")
    p.add_argument("--port", help="/dev/serial/by-id/... (asked for if omitted)")
    p.add_argument("--version", dest="fw_version", metavar="V",
                   help="MeshCore version from the lock, or 'fallback' (default: the pinned one)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the plan; download nothing, run nothing")
    p.add_argument("--yes", action="store_true", help="really flash (or copy the UF2 file)")
    p.add_argument("--force", action="store_true",
                   help="accept a port whose USB name does not match the board "
                        "(never a protected or busy port)")
    p.add_argument("--no-erase", action="store_true",
                   help="ESP32: do not erase first (keeps the node's identity and settings)")
    p.add_argument("--uf2", action="store_true",
                   help="nRF52: use the UF2 drive instead of serial DFU")
    p.add_argument("--uf2-drive", metavar="DIR", help="with --uf2 --yes: copy the file onto this drive")
    p.set_defaults(func=run_flash)

    p = sub.add_parser(
        "config", help="set name, radio preset and the bridged channel",
        description="Configure a radio over USB. Companions get name, preset, clock and a "
                    "private channel; repeaters get name, preset, clock and a reboot.",
        epilog=PROTECT_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", required=True, help="/dev/serial/by-id/...")
    p.add_argument("--name", required=True, help="the radio's node name (max 31 bytes)")
    p.add_argument("--preset", default="us", help="radio preset (default: us), or freq,bw,sf,cr")
    p.add_argument("--channel", default="dusty", help="private channel to create (default: dusty)")
    p.add_argument("--no-channel", action="store_true", help="leave the channels alone")
    p.add_argument("--channel-secret", metavar="HEX",
                   help="join an existing channel: its 32-hex secret ('-' reads it from stdin)")
    p.add_argument("--tx-power", type=int, metavar="DBM", help="transmit power in dBm")
    p.add_argument("--role", choices=["auto", "companion", "repeater"], default="auto",
                   help="what firmware the radio runs (default: detect)")
    p.add_argument("--set-admin-password", action="store_true",
                   help="repeater: prompt for a new admin password")
    p.add_argument("--no-reboot", action="store_true",
                   help="repeater: do not reboot (radio settings apply at the next reboot)")
    p.add_argument("--wait", type=float, default=0.0, metavar="S",
                   help="keep trying S seconds for the radio to answer (right after a flash "
                        "the first start takes about 30 s)")
    p.set_defaults(func=run_config)

    p = sub.add_parser("info", help="read name, firmware and radio settings",
                       epilog=PROTECT_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", required=True, help="/dev/serial/by-id/...")
    p.add_argument("--role", choices=["auto", "companion", "repeater"], default="auto",
                   help="what firmware the radio runs (default: detect)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run_info)


def _err(msg: str) -> None:
    sys.stdout.flush()
    print(f"dusty radio: {msg}", file=sys.stderr)


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def choose_port(board, env=None, ask=input, out=print) -> str | None:
    """List the free ports (matching ones first) and ask which to use."""
    from ..radiosetup import ports as P
    env = env or P.PortEnv()
    try:
        protected = env.protected if env.protected is not None else P.protected_ports()
    except P.PortConfigError as e:
        out(f"cannot read the protected-port list: {e}")
        return None
    cands = []
    for sp in P.list_ports(env.by_id_dir, env.sys_root):
        if P.is_protected(sp.path, protected):
            continue
        if P.port_use(sp.device, env.proc_root, env.fuser, extra_paths=[sp.path]).in_use:
            continue
        cands.append((not board.matches_port(sp.name, sp.vid_pid), sp))
    cands.sort(key=lambda t: t[0])
    if not cands:
        out("No free serial port found. Plug the board in (data cable) and run `dusty doctor`.")
        return None
    for n, (mismatch, sp) in enumerate(cands, 1):
        out(f"  {n}. {sp.path}{'  (name does not match this board)' if mismatch else ''}")
    a = ask("Which port? [number] ").strip()
    if not a.isdigit() or not 1 <= int(a) <= len(cands):
        return None
    return cands[int(a) - 1][1].path


def run_flash(args: argparse.Namespace) -> int:
    from ..catalog import CatalogError, load_catalog, load_lock
    from ..radiosetup import doctor, firmware, flash
    from ..radiosetup import ports as P

    try:
        cat, lock = load_catalog(), load_lock()
        board = cat.board(args.board)
        cat.role(args.role)
        board.flash_method(args.role)
    except CatalogError as e:
        _err(str(e))
        return 2
    if args.uf2_drive and not args.uf2:
        _err("--uf2-drive needs --uf2")
        return 2

    port = args.port
    if not port and not args.uf2 and not args.dry_run:
        if not _interactive():
            _err("give --port /dev/serial/by-id/... (see `dusty doctor`)")
            return 2
        port = choose_port(board)
        if not port:
            return 1

    # Port checks come first: a refused port never triggers a download.
    refusals: list[str] = []
    if port and not args.uf2:
        chk = P.check_port(port, board=board, force=args.force)
        for w in chk.warnings:
            print(f"warning: {w}", file=sys.stderr)
        refusals = chk.errors

    try:
        plan = flash.build_plan(board, args.role, lock=lock, tools=cat.tools,
                                version=args.fw_version, port=port, erase=not args.no_erase,
                                uf2=args.uf2)
    except CatalogError as e:
        _err(str(e))
        return 2

    if args.dry_run:
        flash.print_plan(plan, dry_run=True)
        for f in plan.files:
            state = "cached and verified" if firmware.is_cached(f) else "not downloaded yet"
            print(f"Cache:    {firmware.cached_path(f).name}: {state}")
    if refusals:
        for r in refusals:
            _err(f"refusing: {r}")
        return 1
    if args.dry_run:
        if not port and not args.uf2:
            print("No --port given: PORT above is a placeholder.")
        return 0

    try:
        for f in plan.files:
            firmware.ensure(f)
    except firmware.FirmwareError as e:
        _err(str(e))
        return 1
    flash.print_plan(plan)

    if args.uf2:
        if not args.uf2_drive:
            return 0
        if not args.yes:
            print(f"Nothing was copied. Add --yes to copy the file onto {args.uf2_drive}.")
            return 0
        try:
            dest = flash.copy_uf2(firmware.cached_path(plan.files[0]), args.uf2_drive)
        except (ValueError, OSError) as e:
            _err(str(e))
            return 1
        print(f"Copied to {dest}. The board reboots into MeshCore when the copy completes.")
        return 0

    if not args.yes:
        print("Nothing was run. Check the board and port above, then add --yes to flash.")
        return 0
    if doctor.service_active("ModemManager"):
        print("warning: ModemManager is running and may grab the port while flashing "
              "(sudo systemctl stop ModemManager)", file=sys.stderr)
    chk = P.check_port(port, board=board, force=args.force)      # state may have changed
    if chk.errors:
        for r in chk.errors:
            _err(f"refusing: {r}")
        return 1
    rc = flash.run_plan(plan)
    if rc == 0:
        print("Flashed. The first start takes up to 30 s. Next: dusty radio config --port <port> "
              "--name <name> --preset us --wait 60")
    return rc


def _read_secret(arg: str | None) -> bytes | None:
    from ..radiosetup.companion import parse_channel_secret
    if arg is None:
        return None
    text = sys.stdin.readline() if arg == "-" else arg
    return parse_channel_secret(text)


def run_config(args: argparse.Namespace) -> int:
    return config_result(args)[0]


def config_result(args: argparse.Namespace) -> tuple[int, dict | None]:
    """`dusty radio config`, returning (exit code, summary). `dusty setup` uses the
    summary's ``secret`` to give the other companions the first one's channel."""
    from ..radiosetup import companion as C
    from ..radiosetup import configure as CFG
    from ..radiosetup import ports as P
    from ..radiosetup.presets import get_preset

    channel = None if args.no_channel else args.channel
    try:
        preset = get_preset(args.preset)
        C.validate_name(args.name)
        if channel:
            C.validate_channel_name(channel)
        secret = _read_secret(args.channel_secret)
    except ValueError as e:
        _err(str(e))
        return 2, None
    chk = P.check_port(args.port)
    if chk.errors:
        for r in chk.errors:
            _err(f"refusing: {r}")
        return 1, None
    password = None
    if args.set_admin_password:
        password = getpass.getpass("New admin password: ")
        if password != getpass.getpass("Again: "):
            _err("the passwords differ")
            return 2, None
    wait = getattr(args, "wait", 0.0)
    try:
        res = CFG.configure_radio(args.port, name=args.name, preset=preset, kind=args.role,
                                  channel=channel, channel_secret=secret, tx_power=args.tx_power,
                                  admin_password=password, reboot=not args.no_reboot,
                                  connect=(lambda p: C.connect(p, wait=wait)) if wait else None)
    except Exception as e:  # noqa: BLE001 - radio, console and serial errors alike
        _err(f"{type(e).__name__}: {e}")
        return 1, None
    fw = f", {res['firmware']}" if res.get("firmware") else ""
    print(f"Configured {args.port} ({res['kind']}{fw}):")
    for d in res["done"]:
        print(f"  - {d}")
    for w in res["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    if res.get("new_secret"):
        s = res["new_secret"]
        print()
        print(f"New private channel {channel!r}. Its secret is shown only now: add it to your "
              "phone and to every other radio that should share the channel. Anyone who has it "
              "can read the channel.")
        print(f"  secret: {s.hex()}")
        print(f"  link:   {C.share_url(channel, s)}")
        print(f"  another radio: dusty radio config --port <port> --name <name> --channel {channel} "
              "--channel-secret -   (then paste the secret)")
    return 0, res


def run_info(args: argparse.Namespace) -> int:
    from ..radiosetup import configure as CFG
    from ..radiosetup import ports as P

    chk = P.check_port(args.port)
    if chk.errors:
        for r in chk.errors:
            _err(f"refusing: {r}")
        return 1
    try:
        info = CFG.radio_info(args.port, kind=args.role)
    except Exception as e:  # noqa: BLE001
        _err(f"{type(e).__name__}: {e}")
        return 1
    if args.json:
        print(json.dumps(info, indent=2, default=str))
        return 0
    r = info.get("radio") or {}
    print(f"{args.port}: {info['kind']}")
    print(f"  name:     {info.get('name', '')}")
    extra = info.get("model") or info.get("board") or ""
    print(f"  firmware: {info.get('firmware', '')}" + (f" ({extra})" if extra else ""))
    if r:
        print(f"  radio:    {r.get('freq')} MHz, BW {r.get('bw')}, SF{r.get('sf')}, CR{r.get('cr')}")
    if info.get("tx_power") is not None:
        print(f"  tx power: {info['tx_power']} dBm")
    if info.get("channels") is not None:
        print("  channels: " + (", ".join(f"{c['idx']}:{c['name']}" for c in info["channels"]) or "-"))
    if info.get("packets"):
        print("  packets:  " + ", ".join(f"{k} {v}" for k, v in info["packets"].items()))
    if info.get("clock"):
        print(f"  clock:    {info['clock']}")
    return 0
