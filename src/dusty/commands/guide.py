# owner: T6
"""`dusty guide [<page-or-board>]`: the user guide in the terminal.

The terminal and the website (`site/build.py`) read the same markdown files
(`dusty.guide_dir()`) and the same board catalog (`dusty.catalog_dir()`), and
both use the helpers in this module, so the two cannot drift:

- :func:`guide_pages`, :func:`board_pages`, :func:`find_page`: what pages exist;
- :func:`load_boards`, :func:`board_info`: the catalog, read tolerantly;
- :func:`board_fallback_markdown`: a page for a catalog board nobody wrote yet;
- :func:`resolve_link`, :func:`heading_slug`: how links and anchors map;
- :func:`render_text`, :func:`page_text`: markdown to plain terminal text.

Only the standard library is imported at module level (``register`` must stay
cheap); markdown-it-py is imported when a page is rendered.
"""

from __future__ import annotations

import argparse
import difflib
import posixpath
import re
import shutil
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

# Reading order: the site's sidebar, prev/next links and `dusty guide` all use it.
PAGE_ORDER = (
    "index", "quickstart", "hardware", "base-station", "relay", "repeaters",
    "advanced", "troubleshooting", "privacy", "network-sheet", "first-tester",
)
BOARDS_INDEX = "boards/index"
CATALOG_MARKER = "<!-- catalog -->"
REPO_BLOB_URL = "https://github.com/owlmoshpit/dusty/blob/main/"
GUIDE_REL = "docs/guide"     # where the guide lives in the repo (for links to repo files)


@dataclass(frozen=True)
class Page:
    name: str                  # "quickstart", "boards/heltec-v4", "boards/index"
    title: str
    path: Path | None          # None: generated from the catalog
    board: dict | None = None  # the catalog entry, for board pages

    @property
    def is_board(self) -> bool:
        return self.name.startswith("boards/") and self.name != BOARDS_INDEX

    @property
    def board_id(self) -> str:
        return self.name.split("/", 1)[1] if self.name.startswith("boards/") else ""

    def markdown(self) -> str:
        """The page's markdown. On a hand-written board page, the line
        ``<!-- catalog -->`` is replaced with the board's facts from the catalog
        (so "tested" and the role list have one source)."""
        if self.path is None:
            return board_fallback_markdown(self.board or {"id": self.board_id})
        text = self.path.read_text(encoding="utf-8")
        if CATALOG_MARKER in text:
            facts = catalog_facts_markdown(self.board) if self.board else ""
            text = text.replace(CATALOG_MARKER, facts.rstrip("\n"))
        return text


# --- pages -----------------------------------------------------------------------

def _guide_root(root: Path | None) -> Path:
    if root is not None:
        return Path(root)
    from dusty import guide_dir
    return guide_dir()


def page_title(text: str, default: str) -> str:
    """The first level-1 heading, without markdown inline syntax."""
    for line in text.splitlines():
        if line.startswith("# "):
            return re.sub(r"[`*_]", "", line[2:]).strip() or default
    return default


def guide_pages(root: Path | None = None) -> list[Page]:
    """Top-level guide pages in reading order; unknown extra pages follow, sorted."""
    root = _guide_root(root)
    found = {p.stem: p for p in root.glob("*.md") if not p.name.startswith(("_", "."))}
    names = [n for n in PAGE_ORDER if n in found] + sorted(set(found) - set(PAGE_ORDER))
    return [Page(n, page_title(found[n].read_text(encoding="utf-8"), n), found[n]) for n in names]


def board_pages(root: Path | None = None, catalog: Path | None = None,
                boards: list[dict] | None = None) -> list[Page]:
    """One page per board: every catalog board (hand-written page or generated),
    then hand-written board pages that are not in the catalog. Catalog order."""
    root = _guide_root(root)
    if boards is None:
        boards = load_boards(catalog)
    written = {p.stem: p for p in (root / "boards").glob("*.md")
               if p.stem != "index" and not p.name.startswith(("_", "."))}
    pages = []
    for b in boards:
        bid = b["id"]
        path = written.pop(bid, None)
        title = page_title(path.read_text(encoding="utf-8"), bid) if path else board_info(b)["name"]
        pages.append(Page(f"boards/{bid}", title, path, b))
    for bid in sorted(written):
        path = written[bid]
        pages.append(Page(f"boards/{bid}", page_title(path.read_text(encoding="utf-8"), bid), path))
    return pages


