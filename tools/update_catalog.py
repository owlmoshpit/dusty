#!/usr/bin/env python3
# owner: T5
"""Regenerate catalog/meshcore.lock.toml from catalog/boards.toml and MeshCore's releases.

    .venv/bin/python tools/update_catalog.py                       # 1.19.0 + fallback 1.17.1
    .venv/bin/python tools/update_catalog.py --version 1.20.0 --fallback 1.19.0
    .venv/bin/python tools/update_catalog.py --check               # offline: lock vs boards.toml

For every board and role it finds the release asset on GitHub, downloads it once into
the dusty firmware cache (``$DUSTY_CACHE_DIR/firmware`` or ``~/.cache/dusty/firmware``),
and checks that:
- the computed sha256 equals GitHub's ``digest``;
- the size matches;
- an ESP32 merged image carries the image magic at the board's offset and the right
  chip id.

It fails when a board/role has no asset in the default release. The fallback release
covers companion roles only; its gaps are recorded under ``[[missing]]``.

Stdlib only. GITHUB_TOKEN (or GH_TOKEN) is used if set.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from dusty.catalog import (  # noqa: E402
    KINDS_BY_METHOD, CatalogError, load_catalog, load_lock,
)
from dusty.config import cache_dir  # noqa: E402

REPO = "meshcore-dev/MeshCore"
API = f"https://api.github.com/repos/{REPO}"
USER_AGENT = "dusty-update-catalog"
DEFAULT_VERSION = "1.19.0"
DEFAULT_FALLBACK = "1.17.1"
FALLBACK_ROLES = ("companion-usb", "companion-ble")
EXT_BY_KIND = {"merged-bin": "-merged.bin", "dfu-zip": ".zip", "uf2": ".uf2"}
# ESP image header: magic 0xE9 at byte 0, chip id (little-endian u16) at byte 12.
ESP_MAGIC = 0xE9
ESP_CHIP_IDS = {"esp32": 0x0000, "esp32s2": 0x0002, "esp32c3": 0x0005, "esp32s3": 0x0009,
                "esp32c6": 0x000D, "esp32h2": 0x0010}


def _request(url: str, accept: str = "application/vnd.github+json") -> urllib.request.Request:
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def get_release(tag: str) -> dict:
    with urllib.request.urlopen(_request(f"{API}/releases/tags/{tag}"), timeout=60) as r:
        return json.load(r)


def asset_regex(variant: str, asset_part: str, version: str, kind: str) -> re.Pattern:
    ext = re.escape(EXT_BY_KIND[kind])
    return re.compile(rf"^{re.escape(variant)}_{re.escape(asset_part)}-v{re.escape(version)}"
                      rf"-(?P<build>[0-9a-f]{{7,12}}){ext}$")


def pick_asset(assets: list[dict], variant: str, asset_part: str, version: str,
               kind: str) -> dict | None:
    rx = asset_regex(variant, asset_part, version, kind)
    hits = [a for a in assets if rx.match(a["name"])]
    if len(hits) > 1:
        raise SystemExit(f"ambiguous assets for {variant} {asset_part} {kind}: "
                         f"{[a['name'] for a in hits]}")
    return hits[0] if hits else None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def download(asset: dict, dest_dir: Path, log) -> tuple[Path, str]:
    """Download once into the cache; returns (path, sha256). Reuses a cached file whose
    hash matches GitHub's digest."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / asset["name"]
    want = (asset.get("digest") or "").removeprefix("sha256:")
    if dest.exists() and dest.stat().st_size == asset["size"]:
        got = sha256_file(dest)
        if not want or got == want:
            return dest, got
    part = dest.with_name(dest.name + ".part")
    log(f"  download {asset['name']} ({asset['size']} bytes)")
    with urllib.request.urlopen(_request(asset["browser_download_url"], "application/octet-stream"),
                                timeout=120) as r, open(part, "wb") as f:
        for chunk in iter(lambda: r.read(1 << 16), b""):
            f.write(chunk)
    part.replace(dest)
    return dest, sha256_file(dest)


