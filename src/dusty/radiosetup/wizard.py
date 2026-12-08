# owner: T5
"""``dusty setup``: which boards, which role each, guide, flash, config, station init,
relay join.

Every step is a ``dusty`` command line. The wizard shows it and then:
- runs T5's own steps (doctor, radio flash, radio config) in-process;
- runs ``guide`` and ``station init`` as subprocesses of the same entry point
  (``python -m dusty.cli``);
- runs ``relay join`` in-process too, so the join token's secret never shows up in
  another process's command line (``ps``);
- when a step owned by another task is still a stub in this dusty, prints the command
  for the user to run later instead.

Channel secret: ``--plan`` and the real run use the same steps. Without
``--channel-secret``, the first companion creates the private channel (or keeps the one
it already has, so running setup again changes nothing), and the wizard gives that
channel's secret to the other companions. Only a newly created secret is printed, once,
by the first companion's config step.
"""

from __future__ import annotations

import contextlib
import io
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Callable

from ..catalog import Catalog, CatalogError

PLACEHOLDER_PORT = "/dev/serial/by-id/<port>"
DEFAULT_NAMES = {"companion-usb": "BaseStation", "companion-ble": "Handheld", "repeater": "Repeater"}
REDACT = {"--channel-secret"}
SECRET_FROM_FIRST = "<first-companion-channel-secret>"
OTHER_STEPS = {"guide", "station-init", "relay-join"}  # owned by T2/T6: may still be stubs
SUBPROCESS_STEPS = {"guide", "station-init"}


def default_name(role: str, n: int) -> str:
    """BaseStation, BaseStation2, Handheld1, Handheld2, Repeater1, ..."""
    return DEFAULT_NAMES[role] + ("" if role == "companion-usb" and n == 1 else str(n))


@dataclass
class RadioSpec:
    board: str
    role: str = ""
    port: str = ""
    name: str = ""


def parse_radio_spec(text: str) -> RadioSpec:
    """``board=heltec-t114,role=companion-usb,port=/dev/serial/by-id/...,name=Base``.
    A first bare item is the board."""
    spec: dict[str, str] = {}
    for n, part in enumerate(p for p in text.split(",") if p.strip()):
        if "=" not in part:
            if n == 0:
                spec["board"] = part.strip()
                continue
            raise ValueError(f"--radio: {part!r} is not key=value")
        k, v = part.split("=", 1)
        k = k.strip()
        if k not in ("board", "role", "port", "name"):
            raise ValueError(f"--radio: unknown key {k!r} (board, role, port, name)")
        spec[k] = v.strip()
    if "board" not in spec:
        raise ValueError("--radio needs board=<id>")
    return RadioSpec(**spec)


def complete(specs: list[RadioSpec], cat: Catalog) -> list[RadioSpec]:
    """Check boards and roles, fill in default roles and names."""
    out, counts = [], {}
    have_base = any(s.role == "companion-usb" for s in specs)
    for s in specs:
        board = cat.board(s.board)
        role = s.role
        if not role:
            if not have_base and "companion-usb" in board.roles:
                role, have_base = "companion-usb", True
            elif "companion-ble" in board.roles:
                role = "companion-ble"
            else:
                role = next(iter(board.roles))
        board.flash_method(role)          # raises if the board cannot do it
        counts[role] = counts.get(role, 0) + 1
        name = s.name or default_name(role, counts[role])
        out.append(RadioSpec(board.id, role, s.port, name))
    return out


@dataclass
class Step:
    key: str
    title: str
    argv: list[str]
    missing: list[str] = field(default_factory=list)

    @property
    def display(self) -> str:
        shown, hide = [], False
        for a in self.argv:
            shown.append("****" if hide and not a.startswith("<") else a)
            hide = a in REDACT
        if self.key == "relay-join" and len(shown) > 2 and shown[2] != "-":
            shown[2] = _redact_token(shown[2])
        return "dusty " + shlex.join(shown)


def _redact_token(tok: str) -> str:
    parts = tok.split(":")
    return ":".join(parts[:-1] + ["****"]) if len(parts) > 1 else "****"


