"""``dusty sim demo``: two simulated meshes, a scripted conversation, a timeline.

This is the first thing a new user runs, so the output explains itself: who said
what, who heard it, what crossed to the other mesh, and what stayed home and why.
Everything runs on the virtual clock: about two simulated minutes in a few
milliseconds. The demo also checks itself and exits 1 if a line crossed twice or
a message that must stay home did not.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import timeline as tl
from .world import SimWorld

BRIDGE = "friends"
CHANNEL = "dusty"
LOCAL_CHANNEL = "Family"
USERS = {"alpha": ("Ann", "Cat"), "bravo": ("Bob", "Dee")}


@dataclass(frozen=True)
class Step:
    t: float
    mesh: str
    user: str
    text: str
    channel: str = CHANNEL     # "" with ``to`` set: a direct message
    to: str = ""
    crosses: bool = True       # the demo's own check: should it reach the other mesh?


SCRIPT = (
    Step(0, "alpha", "Ann", "Anyone up at the lake this weekend?"),
    Step(20, "bravo", "Bob", "We'll be there Saturday morning."),
    Step(40, "alpha", "Cat", "Dinner's at six.", channel=LOCAL_CHANNEL, crosses=False),
    Step(55, "alpha", "Ann", "Can you bring the map?", channel="", to="Cat", crosses=False),
    Step(70, "alpha", "Cat", "[bravo] Bob: I typed this to look relayed", crosses=False),
    Step(85, "bravo", "Dee", "Bring the big tent!"),
)
RUN_FOR_S = 120.0


def build(seed: int | str = 1, *, loss: float = 0.0, repeaters: int = 0) -> SimWorld:
    """The demo world: meshes alpha and bravo, one base station and two handhelds each."""
    world = SimWorld(seed=seed)
    for name, users in USERS.items():
        mesh = world.add_mesh(name, loss=loss, repeaters=repeaters)
        world.add_station(mesh, bridges=((BRIDGE, CHANNEL),))
        for user in users:
            world.add_user(mesh, user)
    for step in SCRIPT:
        radio = world.mesh(step.mesh).user(step.user)
        if step.to:
            world.at(step.t, lambda r=radio, s=step: r.dm(s.to, s.text))
        else:
            world.at(step.t, lambda r=radio, s=step: r.say(s.channel, s.text))
    return world


FORWARDER = "demo forwarder"    # never "relay": the hosted relay is a separate service


def header(world: SimWorld) -> list[str]:
    lines = ["dusty sim demo: two simulated meshes linked by a demo forwarder", ""]
    for name, mesh in world.meshes.items():
        st = mesh.stations[0]
        lines.append(f"  {name:<6} a base station (radio {st.radio.name}) and two handhelds: "
                     f"{' and '.join(mesh.users)}")
    lines += [
        f"  Both stations bridge their #{CHANNEL} channel as \"{BRIDGE}\". #{LOCAL_CHANNEL} stays "
        f"inside each mesh.",
        "  A demo forwarder (fwd) in this process passes bridged messages between the",
        "  stations. Nothing goes over the Internet, no radio is used, and the times below",
        "  are simulated.",
        "",
        f"{'time':>7}  {'where':<6} what happened",
    ]
    return lines


def summary(world: SimWorld) -> tuple[list[str], list[str]]:
    """The summary lines, and a list of problems (empty when the demo behaved)."""
    problems: list[str] = []
    crossed: list[str] = []
    txs = world.transmissions()
    seen: dict[tuple[str, str], int] = {}
    for e in txs:
        seen[(e.where, e.text)] = seen.get((e.where, e.text), 0) + 1
        names = [n for h in world.timeline.of(tl.HEARD, where=e.where, who=e.who, text=e.text)
                 for n in h.to]                    # every wave, direct and via repeaters
        who = f"heard by {tl.join_names(dict.fromkeys(names))}" if names else "heard by nobody"
        crossed.append(f"    on {e.where}: {e.text}  ({who})")
    for (mesh, text), n in seen.items():
        if n > 1:
            problems.append(f"{text!r} was transmitted {n} times on {mesh}")
    for step in SCRIPT:
        hits = [e for e in txs if e.text.endswith(f"{step.user}: {step.text}")]
        if step.crosses and not hits and world.meshes[step.mesh].air.loss == 0:
            problems.append(f"{step.user}'s {step.text!r} did not cross")
        if not step.crosses and hits:
            problems.append(f"{step.user}'s {step.text!r} crossed but should have stayed home")

    stayed: list[str] = []
    for e in world.timeline.of(tl.KEPT):
        stayed.append(f"    #{e.channel} on {e.where}: {e.sender}: {e.text}  (not a bridged channel)")
    for e in world.timeline.of(tl.DIRECT):
        stayed.append(f"    direct message on {e.where}, {e.who} to {tl.join_names(e.to)}: {e.text}  "
                      f"(never reaches a station)")
    for e in world.timeline.of(tl.DROP_UP):
        stayed.append(f"    #{e.channel} on {e.where}: {e.sender}: {e.text}  "
                      f"({tl.UP_REASONS.get(e.reason, e.reason)})")

    air = []
    for name, mesh in world.meshes.items():
        st = mesh.stations[0]
        air.append(f"{name} {mesh.air.airtime.get(st.radio.name, 0.0):.2f} s")
    budget = world.stations[0].cfg.limits.airtime_pct / 100 * 3600
    lines = ["", "Summary",
             f"  Crossed to the other mesh, each transmitted once ({len(txs)}):", *crossed,
             f"  Stayed home ({len(stayed)}):", *stayed,
             f"  Relayed airtime per base station: {', '.join(air)} (each may use {budget:.0f} s an hour)",
             "",
             "Next: `dusty doctor` checks this computer for real radios, and `dusty guide` is the user guide."]
    return lines, problems


def run(seed: int | str = 1, *, loss: float = 0.0, repeaters: int = 0,
        out: Callable[[str], None] = print) -> int:
    """Build, run and print the demo. Returns the exit code (1 if its own check failed)."""
    world = build(seed, loss=loss, repeaters=repeaters)
    for line in header(world):
        out(line)
    world.timeline.sinks.append(
        lambda e: e.kind != tl.STATUS and out(tl.describe(e, start=world.clock.start, relay=FORWARDER,
                                                          relay_where="fwd")))
    world.run_for(RUN_FOR_S)
    lines, problems = summary(world)
    for line in lines:
        out(line)
    for p in problems:
        out(f"PROBLEM: {p}")
    return 1 if problems else 0


__all__ = ["BRIDGE", "CHANNEL", "LOCAL_CHANNEL", "SCRIPT", "Step", "build", "header", "run", "summary"]
