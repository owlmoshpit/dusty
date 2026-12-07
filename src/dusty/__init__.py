"""dusty: bridge MeshCore LoRa meshes over the Internet.

The frozen interfaces are documented in docs/design/interfaces.md.
"""

from __future__ import annotations

from pathlib import Path

__version__ = "0.1.0"

__all__ = ["__version__", "contracts_dir", "catalog_dir", "guide_dir", "examples_dir"]


def _data_dir(packaged_name: str, checkout_rel: str) -> Path:
    """An installed wheel carries data as ``dusty/<packaged_name>``; a source
    checkout (including an editable install) reads ``<repo>/<checkout_rel>``."""
    here = Path(__file__).resolve().parent
    packaged = here / packaged_name
    if packaged.is_dir():
        return packaged
    checkout = here.parent.parent / checkout_rel
    if checkout.is_dir():
        return checkout
    raise FileNotFoundError(f"dusty data {checkout_rel!r} not found (broken install?)")


def contracts_dir() -> Path:
    """Wire contracts: ``relay/``, ``mesh/``, ``vectors/``, ``VERSION``."""
    return _data_dir("_contracts", "contracts")


def catalog_dir() -> Path:
    """Board catalog and firmware lock: ``boards.toml``, ``meshcore.lock.toml`` (owner: T5)."""
    return _data_dir("_catalog", "catalog")


def guide_dir() -> Path:
    """Guide pages in markdown, shared by ``dusty guide`` and the site (owner: T6)."""
    return _data_dir("_guide", "docs/guide")


def examples_dir() -> Path:
    """Example files a new user can run without the repo: ``demo.fake.json``,
    ``station.example.toml``, ``secrets.env.example``."""
    return _data_dir("_examples", "examples")
