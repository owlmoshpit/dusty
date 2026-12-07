# owner: T5
"""The board catalog (``catalog/boards.toml``) and firmware lock (``catalog/meshcore.lock.toml``).

Schema: ``catalog/README.md``. Both files ship in the wheel; find them with
:func:`dusty.catalog_dir`. Everything here is stdlib only and cheap to import.

    cat = load_catalog()
    board = cat.board("heltec-v4")
    board.flash_method("companion-usb")        # "esptool"
    lock = load_lock()
    lock.files(board.id, "companion-usb")      # [FirmwareFile(kind="merged-bin", ...)]
"""

from __future__ import annotations

import difflib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import catalog_dir

__all__ = [
    "BOARDS_FILE", "LOCK_FILE", "ROLES", "METHODS", "KINDS_BY_METHOD", "CatalogError",
    "RoleInfo", "UsbHints", "EsptoolParams", "Board", "Catalog", "Release", "FirmwareFile",
    "Lock", "load_catalog", "load_lock", "loads_catalog", "loads_lock",
]

BOARDS_FILE = "boards.toml"
LOCK_FILE = "meshcore.lock.toml"
ROLES = ("companion-usb", "companion-ble", "repeater")
METHODS = ("esptool", "nrfutil")
# Which locked files each flash method needs.
KINDS_BY_METHOD = {"esptool": ("merged-bin",), "nrfutil": ("dfu-zip", "uf2")}
KINDS = ("merged-bin", "dfu-zip", "uf2")
MCUS = ("esp32-s3", "esp32", "nrf52840")
USB_SOURCES = ("seen", "board-json", "bridge-chip")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_VIDPID_RE = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{4}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_URL_PREFIX = "https://github.com/meshcore-dev/MeshCore/releases/download/"


class CatalogError(ValueError):
    """boards.toml or the lock is malformed, or a lookup failed."""


@dataclass(frozen=True)
class RoleInfo:
    id: str
    title: str
    description: str
    release: str      # MeshCore tag prefix: "<release>-v<version>"
    asset: str        # middle part of the firmware file name
    config: str       # "companion" | "console"


@dataclass(frozen=True)
class UsbHints:
    vid_pid: tuple[str, ...] = ()
    by_id: tuple[str, ...] = ()
    source: str = "board-json"

    def matches(self, by_id_name: str | None, vid_pid: str | None) -> bool:
        """True if the by-id name contains one of the hints, or the VID:PID is listed."""
        if vid_pid and vid_pid.lower() in self.vid_pid:
            return True
        name = (by_id_name or "").casefold()
        return any(h.casefold() in name for h in self.by_id)


@dataclass(frozen=True)
class EsptoolParams:
    chip: str
    offset: int
    after: str


@dataclass(frozen=True)
class Board:
    id: str
    name: str
    vendor: str
    mcu: str
    radio: str
    url: str
    variant: str
    roles: dict[str, str]          # role -> flash method, in file order
    tested: bool
    notes: str
    summary: str
    gotchas: tuple[str, ...]
    usb: UsbHints
    esptool: EsptoolParams | None = None

    def flash_method(self, role: str) -> str:
        try:
            return self.roles[role]
        except KeyError:
            raise CatalogError(f"{self.id} cannot be a {role}; it supports: "
                               f"{', '.join(self.roles)}") from None

    def matches_port(self, by_id_name: str | None, vid_pid: str | None) -> bool:
        return self.usb.matches(by_id_name, vid_pid)

    def to_dict(self) -> dict[str, Any]:
        d = {k: getattr(self, k) for k in ("id", "name", "vendor", "mcu", "radio", "url",
                                            "variant", "tested", "notes", "summary")}
        d["roles"] = dict(self.roles)
        d["gotchas"] = list(self.gotchas)
        d["usb"] = {"vid_pid": list(self.usb.vid_pid), "by_id": list(self.usb.by_id),
                    "source": self.usb.source}
        if self.esptool:
            d["esptool"] = {"chip": self.esptool.chip, "offset": hex(self.esptool.offset),
                            "after": self.esptool.after}
        return d