def boards_index_page(root: Path | None = None) -> Page | None:
    path = _guide_root(root) / "boards" / "index.md"
    if not path.is_file():
        return None
    return Page(BOARDS_INDEX, page_title(path.read_text(encoding="utf-8"), "Boards"), path)


def all_pages(root: Path | None = None, catalog: Path | None = None) -> list[Page]:
    pages = guide_pages(root)
    idx = boards_index_page(root)
    if idx:
        pages.append(idx)
    return pages + board_pages(root, catalog)


def find_page(query: str, root: Path | None = None, catalog: Path | None = None) -> Page | None:
    """`quickstart`, `quickstart.md`, `boards/heltec-v4`, `heltec-v4` and `boards` all work."""
    q = query.strip().strip("/").lower()
    if q.endswith(".md"):
        q = q[:-3]
    if q in ("boards", "boards/index"):
        return boards_index_page(root)
    by_name = {p.name.lower(): p for p in all_pages(root, catalog)}
    for key in (q, f"boards/{q}"):
        if key in by_name:
            return by_name[key]
    return None


def suggestions(query: str, root: Path | None = None, catalog: Path | None = None) -> list[str]:
    names = [p.name.removeprefix("boards/") for p in all_pages(root, catalog)]
    return difflib.get_close_matches(query.lower(), names, n=3, cutoff=0.5)


# --- catalog ---------------------------------------------------------------------
# The schema is T5's (catalog/boards.toml, catalog/README.md). This module only
# reads it, and tolerates missing fields so a new board never breaks the guide.

ROLE_SHORT = {"companion-usb": "base station", "companion-ble": "handheld", "repeater": "repeater"}
TOOL_LABEL = {
    "esptool": "esptool over USB (erases the chip first unless you pass --no-erase)",
    "nrfutil": "adafruit-nrfutil over USB serial (1200-baud touch, keeps settings), or a UF2 copy",
}
MCU_LABEL = {"esp32-s3": "ESP32-S3", "esp32": "ESP32", "nrf52840": "nRF52840"}


def load_catalog(catalog: Path | None = None) -> dict:
    """The parsed ``boards.toml``, or ``{}`` if there is none."""
    import tomllib

    if catalog is None:
        from dusty import catalog_dir
        try:
            catalog = catalog_dir()
        except FileNotFoundError:
            return {}
    path = Path(catalog)
    if path.is_dir():
        path = path / "boards.toml"
    if not path.is_file():
        return {}
    return tomllib.loads(path.read_text(encoding="utf-8"))


def load_boards(catalog: Path | None = None) -> list[dict]:
    """Boards in file order, each a dict with at least ``id``. ``[[board]]`` is
    the catalog's form; ``[board.<id>]`` tables are accepted too. Each entry
    carries the catalog's ``[roles]`` and ``[common]`` under ``_roles`` and
    ``_common`` so a page can be rendered from the entry alone."""
    data = load_catalog(catalog)
    raw = data.get("board", data.get("boards", []))
    entries: list[dict] = []
    if isinstance(raw, dict):
        entries = [{**e, "id": str(e.get("id", k))} for k, e in raw.items() if isinstance(e, dict)]
    elif isinstance(raw, list):
        entries = [dict(e) for e in raw if isinstance(e, dict) and e.get("id")]
    roles = data.get("roles", {}) if isinstance(data.get("roles"), dict) else {}
    common = data.get("common", {}) if isinstance(data.get("common"), dict) else {}
    for e in entries:
        e["_roles"], e["_common"] = roles, common
    return entries


def _as_list(v) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        return [x for x in v if x not in (None, "")]
    if isinstance(v, dict):
        return list(v)
    return [v]


def mcu_label(mcu: str) -> str:
    return MCU_LABEL.get(mcu.lower(), mcu)


def mcu_kind(mcu: str) -> str:
    m = mcu.lower().replace("-", "").replace("_", "")
    if m.startswith("esp32"):
        return "esp32"
    if m.startswith("nrf52"):
        return "nrf52"
    return "other"


def role_title(role: str, b: dict | None = None) -> str:
    entry = ((b or {}).get("_roles") or {}).get(role) or {}
    return str(entry.get("title") or ROLE_SHORT.get(role, role))


