from __future__ import annotations

import subprocess
import sys
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from dusty import __version__, cli, plugins

DUSTY = Path(sys.executable).parent / "dusty"


def test_help_lists_every_command(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for name in cli.COMMANDS:
        assert f"    {name} " in out
    assert "relayd" not in out   # the relay server is a private plugin


def test_version(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out.strip() == f"dusty {__version__}"


@pytest.mark.parametrize("argv,name", [
    (["setup"], "setup"), (["doctor"], "doctor"), (["boards", "--json"], "boards"), (["guide", "x"], "guide"),
    (["radio", "info", "--port", "/dev/null"], "radio info"), (["station", "run"], "station run"),
    (["relay", "status"], "relay status"), (["watch"], "watch"), (["sim", "demo"], "sim demo"),
    (["add", "cam"], "add"),
])
def test_stubs_say_not_implemented(argv, name, capsys):
    if not _is_stub(argv):
        pytest.skip(f"`dusty {name}` is implemented now")
    assert cli.main(argv) == 2
    assert f"dusty {name}: not implemented yet" in capsys.readouterr().err


def _is_stub(argv):
    args = cli.build_parser(plugins=False).parse_args(argv)
    return getattr(args.func, "__qualname__", "").startswith("stub.")


def test_group_without_subcommand_prints_its_help(capsys):
    assert cli.main(["radio"]) == 0
    assert "flash" in capsys.readouterr().out


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 0
    assert "<command>" in capsys.readouterr().out


def test_plugins_register_and_failures_only_warn():
    import argparse

    p = argparse.ArgumentParser()
    sub = p.add_subparsers()
    good = EntryPoint("demo", "dusty_test_plugin:register", "dusty.plugins")
    bad = EntryPoint("broken", "no_such_module_xyz", "dusty.plugins")
    module = type(sys)("dusty_test_plugin")

    def register(subparsers):
        q = subparsers.add_parser("demo", help="a plugin command")
        q.set_defaults(func=lambda a: 7)

    module.register = register
    sys.modules["dusty_test_plugin"] = module
    warnings = []
    try:
        status = plugins.load_plugins(sub, eps=[good, bad], warn=warnings.append)
    finally:
        del sys.modules["dusty_test_plugin"]
    assert [s.ok for s in status] == [True, False]
    assert "broken" in warnings[0] and len(warnings) == 1
    assert p.parse_args(["demo"]).func(None) == 7


def test_console_script_runs():
    r = subprocess.run([str(DUSTY), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "station" in r.stdout


def test_register_does_not_import_heavy_libraries():
    code = ("import sys, dusty.cli; dusty.cli.build_parser(plugins=False); "
            "print(sorted(m for m in ('meshcore', 'paho') if m in sys.modules))")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.stdout.strip() == "[]", r.stderr
