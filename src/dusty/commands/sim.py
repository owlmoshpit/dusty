# owner: T4
"""`dusty sim demo|up|say|down`: simulated meshes, no hardware. Design: docs/design/sim.md."""

from __future__ import annotations

import sys

from . import group

TOKEN_ENV = "DUSTY_SIM_TOKEN"


def register(subparsers) -> None:
    sub = group(subparsers, "sim", "simulated meshes talking through a relay (no hardware)")

    p = sub.add_parser(
        "demo", help="two simulated meshes and a scripted conversation",
        description="Two simulated meshes, alpha and bravo, each with a base station and two "
                    "handheld users, linked through a small in-process forwarder. A scripted "
                    "conversation plays out on a simulated clock and is printed as a timeline: "
                    "who said what, where it was heard, what crossed, and what stayed home and why.")
    p.add_argument("--seed", default="1", help="random seed (same seed, same timeline; default 1)")
    p.add_argument("--loss", type=float, default=0.0, metavar="P",
                   help="chance that a radio misses a packet, 0-1 (default 0)")
    p.add_argument("--repeaters", type=int, default=0, metavar="N",
                   help="repeaters per mesh that re-flood each packet once (default 0)")
    p.set_defaults(func=run_demo)

    p = sub.add_parser(
        "up", help="run one simulated mesh and its base station against a real relay",
        description="Run a simulated mesh (a base station plus handhelds you add with `dusty sim "
                    "say`) whose station is the real station code, connected to a real relay "
                    "broker as NETWORK. Runs in the foreground until Ctrl-C or `dusty sim down`.")
    p.add_argument("--network", help="network name, e.g. bravo (default: from a join token)")
    p.add_argument("--relay", metavar="HOST:PORT", help="the relay broker (default: from a join token)")
    p.add_argument("--token", help=f"a join token (dusty1:...) or the network's relay secret; "
                                   f"default ${TOKEN_ENV}, which keeps it out of the process list")
    p.add_argument("--transport", choices=["websockets", "tcp"], default="websockets",
                   help="MQTT over WebSocket (default) or plain TCP (local stacks)")
    p.add_argument("--no-tls", action="store_true", help="plain connection (local testing only)")
    p.add_argument("--ca-file", help="CA certificate, only for a relay with a self-signed certificate")
    p.add_argument("--ws-path", default="/mqtt", help="WebSocket path (default /mqtt)")
    p.add_argument("--bridge", default="friends", help="bridge name (default friends)")
    p.add_argument("--channel", default="dusty", help="bridged channel on the simulated mesh (default dusty)")
    p.add_argument("--radio-name", default="BaseStation", help="the simulated base radio's node name")
    p.set_defaults(func=run_up)

    p = sub.add_parser("down", help="stop simulated meshes started with `dusty sim up`")
    p.add_argument("--network", help="only this one (default: every one running here)")
    p.set_defaults(func=run_down)

    p = sub.add_parser("say", help="a handheld in a running `dusty sim up` mesh sends a channel message",
                       description="A simulated handheld in the mesh started with `dusty sim up "
                                   "--network NETWORK` sends TEXT. The handheld is created the "
                                   "first time its sender name is used.")
    p.add_argument("network")
    p.add_argument("text")
    p.add_argument("--sender", default="SimUser", help="the handheld's node name (default SimUser)")
    p.add_argument("--channel", default=None, help="channel (default: the bridged channel)")
    p.set_defaults(func=run_say)


# --- helpers -------------------------------------------------------------------------

def _err(msg: str, code: int = 2) -> int:
    print(f"dusty sim: {msg}", file=sys.stderr)
    return code


def _quiet_logs(args) -> None:
    """The timeline already says what the station did; keep its INFO logs out of the way."""
    import logging

    if not getattr(args, "verbose", False):
        for name in ("dusty.station", "dusty.bus"):
            logging.getLogger(name).setLevel(logging.WARNING)


# --- demo ----------------------------------------------------------------------------

def run_demo(args) -> int:
    from dusty.sim import demo

    _quiet_logs(args)
    if not 0.0 <= args.loss <= 1.0:
        return _err("--loss must be between 0 and 1")
    if not 0 <= args.repeaters <= 8:
        return _err("--repeaters must be 0-8")
    seed = int(args.seed) if str(args.seed).isdigit() else args.seed
    return demo.run(seed, loss=args.loss, repeaters=args.repeaters,
                    out=lambda line: print(line, flush=True))


# --- up ------------------------------------------------------------------------------

def _split_relay(value: str) -> tuple[str, int | None]:
    host, sep, port = value.rpartition(":")
    if not sep:
        return value, None
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError(f"bad port in --relay {value!r}")
    return host, int(port)


