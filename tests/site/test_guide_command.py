"""`dusty guide`: lists and prints pages; the guide's commands match the real CLI."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import dusty
import pytest
from dusty import cli
from dusty.commands import guide as g

REPO = Path(__file__).resolve().parents[2]
GUIDE = REPO / "docs" / "guide"


def test_guide_dir_is_the_checkout_guide():
    assert dusty.guide_dir().resolve() == GUIDE.resolve()


def test_every_ordered_page_exists():
    names = [p.name for p in g.guide_pages()]
    assert names[: len(g.PAGE_ORDER)] == list(g.PAGE_ORDER)
    for name in ("heltec-v4", "heltec-t114", "rak4631"):
        assert (GUIDE / "boards" / f"{name}.md").is_file()


def test_list(capsys):
    assert cli.main(["guide"]) == 0
    out = capsys.readouterr().out
    for p in g.guide_pages():
        assert f"  {p.name} " in out
    for b in g.load_boards():
        assert f"  {b['id']} " in out
    assert "heltec-v4" in out


def test_print_page(capsys):
    assert cli.main(["guide", "quickstart"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Quickstart\n==========")
    assert "dusty sim demo" in out
    assert "](" not in out and "```" not in out           # markdown syntax is gone
    assert "(dusty guide hardware)" in out                 # internal links say where to go


def test_print_board_page_with_catalog_facts(capsys):
    assert cli.main(["guide", "heltec-v4"]) == 0
    out = capsys.readouterr().out
    assert "Heltec WiFi LoRa 32 V4" in out
    assert "<!-- catalog -->" not in out
    if g.load_boards():
        assert "Tested through dusty" in out


def test_generated_board_page(capsys):
    hand = {p.stem for p in (GUIDE / "boards").glob("*.md")}
    generated = [b for b in g.load_boards() if b["id"] not in hand]
    if not generated:
        pytest.skip("every catalog board has a hand-written page")
    b = generated[0]
    assert cli.main(["guide", b["id"]]) == 0
    out = capsys.readouterr().out
    assert g.board_info(b)["name"] in out
    assert f"dusty radio flash --board {b['id']}" in out


def test_boards_page_lists_boards(capsys):
    assert cli.main(["guide", "boards"]) == 0
    out = capsys.readouterr().out
    assert "How to choose" in out and "Boards (dusty guide <board>):" in out


def test_unknown_page_suggests(capsys):
    assert cli.main(["guide", "quickstrat"]) == 1
    err = capsys.readouterr().err
    assert "quickstart" in err


def test_raw_prints_markdown(capsys):
    assert cli.main(["guide", "network-sheet", "--raw"]) == 0
    assert capsys.readouterr().out == (GUIDE / "network-sheet.md").read_text(encoding="utf-8")


def test_find_page_variants():
    for q in ("quickstart", "quickstart.md", "QuickStart", "/quickstart/"):
        assert g.find_page(q).name == "quickstart"
    assert g.find_page("boards/heltec-v4").name == "boards/heltec-v4"
    assert g.find_page("heltec-v4").name == "boards/heltec-v4"
    assert g.find_page("boards").name == g.BOARDS_INDEX
    assert g.find_page("no-such-thing") is None


def test_every_page_renders_as_text():
    for p in g.all_pages():
        text = g.render_text(p.markdown(), p.name, width=80)
        assert text.strip(), p.name
        assert "<!-- catalog -->" not in text
        code_free = re.sub(r"^ {4}.*$", "", text, flags=re.M)   # code blocks may be long
        assert max(len(line) for line in code_free.splitlines()) <= 100, p.name


def test_render_text_basics():
    md = ("# Title\n\nSome *text* with `code` and a [link](relay.md#x) and "
          "[site](https://example.org).\n\n- one\n- two\n  - nested\n\n1. first\n2. second\n\n"
          "```sh\ndusty doctor\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    out = g.render_text(md, "index", width=200)
    assert "Title\n=====" in out
    assert "Some text with `code` and a link (dusty guide relay) and site (https://example.org)." in out
    assert "- one\n- two\n  - nested" in out
    assert "1. first\n2. second" in out
    assert "    dusty doctor" in out
    assert "a  b\n-  -\n1  2" in out


def test_resolve_link():
    r = g.resolve_link
    assert r("relay.md", "index") == g.Link("page", "relay")
    assert r("../relay.md#x", "boards/heltec-v4") == g.Link("page", "relay", "x")
    assert r("boards/rak4631.md", "hardware") == g.Link("board", "rak4631")
    assert r("rak4631.md", "boards/heltec-v4") == g.Link("board", "rak4631")
    assert r("boards/index.md", "hardware") == g.Link("board", "index")
    assert r("#here", "relay") == g.Link("anchor", "relay", "here")
    assert r("https://example.org", "relay").kind == "external"
    repo = r("../../examples/station.example.toml", "relay")
    assert repo == g.Link("repo", "https://github.com/owlmoshpit/dusty/blob/main/examples/station.example.toml")
    with pytest.raises(ValueError):
        r("../../../outside.txt", "relay")


def test_page_text_helper_for_setup():
    assert "Heltec" in g.page_text("heltec-v4", width=80)
    with pytest.raises(LookupError):
        g.page_text("no-such-board")


# --- the guide documents the real command line -------------------------------------
#
# Every `dusty ...` line in a code block must parse with the real parser. Inline
# mentions (`dusty radio config --preset us`) are often partial, so for those only
# the sub-command path and the option names are checked.

_SHELL_STOP = re.compile(r"\s(\||>|&&|;|#|2>&1)(\s|$)")


def _guide_commands():
    found = set()
    for path in sorted(GUIDE.rglob("*.md")) + [REPO / "README.md"]:
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(REPO).as_posix()
        blocks = re.findall(r"```[a-z]*\n(.*?)```", text, flags=re.S)
        for ln in (ln for b in blocks for ln in b.replace("\\\n", " ").splitlines()):
            found.add((where, "block", ln.strip()))
        for ln in re.findall(r"`(dusty [^`]+)`", text):
            found.add((where, "inline", ln.strip()))
    out = []
    for where, kind, ln in sorted(found):
        if not ln.startswith("dusty ") or "..." in ln or "\u2026" in ln or "<" in ln:
            continue
        ln = _SHELL_STOP.split(ln)[0].strip()
        out.append((where, kind, ln))
    return out


def _walk(argv):
    """Follow sub-commands; return (parser, remaining args, path)."""
    import argparse

    parser = cli.build_parser(plugins=False)
    path = []
    while argv:
        subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs or argv[0] not in subs[0].choices:
            break
        parser = subs[0].choices[argv[0]]
        path.append(argv.pop(0))
    return parser, argv, path


@pytest.mark.parametrize("where,kind,line", _guide_commands())
def test_guide_commands_match_the_cli(where, kind, line):
    argv = shlex.split(line)[1:]
    if argv[:1] in (["cam"], ["relayd"]):
        pytest.skip("plugin command")
    if " / " in line:
        pytest.skip("a summary line, not a command")
    if kind == "block":
        try:
            cli.build_parser(plugins=False).parse_args(argv)
        except SystemExit as e:
            if e.code != 0:          # --help and --version exit 0
                pytest.fail(f"{where}: `{line}` does not parse (exit {e.code})")
        return
    parser, rest, path = _walk(list(argv))
    assert path or (rest and rest[0].startswith("-")), f"{where}: `{line}`: unknown command"
    known = {o for a in parser._actions for o in a.option_strings}
    for tok in rest:
        if tok.startswith("--"):
            assert tok.split("=", 1)[0] in known, f"{where}: `{line}`: no option {tok} on `dusty {' '.join(path)}`"