def check_esp_image(path: Path, chip: str, offset: int) -> None:
    """The merged image must hold the bootloader image header where esptool will expect it.
    ESP32-S3 boots from 0x0; classic ESP32 boots from 0x1000, so its merged images are
    padded with 0xFF up to 0x1000 and still written at 0x0."""
    boot = {"esp32": 0x1000}.get(chip, 0x0)
    pos = boot - offset
    data = path.read_bytes()[: pos + 16]
    if pos < 0 or len(data) < pos + 14 or data[pos] != ESP_MAGIC:
        raise SystemExit(f"{path.name}: no ESP image magic at file offset {pos:#x} "
                         f"(chip {chip}, flash offset {offset:#x})")
    chip_id = int.from_bytes(data[pos + 12:pos + 14], "little")
    if chip in ESP_CHIP_IDS and chip_id != ESP_CHIP_IDS[chip]:
        raise SystemExit(f"{path.name}: image chip id {chip_id:#06x}, expected {chip} "
                         f"({ESP_CHIP_IDS[chip]:#06x})")


def generate(version: str, fallback: str, *, boards_path: Path | None, fw_dir: Path,
             fetch_release=get_release, fetch=download, log=print, today: str | None = None) -> str:
    cat = load_catalog(boards_path)
    releases_meta: dict[str, dict] = {}
    entries: list[dict] = []
    missing: list[dict] = []
    tag_cache: dict[str, dict] = {}

    def release(tag: str) -> dict:
        if tag not in tag_cache:
            log(f"release {tag}")
            tag_cache[tag] = fetch_release(tag)
        return tag_cache[tag]

    for ver, purpose in ((version, "default"), (fallback, "fallback")):
        if not ver:
            continue
        roles_here = list(cat.roles) if purpose == "default" else list(FALLBACK_ROLES)
        builds, published, notes = set(), set(), set()
        for board in cat.boards:
            for role_id, method in board.roles.items():
                if role_id not in roles_here:
                    continue
                role = cat.roles[role_id]
                tag = f"{role.release}-v{ver}"
                rel = release(tag)
                published.add(str(rel.get("published_at", ""))[:10])
                m = re.search(r"https://blog\.meshcore\.io/\S+", rel.get("body") or "")
                if m:
                    notes.add(m.group(0).rstrip(").,"))
                found = []
                for kind in KINDS_BY_METHOD[method]:
                    a = pick_asset(rel.get("assets", []), board.variant, role.asset, ver, kind)
                    if a is None:
                        found = None
                        break
                    found.append((kind, a))
                if found is None:
                    if purpose == "default":
                        raise SystemExit(f"{board.id} {role_id}: no {method} asset for variant "
                                         f"{board.variant!r} in {tag}; fix boards.toml")
                    missing.append({"version": ver, "board": board.id, "role": role_id})
                    log(f"  missing {board.id} {role_id} in {tag}")
                    continue
                for kind, a in found:
                    path, sha = fetch(a, fw_dir, log)
                    want = (a.get("digest") or "").removeprefix("sha256:")
                    if want and sha != want:
                        raise SystemExit(f"{a['name']}: sha256 {sha} != GitHub digest {want}")
                    if path.stat().st_size != a["size"]:
                        raise SystemExit(f"{a['name']}: size differs from the release")
                    if kind == "merged-bin":
                        assert board.esptool is not None
                        check_esp_image(path, board.esptool.chip, board.esptool.offset)
                    builds.add(asset_regex(board.variant, role.asset, ver, kind)
                               .match(a["name"]).group("build"))
                    entries.append({"version": ver, "board": board.id, "role": role_id,
                                    "kind": kind, "tag": tag, "asset": a["name"],
                                    "url": a["browser_download_url"], "size": a["size"],
                                    "sha256": sha})
        if len(builds) > 1:
            raise SystemExit(f"MeshCore {ver}: assets come from several builds {sorted(builds)}")
        releases_meta[ver] = {
            "build": builds.pop() if builds else "",
            "published": min(p for p in published if p) if any(published) else "",
            "notes": sorted(notes)[0] if notes else "",
            "roles": roles_here, "purpose": purpose}
    return render(version, fallback, releases_meta, entries, missing,
                  today or _dt.date.today().isoformat())


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def render(version: str, fallback: str, releases: dict, entries: list[dict], missing: list[dict],
           today: str) -> str:
    out = [
        "# GENERATED by tools/update_catalog.py from catalog/boards.toml and the MeshCore",
        "# GitHub releases. Do not edit by hand. Schema: catalog/README.md.",
        "# Every sha256 was computed from the downloaded file and equals GitHub's digest.",
        "",
        "schema = 1",
        f"generated = {_q(today)}",
        f"default = {_q(version)}",
        f"fallback = {_q(fallback)}",
        "",
    ]
    for v, r in releases.items():
        out += [f"[releases.{_q(v)}]", f"build = {_q(r['build'])}",
                f"published = {_q(r['published'])}", f"notes = {_q(r['notes'])}",
                "roles = [" + ", ".join(_q(x) for x in r["roles"]) + "]",
                f"purpose = {_q(r['purpose'])}", ""]
    for e in entries:
        out += ["[[firmware]]"]
        for k in ("version", "board", "role", "kind", "tag", "asset", "url"):
            out.append(f"{k} = {_q(e[k])}")
        out += [f"size = {e['size']}", f"sha256 = {_q(e['sha256'])}", ""]
    for m in missing:
        out += ["[[missing]]"] + [f"{k} = {_q(m[k])}" for k in ("version", "board", "role")] + [""]
    return "\n".join(out).rstrip("\n") + "\n"


