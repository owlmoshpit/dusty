# owner: T2
"""`dusty station init|run|status|install-service`: the base station."""

from __future__ import annotations

import argparse
import sys

from . import group

PUBLIC_NAME_NOTE = (
    "Note: the network name is public. Other meshes see it in front of every message "
    "you send them (\"[{net}] Bob: hi\"), and relay viewers see it too. Use a pseudonym, "
    "not your name, call sign or street.")


def register(subparsers) -> None:
    sub = group(subparsers, "station", "the base station: radio <-> relay")

    p = sub.add_parser("init", help="write station.toml (network name, serial port, channels)",
                       description="Write (or update) station.toml. Every value can be given as a "
                                   "flag; missing ones are asked for on a terminal.")
    p.add_argument("--network", help="your network's public name, e.g. alpha")
    p.add_argument("--port", help="/dev/serial/by-id/... of the base radio")
    p.add_argument("--view", action="append", default=[], metavar="CHANNEL",
                   help="a channel to publish read-only for viewers (repeatable)")
    p.add_argument("--fake", help="FakeRadio script (JSON) to use instead of a radio")
    p.add_argument("--config", help="where to write it (default: ~/.config/dusty/station.toml)")
    p.add_argument("--force", action="store_true", help="start from scratch instead of updating")
    p.add_argument("--serial-dir", default=None, help=argparse.SUPPRESS)  # tests: list a temp dir
    p.set_defaults(func=run_init)

    p = sub.add_parser("run", help="run the station in the foreground",
                       description="Run the base station until Ctrl-C.")
    p.add_argument("--config", help="station.toml (default: ~/.config/dusty/station.toml)")
    p.add_argument("--fake", nargs="?", const="demo", metavar="SCRIPT",
                   help="use a FakeRadio script (JSON) instead of the USB radio; 'demo' or no "
                        "value uses the bundled demo.fake.json")
    p.set_defaults(func=run_run)

    p = sub.add_parser("status", help="what the station heard, sent and dropped",
                       description="Read the station's state file and database. Never touches "
                                   "the radio or the relay.")
    p.add_argument("--config", help="station.toml")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=run_status)

    p = sub.add_parser("install-service", help="write a systemd user unit for the station",
                       description="Print (or write with --output) a systemd user unit that runs "
                                   "`dusty station run`. It never installs or starts it: it prints "
                                   "the commands for you to run.")
    p.add_argument("--config", help="station.toml")
    p.add_argument("--output", help="write the unit to this file (default: print it)")
    p.set_defaults(func=run_install_service)


# --- helpers -------------------------------------------------------------------------

def _err(msg: str) -> int:
    print(f"dusty: {msg}", file=sys.stderr)
    return 2


def _config_path(args):
    from pathlib import Path

    from dusty import config as C
    return Path(args.config).expanduser() if getattr(args, "config", None) else C.station_config_path()


def _interactive() -> bool:
    return sys.stdin.isatty()


def _ask(prompt: str, default: str = "") -> str:
    shown = f"{prompt} [{default}]: " if default else f"{prompt}: "
    try:
        answer = input(shown).strip()
    except EOFError:
        answer = ""
    return answer or default


def _load(args):
    from dusty import config as C
    try:
        return C.load(_config_path(args)), None
    except C.ConfigError as e:
        return None, str(e)


# --- init ----------------------------------------------------------------------------

def run_init(args) -> int:
    from pathlib import Path

    from dusty import config as C
    from dusty.station import admin
    from dusty.topics import TopicError, check_network_name

    path = _config_path(args)
    existing = None
    if path.exists() and not args.force:
        try:
            existing = C.load(path)
        except C.ConfigError as e:
            return _err(f"{e}\n(use --force to start a new file)")

    network = args.network or (existing.network if existing else "")
    if not network and _interactive():
        network = _ask("Network name (public, e.g. alpha)")
    if not network:
        return _err("give the network name with --network NAME")
    try:
        check_network_name(network)
    except TopicError as e:
        return _err(f"network: {e}")
    print(PUBLIC_NAME_NOTE.format(net=network), file=sys.stderr)

    fake = str(Path(args.fake).expanduser().resolve()) if args.fake else None
    port = args.port
    listing = args.serial_dir or admin.SERIAL_BY_ID
    if port is None and not (existing and existing.radio.serial_port):
        # Only names are listed; a lone device is never picked silently (it may be
        # a radio another program is using).
        ports = admin.list_serial_ports(listing)
        if _interactive() and ports:
            print("Serial devices found (by name; nothing was opened):")
            for i, p in enumerate(ports, 1):
                print(f"  {i}. {p}")
            pick = _ask("Which one is the base station radio? (number, or Enter for none)")
            if pick.isdigit() and 1 <= int(pick) <= len(ports):
                port = ports[int(pick) - 1]
        elif ports:
            print("Serial devices found (by name; nothing was opened):", file=sys.stderr)
            for p in ports:
                print(f"  {p}", file=sys.stderr)
            print("Not choosing one for you: run again with --port <one of these>.", file=sys.stderr)
        elif not fake:
            print(f"No radio found in {listing}. Plug it in and run again with --port, "
                  "or use --fake to try without one.", file=sys.stderr)
    if port:
        from dusty.radiosetup import ports as P
        try:
            if P.is_protected(port, P.protected_ports()):
                return _err(f"{port} is a protected port ({P.PROTECTED_ENV} or protected_ports "
                            f"in {P.radio_config_path()}); dusty will not use it")
        except P.PortConfigError as e:
            return _err(f"cannot read the protected-port list: {e}")
    if port and not port.startswith(admin.SERIAL_BY_ID + "/"):
        print(f"Warning: {port} is not a {admin.SERIAL_BY_ID} path; /dev/ttyACM* numbers can "
              "change between boots.", file=sys.stderr)

    try:
        cfg = admin.init_config(network, existing=existing, serial_port=port, fake=fake, views=args.view)
        admin.write_config(path, cfg)
    except C.ConfigError as e:
        return _err(str(e))
    print(f"{'Updated' if existing else 'Wrote'} {path}")
    print("Next:")
    if cfg.radio.fake:
        print(f"  dusty station run --config {path}    # with the fake radio")
    else:
        print("  dusty station run --fake demo            # try it without the radio")
    if not cfg.relay_enabled:
        print("  dusty relay join -                       # then paste the token from your relay operator")
    return 0