def resolve_up(args, environ) -> dict:
    """Network, host, port and secret from --token / $DUSTY_SIM_TOKEN, --network and
    --relay. Raises ValueError with a message that never contains the secret."""
    from dusty import config as C
    from dusty.topics import TopicError, check_network_name

    token = args.token or environ.get(TOKEN_ENV, "")
    if not token:
        raise ValueError(f"give the network's relay secret or join token with --token, or set {TOKEN_ENV}")
    host = network = None
    port = None
    secret = token
    if token.startswith(C.TOKEN_PREFIX + ":"):
        try:
            jt = C.parse_join_token(token)
        except C.ConfigError as e:
            raise ValueError(f"token: {e}") from None
        host, port, network, secret = jt.host, jt.port, jt.network, jt.secret
    if args.relay:
        r_host, r_port = _split_relay(args.relay)
        if host is not None and (r_host != host or (r_port and port and r_port != port)):
            raise ValueError("--relay does not match the join token")
        host, port = r_host, r_port or port
    if args.network:
        if network is not None and args.network != network:
            raise ValueError(f"--network {args.network} does not match the join token's network")
        network = args.network
    if not network:
        raise ValueError("give --network (or a join token)")
    if not host:
        raise ValueError("give --relay HOST:PORT (or a join token)")
    try:
        check_network_name(network)
    except TopicError as e:
        raise ValueError(f"network: {e}") from None
    return {"network": network, "host": host, "port": port or 443, "secret": secret}


def run_up(args) -> int:
    import asyncio
    import os
    import signal

    from dusty import config as C
    from dusty.sim import control

    _quiet_logs(args)
    try:
        r = resolve_up(args, os.environ)
    except ValueError as e:
        return _err(str(e))
    tls = not args.no_tls
    try:
        cfg = C.from_dict({
            "network": r["network"],
            "relay": {"host": r["host"], "port": r["port"], "transport": args.transport, "tls": tls,
                      "path": args.ws_path, "ca_file": args.ca_file or ""},
            "bridge": [{"name": args.bridge, "channel": args.channel}],
        })
        sock = control.check_socket_path(control.socket_path(r["network"]))
    except (C.ConfigError, control.ControlError) as e:
        return _err(str(e))

    from dusty.bus import MqttBus
    from dusty.sim.live import LiveSim

    net = r["network"]
    bus = MqttBus(r["host"], r["port"], client_id=net, username=net, password=r["secret"],
                  transport=args.transport, tls=tls, ca_file=args.ca_file or None,
                  ws_path=args.ws_path)
    sim = LiveSim(cfg, bus, socket=sock, radio_name=args.radio_name,
                  out=lambda line: print(line, flush=True))
    print(f"dusty sim up: simulated mesh {net} with base station {args.radio_name}, relay "
          f"{r['host']}:{r['port']} ({args.transport}{', tls' if tls else ', no tls'}), bridge "
          f"{args.bridge} on #{args.channel}.", flush=True)
    print(f"  Send from a simulated handheld:  dusty sim say {net} \"hello\" --sender Bob", flush=True)
    print(f"  Stop it with Ctrl-C or:          dusty sim down --network {net}", flush=True)
    if args.transport == "websockets" and tls and r["host"] in ("127.0.0.1", "localhost"):
        print("  (a local stack's plain MQTT port needs --transport tcp --no-tls)", flush=True)

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):  # pragma: no cover - non-POSIX
                pass
        await sim.run(stop)

    try:
        asyncio.run(main())
    except control.ControlError as e:
        return _err(str(e), 1)
    print(f"dusty sim up: {net} stopped.", flush=True)
    return 0


# --- say / down -----------------------------------------------------------------------

def run_say(args) -> int:
    from dusty.sim import control

    path = control.socket_path(args.network)
    req = {"cmd": "say", "text": args.text, "sender": args.sender}
    if args.channel:
        req["channel"] = args.channel
    try:
        answer = control.request(path, req)
    except control.ControlError as e:
        return _err(f"no simulated mesh {args.network} is running here ({e}). "
                    f"Start one with `dusty sim up --network {args.network} ...`.", 1)
    if not answer.get("ok"):
        return _err(str(answer.get("error", "refused")), 1)
    print(f"{answer['sender']} on #{answer['channel']} in {answer['network']}: \"{args.text}\" "
          f"({answer.get('airtime_s', 0):.2f} s on air)")
    return 0


def run_down(args) -> int:
    import time

    from dusty.sim import control

    paths = [control.socket_path(args.network)] if args.network else control.running_sockets()
    if not paths:
        print("No `dusty sim up` is running here.")
        return 0
    rc = 0
    for path in paths:
        name = path.name.removesuffix(control.SOCKET_SUFFIX)
        try:
            answer = control.request(path, {"cmd": "stop"})
        except control.ControlError:
            if path.is_socket():
                path.unlink()
                print(f"{name}: not running (removed its stale control socket)")
            else:
                print(f"{name}: not running")
                if args.network:
                    rc = 1
            continue
        if not answer.get("ok"):
            print(f"{name}: {answer.get('error', 'refused')}", file=sys.stderr)
            rc = 1
            continue
        deadline = time.monotonic() + 15.0       # wait for a clean shutdown (offline status sent)
        while path.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        print(f"{name}: stopped" if not path.exists() else f"{name}: asked to stop")
    return rc