@dataclass(frozen=True)
class Catalog:
    schema: int
    tools: dict[str, str]
    roles: dict[str, RoleInfo]
    boards: tuple[Board, ...]
    common_gotchas: tuple[str, ...] = ()
    source: Path | None = field(default=None, compare=False)

    def board(self, board_id: str) -> Board:
        for b in self.boards:
            if b.id == board_id:
                return b
        close = difflib.get_close_matches(board_id, [b.id for b in self.boards], n=3)
        hint = f" (did you mean {', '.join(close)}?)" if close else ""
        raise CatalogError(f"unknown board {board_id!r}{hint}; see `dusty boards`")

    def role(self, role_id: str) -> RoleInfo:
        try:
            return self.roles[role_id]
        except KeyError:
            raise CatalogError(f"unknown role {role_id!r}; roles: {', '.join(self.roles)}") from None

    def guesses(self, by_id_name: str | None, vid_pid: str | None) -> list[Board]:
        """Boards whose USB hints match a port. Often several: hints are shared."""
        return [b for b in self.boards if b.matches_port(by_id_name, vid_pid)]


@dataclass(frozen=True)
class Release:
    version: str
    build: str
    published: str
    notes: str
    roles: tuple[str, ...]
    purpose: str      # "default" | "fallback"


@dataclass(frozen=True)
class FirmwareFile:
    version: str
    board: str
    role: str
    kind: str         # merged-bin | dfu-zip | uf2
    tag: str
    asset: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Lock:
    schema: int
    generated: str
    default: str
    fallback: str
    releases: dict[str, Release]
    firmware: tuple[FirmwareFile, ...]
    missing: tuple[tuple[str, str, str], ...] = ()     # (version, board, role)
    source: Path | None = field(default=None, compare=False)

    def resolve_version(self, version: str | None) -> str:
        """``None``/"default" -> the default pin, "fallback" -> the fallback pin."""
        if version in (None, "", "default"):
            return self.default
        if version == "fallback":
            if not self.fallback:
                raise CatalogError("the lock has no fallback version")
            return self.fallback
        v = version.removeprefix("v")
        if v not in self.releases:
            raise CatalogError(f"MeshCore {version} is not in the lock; pinned: "
                               f"{', '.join(self.releases)}")
        return v

    def files(self, board: str, role: str, version: str | None = None) -> list[FirmwareFile]:
        v = self.resolve_version(version)
        return [f for f in self.firmware if f.board == board and f.role == role and f.version == v]

    def find(self, board: str, role: str, kind: str, version: str | None = None) -> FirmwareFile:
        for f in self.files(board, role, version):
            if f.kind == kind:
                return f
        v = self.resolve_version(version)
        raise CatalogError(f"no {kind} firmware for {board} as {role} in MeshCore {v}")


# --- loading -----------------------------------------------------------------------

def _check_keys(d: dict, allowed: set[str], required: set[str], where: str) -> None:
    if not isinstance(d, dict):
        raise CatalogError(f"{where}: expected a table")
    unknown = set(d) - allowed
    if unknown:
        raise CatalogError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")
    missing = required - set(d)
    if missing:
        raise CatalogError(f"{where}: missing key(s) {', '.join(sorted(missing))}")


def _str(v: Any, where: str) -> str:
    if not isinstance(v, str):
        raise CatalogError(f"{where}: expected a string")
    return v


def _strs(v: Any, where: str) -> tuple[str, ...]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise CatalogError(f"{where}: expected a list of strings")
    return tuple(v)


def _role(rid: str, d: dict) -> RoleInfo:
    where = f"roles.{rid}"
    keys = {"title", "description", "release", "asset", "config"}
    _check_keys(d, keys, keys, where)
    if d["config"] not in ("companion", "console"):
        raise CatalogError(f"{where}.config: must be companion or console")
    return RoleInfo(rid, *(_str(d[k], f"{where}.{k}") for k in
                           ("title", "description", "release", "asset", "config")))