# --- run -----------------------------------------------------------------------------

def run_run(args) -> int:
    import asyncio
    import signal

    from dusty import config as C

    cfg, err = _load(args)
    if cfg is None:
        return _err(err)
    fake = args.fake or cfg.radio.fake
    if args.fake == "demo":
        import dusty
        fake = str(dusty.examples_dir() / "demo.fake.json")
    # The radio is chosen before anything that could open a serial port is imported.
    if fake:
        from dusty.radio.fake import FakeRadio
        try:
            radio = FakeRadio.from_file(fake)
        except (OSError, ValueError, KeyError, TypeError) as e:
            return _err(f"fake radio script {fake}: {e}")
        radio_desc = f"fake radio ({fake})"
    else:
        if not cfg.radio.serial_port:
            return _err("no [radio] serial_port in the config: run `dusty station init --port ...`, "
                        "or try it with --fake demo")
        from dusty.radio.meshcore import MeshcoreRadio
        radio = MeshcoreRadio(cfg.radio.serial_port, baudrate=cfg.radio.baudrate)
        radio_desc = cfg.radio.serial_port

    bus = None
    r = cfg.relay
    if cfg.relay_enabled:
        secret = C.get_secret(C.SECRET_RELAY)
        if not secret:
            return _err(f"no relay secret ({C.SECRET_RELAY}): run `dusty relay join <token>`")
        if not C.secrets_file_is_private():
            print(f"Warning: {C.secrets_path()} is readable by others; chmod 600 it.", file=sys.stderr)
        from dusty.bus import MqttBus
        bus = MqttBus(r.host, r.port, client_id=cfg.network, username=cfg.network, password=secret,
                      transport=r.transport, tls=r.tls, ca_file=r.ca_file or None, ws_path=r.path)

    if not fake:
        # Like `dusty radio info/config`: never a protected port, and not a port another
        # program has open (a second `station run`, meshcore-cli). A port that is not
        # there yet is fine: the station keeps retrying until the radio is plugged in.
        import os

        from dusty.radiosetup import ports as P
        port = cfg.radio.serial_port
        try:
            if P.is_protected(port, P.protected_ports()):
                return _err(f"refusing: {port} is a protected port ({P.PROTECTED_ENV} or "
                            f"protected_ports in {P.radio_config_path()}); dusty will not touch it")
        except P.PortConfigError as e:
            return _err(f"cannot read the protected-port list: {e}")
        if os.path.exists(port):
            chk = P.check_port(port)
            if chk.use is not None and chk.use.in_use:
                return _err("; ".join(f"refusing: {e}" for e in chk.errors))

    from dusty.station import Station

    station = Station(cfg, radio, bus)
    relay_desc = (f"{r.host}:{r.port} ({r.transport}{', tls' if r.tls else ', no tls'})" if r.host
                  else "none (local only: publishes are logged)")
    print(f"dusty station {cfg.network}: radio {radio_desc}; relay {relay_desc}; "
          f"transmit {'on' if r.transmit else 'off'}. Ctrl-C stops.", flush=True)

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):  # pragma: no cover - non-POSIX
                pass
        await station.run(stop)

    asyncio.run(main())
    print(f"dusty station {cfg.network}: stopped.", flush=True)
    return 0


# --- status ------------------------------------------------------------------------------

def run_status(args) -> int:
    import json
    import time

    from dusty.station import admin
    from dusty.station.state import is_live, read_state, state_path

    cfg, err = _load(args)
    if cfg is None:
        return _err(err)
    state = read_state(state_path(cfg))
    if args.json:
        now = time.time()
        print(json.dumps({"network": cfg.network, "state_file": str(state_path(cfg)),
                          "live": bool(state and is_live(state, now)),
                          "tx_last_hour": admin.recent_transmissions(cfg, now), "state": state},
                         indent=1, sort_keys=True))
    else:
        print(admin.status_report(cfg, state))
    return 0 if state is not None else 1


# --- install-service ------------------------------------------------------------------------

def run_install_service(args) -> int:
    import os
    import shutil
    from pathlib import Path

    from dusty.station import admin

    cfg, err = _load(args)
    if cfg is None:
        return _err(err)
    config_path = _config_path(args).resolve()
    exe = shutil.which("dusty")
    cmd = [exe] if exe else [sys.executable, "-m", "dusty.cli"]
    env = {k: os.environ[k] for k in ("DUSTY_CONFIG_DIR", "DUSTY_STATE_DIR") if os.environ.get(k)}
    unit = admin.render_unit(cfg, config_path, cmd, env)
    if args.output:
        out = Path(args.output).expanduser()
        if admin.is_inside_systemd_dir(out):
            return _err(f"not writing into {admin.systemd_user_dir()}: write the unit somewhere else "
                        "with --output and copy it yourself")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(unit)
        print(f"Wrote {out}", file=sys.stderr)
        for line in admin.install_instructions(str(out)):
            print(line, file=sys.stderr)
    else:
        sys.stdout.write(unit)
        for line in admin.install_instructions(None):
            print(line, file=sys.stderr)
    return 0