def build_steps(radios: list[RadioSpec], *, cat: Catalog | None, network: str = "",
                token: str = "", channel: str = "dusty", preset: str = "us",
                channel_secret: str = "") -> list[Step]:
    steps = [Step("doctor", "check this machine (serial access, ModemManager, ports)", ["doctor"])]
    if not radios:
        radios = [RadioSpec("<board>", "companion-usb", "", "BaseStation")]
        steps.insert(1, Step("boards", "pick boards from the catalog", ["boards"]))
    companions = [r for r in radios if r.role != "repeater"]
    for r in radios:
        bname = cat.board(r.board).name if cat and not r.board.startswith("<") else r.board
        port = r.port or PLACEHOLDER_PORT
        missing = [] if r.port else ["port"]
        steps.append(Step("guide", f"read the {bname} guide", ["guide", r.board]))
        steps.append(Step("flash", f"flash the {bname} as {r.role}",
                          ["radio", "flash", "--board", r.board, "--role", r.role, "--port", port],
                          missing))
        if r.role == "repeater":
            argv = ["radio", "config", "--port", port, "--name", r.name, "--role", "repeater",
                    "--preset", preset]
        else:
            argv = ["radio", "config", "--port", port, "--name", r.name, "--role", "companion",
                    "--preset", preset, "--channel", channel, "--wait", "60"]
            if channel_secret:
                argv += ["--channel-secret", channel_secret]
            elif len(companions) > 1 and r is not companions[0]:
                argv += ["--channel-secret", SECRET_FROM_FIRST]
        steps.append(Step("config", f"configure {r.name} ({r.role})", argv, list(missing)))
    base = next((r for r in radios if r.role == "companion-usb"), None)
    if base is not None:
        net_missing = [] if network else ["network"]
        steps.append(Step("station-init", "write the station config",
                          ["station", "init", "--network", network or "<network>",
                           "--port", base.port or PLACEHOLDER_PORT],
                          net_missing + ([] if base.port else ["port"])))
        steps.append(Step("relay-join", "join the relay (needs a token from the relay operator)",
                          ["relay", "join", token or "-", "--channel", channel],
                          [] if token else ["token"]))
        steps.append(Step("station-run", "start the station (keeps running; or install-service)",
                          ["station", "run"]))
    return steps


SECRET_NOTE = (f"{SECRET_FROM_FIRST}: dusty setup fills this in with the channel secret of the "
               "first companion, which creates the channel (and prints the new secret once) or "
               "keeps the one it already has. By hand, give `--channel-secret -` and paste that "
               "printed secret when asked (it stays out of your shell history), or share the "
               "channel from the MeshCore app.")


def print_plan(steps: list[Step], out: Callable[[str], None] = print) -> None:
    for n, s in enumerate(steps, 1):
        out(f"{n:>2}. {s.title}")
        out(f"    {s.display}")
    if any(SECRET_FROM_FIRST in s.argv for s in steps):
        out("")
        out(SECRET_NOTE)


def is_stub(argv: list[str]) -> bool:
    """True if this dusty only has a stub for the command (or cannot parse it)."""
    from .. import cli
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            args = cli.build_parser(plugins=False).parse_args(argv)
    except SystemExit:
        return True
    return getattr(getattr(args, "func", None), "__qualname__", "").startswith("stub.")


def run_inprocess(argv: list[str]) -> int:
    from .. import cli
    try:
        return cli.main(argv)
    except SystemExit as e:          # argparse errors
        return int(e.code or 0)


def run_config_inprocess(argv: list[str]) -> tuple[int, dict | None]:
    """`dusty radio config ...`, returning the summary too (for the channel secret)."""
    from .. import cli
    from ..commands import radio
    try:
        args = cli.build_parser(plugins=False).parse_args(argv)
        return radio.config_result(args)
    except SystemExit as e:
        return int(e.code or 0), None


def run_subprocess(argv: list[str]) -> int:
    return subprocess.run([sys.executable, "-m", "dusty.cli", *argv]).returncode


def wait_for_port(port: str, timeout: float = 30.0, poll: float = 0.5, gone_wait: float = 3.0,
                  settle: float = 2.0, exists: Callable[[str], bool] = os.path.exists,
                  sleep: Callable[[float], None] = time.sleep) -> bool:
    """After flashing, the board restarts. Native-USB boards drop off the bus for a moment
    (the by-id link disappears), and esptool may exit before that happens; USB-UART bridge
    boards keep their link. So: give the link up to ``gone_wait`` to disappear, wait up to
    ``timeout`` for it to come back, then let the firmware boot for ``settle`` seconds.
    Only checks that the path exists; never opens it."""
    waited = 0.0
    while exists(port) and waited < gone_wait:
        sleep(poll)
        waited += poll
    waited = 0.0
    while not exists(port):
        if waited >= timeout:
            return False
        sleep(poll)
        waited += poll
    sleep(settle)
    return True


@dataclass
class Runner:
    ask: Callable[[str], str] = input
    out: Callable[[str], None] = print
    inprocess: Callable[[list[str]], int] = run_inprocess
    config: Callable[[list[str]], tuple[int, dict | None]] = run_config_inprocess
    subproc: Callable[[list[str]], int] = run_subprocess
    stub: Callable[[list[str]], bool] = is_stub
    wait_port: Callable[[str], bool] = wait_for_port
    yes: bool = False