def _board(d: dict, roles: dict[str, RoleInfo], n: int) -> Board:
    where = f"board[{n}]"
    req = {"id", "name", "vendor", "mcu", "radio", "url", "variant", "roles", "tested", "notes",
           "summary", "gotchas", "usb"}
    _check_keys(d, req | {"esptool"}, req, where)
    bid = _str(d["id"], f"{where}.id")
    if not _ID_RE.match(bid):
        raise CatalogError(f"{where}.id: {bid!r} must match {_ID_RE.pattern}")
    where = f"board {bid}"
    if d["mcu"] not in MCUS:
        raise CatalogError(f"{where}.mcu: must be one of {', '.join(MCUS)}")
    if not isinstance(d["tested"], bool):
        raise CatalogError(f"{where}.tested: expected true or false")
    if not str(d["url"]).startswith("https://"):
        raise CatalogError(f"{where}.url: must be an https URL")
    broles = d["roles"]
    if not isinstance(broles, dict) or not broles:
        raise CatalogError(f"{where}.roles: expected a table of role = method")
    for r, m in broles.items():
        if r not in roles:
            raise CatalogError(f"{where}.roles: unknown role {r!r}")
        if m not in METHODS:
            raise CatalogError(f"{where}.roles.{r}: unknown flash method {m!r}")
    usb = d["usb"]
    _check_keys(usb, {"vid_pid", "by_id", "source"}, {"vid_pid", "by_id", "source"}, f"{where}.usb")
    vid_pid = tuple(x.lower() for x in _strs(usb["vid_pid"], f"{where}.usb.vid_pid"))
    for x in vid_pid:
        if not _VIDPID_RE.match(x):
            raise CatalogError(f"{where}.usb.vid_pid: {x!r} is not vvvv:pppp")
    by_id = _strs(usb["by_id"], f"{where}.usb.by_id")
    if any(h.lower().startswith("usb-") for h in by_id):
        raise CatalogError(f"{where}.usb.by_id: leave out the leading 'usb-'")
    if usb["source"] not in USB_SOURCES:
        raise CatalogError(f"{where}.usb.source: must be one of {', '.join(USB_SOURCES)}")
    esp = None
    if "esptool" in broles.values():
        if "esptool" not in d:
            raise CatalogError(f"{where}: [board.esptool] is required for esptool roles")
        e = d["esptool"]
        _check_keys(e, {"chip", "offset", "after"}, {"chip", "offset", "after"}, f"{where}.esptool")
        if e["after"] not in ("watchdog-reset", "hard-reset"):
            raise CatalogError(f"{where}.esptool.after: watchdog-reset or hard-reset")
        try:
            offset = int(_str(e["offset"], f"{where}.esptool.offset"), 0)
        except ValueError:
            raise CatalogError(f"{where}.esptool.offset: not a number") from None
        esp = EsptoolParams(_str(e["chip"], f"{where}.esptool.chip"), offset, e["after"])
    elif "esptool" in d:
        raise CatalogError(f"{where}: [board.esptool] given but no role uses esptool")
    return Board(
        id=bid, name=_str(d["name"], f"{where}.name"), vendor=_str(d["vendor"], f"{where}.vendor"),
        mcu=d["mcu"], radio=_str(d["radio"], f"{where}.radio"), url=d["url"],
        variant=_str(d["variant"], f"{where}.variant"), roles=dict(broles), tested=d["tested"],
        notes=_str(d["notes"], f"{where}.notes"), summary=_str(d["summary"], f"{where}.summary"),
        gotchas=_strs(d["gotchas"], f"{where}.gotchas"),
        usb=UsbHints(vid_pid, by_id, usb["source"]), esptool=esp)


