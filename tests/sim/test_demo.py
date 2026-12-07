"""`dusty sim demo` (owner: T4): exits 0, prints the crossings, finishes quickly."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from dusty import cli
from dusty.sim import demo

DUSTY = Path(sys.executable).parent / "dusty"
CROSSINGS = (
    '"[alpha] Ann: Anyone up at the lake this weekend?"',
    '"[bravo] Bob: We\'ll be there Saturday morning."',
    '"[bravo] Dee: Bring the big tent!"',
)


def test_sim_demo_exits_0_and_prints_the_timeline(capsys):
    assert cli.main(["sim", "demo"]) == 0
    out = capsys.readouterr().out
    tx_lines = [line for line in out.splitlines() if "transmits on #dusty" in line]
    assert len(tx_lines) == 3
    for crossing in CROSSINGS:
        assert sum(crossing in line for line in tx_lines) == 1, crossing
    assert "demo forwarder forwards it from alpha to bravo" in out
    assert not re.search(r"\brelay\b", out.split("Summary")[0])   # the demo forwarder is never "relay"
    assert "stays in alpha: #Family is not a bridged channel" in out
    assert "only Cat receives it; direct messages never reach a station or the demo forwarder" in out
    assert "does not send it up: it starts with [net]" in out
    assert "Crossed to the other mesh, each transmitted once (3)" in out
    assert "Stayed home (3)" in out
    assert "PROBLEM" not in out


def test_sim_demo_console_script_is_quick_and_quiet():
    env = {**os.environ}
    started = time.monotonic()
    r = subprocess.run([str(DUSTY), "sim", "demo"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    assert time.monotonic() - started < 10
    assert r.stderr == ""                       # no station log noise on stderr
    assert all(c in r.stdout for c in CROSSINGS)


@pytest.mark.parametrize("loss,repeaters", [(0.0, 1), (0.3, 2), (0.0, 0)])
def test_demo_checks_itself_across_seeds(loss, repeaters):
    for seed in range(1, 21):
        lines: list[str] = []
        assert demo.run(seed, loss=loss, repeaters=repeaters, out=lines.append) == 0, "\n".join(lines)


def test_demo_flags_are_checked(capsys):
    assert cli.main(["sim", "demo", "--loss", "2"]) == 2
    assert cli.main(["sim", "demo", "--repeaters", "99"]) == 2
    assert "between 0 and 1" in capsys.readouterr().err


def test_demo_reports_a_problem_when_a_line_crosses_twice(monkeypatch):
    real = demo.summary

    def doubled(world):
        txs = world.transmissions()
        world.timeline.append(txs[0])            # pretend the first crossing went out twice
        return real(world)

    monkeypatch.setattr(demo, "summary", doubled)
    lines: list[str] = []
    assert demo.run(1, out=lines.append) == 1
    assert any(line.startswith("PROBLEM:") and "transmitted 2 times" in line for line in lines)
