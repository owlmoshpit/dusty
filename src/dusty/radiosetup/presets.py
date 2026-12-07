# owner: T5
"""Radio presets for ``dusty radio config --preset``.

Units are MeshCore's own: frequency in MHz, bandwidth in kHz, coding rate as the
denominator 5..8 (5 means 4/5).

``us``: 910.525 MHz, BW 62.5, SF7, CR5. MeshCore's FAQ (docs/faq.md, 2.3) calls this
"USA/Canada (Recommended)". Upstream keeps the current presets on its app API server
(docs/radio_presets.md), so check there before adding one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    name: str
    freq: float      # MHz
    bw: float        # kHz
    sf: int
    cr: int
    description: str

    def console_args(self) -> str:
        """``<freq>,<bw>,<sf>,<cr>`` as the repeater's ``set radio`` takes it."""
        return f"{_num(self.freq)},{_num(self.bw)},{self.sf},{self.cr}"


def _num(x: float) -> str:
    s = f"{x:.3f}".rstrip("0").rstrip(".")
    return s or "0"


PRESETS: dict[str, Preset] = {
    "us": Preset("us", 910.525, 62.5, 7, 5, "USA/Canada (MeshCore's recommended narrow preset)"),
}

_CUSTOM_RE = re.compile(r"^\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$")


def get_preset(name: str) -> Preset:
    """A named preset, or ``freq,bw,sf,cr`` for custom settings (validated against
    the firmware's own limits: 150-2500 MHz, BW 7-500 kHz, SF 5-12, CR 5-8)."""
    key = name.strip().lower()
    if key in PRESETS:
        return PRESETS[key]
    m = _CUSTOM_RE.match(name)
    if not m:
        raise ValueError(f"unknown preset {name!r}; known: {', '.join(PRESETS)}, "
                         "or freq,bw,sf,cr (e.g. 910.525,62.5,7,5)")
    freq, bw, sf, cr = float(m[1]), float(m[2]), int(m[3]), int(m[4])
    if not (150 <= freq <= 2500 and 7 <= bw <= 500 and 5 <= sf <= 12 and 5 <= cr <= 8):
        raise ValueError("radio settings out of range: freq 150-2500 MHz, bw 7-500 kHz, "
                         "sf 5-12, cr 5-8")
    return Preset("custom", freq, bw, sf, cr, "custom")


def same_settings(p: Preset, freq: float, bw: float, sf: int, cr: int) -> bool:
    return abs(p.freq - freq) < 0.0015 and abs(p.bw - bw) < 0.0015 and p.sf == sf and p.cr == cr