def loads_catalog(text: str, source: Path | None = None) -> Catalog:
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise CatalogError(f"{source or BOARDS_FILE}: {e}") from None
    _check_keys(d, {"schema", "tools", "roles", "common", "board"},
                {"schema", "tools", "roles", "board"}, BOARDS_FILE)
    if d["schema"] != 1:
        raise CatalogError(f"{BOARDS_FILE}: unsupported schema {d['schema']!r}")
    tools = d["tools"]
    _check_keys(tools, {"esptool", "adafruit_nrfutil"}, {"esptool", "adafruit_nrfutil"}, "tools")
    roles = {rid: _role(rid, r) for rid, r in d["roles"].items()}
    for rid in roles:
        if rid not in ROLES:
            raise CatalogError(f"roles.{rid}: unknown role (known: {', '.join(ROLES)})")
    common = d.get("common", {})
    _check_keys(common, {"gotchas"}, set(), "common")
    boards = tuple(_board(b, roles, n) for n, b in enumerate(d["board"]))
    ids = [b.id for b in boards]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise CatalogError(f"duplicate board id(s): {', '.join(sorted(dup))}")
    return Catalog(schema=1, tools={k: _str(v, f"tools.{k}") for k, v in tools.items()},
                   roles=roles, boards=boards,
                   common_gotchas=_strs(common.get("gotchas", []), "common.gotchas"), source=source)


def load_catalog(path: str | Path | None = None) -> Catalog:
    p = Path(path) if path else catalog_dir() / BOARDS_FILE
    return loads_catalog(p.read_text(encoding="utf-8"), source=p)


def _file(d: dict, n: int) -> FirmwareFile:
    where = f"firmware[{n}]"
    keys = {"version", "board", "role", "kind", "tag", "asset", "url", "size", "sha256"}
    _check_keys(d, keys, keys, where)
    if d["kind"] not in KINDS:
        raise CatalogError(f"{where}.kind: must be one of {', '.join(KINDS)}")
    if not _SHA_RE.match(str(d["sha256"])):
        raise CatalogError(f"{where}.sha256: expected 64 lowercase hex characters")
    if not str(d["url"]).startswith(_URL_PREFIX) or not str(d["url"]).endswith("/" + d["asset"]):
        raise CatalogError(f"{where}.url: must be the MeshCore release URL of the asset")
    if not isinstance(d["size"], int) or isinstance(d["size"], bool) or d["size"] <= 0:
        raise CatalogError(f"{where}.size: expected a positive integer")
    return FirmwareFile(**{k: d[k] for k in keys})


def loads_lock(text: str, source: Path | None = None) -> Lock:
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise CatalogError(f"{source or LOCK_FILE}: {e}") from None
    _check_keys(d, {"schema", "generated", "default", "fallback", "releases", "firmware", "missing"},
                {"schema", "generated", "default", "releases", "firmware"}, LOCK_FILE)
    if d["schema"] != 1:
        raise CatalogError(f"{LOCK_FILE}: unsupported schema {d['schema']!r}")
    releases = {}
    for v, r in d["releases"].items():
        if not _VERSION_RE.match(v):
            raise CatalogError(f"releases.{v}: not a version")
        keys = {"build", "published", "notes", "roles", "purpose"}
        _check_keys(r, keys, keys, f"releases.{v}")
        releases[v] = Release(v, r["build"], r["published"], r["notes"],
                              _strs(r["roles"], f"releases.{v}.roles"), r["purpose"])
    default, fallback = d["default"], d.get("fallback", "")
    if default not in releases:
        raise CatalogError(f"{LOCK_FILE}: default {default!r} has no [releases] entry")
    if fallback and fallback not in releases:
        raise CatalogError(f"{LOCK_FILE}: fallback {fallback!r} has no [releases] entry")
    files = tuple(_file(f, n) for n, f in enumerate(d["firmware"]))
    for f in files:
        if f.version not in releases:
            raise CatalogError(f"{f.asset}: version {f.version} has no [releases] entry")
    missing = []
    for n, m in enumerate(d.get("missing", [])):
        _check_keys(m, {"version", "board", "role"}, {"version", "board", "role"}, f"missing[{n}]")
        missing.append((m["version"], m["board"], m["role"]))
    return Lock(schema=1, generated=str(d["generated"]), default=default, fallback=fallback,
                releases=releases, firmware=files, missing=tuple(missing), source=source)


def load_lock(path: str | Path | None = None) -> Lock:
    p = Path(path) if path else catalog_dir() / LOCK_FILE
    return loads_lock(p.read_text(encoding="utf-8"), source=p)
