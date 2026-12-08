"""site/build.py and site/check.py: every page is built, links and anchors check out,
the picker lists every catalog board, and boards without a page get one."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest
from dusty.commands import guide as g

REPO = Path(__file__).resolve().parents[2]
GUIDE = REPO / "docs" / "guide"
CATALOG = REPO / "catalog"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


build_mod = _load("dusty_site_build", REPO / "site" / "build.py")
check_mod = _load("dusty_site_check", REPO / "site" / "check.py")

FIXTURE_CATALOG = """
schema = 1
[roles.companion-usb]
title = "Base station (USB companion)"
[roles.repeater]
title = "Repeater"
[common]
gotchas = ["Never power a radio without its antenna."]

[[board]]
id = "heltec-v4"
name = "Heltec WiFi LoRa 32 V4"
vendor = "Heltec"
mcu = "esp32-s3"
radio = "SX1262"
roles = { companion-usb = "esptool", repeater = "esptool" }
tested = true
summary = "A good base station."

[[board]]
id = "fixture-board"
name = "Fixture Board 9000"
vendor = "Example"
mcu = "nrf52840"
roles = { repeater = "nrfutil" }
tested = false
summary = "Exists only in this test catalog."
gotchas = ["A gotcha that only this board has."]
notes = "Never tested."
"""


@pytest.fixture(scope="module")
def real_site(tmp_path_factory):
    out = tmp_path_factory.mktemp("site") / "dist"
    return build_mod.build(out=out)


@pytest.fixture
def fixture_catalog(tmp_path):
    p = tmp_path / "catalog"
    p.mkdir()
    (p / "boards.toml").write_text(FIXTURE_CATALOG, encoding="utf-8")
    return p


def html(out: Path, url: str) -> str:
    return build_mod.out_file(out, url).read_text(encoding="utf-8")


def test_every_guide_page_is_built(real_site):
    out = real_site.out
    pages = g.guide_pages(GUIDE)
    assert [p.name for p in pages[: len(g.PAGE_ORDER)]] == list(g.PAGE_ORDER)
    for p in pages:
        doc = html(out, build_mod.page_url(p.name))
        assert f"<title>{p.title}" in doc.replace("&#x27;", "'")
    for url in ("/", "/guide/", "/boards/", "/status/", "/404.html"):
        assert build_mod.out_file(out, url).is_file(), url
    assert (out / "install.sh").read_bytes() == (REPO / "install.sh").read_bytes()


def test_link_check_passes(real_site):
    count, problems = check_mod.check(real_site.out)
    assert problems == []
    assert count >= len(g.PAGE_ORDER) + 4


def test_check_script_cli(real_site):
    r = subprocess.run([sys.executable, str(REPO / "site" / "check.py"), str(real_site.out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_picker_lists_every_catalog_board(real_site):
    boards = g.load_boards(CATALOG)
    if not boards:
        pytest.skip("catalog/boards.toml has no boards yet")
    picker = html(real_site.out, "/boards/")
    for b in boards:
        assert f'href="/boards/{b["id"]}/"' in picker, b["id"]
        assert build_mod.out_file(real_site.out, f"/boards/{b['id']}/").is_file()
        assert f"--board {b['id']} " in picker
    assert picker.count('<li class="board"') == len(boards)
    assert set(real_site.boards) >= {b["id"] for b in boards}


def test_hand_written_board_pages_get_catalog_facts(real_site):
    for p in (GUIDE / "boards").glob("*.md"):
        if p.stem == "index":
            continue
        doc = html(real_site.out, f"/boards/{p.stem}/")
        assert "&lt;!-- catalog --&gt;" not in doc and "<!-- catalog -->" not in doc
        if any(b["id"] == p.stem for b in g.load_boards(CATALOG)):
            assert "Tested through dusty" in doc, p.stem


def test_fixture_catalog_generates_missing_pages(tmp_path, fixture_catalog):
    built = build_mod.build(out=tmp_path / "dist", catalog=fixture_catalog)
    out = built.out
    assert "fixture-board" in built.generated_boards
    assert "heltec-v4" not in built.generated_boards          # has a hand-written page
    page = html(out, "/boards/fixture-board/")
    assert "Fixture Board 9000" in page
    assert "A gotcha that only this board has." in page
    assert "Never power a radio without its antenna." in page
    assert "dusty radio flash --board fixture-board --role repeater" in page
    picker = html(out, "/boards/")
    assert picker.count('<li class="board"') == 2
    assert 'data-roles="repeater" data-mcu="nrf52840"' in picker
    assert "Tested here" in picker                           # heltec-v4 is tested in the fixture
    # Filters work without JavaScript: radio inputs + :has() rules for each value.
    assert 'id="role-repeater"' in picker and 'id="mcu-esp32-s3"' in picker
    assert '.picker:has(#role-repeater:checked) .board:not([data-roles~="repeater"])' in picker
    # Hand-written board pages that are not in this catalog still get a page.
    assert build_mod.out_file(out, "/boards/rak4631/").is_file()
    assert check_mod.check(out)[1] == []


def test_build_fails_on_a_broken_guide_link(tmp_path):
    guide = tmp_path / "guide"
    (guide / "boards").mkdir(parents=True)
    (guide / "index.md").write_text("# Home\n\nSee [nowhere](nowhere.md).\n", encoding="utf-8")
    with pytest.raises(build_mod.BuildError, match="nowhere.md"):
        build_mod.build(out=tmp_path / "dist", guide_root=guide, catalog=tmp_path / "none")
    (guide / "index.md").write_text("# Home\n\nSee [a board](boards/nope.md).\n", encoding="utf-8")
    with pytest.raises(build_mod.BuildError, match="nope"):
        build_mod.build(out=tmp_path / "dist", guide_root=guide, catalog=tmp_path / "none")


def test_links_and_anchors_are_rewritten(real_site):
    doc = html(real_site.out, "/guide/troubleshooting/")
    assert 'href="/boards/heltec-v4/"' in doc
    assert 'href="/guide/base-station/#3-put-the-dusty-channel-on-your-handhelds"' in doc
    assert 'id="a-radio-disappears-or-flashing-fails-halfway"' in doc
    relay = html(real_site.out, "/guide/relay/")
    assert "https://github.com/owlmoshpit/dusty/blob/main/examples/station.example.toml" in relay
    assert not re.search(r'href="(?!https://github\.com/)[^"]*\.md[#"]', relay)


def test_static_no_cdn_and_no_js_except_status(real_site):
    out = real_site.out
    for page in out.rglob("*.html"):
        doc = page.read_text(encoding="utf-8")
        assert not re.search(r'<(script|link)[^>]+(src|href)="(https?:)?//', doc), page
        has_script = "<script" in doc
        assert has_script == (page == out / "status" / "index.html"), page
    css = list((out / "assets").glob("style.*.css"))
    assert len(css) == 1 and "prefers-color-scheme: dark" in css[0].read_text()


def test_status_page_reads_api_status(real_site):
    doc = html(real_site.out, "/status/")
    assert 'data-endpoint="/api/status"' in doc
    assert "<noscript>" in doc
    js = next((real_site.out / "assets").glob("status.*.js")).read_text()
    assert "/api/status" in js and "textContent" in js and "innerHTML" not in js


def test_status_js_reads_only_fields_of_the_example_status():
    """status.js reads the shape of contracts/relay/api-status.example.json; the relay's
    own test checks its real /api/status against the same file."""
    import json

    example = json.loads((REPO / "contracts" / "relay" / "api-status.example.json").read_text())
    js = (REPO / "site" / "static" / "status.js").read_text()
    assert set(re.findall(r"\bdata\.(\w+)", js)) == {"networks"} <= set(example)
    read = set(re.findall(r"\bn\.(\w+)", js))
    net = example["networks"][0]
    assert read == {"name", "state", "radio", "since", "counts"}
    assert read <= set(net), read - set(net)
    assert all(isinstance(v, int) for v in net["counts"].values())
    assert {n["state"] for n in example["networks"]} == {"online", "offline"}
    for word in ('"text"', '"sender"'):
        assert word not in json.dumps(example)


def test_landing_has_install_command(real_site):
    doc = html(real_site.out, "/")
    assert "curl -LsSf https://raw.githubusercontent.com/owlmoshpit/dusty/main/install.sh | sh" in doc
    assert "dusty sim demo" in doc


def test_checker_catches_missing_targets_and_fragments(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "index.html").write_text(
        '<a href="/a/">ok</a><a href="/a/#here">ok</a><a href="/a/#gone">bad</a>'
        '<a href="/missing/">bad</a><a href="#top">bad</a><a href="/api/status">runtime</a>'
        '<a href="https://example.org/x">external</a><a href="../../etc/passwd">escape</a>',
        encoding="utf-8")
    (tmp_path / "a" / "index.html").write_text('<h2 id="here">x</h2>', encoding="utf-8")
    _, problems = check_mod.check(tmp_path)
    joined = "\n".join(problems)
    assert "#gone" in joined and "/missing/" in joined and "#top" in joined and "escape" in joined
    assert len(problems) == 4


def test_heading_slugs_match_github():
    assert g.heading_slug("3. Put the dusty channel on your handhelds") == \
        "3-put-the-dusty-channel-on-your-handhelds"
    assert g.heading_slug("Flash it without any tools (UF2)") == "flash-it-without-any-tools-uf2"
    assert g.heading_slug("\"Port is busy\" or `x`") == "port-is-busy-or-x"
