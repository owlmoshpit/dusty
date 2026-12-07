# owner: T5
"""catalog/boards.toml, catalog/meshcore.lock.toml, tools/update_catalog.py and
`dusty boards`. Offline: generate() runs against fake releases and fake downloads."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import tomllib
from pathlib import Path

import pytest
from dusty import catalog_dir, cli
from dusty.catalog import (KINDS_BY_METHOD, ROLES, CatalogError, load_catalog, load_lock,
                           loads_catalog, loads_lock)

REPO = Path(__file__).resolve().parents[2]
BOARDS_TEXT = (catalog_dir() / "boards.toml").read_text()
LOCK_TEXT = (catalog_dir() / "meshcore.lock.toml").read_text()
CAT = load_catalog()
LOCK = load_lock()
OWNED = ("heltec-v4", "heltec-t114", "rak4631")


def _load_tool():
    spec = importlib.util.spec_from_file_location("update_catalog", REPO / "tools" / "update_catalog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


UC = _load_tool()


# --- boards.toml --------------------------------------------------------------------------

def test_catalog_loads_with_unique_ids():
    ids = [b.id for b in CAT.boards]
    assert len(ids) == len(set(ids)) >= 3
    assert set(CAT.roles) == set(ROLES)


def test_owned_boards_are_listed_untested_with_notes():
    for bid in OWNED:
        b = CAT.board(bid)
        assert b.tested is False and b.notes and b.summary and b.gotchas


def test_every_board_has_what_the_guide_pages_need():
    for b in CAT.boards:
        assert b.name and b.vendor and b.url.startswith("https://") and b.variant
        assert b.roles and all(r in ROLES for r in b.roles)
        if "esptool" in b.roles.values():
            assert b.esptool is not None and b.esptool.offset == 0
            assert b.esptool.after in ("watchdog-reset", "hard-reset")


def test_usb_hints_have_no_usb_prefix():
    for b in CAT.boards:
        for h in b.usb.by_id if b.usb else ():
            assert not h.lower().startswith("usb-")


def test_board_lookup_suggests():
    with pytest.raises(CatalogError, match="heltec-v4"):
        CAT.board("heltec-v40")


def test_guesses_from_by_id_name_and_vid_pid():
    name = "usb-EXAMPLE_Espressif_USB_JTAG_serial_debug_unit_0001-if00"
    assert "heltec-v4" in [b.id for b in CAT.guesses(name, None)]
    assert "rak4631" in [b.id for b in CAT.guesses(
        "usb-EXAMPLE_RAKwireless_WisCore_RAK4631_Board_0001-if00", None)]
    assert "heltec-v3" in [b.id for b in CAT.guesses("usb-EXAMPLE_x-if00", "10c4:ea60")]
    assert CAT.guesses("usb-EXAMPLE_Nothing_Like_It-if00", "ffff:ffff") == []


def _first_board_block(text: str) -> tuple[str, str]:
    head, rest = text.split("\n[[board]]\n", 1)
    return head, "[[board]]\n" + rest


@pytest.mark.parametrize("old,new,msg", [
    ('variant = "heltec_v4"', 'variant = "heltec_v4"\ncolour = "red"', "colour"),
    ('id = "heltec-v4"', 'id = "Heltec V4"', "id"),
    ('mcu = "esp32-s3"', 'mcu = "esp8266"', "mcu"),
    ('tested = false', 'tested = "no"', "tested"),
    ('repeater = "esptool" }', 'repeater = "jtag" }', "jtag"),
    ('schema = 1', 'schema = 2', "schema"),
])
def test_catalog_validation(old, new, msg):
    assert old in BOARDS_TEXT
    with pytest.raises(CatalogError, match=msg):
        loads_catalog(BOARDS_TEXT.replace(old, new, 1))


def test_catalog_rejects_usb_prefixed_hint_and_duplicate_ids():
    bad = re.sub(r'by_id = \["', 'by_id = ["usb-', BOARDS_TEXT, count=1)
    with pytest.raises(CatalogError, match="usb-"):
        loads_catalog(bad)
    head, boards = _first_board_block(BOARDS_TEXT)
    first = boards.split("\n[[board]]\n")[0]
    with pytest.raises(CatalogError, match="duplicate"):
        loads_catalog(BOARDS_TEXT + "\n" + first + "\n")


def test_readme_documents_every_board_key():
    readme = (catalog_dir() / "README.md").read_text()
    keys = set()
    for b in tomllib.loads(BOARDS_TEXT)["board"]:
        keys |= set(b)
    for k in keys:
        assert f"`{k}`" in readme or f"[board.{k}]" in readme, k
    for k in ("version", "board", "role", "kind", "tag", "asset", "url", "size", "sha256"):
        assert f"`{k}`" in readme


# --- meshcore.lock.toml -------------------------------------------------------------------

def test_lock_pins_default_and_fallback():
    assert LOCK.default == "1.19.0" and LOCK.fallback == "1.17.1"
    assert LOCK.releases["1.19.0"].purpose == "default"
    assert set(LOCK.releases["1.17.1"].roles) == {"companion-usb", "companion-ble"}


def test_every_board_role_has_default_files_of_the_right_kinds():
    for b in CAT.boards:
        for role, method in b.roles.items():
            files = LOCK.files(b.id, role)
            assert {f.kind for f in files} == set(KINDS_BY_METHOD[method]), (b.id, role)
            for f in files:
                assert f.asset.startswith(f"{b.variant}_") and f"-v{LOCK.default}-" in f.asset
                assert f.url.endswith("/" + f.asset) and f.size > 10_000
                assert re.fullmatch(r"[0-9a-f]{64}", f.sha256)
                assert f.tag == f"{CAT.roles[role].release}-v{f.version}"


def test_lock_builds_are_consistent():
    for v, rel in LOCK.releases.items():
        for f in LOCK.firmware:
            if f.version == v:
                assert f"-{rel.build}" in f.asset


def test_fallback_has_companions_only():
    for f in LOCK.firmware:
        if f.version == LOCK.fallback:
            assert f.role in ("companion-usb", "companion-ble")


def test_resolve_version():
    assert LOCK.resolve_version(None) == LOCK.resolve_version("default") == "1.19.0"
    assert LOCK.resolve_version("fallback") == "1.17.1"
    assert LOCK.resolve_version("v1.19.0") == "1.19.0"
    with pytest.raises(CatalogError):
        LOCK.resolve_version("1.2.3")


@pytest.mark.parametrize("old,new", [
    (r'sha256 = "[0-9a-f]{64}"', 'sha256 = "abc"'),
    (r'url = "https://github\.com/[^"]+"', 'url = "https://example.org/fw.bin"'),
    (r'kind = "merged-bin"', 'kind = "elf"'),
])
def test_lock_validation(old, new):
    with pytest.raises(CatalogError):
        loads_lock(re.sub(old, new, LOCK_TEXT, count=1))


def test_update_catalog_check_passes():
    assert UC.check() == []
    assert UC.main(["--check"]) == 0


def test_update_catalog_check_finds_gaps(tmp_path):
    lock = tmp_path / "lock.toml"
    blocks = LOCK_TEXT.split("\n[[firmware]]\n")
    lock.write_text("\n[[firmware]]\n".join(blocks[:1] + blocks[2:]))
    problems = UC.check(lock_path=lock)
    assert len(problems) == 1 and "run tools/update_catalog.py" in problems[0]


# --- generate() against fake releases -----------------------------------------------------

def _esp_image(chip_id: int, pad: int = 0) -> bytes:
    hdr = bytes([0xE9, 3, 2, 0x4F]) + bytes(8) + chip_id.to_bytes(2, "little") + bytes(2)
    return b"\xff" * pad + hdr + b"\x00" * 64


def _mini_boards(tmp_path: Path, ids: tuple[str, ...]) -> Path:
    head, boards = _first_board_block(BOARDS_TEXT)
    chosen = [blk for blk in boards.split("\n[[board]]\n")
              if re.search(r'^id = "([^"]+)"', blk.removeprefix("[[board]]\n"), re.M).group(1) in ids]
    text = head + "\n" + "\n".join(
        ("" if blk.startswith("[[board]]") else "[[board]]\n") + blk for blk in chosen)
    p = tmp_path / "boards.toml"
    p.write_text(text)
    assert [b.id for b in load_catalog(p).boards] == list(ids)
    return p


class FakeGitHub:
    """Releases with one asset per board/role/kind, made from boards.toml."""

    def __init__(self, boards: Path, versions: dict[str, str], skip: set[str] = frozenset(),
                 bad_digest: set[str] = frozenset()):
        self.cat = load_catalog(boards)
        self.blobs: dict[str, bytes] = {}
        self.releases: dict[str, dict] = {}
        self.fetched: list[str] = []
        for ver, build in versions.items():
            for role in self.cat.roles.values():
                tag = f"{role.release}-v{ver}"
                rel = self.releases.setdefault(tag, {
                    "tag_name": tag, "published_at": "2026-12-03T10:00:00Z",
                    "body": "Notes: https://blog.meshcore.io/2026/12/03/release-x", "assets": []})
                for b in self.cat.boards:
                    for rid, method in b.roles.items():
                        if self.cat.roles[rid].release != role.release or rid != role.id:
                            continue
                        for kind in KINDS_BY_METHOD[method]:
                            name = f"{b.variant}_{role.asset}-v{ver}-{build}{UC.EXT_BY_KIND[kind]}"
                            if name in skip:
                                continue
                            if kind == "merged-bin":
                                chip = b.esptool.chip
                                data = _esp_image(UC.ESP_CHIP_IDS[chip], 0x1000 if chip == "esp32" else 0)
                            else:
                                data = name.encode() * 400
                            self.blobs[name] = data
                            digest = hashlib.sha256(data).hexdigest()
                            if name in bad_digest:
                                digest = "0" * 64
                            rel["assets"].append({
                                "name": name, "size": len(data), "digest": f"sha256:{digest}",
                                "browser_download_url":
                                    f"https://github.com/meshcore-dev/MeshCore/releases/download/{tag}/{name}"})

    def release(self, tag):
        return self.releases[tag]

    def fetch(self, asset, dest_dir, log):
        self.fetched.append(asset["name"])
        dest_dir.mkdir(parents=True, exist_ok=True)
        p = dest_dir / asset["name"]
        p.write_bytes(self.blobs[asset["name"]])
        return p, hashlib.sha256(p.read_bytes()).hexdigest()


def test_generate_and_reload(tmp_path):
    boards = _mini_boards(tmp_path, ("heltec-v4", "rak4631", "t-beam"))
    gh = FakeGitHub(boards, {"1.19.0": "a292187", "1.17.1": "d929643"})
    text = UC.generate("1.19.0", "1.17.1", boards_path=boards, fw_dir=tmp_path / "fw",
                       fetch_release=gh.release, fetch=gh.fetch, log=lambda s: None,
                       today="2026-12-07")
    lock_path = tmp_path / "lock.toml"
    lock_path.write_text(text)
    lock = load_lock(lock_path)
    assert lock.default == "1.19.0" and lock.releases["1.19.0"].build == "a292187"
    assert lock.releases["1.19.0"].published == "2026-12-03"
    assert lock.releases["1.19.0"].notes == "https://blog.meshcore.io/2026/12/03/release-x"
    assert UC.check(boards, lock_path) == []
    # 3 + 3*2 + 2 (t-beam: ble + repeater) default files, companions only for the fallback
    assert sum(f.version == "1.19.0" for f in lock.firmware) == 3 + 6 + 2
    assert sum(f.version == "1.17.1" for f in lock.firmware) == 2 + 4 + 1
    assert all(f.sha256 == hashlib.sha256(gh.blobs[f.asset]).hexdigest() for f in lock.firmware)


def test_generate_missing_default_asset_is_fatal(tmp_path):
    boards = _mini_boards(tmp_path, ("heltec-v4",))
    gh = FakeGitHub(boards, {"1.19.0": "a292187"},
                    skip={"heltec_v4_repeater-v1.19.0-a292187-merged.bin"})
    with pytest.raises(SystemExit, match="heltec-v4 repeater"):
        UC.generate("1.19.0", "", boards_path=boards, fw_dir=tmp_path / "fw",
                    fetch_release=gh.release, fetch=gh.fetch, log=lambda s: None)


def test_generate_missing_fallback_asset_is_recorded(tmp_path):
    boards = _mini_boards(tmp_path, ("heltec-v4",))
    gh = FakeGitHub(boards, {"1.19.0": "a292187", "1.17.1": "d929643"},
                    skip={"heltec_v4_companion_radio_ble-v1.17.1-d929643-merged.bin"})
    text = UC.generate("1.19.0", "1.17.1", boards_path=boards, fw_dir=tmp_path / "fw",
                       fetch_release=gh.release, fetch=gh.fetch, log=lambda s: None)
    assert '[[missing]]\nversion = "1.17.1"\nboard = "heltec-v4"\nrole = "companion-ble"' in text


def test_generate_rejects_digest_mismatch(tmp_path):
    boards = _mini_boards(tmp_path, ("heltec-t114",))
    name = "Heltec_t114_repeater-v1.19.0-a292187.zip"
    gh = FakeGitHub(boards, {"1.19.0": "a292187"}, bad_digest={name})
    with pytest.raises(SystemExit, match="GitHub digest"):
        UC.generate("1.19.0", "", boards_path=boards, fw_dir=tmp_path / "fw",
                    fetch_release=gh.release, fetch=gh.fetch, log=lambda s: None)


def test_generate_rejects_mixed_builds(tmp_path):
    boards = _mini_boards(tmp_path, ("heltec-v4",))
    gh = FakeGitHub(boards, {"1.19.0": "a292187"})
    for a in gh.releases["repeater-v1.19.0"]["assets"]:
        new = a["name"].replace("a292187", "bbbbbbb")
        gh.blobs[new] = gh.blobs[a["name"]]
        a["name"] = new
    with pytest.raises(SystemExit, match="several builds"):
        UC.generate("1.19.0", "", boards_path=boards, fw_dir=tmp_path / "fw",
                    fetch_release=gh.release, fetch=gh.fetch, log=lambda s: None)


def test_asset_regex_is_anchored():
    rx = UC.asset_regex("heltec_v4", "repeater", "1.19.0", "merged-bin")
    assert rx.match("heltec_v4_repeater-v1.19.0-a292187-merged.bin")
    assert not rx.match("heltec_v4_r8_repeater-v1.19.0-a292187-merged.bin")
    assert not rx.match("heltec_v4_repeater-v1.19.0-a292187.bin")
    assert not rx.match("xheltec_v4_repeater-v1.19.0-a292187-merged.bin")


def test_check_esp_image(tmp_path):
    s3 = tmp_path / "s3.bin"
    s3.write_bytes(_esp_image(9))
    UC.check_esp_image(s3, "esp32s3", 0)
    classic = tmp_path / "esp32.bin"
    classic.write_bytes(_esp_image(0, 0x1000))
    UC.check_esp_image(classic, "esp32", 0)
    with pytest.raises(SystemExit, match="chip id"):
        UC.check_esp_image(s3, "esp32c3", 0)
    with pytest.raises(SystemExit, match="magic"):
        UC.check_esp_image(s3, "esp32", 0)        # classic chip expects the header at 0x1000


def test_cached_real_firmware_matches_the_lock():
    """When the maintainer's firmware cache exists, the pinned merged images there must
    hash to the lock and carry the right ESP header. Skipped on a fresh machine."""
    real = Path.home() / ".cache" / "dusty" / "firmware"
    checked = 0
    for b in CAT.boards:
        for role in b.roles:
            for f in LOCK.files(b.id, role):
                p = real / f.asset
                if not p.is_file():
                    continue
                assert UC.sha256_file(p) == f.sha256, f.asset
                if f.kind == "merged-bin":
                    UC.check_esp_image(p, b.esptool.chip, b.esptool.offset)
                checked += 1
    if not checked:
        pytest.skip("no cached firmware")


# --- dusty boards -------------------------------------------------------------------------

def test_cli_boards_table(capsys):
    assert cli.main(["boards"]) == 0
    out = capsys.readouterr().out
    for b in CAT.boards:
        assert b.id in out
    assert LOCK.default in out


def test_cli_boards_json(capsys):
    assert cli.main(["boards", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert [b["id"] for b in d["boards"]] == [b.id for b in CAT.boards]
    assert d["meshcore"]["default"] == "1.19.0" and d["tools"]["esptool"] == "5.7.0"
    v4 = d["boards"][0]
    assert v4["id"] == "heltec-v4" and v4["tested"] is False
    assert {f["version"] for f in v4["firmware"]["companion-usb"]} == {"1.19.0", "1.17.1"}
    assert {f["version"] for f in v4["firmware"]["repeater"]} == {"1.19.0"}


def test_cli_boards_one(capsys):
    assert cli.main(["boards", "rak4631"]) == 0
    out = capsys.readouterr().out
    assert "RAK" in out and "dusty guide rak4631" in out and "Gotchas" in out
    assert cli.main(["boards", "rak4631", "--json"]) == 0
    assert [b["id"] for b in json.loads(capsys.readouterr().out)["boards"]] == ["rak4631"]
    assert cli.main(["boards", "rak463"]) == 2
    assert "did you mean" in capsys.readouterr().err