def board_info(b: dict) -> dict:
    """A normalised view of one catalog entry."""
    roles = b.get("roles") or {}
    tools = sorted({str(t) for t in roles.values()}) if isinstance(roles, dict) else []
    usb = b.get("usb") if isinstance(b.get("usb"), dict) else {}
    tested = b.get("tested", False)
    if isinstance(tested, str):
        tested = tested.lower() in ("yes", "true")
    return {
        "id": str(b["id"]),
        "name": str(b.get("name") or b["id"]),
        "vendor": str(b.get("vendor") or ""),
        "mcu": str(b.get("mcu") or "unknown").lower(),
        "radio": str(b.get("radio") or ""),
        "url": str(b.get("url") or ""),
        "roles": [str(r) for r in _as_list(roles)],
        "tools": tools,
        "usb_names": [str(x) for x in _as_list(usb.get("by_id"))],
        "usb_ids": [str(x) for x in _as_list(usb.get("vid_pid"))],
        "summary": str(b.get("summary") or ""),
        "notes": str(b.get("notes") or ""),
        "gotchas": [str(g) for g in _as_list(b.get("gotchas"))],
        "common_gotchas": [str(g) for g in _as_list((b.get("_common") or {}).get("gotchas"))],
        "tested": bool(tested),
    }


def catalog_facts_markdown(b: dict) -> str:
    """The board's catalog entry as a small two-column table."""
    i = board_info(b)
    maker = i["vendor"] or "?"
    if i["url"]:
        maker += f" ([product page]({i['url']}))"
    chip = mcu_label(i["mcu"]) + (f", LoRa radio {i['radio']}" if i["radio"] else "")
    roles = ", ".join(f"{role_title(r, b)} (`{r}`)" for r in i["roles"]) or "see `dusty boards`"
    rows = [("Board id", f"`{i['id']}`"), ("Maker", maker), ("Chip", chip), ("Roles", roles)]
    if i["tools"]:
        rows.append(("Flashed with", "; ".join(TOOL_LABEL.get(t, t) for t in i["tools"])))
    if i["usb_names"]:
        shown = ", ".join(f"`{n}`" for n in i["usb_names"])
        if i["usb_ids"]:
            shown += " (USB id " + ", ".join(i["usb_ids"]) + ")"
        rows.append(("Name on USB", shown))
    rows.append(("Tested through dusty", "yes" if i["tested"] else "not yet"))
    return "\n".join(["| | |", "|---|---|"] + [f"| {k} | {v} |" for k, v in rows]) + "\n"


def board_fallback_markdown(b: dict) -> str:
    """A board page built from the catalog entry alone, for boards nobody has
    written a page for yet."""
    i = board_info(b)
    kind = mcu_kind(i["mcu"])
    role = "companion-usb" if "companion-usb" in i["roles"] else (i["roles"][0] if i["roles"] else "ROLE")
    port = "/dev/serial/by-id/usb-EXAMPLE-if00"
    lines = [f"# {i['name']}", ""]
    if i["summary"]:
        lines += [i["summary"], ""]
    lines += [catalog_facts_markdown(b),
              "This page is generated from dusty's board catalog (`dusty boards`); nobody "
              "has written a longer one yet. The general advice in [Hardware](../hardware.md) "
              "and [Troubleshooting](../troubleshooting.md) applies.", ""]
    lines += ["## Flash it", "",
              "Attach the antenna, plug the board in with a data cable, find its port with "
              "`ls -l /dev/serial/by-id/`, then:", "",
              "```sh", f"dusty radio flash --board {i['id']} --role {role} --port {port}", "```", "",
              "dusty prints the plan first (firmware file, checksum, exact commands); add "
              "`--yes` to the same line to really flash.", ""]
    if i["roles"]:
        lines += ["Roles this board can take: "
                  + ", ".join(f"`{r}` ({role_title(r, b).lower()})" for r in i["roles"]) + ".", ""]
    if kind == "esp32":
        lines += ["This is an ESP32 board. dusty erases the chip before it writes the image, "
                  "which gives the radio a new identity; pass `--no-erase` to update a radio you "
                  "want to keep. The [Heltec V4 page](heltec-v4.md) explains the steps. To flash "
                  "in a browser instead, use MeshCore's web flasher at "
                  "[flasher.meshcore.io](https://flasher.meshcore.io) (Chrome or Edge).", ""]
    elif kind == "nrf52":
        lines += ["This is an nRF52 board. dusty puts it into its bootloader with a 1200-baud "
                  "\"touch\" and sends MeshCore's update package with adafruit-nrfutil, which keeps "
                  "the radio's settings and identity. To flash without tools, double-press reset "
                  "and copy the `.uf2` file onto the USB drive that appears (`dusty radio flash "
                  "... --uf2`). The [Heltec T114 page](heltec-t114.md) explains both.", ""]
    lines += ["## First settings", "", "```sh",
              f"dusty radio config --port {port} --name Radio1 --preset us",
              "```", "",
              "Use a name of your own; it is broadcast to everyone in radio range. On a "
              "companion, the first run creates the private `dusty` channel and prints its key "
              "once: keep it (see [Base station](../base-station.md#3-put-the-dusty-channel-on-your-handhelds)). "
              "For a repeater, see [Repeaters](../repeaters.md).", ""]
    if i["gotchas"]:
        lines += ["## Gotchas", ""] + [f"- {g}" for g in i["gotchas"]] + [""]
    if i["common_gotchas"]:
        lines += ["## For every board", ""] + [f"- {g}" for g in i["common_gotchas"]] + [""]
    if i["notes"]:
        lines += ["## Status", "", i["notes"], ""]
    return "\n".join(lines)


