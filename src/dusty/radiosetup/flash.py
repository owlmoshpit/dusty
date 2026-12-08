# owner: T5
"""Build, print and (only when asked) run the flash commands for a board and role.

ESP32 (method ``esptool``), from the Heltec V4 bring-up:
- ``uvx esptool@<v> --chip <chip> --port <by-id> erase-flash`` (skipped with ``--no-erase``);
- ``uvx esptool@<v> --chip <chip> --port <by-id> --after <after> write-flash <offset> <merged.bin>``.

Native-USB boards leave download mode with ``--after watchdog-reset``; a plain reset
can leave them there. USB-UART bridge boards use ``hard-reset``. esptool 5.7 already
prefers the v2 flasher stub, so the ``ESPTOOL_STUB_VERSION=2`` work-around from the
bring-up notes is not needed. The merged image goes at 0x0 on every board in the
catalog: ESP32-S3 images start with the bootloader, and classic-ESP32 images are padded
to 0x1000 (``tools/update_catalog.py`` checks both).

nRF52 (method ``nrfutil``), as in MeshCore's FAQ 5.13 and the RAK4631 update:
``uvx adafruit-nrfutil@<v> --verbose dfu serial --package <zip> -p <device> -b 115200
--singlebank --touch 1200``. The 1200-baud touch restarts the board into its
bootloader, which enumerates under a different USB name, so the by-id link vanishes.
The command therefore gets the resolved ``/dev/ttyACMn``.

UF2 (nRF52 alternative): double-press reset, then copy the ``.uf2`` onto the drive
that appears. dusty prints the steps and copies the file itself when given the drive
(it must contain ``INFO_UF2.TXT``).
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..catalog import Board, CatalogError, FirmwareFile, Lock
from .firmware import cached_path

PLACEHOLDER_PORT = "PORT"


@dataclass(frozen=True)
class Step:
    title: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()

    def shell(self) -> str:
        pre = " ".join(f"{k}={shlex.quote(v)}" for k, v in self.env)
        return (pre + " " if pre else "") + shlex.join(self.argv)


@dataclass
class FlashPlan:
    board: Board
    role: str
    version: str
    method: str                      # esptool | nrfutil | uf2
    files: list[FirmwareFile]
    port: str | None
    target: str | None               # what the tool is pointed at (by-id or resolved device)
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    uf2_steps: list[str] = field(default_factory=list)

    @property
    def runnable(self) -> bool:
        return bool(self.steps) and self.target is not None


def _paths(files: list[FirmwareFile]) -> dict[str, Path]:
    return {f.kind: cached_path(f) for f in files}


def build_plan(board: Board, role: str, *, lock: Lock, tools: dict[str, str],
               version: str | None = None, port: str | None = None, erase: bool = True,
               uf2: bool = False, uvx: str = "uvx") -> FlashPlan:
    """The exact commands for flashing ``board`` as ``role``. Nothing is run or fetched;
    firmware paths point into the cache, where :func:`firmware.ensure` puts them."""
    method = board.flash_method(role)
    v = lock.resolve_version(version)
    files = lock.files(board.id, role, v)
    if not files:
        raise CatalogError(f"MeshCore {v} has no firmware for {board.id} as {role}")
    paths = _paths(files)
    if uf2 and method != "nrfutil":
        raise CatalogError(f"{board.name} has no UF2 bootloader; flash it with esptool")
    plan = FlashPlan(board, role, v, "uf2" if uf2 else method, files, port, None)

    if uf2:
        f = lock.find(board.id, role, "uf2", v)
        plan.files = [f]
        plan.uf2_steps = [
            "Plug the board in with a data cable.",
            "Double-press its reset button. A USB drive appears "
            "(it holds INFO_UF2.TXT and CURRENT.UF2).",
            f"Copy {paths['uf2']} onto that drive.",
            "The board reboots into MeshCore when the copy finishes; the drive disappears.",
        ]
        plan.notes.append("UF2 keeps the node's identity and settings.")
        return plan

    if method == "esptool":
        assert board.esptool is not None
        target = port or PLACEHOLDER_PORT
        plan.target = port
        base = (uvx, f"esptool@{tools['esptool']}", "--chip", board.esptool.chip, "--port", target)
        if erase:
            plan.steps.append(Step("erase the whole flash", base + ("erase-flash",)))
            plan.notes.append("erase-flash wipes everything: the node gets a new identity (key), "
                              "and contacts and channels are gone. Use --no-erase to keep them.")
        else:
            plan.notes.append("No erase: the merged image replaces the bootloader and the Bluetooth "
                              "pairing list but keeps the node's settings (MeshCore FAQ 5.13).")
        plan.steps.append(Step(
            f"write MeshCore {v} and restart ({board.esptool.after})",
            base + ("--after", board.esptool.after, "write-flash", hex(board.esptool.offset),
                    str(paths["merged-bin"]))))
        if board.mcu == "esp32-s3" and board.esptool.after == "watchdog-reset":
            plan.notes.append("After flashing, the USB identity can change for a moment while the "
                              "board restarts. Wait for it to come back before `dusty radio config`.")
        return plan

    # nrfutil
    if port and os.path.exists(port):
        target = os.path.realpath(port)
    else:
        target = port
    plan.target = target
    plan.steps.append(Step(
        f"DFU over USB serial (MeshCore {v}; ~30 s)",
        (uvx, f"adafruit-nrfutil@{tools['adafruit_nrfutil']}", "--verbose", "dfu", "serial",
         "--package", str(paths["dfu-zip"]), "-p", target or PLACEHOLDER_PORT, "-b", "115200",
         "--singlebank", "--touch", "1200")))
    if port and target != port:
        plan.notes.append(f"adafruit-nrfutil gets {target}, not the by-id link: the bootloader "
                          "shows up under a different USB name.")
    plan.notes.append("DFU keeps the node's identity and settings. If it fails, use --uf2.")
    return plan


def print_plan(plan: FlashPlan, out: Callable[[str], None] = print, *, dry_run: bool = False) -> None:
    b = plan.board
    out(f"Board:    {b.name} ({b.id}), role {plan.role}")
    for f in plan.files:
        out(f"Firmware: MeshCore {plan.version}  {f.asset}")
        out(f"          {f.size / 1e6:.2f} MB, sha256 {f.sha256}")
    if plan.port:
        out(f"Port:     {plan.port}")
    if plan.uf2_steps:
        out("UF2 steps:")
        for n, s in enumerate(plan.uf2_steps, 1):
            out(f"  {n}. {s}")
    if plan.steps:
        out("Commands" + (" (dry run: nothing is downloaded or run):" if dry_run else ":"))
        for s in plan.steps:
            out(f"  # {s.title}")
            out(f"  {s.shell()}")
    for n in plan.notes:
        out(f"Note: {n}")
    out(f"Board notes: dusty guide {b.id}")


Runner = Callable[..., subprocess.CompletedProcess]


def run_plan(plan: FlashPlan, runner: Runner | None = None,
             out: Callable[[str], None] = print) -> int:
    """Run each step in order; stop at the first failure. Returns its exit code."""
    if not plan.runnable:
        raise ValueError("this plan has no port; nothing to run")
    runner = runner or subprocess.run
    for s in plan.steps:
        out(f"==> {s.title}")
        out(f"    {s.shell()}")
        env = dict(os.environ, **dict(s.env))
        argv = list(s.argv)
        if not shutil.which(argv[0]):
            from .doctor import find_uv_tool
            argv[0] = find_uv_tool(argv[0]) or argv[0]
        try:
            r = runner(argv, env=env)
        except FileNotFoundError:
            out(f"dusty: {s.argv[0]} not found on PATH or in ~/.local/bin. "
                "Install uv: https://docs.astral.sh/uv/")
            return 127
        if r.returncode != 0:
            out(f"dusty: step failed with exit code {r.returncode}: {s.title}")
            return r.returncode or 1
    return 0


def copy_uf2(src: Path, drive: str | Path) -> Path:
    """Copy a UF2 file onto a mounted UF2 bootloader drive (must hold INFO_UF2.TXT)."""
    d = Path(drive)
    if not (d / "INFO_UF2.TXT").is_file():
        raise ValueError(f"{d} does not look like a UF2 bootloader drive (no INFO_UF2.TXT). "
                         "Double-press reset on the board and use the drive that appears.")
    dest = d / src.name
    shutil.copyfile(src, dest)
    return dest
