# owner: T5
"""`dusty boards`: the board catalog (catalog/boards.toml)."""

from __future__ import annotations

import argparse
import json
import sys


def register(subparsers) -> None:
    p = subparsers.add_parser("boards", help="list supported boards and what each can do")
    p.add_argument("board", nargs="?", help="show one board in detail")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def catalog_json(cat, lock) -> dict:
    boards = []
    for b in cat.boards:
        d = b.to_dict()
        d["firmware"] = {}
        for role in b.roles:
            d["firmware"][role] = [
                {"version": f.version, "kind": f.kind, "asset": f.asset, "url": f.url,
                 "size": f.size, "sha256": f.sha256}
                for v in (lock.default, lock.fallback) if v
                for f in lock.files(b.id, role, v)]
        boards.append(d)
    return {
        "meshcore": {"default": lock.default, "fallback": lock.fallback,
                     "releases": {v: {"build": r.build, "published": r.published, "notes": r.notes,
                                      "roles": list(r.roles), "purpose": r.purpose}
                                  for v, r in lock.releases.items()}},
        "tools": dict(cat.tools),
        "roles": {r.id: {"title": r.title, "description": r.description} for r in cat.roles.values()},
        "common_gotchas": list(cat.common_gotchas),
        "boards": boards,
    }


def _detail(cat, lock, b) -> None:
    print(f"{b.name} ({b.id})")
    print(f"  {b.vendor}, {b.mcu}, {b.radio}. {b.url}")
    print(f"  tested with dusty: {'yes' if b.tested else 'no'}. {b.notes}")
    print()
    print(f"  {b.summary}")
    print()
    print("  Roles:")
    for role, method in b.roles.items():
        names = ", ".join(f.asset for f in lock.files(b.id, role))
        print(f"    {role:<14} {cat.roles[role].title}; flashed with {method}")
        print(f"    {'':<14} {names}")
    print()
    print("  Gotchas:")
    for g in list(b.gotchas) + list(cat.common_gotchas):
        print(f"    - {g}")
    print()
    first = next(iter(b.roles))
    print(f"  Flash:  dusty radio flash --board {b.id} --role {first} "
          "--port /dev/serial/by-id/... --dry-run")
    print(f"  Guide:  dusty guide {b.id}")


def run(args: argparse.Namespace) -> int:
    from ..catalog import CatalogError, load_catalog, load_lock
    try:
        cat, lock = load_catalog(), load_lock()
        one = cat.board(args.board) if args.board else None
    except CatalogError as e:
        print(f"dusty boards: {e}", file=sys.stderr)
        return 2
    if args.json:
        d = catalog_json(cat, lock)
        if one:
            d["boards"] = [x for x in d["boards"] if x["id"] == one.id]
        print(json.dumps(d, indent=2))
        return 0
    if one:
        _detail(cat, lock, one)
        return 0
    short = {"companion-usb": "base(usb)", "companion-ble": "handheld(ble)", "repeater": "repeater"}
    head = ("id", "board", "mcu", "roles", "tested")
    rows = [(b.id, b.name, b.mcu, " ".join(short.get(r, r) for r in b.roles),
             "yes" if b.tested else "no") for b in cat.boards]
    w = [max(len(r[i]) for r in rows + [head]) for i in range(len(head))]
    for r in [head] + rows:
        print("  ".join(c.ljust(w[i]) for i, c in enumerate(r)).rstrip())
    print()
    fb = f" (fallback {lock.fallback} for companions)" if lock.fallback else ""
    print(f"MeshCore {lock.default}{fb}. Details: dusty boards <id>. Guide: dusty guide <id>.")
    print("tested = run through dusty on real hardware. Untested boards have confirmed firmware "
          "files, but nobody has tried them with dusty yet.")
    return 0