# --- links and anchors (shared with the site) -------------------------------------

@dataclass(frozen=True)
class Link:
    kind: str        # "page", "board", "repo", "external", "anchor"
    target: str      # page name, board id ("index" = the board list), or a URL
    fragment: str = ""


def resolve_link(href: str, page_name: str) -> Link:
    """Map a markdown link found on page ``page_name`` (e.g. "boards/heltec-v4").

    Links between guide pages are relative ``.md`` paths, so they also work on
    GitHub. Links to other files in the repo become GitHub URLs. Raises
    ValueError for a link that leaves the repo.
    """
    parts = urlsplit(href)
    if parts.scheme or href.startswith("//"):
        return Link("external", href)
    if not parts.path:
        return Link("anchor", page_name, parts.fragment)
    base = posixpath.dirname(page_name)
    target = posixpath.normpath(posixpath.join(base, parts.path))
    if target.endswith(".md") and not target.startswith("../"):
        name = target[:-3]
        if name.startswith("boards/"):
            return Link("board", name.split("/", 1)[1], parts.fragment)
        return Link("page", name, parts.fragment)
    if target == "boards":
        return Link("board", "index", parts.fragment)
    repo_path = posixpath.normpath(posixpath.join(GUIDE_REL, target))
    if repo_path.startswith("../"):
        raise ValueError(f"link {href!r} on {page_name} points outside the repo")
    return Link("repo", REPO_BLOB_URL + repo_path, parts.fragment)


def heading_slug(text: str) -> str:
    """GitHub's anchor rule: lowercase, drop punctuation except '-' and '_', spaces to '-'."""
    s = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return s.replace(" ", "-")


def markdown_parser():
    from markdown_it import MarkdownIt
    return MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def inline_plain(token) -> str:
    """Text of an inline token (text and code), without markup."""
    out = []
    for c in token.children or []:
        if c.type in ("text", "code_inline", "image"):
            out.append(c.content)
        elif c.type in ("softbreak", "hardbreak"):
            out.append(" ")
    return "".join(out)


# --- plain text rendering -----------------------------------------------------------

def _term_width() -> int:
    return max(40, min(shutil.get_terminal_size((88, 24)).columns, 88) - 1)


def _link_note(link: Link) -> str:
    if link.kind == "page":
        return f"dusty guide {link.target}"
    if link.kind == "board":
        return "dusty guide boards" if link.target == "index" else f"dusty guide {link.target}"
    if link.kind == "repo":
        return link.target + (f"#{link.fragment}" if link.fragment else "")
    if link.kind == "external":
        return link.target
    return ""


def _inline_text(token, page_name: str) -> str:
    out: list[str] = []
    stack: list[tuple[int, str]] = []   # (where the label starts in out, where it goes)
    for c in token.children or []:
        t = c.type
        if t == "text":
            out.append(c.content)
        elif t == "code_inline":
            out.append(f"`{c.content}`")
        elif t in ("softbreak", "hardbreak"):
            out.append(" ")
        elif t == "link_open":
            href = c.attrGet("href") or ""
            try:
                note = _link_note(resolve_link(href, page_name))
            except ValueError:
                note = href
            stack.append((len(out), note))
        elif t == "link_close" and stack:
            start, note = stack.pop()
            label = "".join(out[start:])
            if note and note != label and f"`{note}`" != label:
                out.append(f" ({note})")
        elif t == "image":
            out.append(f"[image: {c.content}]")
    return "".join(out)