def run_steps(steps: list[Step], r: Runner) -> int:
    later: list[Step] = []
    shared: bytes | None = None          # the first companion's channel secret
    for n, s in enumerate(steps, 1):
        r.out(f"\nStep {n}/{len(steps)}: {s.title}")
        r.out(f"  {s.display}")
        if s.key == "station-run":
            r.out("  Run this yourself when you are ready; it keeps running in the foreground.")
            continue
        if s.missing:
            r.out(f"  skipped: needs {', '.join(s.missing)}. Run it later with the real values.")
            later.append(s)
            continue
        argv = list(s.argv)
        if SECRET_FROM_FIRST in argv:
            if shared is None:
                r.out("  skipped: needs the channel secret from the first companion. Run it "
                      "later with --channel-secret.")
                later.append(s)
                continue
            argv[argv.index(SECRET_FROM_FIRST)] = shared.hex()
        if s.key in OTHER_STEPS and r.stub(s.argv):
            r.out("  This dusty does not have that command yet. Run it yourself later.")
            later.append(s)
            continue
        if s.key == "guide" and r.yes:
            r.out("  (read it with the command above)")
            continue
        erases = s.key == "flash" and "--no-erase" not in argv
        if not r.yes:
            a = r.ask("  This erases the radio: new identity, and its channels and channel key are "
                      "gone. Flash it? [y/N/q] " if erases else "  Run it? [Y/n/q] ").strip().lower()
            if a.startswith("q"):
                r.out("Stopped. Run `dusty setup` again to continue.")
                return 0
            if a.startswith("n") or (erases and not a.startswith("y")):
                later.append(s)
                continue
        if s.key == "flash":
            argv.append("--yes")
        if s.key == "config":
            rc, res = r.config(argv)
            if rc == 0 and shared is None and res and res.get("secret"):
                shared = res["secret"]
        elif s.key in SUBPROCESS_STEPS:
            rc = r.subproc(argv)
        else:
            rc = r.inprocess(argv)
        if rc != 0:
            r.out(f"  Step failed (exit {rc}). Fix the problem, then run `dusty setup` again "
                  "or the remaining steps by hand.")
            return rc
        if s.key == "flash":
            port = s.argv[s.argv.index("--port") + 1]
            r.out("  Waiting for the board to restart (the first start takes up to 30 s) ...")
            if not r.wait_port(port):
                r.out(f"  {port} did not come back. Unplug and replug the board, then continue.")
    if later:
        r.out("\nStill to do:")
        for s in later:
            r.out(f"  {s.display}")
        if any(SECRET_FROM_FIRST in s.argv for s in later):
            r.out(SECRET_NOTE)
        if any(s.key == "flash" for s in later):
            r.out("  (Flashing erases the radio. Skip it if the radio already runs MeshCore "
                  "companion firmware.)")
    return 0


def ask_radios(cat: Catalog, ask: Callable[[str], str], out: Callable[[str], None],
               choose_port: Callable | None = None) -> list[RadioSpec]:
    out("Which boards do you have? (`dusty boards <id>` explains the trade-offs)")
    for n, b in enumerate(cat.boards, 1):
        out(f"  {n:>2}. {b.name} ({b.id}){'' if b.tested else '  [untested]'}")
    picks = ask("Numbers, comma-separated (one per radio): ").replace(" ", "").split(",")
    radios = []
    for p in picks:
        if not p.isdigit() or not 1 <= int(p) <= len(cat.boards):
            continue
        b = cat.boards[int(p) - 1]
        roles = list(b.roles)
        out(f"What should the {b.name} do?")
        for i, role in enumerate(roles, 1):
            out(f"  {i}. {cat.roles[role].title}: {cat.roles[role].description}")
        a = ask(f"Role [1-{len(roles)}, Enter = 1]: ").strip() or "1"
        role = roles[int(a) - 1] if a.isdigit() and 1 <= int(a) <= len(roles) else roles[0]
        port = ""
        if choose_port is not None:
            out(f"Plug in the {b.name}. Ports:")
            port = choose_port(b) or ""
        n = 1 + sum(r.role == role for r in radios)
        name = ask(f"Node name [{default_name(role, n)}]: ").strip()
        radios.append(RadioSpec(b.id, role, port, name))
    return radios


def collect_and_build(*, cat: Catalog, radios: list[RadioSpec], network: str, token: str,
                      channel: str, preset: str, channel_secret: str) -> list[Step]:
    """Complete the specs and build the steps (the same for --plan and a real run)."""
    return build_steps(complete(radios, cat), cat=cat, network=network, token=token,
                       channel=channel, preset=preset, channel_secret=channel_secret)


__all__ = ["RadioSpec", "Step", "Runner", "parse_radio_spec", "complete", "build_steps",
           "print_plan", "run_steps", "ask_radios", "collect_and_build", "is_stub",
           "wait_for_port", "CatalogError"]
