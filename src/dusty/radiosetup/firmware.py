# owner: T5
"""Locked firmware files: download once into ``cache_dir()/firmware`` and verify.

A file is used only when its size and sha256 match ``catalog/meshcore.lock.toml``.
A cached file that no longer matches is deleted and downloaded again. A download that
does not match is deleted, and dusty refuses to flash it.
"""

from __future__ import annotations

import hashlib
import os
import urllib.request
from pathlib import Path
from typing import Callable

from ..catalog import FirmwareFile
from ..config import cache_dir

USER_AGENT = "dusty-firmware-fetch"

Fetch = Callable[[str, Path], None]          # (url, destination) -> writes the file


class FirmwareError(RuntimeError):
    """Download failed or the file does not match the lock."""


def firmware_dir() -> Path:
    return cache_dir() / "firmware"


def cached_path(f: FirmwareFile) -> Path:
    return firmware_dir() / f.asset


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def mismatch(path: Path, f: FirmwareFile) -> str:
    """'' if the file matches the lock, else what is wrong."""
    size = path.stat().st_size
    if size != f.size:
        return f"size {size} bytes, the lock says {f.size}"
    got = sha256_file(path)
    if got != f.sha256:
        return f"sha256 {got}, the lock says {f.sha256}"
    return ""


def is_cached(f: FirmwareFile) -> bool:
    p = cached_path(f)
    return p.is_file() and not mismatch(p, f)


def urllib_fetch(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as out:
        for chunk in iter(lambda: r.read(1 << 16), b""):
            out.write(chunk)


def ensure(f: FirmwareFile, fetch: Fetch | None = None, log: Callable[[str], None] = print) -> Path:
    """Return the verified cached file, downloading it if needed."""
    fetch = fetch or urllib_fetch
    dest = cached_path(f)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        why = mismatch(dest, f)
        if not why:
            return dest
        log(f"cached {dest.name} does not match the lock ({why}); downloading it again")
        dest.unlink()
    part = dest.with_name(dest.name + ".part")
    log(f"downloading {f.asset} ({f.size / 1e6:.1f} MB)")
    try:
        fetch(f.url, part)
    except Exception as e:  # noqa: BLE001 - network errors come in many types
        part.unlink(missing_ok=True)
        raise FirmwareError(f"download of {f.url} failed: {e}") from None
    why = mismatch(part, f)
    if why:
        part.unlink(missing_ok=True)
        raise FirmwareError(f"{f.asset}: downloaded file does not match the lock ({why}). "
                            "Refusing to flash it.")
    os.replace(part, dest)
    log(f"verified {f.asset}: size and sha256 match the lock")
    return dest