class _TextRenderer:
    def __init__(self, page_name: str, width: int):
        self.page = page_name
        self.width = width
        self.lines: list[str] = []
        self.lists: list[dict] = []     # {"ordered", "n", "tight"}
        self.marker = ""                # list marker not yet printed
        self.quote = 0

    def blank(self):
        if self.lines and self.lines[-1] != "":
            self.lines.append("")

    def _marker_width(self, lst: dict) -> int:
        return len(f"{lst['n']}. ") if lst["ordered"] else 2

    def prefixes(self) -> tuple[str, str]:
        """(first line, following lines) prefixes for a block at the current depth."""
        base = "| " * self.quote + "".join(" " * self._marker_width(l) for l in self.lists[:-1])
        if not self.lists:
            return base, base
        rest = base + " " * self._marker_width(self.lists[-1])
        if self.marker:
            first, self.marker = base + self.marker, ""
            return first, rest
        return rest, rest

    def para(self, text: str):
        first, rest = self.prefixes()
        wrapped = textwrap.wrap(text, width=self.width, initial_indent=first, subsequent_indent=rest,
                                break_long_words=False, break_on_hyphens=False)
        self.lines.extend(wrapped or [first.rstrip()])
        if not (self.lists and self.lists[-1]["tight"]):
            self.lines.append("")

    def code(self, content: str):
        first, rest = self.prefixes()
        if first.strip():                 # a list item that starts with code
            self.lines.append(first.rstrip())
        elif not self.lists:
            self.blank()
        for ln in content.rstrip("\n").splitlines():
            self.lines.append((rest + "    " + ln).rstrip())
        self.lines.append("")

    def table(self, rows: list[list[str]]):
        self.blank()
        self.lines += _render_table(rows, self.width, "| " * self.quote)
        self.lines.append("")

    def render(self, tokens) -> str:
        i, table = 0, None
        row: list[str] = []
        while i < len(tokens):
            tok, t = tokens[i], tokens[i].type
            if t == "heading_open":
                text = _inline_text(tokens[i + 1], self.page)
                self.blank()
                if tok.tag == "h1":
                    self.lines += [text, "=" * min(len(text), self.width)]
                elif tok.tag == "h2":
                    self.lines += [text, "-" * min(len(text), self.width)]
                else:
                    self.lines.append(text + ":")
                self.lines.append("")
                i += 3
                continue
            if t == "paragraph_open" and table is None:
                self.para(_inline_text(tokens[i + 1], self.page))
                i += 3
                continue
            if t in ("bullet_list_open", "ordered_list_open"):
                if not self.lists:
                    self.blank()
                tight = i + 2 < len(tokens) and tokens[i + 2].type == "paragraph_open" and tokens[i + 2].hidden
                self.lists.append({"ordered": t == "ordered_list_open",
                                   "n": int(tok.attrGet("start") or 1) - 1, "tight": tight})
            elif t in ("bullet_list_close", "ordered_list_close"):
                self.lists.pop()
                if not self.lists or self.lists[-1]["tight"] is False:
                    self.blank()
            elif t == "list_item_open":
                lst = self.lists[-1]
                lst["n"] += 1
                self.marker = f"{lst['n']}. " if lst["ordered"] else "- "
            elif t in ("fence", "code_block"):
                self.code(tok.content)
            elif t == "blockquote_open":
                self.quote += 1
            elif t == "blockquote_close":
                self.quote -= 1
            elif t == "hr":
                self.blank()
                self.lines += ["* * *", ""]
            elif t == "table_open":
                table = []
            elif t == "tr_open":
                row = []
            elif t == "inline" and table is not None:
                row.append(_inline_text(tok, self.page))
            elif t == "tr_close" and table is not None:
                table.append(row)
            elif t == "table_close" and table is not None:
                self.table(table)
                table = None
            i += 1
        while self.lines and self.lines[-1] == "":
            self.lines.pop()
        return "\n".join(self.lines) + "\n"


def render_text(md_text: str, page_name: str = "index", width: int | None = None) -> str:
    """Markdown to plain text for a terminal: wrapped paragraphs, underlined
    headings, indented code, aligned tables, and each link followed by where it goes."""
    tokens = markdown_parser().parse(md_text)
    return _TextRenderer(page_name, width or _term_width()).render(tokens)


