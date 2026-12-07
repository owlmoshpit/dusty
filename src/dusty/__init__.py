"""dusty: bridge MeshCore LoRa meshes over the Internet.

The frozen interfaces are documented in docs/design/interfaces.md.
"""

from __future__ import annotations

from pathlib import Path

__version__ = "0.1.0"

__all__ = ["__version__", "contracts_dir"]


def contracts_dir() -> Path:
    """Directory holding the wire contracts (``relay/``, ``mesh/``, ``vectors/``, ``VERSION``).

    An installed wheel carries them as ``dusty/_contracts``; a source checkout
    (including an editable install) reads ``<repo>/contracts``.
    """
    here = Path(__file__).resolve().parent
    packaged = here / "_contracts"
    if packaged.is_dir():
        return packaged
    checkout = here.parent.parent / "contracts"
    if checkout.is_dir():
        return checkout
    raise FileNotFoundError("dusty contracts not found (broken install?)")