def check(boards_path: Path | None = None, lock_path: Path | None = None) -> list[str]:
    """Offline consistency check; returns problems (empty means fine)."""
    problems = []
    try:
        cat = load_catalog(boards_path)
        lock = load_lock(lock_path)
    except CatalogError as e:
        return [str(e)]
    ids = {b.id: b for b in cat.boards}
    for f in lock.firmware:
        b = ids.get(f.board)
        if b is None:
            problems.append(f"{f.asset}: board {f.board!r} is not in boards.toml")
        elif f.role not in b.roles:
            problems.append(f"{f.asset}: {f.board} has no role {f.role!r}")
        elif f.kind not in KINDS_BY_METHOD[b.roles[f.role]]:
            problems.append(f"{f.asset}: kind {f.kind} does not fit method {b.roles[f.role]}")
    for b in cat.boards:
        for role, method in b.roles.items():
            have = {f.kind for f in lock.files(b.id, role)}
            for kind in KINDS_BY_METHOD[method]:
                if kind not in have:
                    problems.append(f"{b.id} {role}: no {kind} in MeshCore {lock.default}; "
                                    "run tools/update_catalog.py")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", default=DEFAULT_VERSION, help="MeshCore release to pin")
    ap.add_argument("--fallback", default=DEFAULT_FALLBACK,
                    help="second release for companion roles ('' for none)")
    ap.add_argument("--boards", type=Path, help="boards.toml (default: catalog/boards.toml)")
    ap.add_argument("--out", type=Path, default=ROOT / "catalog" / "meshcore.lock.toml")
    ap.add_argument("--check", action="store_true", help="offline check of the existing lock")
    a = ap.parse_args(argv)
    if a.check:
        problems = check(a.boards, a.out)
        for p in problems:
            print(f"catalog: {p}", file=sys.stderr)
        print("catalog: ok" if not problems else f"catalog: {len(problems)} problem(s)")
        return 1 if problems else 0
    text = generate(a.version, a.fallback, boards_path=a.boards, fw_dir=cache_dir() / "firmware")
    a.out.write_text(text, encoding="utf-8")
    print(f"wrote {a.out.relative_to(ROOT) if a.out.is_relative_to(ROOT) else a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
