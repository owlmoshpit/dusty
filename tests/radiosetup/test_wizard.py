# owner: T5
"""`dusty setup`: plan output, spec parsing, and the step runner with fakes."""

from __future__ import annotations

import pytest
from dusty import cli
from dusty.catalog import CatalogError, load_catalog
from dusty.radiosetup import wizard as W

CAT = load_catalog()
PORT = "/dev/serial/by-id/usb-EXAMPLE-if00"


def test_parse_radio_spec():
    s = W.parse_radio_spec(f"board=heltec-v4,role=companion-usb,port={PORT},name=Base")
    assert (s.board, s.role, s.port, s.name) == ("heltec-v4", "companion-usb", PORT, "Base")
    assert W.parse_radio_spec("heltec-t114").board == "heltec-t114"
    for bad in ("role=repeater", "board=x,colour=red", "board=x,oops"):
        with pytest.raises(ValueError):
            W.parse_radio_spec(bad)


def test_complete_defaults_roles_and_names():
    got = W.complete([W.RadioSpec("heltec-v4"), W.RadioSpec("heltec-t114"),
                      W.RadioSpec("rak4631", "repeater"), W.RadioSpec("t-beam")], CAT)
    assert [(r.role, r.name) for r in got] == [
        ("companion-usb", "BaseStation"), ("companion-ble", "Handheld1"),
        ("repeater", "Repeater1"), ("companion-ble", "Handheld2")]
    with pytest.raises(CatalogError):
        W.complete([W.RadioSpec("t-beam", "companion-usb")], CAT)
    with pytest.raises(CatalogError):
        W.complete([W.RadioSpec("no-such-board")], CAT)


def test_steps_order_and_commands():
    radios = W.complete([W.RadioSpec("heltec-v4", port=PORT), W.RadioSpec("rak4631", "repeater")], CAT)
    steps = W.build_steps(radios, cat=CAT, network="alpha", token="hub.example.org:alpha:tok3n")
    assert [s.key for s in steps] == ["doctor", "guide", "flash", "config", "guide", "flash", "config",
                                      "station-init", "relay-join", "station-run"]
    flash = steps[2]
    assert flash.argv == ["radio", "flash", "--board", "heltec-v4", "--role", "companion-usb",
                          "--port", PORT] and not flash.missing
    assert steps[5].missing == ["port"]          # repeater has no port given
    assert "--channel" not in steps[6].argv      # repeaters have no channels
    assert steps[7].argv == ["station", "init", "--network", "alpha", "--port", PORT]
    assert "tok3n" not in steps[8].display and "****" in steps[8].display


def test_secret_is_redacted_in_display():
    radios = W.complete([W.RadioSpec("heltec-v4"), W.RadioSpec("heltec-t114")], CAT)
    steps = W.build_steps(radios, cat=CAT, channel_secret="00" * 16)
    cfg = [s for s in steps if s.key == "config"]
    assert all("00" * 16 in s.argv for s in cfg)
    assert all("00" * 16 not in s.display and "****" in s.display for s in cfg)


def _two_companions(**kw):
    return W.collect_and_build(
        cat=CAT, radios=[W.RadioSpec("heltec-v4", port=PORT),
                         W.RadioSpec("heltec-t114", port=PORT.replace("EXAMPLE", "EXAMPLE_2")),
                         W.RadioSpec("rak4631", "repeater", PORT.replace("EXAMPLE", "EXAMPLE_3"))],
        network="alpha", token="", channel="dusty", preset="us", channel_secret="", **kw)


def test_first_companion_creates_or_keeps_the_others_share():
    first, second, rep = [s for s in _two_companions() if s.key == "config"]
    assert "--channel-secret" not in first.argv
    assert second.argv[second.argv.index("--channel-secret") + 1] == W.SECRET_FROM_FIRST
    assert W.SECRET_FROM_FIRST in second.display
    assert "--channel-secret" not in rep.argv and "--channel" not in rep.argv


def test_plan_and_run_are_the_same_steps(capsys):
    """What --plan prints is what a run executes (with the secret filled in)."""
    steps = _two_companions()
    W.print_plan(steps)
    out = capsys.readouterr().out
    planned = [ln.strip() for ln in out.splitlines() if ln.startswith("    ")]
    assert planned == [s.display for s in steps]
    assert W.SECRET_NOTE in out
    r = Recorder(stubs={"station", "relay"}, secret=bytes(range(16)))
    W.run_steps(steps, r.runner(yes=True))
    ran = [a for a in r.config_calls]
    want = [s.argv for s in steps if s.key == "config"]
    assert len(ran) == len(want) == 3
    for got, planned_argv in zip(ran, want):
        assert [a for a in got if a != bytes(range(16)).hex()] == \
            [a for a in planned_argv if a != W.SECRET_FROM_FIRST]
        assert ("--channel-secret" in got) == ("--channel-secret" in planned_argv)


