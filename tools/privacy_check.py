#!/usr/bin/env python3
"""Find identifying information before it reaches a public repo.

Stdlib only; runs with any python3 >= 3.9. The same file is copied into every dusty repo.

    python3 tools/privacy_check.py [ROOT]                # working tree (default)
    python3 tools/privacy_check.py --range A..B [ROOT]   # commits A..B: added lines + author/committer
    python3 tools/privacy_check.py --range REV [ROOT]    # commits reachable from REV not on any remote

Working tree = git-tracked files plus untracked files that are not ignored (a
plain directory walk when ROOT is not a git checkout). Binary files are skipped.

Two kinds of rules:
- built-in patterns (MAC addresses, by-id USB serial paths, 64-hex keys, tailnet
  and LAN addresses, tailnet host names, machine paths, e-mail addresses,
  latitude/longitude). A hit shows the matched text.
- the private denylist: $DUSTY_DENYLIST, else ~/.config/dusty/denylist.txt.
  Plain lines are case-insensitive substrings; ``re:`` lines are Python regexes
  (case-sensitive unless they start with ``(?i)``); ``#`` starts a comment line.
  A hit is reported ONLY as ``denylist entry #N`` (N = line number in the
  denylist file). Entries are never printed, not even in error messages.

Exceptions to the built-in patterns go in tools/privacy_allow.txt, one per line:
``path-glob<TAB>regex<TAB>reason``; the regex is searched in the offending line.
Denylist hits cannot be allowlisted: fix the file or the denylist instead.

Exit status: 0 clean, 1 findings, 2 usage or setup error.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator, List, Optional, Tuple

MAX_FILE_BYTES = 4 * 1024 * 1024
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}
ALLOW_FILE = "tools/privacy_allow.txt"

# --- built-in patterns ------------------------------------------------------------
# Literal fragments are split with character classes ([w]ork, hd[2]) so that this
# file does not match its own patterns.

_HEX_LABEL = re.compile(r"(sha-?256|sha-?512|digest)", re.I)
_ALLOWED_EMAIL_DOMAIN = re.compile(
    r"(^|\.)(example\.(org|com|net)|users\.noreply\.github\.com|noreply\.github\.com)$", re.I)
# git@github.com: ssh remotes; noreply@github.com: GitHub web-UI and merge commits.
_ALLOWED_EMAILS = {"git" + "@" + "github.com", "noreply" + "@" + "github.com"}


def _not_a_hash(line: str, m: re.Match) -> bool:
    """A 64-hex string labelled sha256 (lock files, catalogs) is a hash, not a key."""
    return not _HEX_LABEL.search(line[max(0, m.start() - 24):m.start()])


def _email_not_allowed(line: str, m: re.Match) -> bool:
    addr = m.group(0)
    if addr.lower() in _ALLOWED_EMAILS:
        return False
    return not _ALLOWED_EMAIL_DOMAIN.search(addr.rsplit("@", 1)[1])


def _plausible_latlon(line: str, m: re.Match) -> bool:
    try:
        lat, lon = float(m.group("lat")), float(m.group("lon"))
    except (IndexError, ValueError):
        return True  # keyed form: always suspicious
    if abs(lat) > 90 or abs(lon) > 180:
        return False
    return not (abs(lat) < 1 and abs(lon) < 1)


Rule = Tuple[str, "re.Pattern[str]", Optional[Callable[[str, re.Match], bool]]]

BUILTINS: List[Rule] = [
    ("mac-address", re.compile(r"(?<![0-9A-Fa-f:-])[0-9A-Fa-f]{2}(?:([:-])[0-9A-Fa-f]{2})(?:\1[0-9A-Fa-f]{2}){4}"
                               r"(?![0-9A-Fa-f:-])"), None),
    ("usb-serial-path", re.compile(r"\busb-(?!EXAMPLE)[A-Za-z0-9][\w.+:-]*?_[\w.+:-]+"), None),
    ("hex-64", re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])"), _not_a_hash),
    ("tailnet-address", re.compile(r"(?<![\d.])100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
                                   r"(?![\d.])"), None),
    ("lan-address", re.compile(r"(?<![\d.])19[2]\.168\.\d{1,3}\.\d{1,3}(?![\d.])"), None),
    ("tailnet-host", re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.t[s]\.net\b", re.I), None),
    ("work-path", re.compile(r"/srv/[w]ork\b"), None),
    ("data-path", re.compile(r"/hd[2]/"), None),
    ("home-path", re.compile(r"/hom[e]/(?!(?:user|username|runner|example|you|pi|ubuntu)\b)[a-z_][a-z0-9_-]*"),
     None),
    ("code-path", re.compile(r"~/[c]ode\b"), None),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z0-9-])"), _email_not_allowed),
    ("lat-lon", re.compile(r"(?<![\w.])(?P<lat>-?\d{1,2}\.\d{4,})\s*,\s*(?P<lon>-?\d{1,3}\.\d{4,})(?![\w.])"),
     _plausible_latlon),
    ("lat-lon", re.compile(r"\b(?:lat|latitude|lon|lng|longitude)\b[\"']?\s*[:=]\s*-?\d{1,3}\.\d{3,}", re.I),
     _plausible_latlon),
]


# --- denylist and allowlist ---------------------------------------------------------

@dataclass
class DenyEntry:
    number: int                       # line number in the denylist file
    plain: Optional[str] = None       # casefolded substring
    rx: Optional["re.Pattern[str]"] = None

    def hits(self, line: str, folded: str) -> bool:
        if self.plain is not None:
            return self.plain in folded
        assert self.rx is not None
        return self.rx.search(line) is not None


def default_denylist_path() -> Path:
    env = os.environ.get("DUSTY_DENYLIST")
    return Path(env).expanduser() if env else Path.home() / ".config" / "dusty" / "denylist.txt"


def load_denylist(path: Path) -> Tuple[List[DenyEntry], List[str]]:
    """Returns (entries, errors). Errors name line numbers, never contents."""
    entries: List[DenyEntry] = []
    errors: List[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [], ["denylist is not UTF-8"]
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("re:"):
            try:
                entries.append(DenyEntry(n, rx=re.compile(line[3:])))
            except re.error:
                errors.append(f"denylist entry #{n}: invalid regex")
        else:
            entries.append(DenyEntry(n, plain=line.casefold()))
    return entries, errors


@dataclass
class AllowEntry:
    glob: str
    rx: "re.Pattern[str]"
    reason: str


def load_allowlist(path: Path) -> List[AllowEntry]:
    out: List[AllowEntry] = []
    if not path.is_file():
        return out
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        parts = raw.split("\t")
        if len(parts) != 3 or not all(p.strip() for p in parts):
            raise SystemExit(f"{path}:{n}: expected path-glob<TAB>regex<TAB>reason")
        try:
            out.append(AllowEntry(parts[0].strip(), re.compile(parts[1]), parts[2].strip()))
        except re.error as e:
            raise SystemExit(f"{path}:{n}: invalid regex: {e}")
    return out


# --- scanning -------------------------------------------------------------------------

@dataclass
class Finding:
    where: str      # path:line (or commit:path:line, or commit:author)
    rule: str       # built-in rule name, or "denylist entry #N"
    shown: str = "" # matched text for built-in rules ("" for the denylist)

    def __str__(self) -> str:
        return f"{self.where}: {self.rule}" + (f": {self.shown}" if self.shown else "")


class Scanner:
    def __init__(self, deny: List[DenyEntry], allow: List[AllowEntry]):
        self.deny = deny
        self.allow = allow
        self.findings: List[Finding] = []

    def _redact(self, text: str) -> str:
        folded = text.casefold()
        for d in self.deny:
            if d.hits(text, folded):
                return f"<hidden: matches denylist entry #{d.number}>"
        return text

    def line(self, path: str, where: str, line: str, builtins: bool = True) -> None:
        folded = line.casefold()
        for d in self.deny:
            if d.hits(line, folded):
                self.findings.append(Finding(where, f"denylist entry #{d.number}"))
        if not builtins:
            return
        for name, rx, keep in BUILTINS:
            for m in rx.finditer(line):
                if keep is not None and not keep(line, m):
                    continue
                if any(fnmatch.fnmatch(path, a.glob) and a.rx.search(line) for a in self.allow):
                    continue
                self.findings.append(Finding(where, name, self._redact(m.group(0))))

    def text(self, path: str, text: str, prefix: str = "") -> None:
        builtins = path != ALLOW_FILE
        for n, line in enumerate(text.splitlines(), 1):
            self.line(path, f"{prefix}{path}:{n}", line, builtins)


def _git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return r.stdout.decode("utf-8", "replace")


def is_git(root: Path) -> bool:
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-prefix"], capture_output=True)
    return r.returncode == 0


def tree_files(root: Path) -> Iterator[str]:
    if is_git(root):
        out = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        for p in sorted(set(filter(None, out.split("\0")))):
            yield p
        return
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".venv")]
        found += [(Path(dirpath) / f).relative_to(root).as_posix() for f in filenames]
    yield from sorted(found)


def read_text_file(p: Path) -> Optional[str]:
    """File contents, or None for binary / oversized / unreadable files."""
    try:
        if p.stat().st_size > MAX_FILE_BYTES:
            return None
        data = p.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


def scan_tree(root: Path, scanner: Scanner) -> int:
    count = 0
    for rel in tree_files(root):
        p = root / rel
        if p.is_symlink():
            scanner.line(rel, f"{rel} (symlink target)", os.readlink(p))
            count += 1
            continue
        if not p.is_file():
            continue  # deleted but still tracked, or a directory
        text = read_text_file(p)
        if text is None:
            continue
        scanner.text(rel, text)
        count += 1
    return count


def commits_in_range(root: Path, spec: str) -> List[str]:
    if ".." in spec:
        out = _git(root, "rev-list", "--reverse", spec)
    else:
        out = _git(root, "rev-list", "--reverse", spec, "--not", "--remotes")
    return [c for c in out.split() if c]


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def scan_commit(root: Path, sha: str, scanner: Scanner) -> None:
    short = sha[:10]
    meta = _git(root, "show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce", sha).rstrip("\n").split("\0")
    for label, value in zip(("author name", "author email", "committer name", "committer email"), meta):
        scanner.line(f"<{label}>", f"{short}: {label}", value)
    diff = _git(root, "diff-tree", "--root", "-r", "-p", "-m", "--first-parent", "--unified=0",
                "--no-color", "--no-ext-diff", "--no-renames", sha)
    path, lineno, binary = "", 0, False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, lineno, binary = "", 0, False
        elif line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("Binary files "):
            binary = True
        elif line.startswith("@@"):
            m = _HUNK.match(line)
            lineno = int(m.group(1)) if m else 0
        elif line.startswith("+") and path and not binary:
            scanner.line(path, f"{short}:{path}:{lineno}", line[1:], builtins=path != ALLOW_FILE)
            lineno += 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("root", nargs="?", default=".", help="repo or directory to scan (default .)")
    ap.add_argument("--range", dest="range_spec", metavar="A..B|REV",
                    help="scan commits instead of the working tree")
    ap.add_argument("--denylist", type=Path, help="denylist file (default $DUSTY_DENYLIST or "
                                                  "~/.config/dusty/denylist.txt)")
    ap.add_argument("--no-denylist", action="store_true", help="built-in patterns only (CI)")
    ap.add_argument("--allowlist", type=Path, help=f"allowlist (default ROOT/{ALLOW_FILE})")
    ap.add_argument("-q", "--quiet", action="store_true", help="no summary line")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"privacy_check: {args.root} is not a directory", file=sys.stderr)
        return 2

    deny: List[DenyEntry] = []
    note = "built-in patterns only"
    if not args.no_denylist:
        dpath = args.denylist or default_denylist_path()
        if dpath.is_file():
            deny, errors = load_denylist(dpath)
            for e in errors:
                print(f"privacy_check: {e}", file=sys.stderr)
            if errors:
                return 2
            note = f"denylist: {len(deny)} entries"
        elif args.denylist:
            print("privacy_check: the given denylist file does not exist", file=sys.stderr)
            return 2
        else:
            note = "no denylist found; built-in patterns only"
    allow = load_allowlist(args.allowlist or root / ALLOW_FILE)
    scanner = Scanner(deny, allow)

    try:
        if args.range_spec:
            commits = commits_in_range(root, args.range_spec)
            for sha in commits:
                scan_commit(root, sha, scanner)
            what = f"{len(commits)} commits"
        else:
            what = f"{scan_tree(root, scanner)} files"
    except RuntimeError as e:
        print(f"privacy_check: git: {e}", file=sys.stderr)
        return 2

    for f in scanner.findings:
        print(f)
    if not args.quiet:
        print(f"privacy_check: {what} scanned, {len(scanner.findings)} findings ({note})", file=sys.stderr)
    return 1 if scanner.findings else 0


if __name__ == "__main__":
    sys.exit(main())
