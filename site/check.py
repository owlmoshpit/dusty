#!/usr/bin/env python3
"""Check every internal link and anchor in the built site. Stdlib only.

    python3 site/check.py [site/dist]
    make site-check

Ported from the old landing site's checker, plus root-absolute links (``/guide/``),
which this site uses everywhere. For each HTML page it checks every ``href``,
``src`` and ``manifest``:

- relative and root-absolute links must point at a file inside the site
  (a directory means its ``index.html``);
- a ``#fragment`` must match an ``id`` on the target page (or on the same page);
- external ``http(s)``, ``mailto``, ``tel`` and ``data`` links are not fetched;
- paths the relay serves at run time (``/api/``, ``/mqtt``) are skipped.

Exit status: 0 when clean, 1 with a list of problems.
"""

from __future__ import annotations

import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

SKIP_SCHEMES = {"http", "https", "mailto", "tel", "data"}
RUNTIME_PREFIXES = ("/api/", "/mqtt", "/healthz")


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.add(values["id"] or "")
        if tag == "a" and values.get("name"):
            self.ids.add(values["name"] or "")
        for attribute in ("href", "src", "manifest"):
            if values.get(attribute):
                self.links.append((attribute, values[attribute] or ""))


def parse_page(path: Path) -> PageParser:
    parser = PageParser()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser


def check(root: Path) -> tuple[int, list[str]]:
    """(number of pages, problems)."""
    root = root.resolve()
    pages = sorted(root.rglob("*.html"))
    parsed = {page.resolve(): parse_page(page) for page in pages}
    problems: list[str] = []

    for page, parser in parsed.items():
        rel = page.relative_to(root)
        for attribute, raw_link in parser.links:
            link = urlsplit(raw_link)
            if link.scheme in SKIP_SCHEMES or raw_link.startswith("//"):
                continue
            if link.scheme:
                problems.append(f"{rel}: unsupported URL {raw_link!r}")
                continue
            path = unquote(link.path)
            if path.startswith(RUNTIME_PREFIXES):
                continue
            if not path:
                target = page
            elif path.startswith("/"):
                target = (root / path.lstrip("/")).resolve()
            else:
                target = (page.parent / path).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                problems.append(f"{rel}: {attribute} escapes the site: {raw_link!r}")
                continue
            if target.is_dir():
                if path and not path.endswith("/"):
                    problems.append(f"{rel}: directory link without a trailing slash: {raw_link!r}")
                target = target / "index.html"
            if not target.exists():
                problems.append(f"{rel}: missing target {raw_link!r}")
                continue
            if link.fragment and target.suffix == ".html":
                target_parser = parsed.get(target.resolve())
                if target_parser is None or unquote(link.fragment) not in target_parser.ids:
                    problems.append(f"{rel}: missing fragment {raw_link!r}")
    return len(pages), problems


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(argv[0]) if argv else Path(__file__).resolve().parent / "dist"
    if not (root / "index.html").is_file():
        print(f"site check: {root} has no index.html; run `make site-build` first", file=sys.stderr)
        return 1
    count, problems = check(root)
    if problems:
        print("Site check failed:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"Checked {count} HTML pages and their internal links.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