def test_run_passes_the_first_companions_secret_on():
    r = Recorder(secret=bytes(range(16)))
    W.run_steps(_two_companions(), r.runner(yes=True))
    first, second, rep = r.config_calls
    assert "--channel-secret" not in first
    assert second[second.index("--channel-secret") + 1] == bytes(range(16)).hex()
    assert "--channel-secret" not in rep
    assert not any(bytes(range(16)).hex() in line for line in r.lines)   # never printed


def test_second_companion_waits_for_a_secret():
    r = Recorder(secret=None)                       # e.g. the first had --no-channel
    W.run_steps(_two_companions(), r.runner(yes=True))
    assert len(r.config_calls) == 2                 # first companion + repeater
    assert any("needs the channel secret from the first companion" in s for s in r.lines)


def test_given_secret_goes_to_every_companion():
    steps = W.collect_and_build(cat=CAT, radios=[W.RadioSpec("heltec-v4"), W.RadioSpec("heltec-t114")],
                                network="", token="", channel="dusty", preset="us",
                                channel_secret="ab" * 16)
    assert all("ab" * 16 in s.argv for s in steps if s.key == "config")


class Recorder:
    def __init__(self, stubs=(), answers=(), rc=0, secret=None):
        self.inproc, self.sub, self.lines, self.waited = [], [], [], []
        self.config_calls = []
        self.stubs, self.answers, self.rc, self.secret = set(stubs), list(answers), rc, secret

    def config(self, argv):
        self.config_calls.append(argv)
        self.inproc.append(argv)
        return self.rc, ({"secret": self.secret} if "--channel" in argv else {"secret": None})

    def runner(self, yes):
        return W.Runner(ask=lambda q: self.answers.pop(0) if self.answers else "",
                        out=self.lines.append,
                        inprocess=lambda a: self.inproc.append(a) or self.rc,
                        config=self.config,
                        subproc=lambda a: self.sub.append(a) or self.rc,
                        stub=lambda a: a[0] in self.stubs,
                        wait_port=lambda p: self.waited.append(p) or True, yes=yes)


def _full_steps():
    radios = W.complete([W.RadioSpec("heltec-v4", port=PORT)], CAT)
    return W.build_steps(radios, cat=CAT, network="alpha", token="hub.example.org:alpha:t")


def test_runner_yes_routes_steps_and_reports_stubs():
    r = Recorder(stubs={"station", "relay"})
    assert W.run_steps(_full_steps(), r.runner(yes=True)) == 0
    assert [a[0:2] for a in r.inproc] == [["doctor"], ["radio", "flash"], ["radio", "config"]]
    assert r.inproc[1][-1] == "--yes"
    assert r.waited == [PORT]                    # waited for the board after flashing
    assert r.sub == []                           # guide skipped under --yes, T2 steps are stubs
    text = "\n".join(r.lines)
    assert "Still to do:" in text and "dusty station init --network alpha" in text
    assert "does not have that command yet" in text


def test_runner_station_init_in_a_subprocess_relay_join_in_process():
    r = Recorder(stubs=set())
    W.run_steps(_full_steps(), r.runner(yes=True))
    assert [a[0:2] for a in r.sub] == [["station", "init"]]
    assert r.inproc[-1][0:3] == ["relay", "join", "hub.example.org:alpha:t"]   # token not in ps
    assert not any("alpha:t" in line and "****" not in line for line in r.lines if "relay" in line)


def test_runner_interactive_skip_and_quit():
    r = Recorder(answers=["y", "n", "q"])
    assert W.run_steps(_full_steps(), r.runner(yes=False)) == 0
    assert r.inproc == [["doctor"]] and r.sub == []
    assert any("Stopped" in s for s in r.lines)


def test_runner_stops_on_failure():
    r = Recorder(rc=3)
    assert W.run_steps(_full_steps(), r.runner(yes=True)) == 3
    assert len(r.inproc) == 1


def test_missing_values_are_left_for_later():
    radios = W.complete([W.RadioSpec("heltec-v4")], CAT)
    r = Recorder()
    W.run_steps(W.build_steps(radios, cat=CAT), r.runner(yes=True))
    assert r.inproc == [["doctor"]]
    assert sum("skipped: needs" in s for s in r.lines) == 4


def test_is_stub_on_this_dusty():
    assert W.is_stub(["no-such-command"])
    assert not W.is_stub(["radio", "flash", "--board", "heltec-v4", "--role", "repeater"])
    assert not W.is_stub(["doctor"])