def _render_table(rows: list[list[str]], width: int, pad: str) -> list[str]:
    if not rows:
        return []
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    widths = [max(len(r[c]) for r in rows) for c in range(ncol)]
    header_blank = not any(rows[0])
    if len(pad) + sum(widths) + 2 * (ncol - 1) <= width:
        out = []
        for n, r in enumerate(rows):
            if n == 0 and header_blank:
                continue
            out.append((pad + "  ".join(cell.ljust(widths[c]) for c, cell in enumerate(r))).rstrip())
            if n == 0:
                out.append(pad + "  ".join("-" * w for w in widths))
        return out
    head, out = rows[0], []
    if ncol == 2 and widths[0] <= 24:
        # Too wide, but a key/value table: wrap the values under themselves.
        body = rows[1:] if header_blank else rows
        kw = widths[0]
        for n, (k, v) in enumerate(body):
            lines = textwrap.wrap(v, width=max(20, width - len(pad) - kw - 2),
                                  break_long_words=False, break_on_hyphens=False) or [""]
            out.append((pad + k.ljust(kw) + "  " + lines[0]).rstrip())
            out += [pad + " " * (kw + 2) + ln for ln in lines[1:]]
            if n == 0 and not header_blank:
                out.append(pad + "-" * kw + "  " + "-" * min(widths[1], width - len(pad) - kw - 2))
        return out
    # Too wide for the terminal: one block per row, "header: value".
    for r in rows[1:]:
        out.append(pad + f"- {r[0] or '-'}")
        for c in range(1, ncol):
            if r[c]:
                text = f"{head[c]}: {r[c]}" if head[c] else r[c]
                out.extend(textwrap.wrap(text, width=width, initial_indent=pad + "    ",
                                         subsequent_indent=pad + "      ", break_long_words=False))
    return out


def page_text(name: str, root: Path | None = None, catalog: Path | None = None,
              width: int | None = None) -> str:
    """Plain text of one page or board. `dusty setup` may call this too.
    Raises LookupError for an unknown name."""
    page = find_page(name, root, catalog)
    if page is None:
        raise LookupError(name)
    text = render_text(page.markdown(), page.name, width)
    if page.name == BOARDS_INDEX:
        text += "\n" + boards_listing(root, catalog)
    return text


def boards_listing(root: Path | None = None, catalog: Path | None = None) -> str:
    pages = board_pages(root, catalog)
    if not pages:
        return "Boards: none in the catalog yet.\n"
    out = ["Boards (dusty guide <board>):"]
    w = max(len(p.board_id) for p in pages)
    for p in pages:
        extra = ""
        if p.board:
            info = board_info(p.board)
            extra = f"  [{mcu_label(info['mcu'])}{', tested' if info['tested'] else ''}]"
        out.append(f"  {p.board_id.ljust(w)}  {p.title}{extra}")
    return "\n".join(out) + "\n"


def listing(root: Path | None = None, catalog: Path | None = None) -> str:
    pages = guide_pages(root)
    out = ["Guide pages (dusty guide <page>):"]
    w = max([len(p.name) for p in pages] + [6])
    for p in pages:
        out.append(f"  {p.name.ljust(w)}  {p.title}")
    out += ["", boards_listing(root, catalog).rstrip("\n"), "",
            "`dusty guide boards` explains how to choose. The website shows the same pages."]
    return "\n".join(out) + "\n"


# --- command -----------------------------------------------------------------------

def register(subparsers) -> None:
    p = subparsers.add_parser(
        "guide", help="read the guide in the terminal (same text as the website)",
        description="Without an argument, list the guide pages and boards. With a page "
                    "name (quickstart, relay, ...) or a board id (heltec-v4, ...), print it.")
    p.add_argument("board", nargs="?", metavar="page-or-board",
                   help="a page name or a board id from `dusty boards`; omit to list pages")
    p.add_argument("--raw", action="store_true", help="print the markdown source instead")
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    name = getattr(args, "board", None)
    if not name:
        sys.stdout.write(listing())
        return 0
    page = find_page(name)
    if page is None:
        print(f"dusty guide: no page or board called {name!r}.", file=sys.stderr)
        close = suggestions(name)
        if close:
            print(f"Did you mean: {', '.join(close)}?", file=sys.stderr)
        print("Run `dusty guide` for the list.", file=sys.stderr)
        return 1
    if getattr(args, "raw", False):
        sys.stdout.write(page.markdown())
        return 0
    sys.stdout.write(page_text(page.name))
    return 0
