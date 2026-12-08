#!/usr/bin/env python3
"""Build the dusty website into site/dist/. Fully static; no external CDNs.

    .venv/bin/python site/build.py [--out DIR] [--guide DIR] [--catalog DIR]
    make site-build

Output:

    /                  landing page with the install command
    /guide/            docs/guide/index.md; /guide/<page>/ for every other page
    /boards/           hardware picker: docs/guide/boards/index.md + catalog/boards.toml
    /boards/<id>/      docs/guide/boards/<id>.md, or a page generated from the catalog
    /status/           relay status; a small script reads /api/status
    /install.sh        a copy of the installer
    /assets/           CSS, JS and icon, with content hashes in their names
    /404.html          not-found page

Needs Python 3.11+ and markdown-it-py. The page list, link mapping and catalog
reading are shared with `dusty guide` (src/dusty/commands/guide.py), so the
terminal and the site show the same pages. Links are root-absolute (/guide/...);
serve dist/ at the root of a host.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from string import Template

SITE = Path(__file__).resolve().parent
REPO = SITE.parent
sys.path.insert(0, str(REPO / "src"))

from dusty import __version__  # noqa: E402
from dusty.commands import guide as g  # noqa: E402

INSTALL_URL = "https://raw.githubusercontent.com/owlmoshpit/dusty/main/install.sh"
INSTALL_CMD = f"curl -LsSf {INSTALL_URL} | sh"
REPO_URL = "https://github.com/owlmoshpit/dusty"
WEB_FLASHER = "https://flasher.meshcore.io"


class BuildError(Exception):
    pass


@dataclass
class Built:
    out: Path
    pages: list[str] = field(default_factory=list)      # URL paths written, e.g. "/guide/relay/"
    boards: list[str] = field(default_factory=list)     # board ids with a page
    generated_boards: list[str] = field(default_factory=list)


# --- URLs ---------------------------------------------------------------------------

def page_url(name: str) -> str:
    if name == "index":
        return "/guide/"
    if name == g.BOARDS_INDEX:
        return "/boards/"
    if name.startswith("boards/"):
        return f"/boards/{name.split('/', 1)[1]}/"
    return f"/guide/{name}/"


def out_file(out: Path, url: str) -> Path:
    return out / url.strip("/") / "index.html" if url.endswith("/") else out / url.lstrip("/")


# --- markdown to HTML -----------------------------------------------------------------

class Renderer:
    """Renders guide markdown with site links and GitHub-style heading ids."""

    def __init__(self, known_pages: set[str], known_boards: set[str]):
        self.md = g.markdown_parser()
        self.known_pages = known_pages
        self.known_boards = known_boards

    def link_url(self, href: str, page_name: str) -> str:
        try:
            link = g.resolve_link(href, page_name)
        except ValueError as e:
            raise BuildError(str(e)) from None
        frag = f"#{link.fragment}" if link.fragment else ""
        if link.kind == "external":
            return link.target
        if link.kind == "anchor":
            return frag or "#"
        if link.kind == "repo":
            return link.target + frag
        if link.kind == "page":
            if link.target not in self.known_pages:
                raise BuildError(f"{page_name}.md links to a missing page: {href}")
            return page_url(link.target) + frag
        if link.kind == "board":
            if link.target != "index" and link.target not in self.known_boards:
                raise BuildError(f"{page_name}.md links to a board that has no page: {href}")
            return ("/boards/" if link.target == "index" else f"/boards/{link.target}/") + frag
        raise BuildError(f"unhandled link {href!r}")

    def render(self, text: str, page_name: str) -> tuple[str, list[tuple[int, str, str]]]:
        """HTML body and the headings [(level, id, text)]."""
        tokens = self.md.parse(text)
        seen: dict[str, int] = {}
        headings: list[tuple[int, str, str]] = []
        for i, tok in enumerate(tokens):
            if tok.type == "heading_open":
                title = g.inline_plain(tokens[i + 1])
                slug = g.heading_slug(title) or "section"
                n = seen.get(slug, 0)
                seen[slug] = n + 1
                if n:
                    slug = f"{slug}-{n}"
                tok.attrSet("id", slug)
                headings.append((int(tok.tag[1]), slug, title))
            elif tok.type == "inline":
                for child in tok.children or []:
                    if child.type == "link_open":
                        href = child.attrGet("href") or ""
                        child.attrSet("href", self.link_url(href, page_name))
                        if href.startswith(("http://", "https://")):
                            child.attrSet("class", "ext")
        body = self.md.renderer.render(tokens, self.md.options, {})
        return _polish(body, headings), headings


def _polish(body: str, headings) -> str:
    # Section links next to h2/h3, scrollable tables, checklist boxes.
    def add_anchor(m: re.Match) -> str:
        level, hid, inner = m.group(1), m.group(2), m.group(3)
        if level in ("2", "3"):
            inner += (f' <a class="hash" href="#{hid}" aria-label="Link to this section">#</a>')
        return f'<h{level} id="{hid}">{inner}</h{level}>'

    body = re.sub(r'<h([1-6]) id="([^"]+)">(.*?)</h\1>', add_anchor, body, flags=re.S)
    body = body.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")
    body = re.sub(r"<li>(<p>)?\[ \] ", r'<li class="task">\1<span class="box" aria-hidden="true"></span>', body)
    return body


# --- templates and assets -------------------------------------------------------------

def load_template(name: str) -> Template:
    return Template((SITE / "templates" / name).read_text(encoding="utf-8"))


def write_asset(out: Path, src: Path) -> str:
    data = src.read_bytes()
    digest = hashlib.sha256(data).hexdigest()[:10]
    name = f"{src.stem}.{digest}{src.suffix}"
    dest = out / "assets" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return f"/assets/{name}"


def esc(s: str) -> str:
    return html.escape(s, quote=True)


class Site:
    def __init__(self, out: Path, guide_root: Path, catalog: Path | None):
        self.out = out
        self.guide_root = guide_root
        self.catalog = catalog
        self.layout = load_template("layout.html")
        self.assets: dict[str, str] = {}
        self.built = Built(out)

    # -- shared chrome --
    def nav(self, current: str) -> str:
        items = [("/guide/", "Guide"), ("/boards/", "Boards"), ("/status/", "Status"),
                 (REPO_URL, "GitHub")]
        out = []
        for href, label in items:
            cur = ' aria-current="page"' if href == current else ""
            out.append(f'<li><a href="{href}"{cur}>{label}</a></li>')
        return "\n".join(out)

    def page(self, url: str, title: str, main: str, *, section: str = "", description: str = "",
             body_class: str = "", head_extra: str = "") -> None:
        full_title = f"{title} · dusty" if title != "dusty" else "dusty: link LoRa meshes over the Internet"
        doc = self.layout.substitute(
            title=esc(full_title),
            description=esc(description or "dusty links MeshCore LoRa meshes over the Internet."),
            css=self.assets["css"], icon=self.assets["icon"], head_extra=head_extra,
            nav=self.nav(section), main=main, body_class=body_class, version=esc(__version__),
            repo=REPO_URL,
        )
        dest = out_file(self.out, url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(doc, encoding="utf-8")
        self.built.pages.append(url)

    def sidebar(self, guide: list[g.Page], boards: list[g.Page], current: str) -> str:
        def item(p: g.Page) -> str:
            url = page_url(p.name)
            cur = ' aria-current="page"' if p.name == current else ""
            return f'<li><a href="{url}"{cur}>{esc(p.title)}</a></li>'

        hand = [p for p in boards if p.path is not None]
        more = len(boards) - len(hand)
        cur_board = current.startswith("boards/")
        all_cur = ' aria-current="page"' if current == g.BOARDS_INDEX else ""
        lines = ['<nav class="sidebar" aria-label="Guide">', '<h2 class="sidebar-title">Guide</h2>',
                 '<ul>'] + [item(p) for p in guide] + ['</ul>',
                 '<h2 class="sidebar-title">Boards</h2>', '<ul>',
                 f'<li><a href="/boards/"{all_cur}>All boards</a></li>'] + [item(p) for p in hand]
        if cur_board and current not in {p.name for p in hand} and current != g.BOARDS_INDEX:
            lines += [item(p) for p in boards if p.name == current]
        if more:
            lines.append(f'<li class="muted">and {more} more in the <a href="/boards/">board list</a></li>')
        lines += ["</ul>", "</nav>"]
        return "\n".join(lines)

    # -- build steps --
    def build(self) -> Built:
        if self.out.exists():
            shutil.rmtree(self.out)
        self.out.mkdir(parents=True)
        static = SITE / "static"
        self.assets = {"css": write_asset(self.out, static / "style.css"),
                       "js": write_asset(self.out, static / "status.js"),
                       "icon": write_asset(self.out, static / "icon.svg")}

        guide = g.guide_pages(self.guide_root)
        if not guide or guide[0].name != "index":
            raise BuildError(f"{self.guide_root}/index.md is missing")
        boards_data = g.load_boards(self.catalog) if self.catalog is not None else []
        boards = g.board_pages(self.guide_root, boards=boards_data)
        idx = g.boards_index_page(self.guide_root)
        renderer = Renderer({p.name for p in guide}, {p.board_id for p in boards})

        for n, p in enumerate(guide):
            self.guide_page(renderer, p, guide, boards, n)
        for p in boards:
            self.board_page(renderer, p, guide, boards)
        self.picker(renderer, idx, guide, boards, boards_data)
        self.landing(guide)
        self.status()
        self.not_found()
        shutil.copyfile(REPO / "install.sh", self.out / "install.sh")
        self.built.pages.append("/install.sh")
        (self.out / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
        return self.built

    def doc_main(self, sidebar: str, article: str, pager: str = "") -> str:
        return (f'<div class="wrap docs">\n<main id="main" class="doc">\n{article}\n{pager}\n</main>\n'
                f"{sidebar}\n</div>")

    def guide_page(self, r: Renderer, p: g.Page, guide, boards, n: int) -> None:
        body, _ = r.render(p.markdown(), p.name)
        prev_p = guide[n - 1] if n > 0 else None
        next_p = guide[n + 1] if n + 1 < len(guide) else None
        pager = ['<nav class="pager" aria-label="Previous and next page">']
        if prev_p:
            pager.append(f'<a class="prev" href="{page_url(prev_p.name)}"><span>Previous</span>'
                         f"{esc(prev_p.title)}</a>")
        if next_p:
            pager.append(f'<a class="next" href="{page_url(next_p.name)}"><span>Next</span>'
                         f"{esc(next_p.title)}</a>")
        pager.append("</nav>")
        source = f'<p class="source">Source: <a href="{REPO_URL}/blob/main/docs/guide/{p.name}.md">docs/guide/{p.name}.md</a>' \
                 f' · in a terminal: <code>dusty guide {"" if p.name == "index" else p.name}</code></p>'
        self.page(page_url(p.name), p.title,
                  self.doc_main(self.sidebar(guide, boards, p.name), body + source, "\n".join(pager)),
                  section="/guide/", description=_first_sentence(p.markdown()))

    def board_page(self, r: Renderer, p: g.Page, guide, boards) -> None:
        body, _ = r.render(p.markdown(), p.name)
        info = g.board_info(p.board) if p.board else None
        badges = ""
        if info:
            badges = '<p class="badges">' + _badges(info) + "</p>"
            body = body.replace("</h1>", "</h1>\n" + badges, 1)
        if p.path is not None:
            src = f'docs/guide/{p.name}.md'
            note = f'<p class="source">Source: <a href="{REPO_URL}/blob/main/{src}">{src}</a>'
        else:
            note = (f'<p class="source">Generated from <a href="{REPO_URL}/blob/main/catalog/boards.toml">'
                    "catalog/boards.toml</a>")
            self.built.generated_boards.append(p.board_id)
        note += f' · in a terminal: <code>dusty guide {p.board_id}</code></p>'
        self.page(page_url(p.name), p.title,
                  self.doc_main(self.sidebar(guide, boards, p.name), body + note),
                  section="/boards/", description=(info or {}).get("summary") or f"{p.title} with dusty.")
        self.built.boards.append(p.board_id)

    def picker(self, r: Renderer, idx: g.Page | None, guide, boards, boards_data) -> None:
        intro = r.render(idx.markdown(), idx.name)[0] if idx else "<h1>Boards</h1>"
        cards, roles, mcus = [], {}, {}
        for p in boards:
            info = g.board_info(p.board) if p.board else None
            if info is None:
                continue
            for role in info["roles"]:
                roles.setdefault(role, g.role_title(role, p.board))
            mcus.setdefault(info["mcu"], g.mcu_label(info["mcu"]))
            cards.append(self.card(p, info, r))
        loose = [p for p in boards if not p.board]
        filters, css = _filters(roles, mcus)
        parts = [intro,
                 '<section class="picker" aria-labelledby="picker-title">',
                 f'<h2 id="picker-title">All boards in the catalog <span class="count">{len(cards)}</span></h2>',
                 filters,
                 '<ul class="board-list">', *cards, "</ul>"]
        if loose:
            parts += ["<h3>Other board pages</h3>", "<ul>"] + [
                f'<li><a href="{page_url(p.name)}">{esc(p.title)}</a></li>' for p in loose] + ["</ul>"]
        if not cards:
            parts.append('<p class="muted">The catalog is empty.</p>')
        parts += ["</section>",
                  f'<p class="source">From <a href="{REPO_URL}/blob/main/catalog/boards.toml">catalog/boards.toml</a>'
                  " · in a terminal: <code>dusty boards</code></p>"]
        self.page("/boards/", "Boards",
                  self.doc_main(self.sidebar(guide, boards, g.BOARDS_INDEX), "\n".join(parts)),
                  section="/boards/", description="Pick LoRa boards for a dusty mesh.",
                  head_extra=f"<style>{css}</style>" if css else "")

    def card(self, p: g.Page, info: dict, r: Renderer) -> str:
        url = page_url(p.name)
        role_list = " ".join(info["roles"])
        role_tags = "".join(f'<li class="tag">{esc(g.role_title(x, p.board))}</li>' for x in info["roles"])
        kind = g.mcu_kind(info["mcu"])
        first_role = "companion-usb" if "companion-usb" in info["roles"] else (info["roles"] or ["ROLE"])[0]
        if kind == "esp32":
            browser = f'<a href="{WEB_FLASHER}" class="ext">Flash in a browser</a> (Chrome or Edge)'
        elif kind == "nrf52":
            uf2 = _first_heading_with(r, p, "uf2")
            browser = f'<a href="{url}{"#" + uf2 if uf2 else ""}">UF2 drag-and-drop steps</a>'
        else:
            browser = ""
        summary = f'<p>{esc(info["summary"])}</p>' if info["summary"] else ""
        return "\n".join([
            f'<li class="board" data-roles="{esc(role_list)}" data-mcu="{esc(_slug(info["mcu"]))}">',
            f'<h3><a href="{url}">{esc(info["name"])}</a></h3>',
            f'<p class="badges">{_badges(info)}</p>',
            summary,
            f'<ul class="tags" aria-label="Roles">{role_tags}</ul>',
            f'<pre><code>dusty radio flash --board {esc(info["id"])} --role {esc(first_role)}</code></pre>',
            f'<p class="board-links"><a href="{url}">Setup page</a>' + (f" · {browser}" if browser else "") + "</p>",
            "</li>",
        ])

    def landing(self, guide) -> None:
        main = load_template("landing.html").substitute(
            install_cmd=esc(INSTALL_CMD), repo=REPO_URL, version=esc(__version__))
        self.page("/", "dusty", main, body_class="home",
                  description="dusty links MeshCore LoRa meshes in different places over the Internet. "
                              "Install with one command and try it with no hardware.")

    def status(self) -> None:
        main = load_template("status.html").substitute(js=self.assets["js"])
        self.page("/status/", "Relay status", main, section="/status/",
                  description="Which dusty networks are online on the relay.")

    def not_found(self) -> None:
        main = ('<main id="main" class="wrap narrow"><h1>Page not found</h1>'
                '<p>That page doesn\'t exist. Try the <a href="/guide/">guide</a> or the '
                '<a href="/boards/">board list</a>.</p></main>')
        self.page("/404.html", "Not found", main)


def _first_sentence(md: str) -> str:
    for block in md.split("\n\n"):
        b = block.strip()
        if b and not b.startswith(("#", "|", "```", "<!--", "-", ">")):
            text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", " ".join(b.split()))
            text = text.replace("`", "").replace("*", "")
            m = re.match(r"(.+?[.!?])(\s|$)", text)
            return (m.group(1) if m else text)[:200]
    return ""


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "x"


def _badges(info: dict) -> str:
    out = [f'<span class="badge chip">{esc(g.mcu_label(info["mcu"]))}</span>']
    if info["vendor"]:
        out.append(f'<span class="badge">{esc(info["vendor"])}</span>')
    if info["tested"]:
        out.append('<span class="badge tested" title="Run through dusty\'s own flashing and setup">'
                   'Tested here</span>')
    return " ".join(out)


def _first_heading_with(r: Renderer, p: g.Page, word: str) -> str:
    _, heads = r.render(p.markdown(), p.name)
    for _level, hid, text in heads:
        if word in text.lower():
            return hid
    return ""


def _filters(roles: dict[str, str], mcus: dict[str, str]) -> tuple[str, str]:
    """Radio-button filters that work with CSS alone (:has()); without :has()
    support the controls are hidden and every board shows."""
    if not roles and not mcus:
        return "", ""
    css, html_parts = [], ['<form class="filters" aria-label="Filter boards">']

    def group(name: str, legend: str, values: dict[str, str], attr: str, op: str) -> None:
        html_parts.append(f'<fieldset><legend>{legend}</legend>')
        html_parts.append(f'<label><input type="radio" name="{name}" id="{name}-all" checked> Any</label>')
        for value, label in values.items():
            vid = f"{name}-{_slug(value)}"
            html_parts.append(f'<label><input type="radio" name="{name}" id="{vid}"> {esc(label)}</label>')
            sel = f'[{attr}{op}"{value if attr == "data-roles" else _slug(value)}"]'
            css.append(f".picker:has(#{vid}:checked) .board:not({sel}) {{ display: none; }}")
        html_parts.append("</fieldset>")

    group("role", "Role", roles, "data-roles", "~=")
    group("mcu", "Chip", mcus, "data-mcu", "=")
    html_parts.append("</form>")
    css.append("@supports not selector(:has(*)) { .filters { display: none; } }")
    return "\n".join(html_parts), "\n".join(css)


def build(out: Path | None = None, guide_root: Path | None = None,
          catalog: Path | None = None) -> Built:
    out = Path(out) if out else SITE / "dist"
    guide_root = Path(guide_root) if guide_root else REPO / "docs" / "guide"
    catalog = Path(catalog) if catalog else REPO / "catalog"
    return Site(out, guide_root, catalog).build()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, help="output directory (default: site/dist)")
    ap.add_argument("--guide", type=Path, help="guide markdown (default: docs/guide)")
    ap.add_argument("--catalog", type=Path, help="catalog dir or boards.toml (default: catalog)")
    ap.add_argument("--json", action="store_true", help="print what was built as JSON")
    args = ap.parse_args(argv)
    try:
        built = build(args.out, args.guide, args.catalog)
    except BuildError as e:
        print(f"site build failed: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"out": str(built.out), "pages": built.pages, "boards": built.boards,
                          "generated_boards": built.generated_boards}, indent=2))
    else:
        print(f"Built {len(built.pages)} pages ({len(built.boards)} boards, "
              f"{len(built.generated_boards)} generated from the catalog) into {built.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