def test_ask_radios():
    answers = iter(["1,3", "", "", "2", "Rep"])   # boards; role, name; role, name
    v4 = next(i for i, b in enumerate(CAT.boards, 1) if b.id == "heltec-v4")
    assert v4 == 1
    lines = []
    prompts = []
    radios = W.ask_radios(CAT, lambda q: prompts.append(q) or next(answers), lines.append)
    assert [(r.board, r.role, r.name) for r in radios] == [
        ("heltec-v4", "companion-usb", ""), (CAT.boards[2].id, list(CAT.boards[2].roles)[1], "Rep")]
    assert "Node name [BaseStation]: " in prompts


def test_default_names():
    assert [W.default_name("companion-usb", n) for n in (1, 2)] == ["BaseStation", "BaseStation2"]
    assert W.default_name("repeater", 1) == "Repeater1"


# --- through the CLI ---------------------------------------------------------------------

def test_cli_plan_default(capsys):
    assert cli.main(["setup", "--plan"]) == 0
    out = capsys.readouterr().out
    for cmd in ("dusty doctor", "dusty boards", "dusty radio flash", "dusty radio config",
                "dusty station init", "dusty relay join", "dusty station run"):
        assert cmd in out


def test_cli_plan_with_radios(capsys):
    rc = cli.main(["setup", "--plan", "--radio", f"board=heltec-v4,port={PORT}", "--radio",
                   "rak4631,role=repeater", "--network", "alpha", "--token", "hub.example.org:alpha:s3cr3t"])
    out = capsys.readouterr().out
    assert rc == 0 and "dusty guide rak4631" in out and "s3cr3t" not in out
    assert "--name Repeater1 --role repeater" in out


def test_cli_plan_rejects_bad_input(capsys):
    assert cli.main(["setup", "--plan", "--radio", "board=heltec-v9"]) == 2
    assert cli.main(["setup", "--plan", "--channel", "#public"]) == 2
    assert cli.main(["setup", "--plan", "--channel-secret", "abc"]) == 2
    assert cli.main(["setup", "--plan", "--network", "Not A Name!"]) == 2


def test_cli_non_tty_without_yes_only_prints(monkeypatch, capsys):
    from dusty.commands import setup
    monkeypatch.setattr(setup, "_interactive", lambda: False)    # even under `pytest -s`
    monkeypatch.setattr(W, "run_steps", lambda *a, **k: pytest.fail("ran steps"))
    assert cli.main(["setup"]) == 0
    assert "Nothing was run" in capsys.readouterr().out


def test_wait_for_port_native_usb_drop_and_return():
    # link still there right after esptool exits, then gone, then back
    seen = iter([True, True, False, False, False, True])
    slept = []
    assert W.wait_for_port("p", exists=lambda p: next(seen), sleep=slept.append)
    assert slept == [0.5, 0.5, 0.5, 0.5, 2.0]        # two polls, two polls, settle


def test_wait_for_port_bridge_board_keeps_its_link():
    slept = []
    assert W.wait_for_port("p", exists=lambda p: True, sleep=slept.append)
    assert sum(slept) == 3.0 + 2.0                   # gone_wait, then settle


def test_wait_for_port_gives_up():
    assert not W.wait_for_port("p", timeout=1, exists=lambda p: False, sleep=lambda s: None)


def test_runner_flash_needs_an_explicit_yes():
    """Enter at the flash prompt skips it (a rerun must not erase the radio again)."""
    r = Recorder(answers=["y", "n", ""])          # doctor, guide, flash: Enter
    prompts = []
    run = r.runner(yes=False)
    ask = run.ask
    run.ask = lambda q: prompts.append(q) or ask(q)
    assert W.run_steps(_full_steps(), run) == 0
    assert not any(a[0:2] == ["radio", "flash"] for a in r.inproc)
    assert any("erases the radio" in q and "[y/N/q]" in q for q in prompts)
    text = "\n".join(r.lines)
    assert "Still to do:" in text and "dusty radio flash" in text
    assert "Skip it if the radio already runs MeshCore" in text


def test_companion_config_waits_for_the_first_start():
    steps = _full_steps()
    cfg = next(s for s in steps if s.key == "config")
    assert cfg.argv[cfg.argv.index("--wait") + 1] == "60"


def test_cli_ask_mode_runs_doctor_first_and_stops_on_fail(monkeypatch, capsys):
    from dusty.commands import setup
    monkeypatch.setattr(setup, "_interactive", lambda: True)
    monkeypatch.setattr(W, "run_inprocess", lambda argv: 1 if argv == ["doctor"] else 0)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("asked a question"))
    assert cli.main(["setup"]) == 1
    assert "Fix the FAIL lines above" in capsys.readouterr().out
