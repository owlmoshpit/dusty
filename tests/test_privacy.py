"""tools/privacy_check.py (PLAN §6.2). Planted values are assembled at runtime so this
file itself stays clean under the checker."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "privacy_check.py"
SYSTEM_PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable

MAC = ":".join(["de", "ad", "be", "ef", "00", "01"])
SECRET_WORD = "Zq" + "uokkaville"           # stands in for a real name on the denylist


def run(*args, env_extra=None, cwd=None):
    env = {k: v for k, v in os.environ.items() if k != "DUSTY_DENYLIST"}
    env.update(env_extra or {})
    r = subprocess.run([SYSTEM_PY, str(TOOL), *map(str, args)], capture_output=True, text=True,
                       env=env, cwd=cwd)
    return r.returncode, r.stdout, r.stderr


def tree(tmp_path, files: dict[str, str | bytes]) -> Path:
    root = tmp_path / "tree"
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content)
    root.mkdir(exist_ok=True)
    return root


def test_runs_with_system_python_stdlib_only(tmp_path):
    code, _, err = run("--no-denylist", tree(tmp_path, {"a.txt": "hello"}))
    assert code == 0, err


def test_planted_mac_fails(tmp_path):
    root = tree(tmp_path, {"notes/radio.md": f"the radio is {MAC} on the bench\n"})
    code, out, _ = run("--no-denylist", root)
    assert code == 1
    assert out.strip() == f"notes/radio.md:1: mac-address: {MAC}"


def test_clean_tree_passes(tmp_path):
    root = tree(tmp_path, {"README.md": "Use /dev/serial/by-id/usb-EXAMPLE-if00 and hub.example.org.\n",
                           "src/x.py": "PRESET = (910.525, 62.5, 7, 5)\n"})
    code, out, err = run("--no-denylist", root)
    assert (code, out) == (0, ""), out + err


def test_denylist_hit_is_reported_without_the_entry(tmp_path):
    deny = tmp_path / "deny.txt"
    deny.write_text("# private\n\n" + SECRET_WORD.lower() + "\nre:" + "Zz" + "[0-9]{3}Q\nre:(" + "\n")
    root = tree(tmp_path, {"a.md": f"meet at {SECRET_WORD.upper()} trailhead\n", "b.md": "code Zz" + "123Q\n"})
    code, out, err = run(root, env_extra={"DUSTY_DENYLIST": str(deny)})
    # the invalid regex on line 5 is an error that also does not echo the pattern
    assert code == 2 and "denylist entry #5: invalid regex" in err
    for text in (out, err):
        assert SECRET_WORD.lower() not in text.lower() and "Zz" not in text
    deny.write_text("# private\n\n" + SECRET_WORD.lower() + "\nre:" + "Zz" + "[0-9]{3}Q\n")
    code, out, err = run(root, env_extra={"DUSTY_DENYLIST": str(deny)})
    assert code == 1
    assert out.splitlines() == ["a.md:1: denylist entry #3", "b.md:1: denylist entry #4"]
    assert SECRET_WORD.lower() not in (out + err).lower() and "Zz" not in out + err


def test_builtin_hit_that_is_also_denylisted_is_hidden(tmp_path):
    deny = tmp_path / "deny.txt"
    deny.write_text(MAC + "\n")
    code, out, _ = run(tree(tmp_path, {"a.md": MAC + "\n"}), "--denylist", deny)
    assert code == 1 and MAC not in out
    assert "a.md:1: mac-address: <hidden: matches denylist entry #1>" in out


POSITIVE = {
    "mac-address": "x " + "-".join(["0a", "1b", "2c", "3d", "4e", "5f"]),
    "usb-serial-path": "/dev/serial/by-id/usb-" + "Acme_Widget_ABC123-if00",
    "hex-64": "key " + "ab" * 32,
    "tailnet-address": "http://" + "100" + ".101.2.3:8080",
    "lan-address": "ip " + "192" + ".168.1.20",
    "tailnet-host": "box.tail1234" + ".ts" + ".net",
    "work-path": "cd " + "/srv" + "/work/thing",
    "data-path": "/hd" + "2/data/x",
    "home-path": "/home" + "/alice/notes",
    "code-path": "~/" + "code/x",
    "email": "mail " + "someone" + "@" + "corp.io",
    "lat-lon": "at -40.1234, " + "-120.5678",
}
NEGATIVE = [
    "uvx adafruit-nrfutil" + "@" + "0.5.3.post16 dfu", "esptool" + "@" + "5.7.0", "/dev/serial/by-id/usb-EXAMPLE-if00", "sha256:" + "ab" * 32, 'sha256 = "' + "cd" * 32 + '"',
    "you" + "@" + "example.org", "git" + "@" + "github.com:org/repo.git",
    "123+name" + "@" + "users.noreply.github.com", "GitHub <noreply" + "@" + "github.com>", "910.525, 62.5", "0.1234, 0.5678", "/home/user/x",
    "/home/<user>", "12:34:56", "2026-12-07", "100.63.1.1", "100.128.0.1", "ab" * 31, "lat = 43",
]


@pytest.mark.parametrize("rule", sorted(POSITIVE))
def test_each_builtin_pattern(tmp_path, rule):
    code, out, _ = run("--no-denylist", tree(tmp_path, {"f.txt": POSITIVE[rule] + "\n"}))
    assert code == 1 and f": {rule}: " in out, out


def test_keyed_latitude(tmp_path):
    code, out, _ = run("--no-denylist", tree(tmp_path, {"f.toml": "lat = -40." + "1234\n"}))
    assert code == 1 and "lat-lon" in out


@pytest.mark.parametrize("text", NEGATIVE)
def test_known_safe_text_passes(tmp_path, text):
    code, out, _ = run("--no-denylist", tree(tmp_path, {"f.txt": text + "\n"}))
    assert code == 0, out


def test_allowlist_suppresses_builtins_but_not_the_denylist(tmp_path):
    deny = tmp_path / "deny.txt"
    deny.write_text(SECRET_WORD + "\n")
    root = tree(tmp_path, {"docs/a.md": f"{MAC} {SECRET_WORD}\n", "other.md": MAC + "\n",
                           "tools/privacy_allow.txt": "docs/*.md\tde:ad\ttest fixture MAC\n"})
    code, out, _ = run(root, "--denylist", deny)
    assert code == 1
    assert out.splitlines() == ["docs/a.md:1: denylist entry #1", f"other.md:1: mac-address: {MAC}"]


def test_binary_files_are_skipped(tmp_path):
    code, out, _ = run("--no-denylist", tree(tmp_path, {"img.bin": b"\0\1" + MAC.encode()}))
    assert (code, out) == (0, "")


def git(root, *args, email="1+owner" + "@" + "users.noreply.github.com"):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=owner", "-c", f"user.email={email}",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def test_git_working_tree_respects_gitignore(tmp_path):
    root = tree(tmp_path, {".gitignore": "*.env\n", "secret.env": MAC + "\n", "ok.txt": "fine\n",
                           "new.txt": "untracked " + MAC + "\n"})
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "ok.txt", ".gitignore")
    code, out, _ = run("--no-denylist", root)
    assert code == 1 and out.splitlines() == [f"new.txt:1: mac-address: {MAC}"]


def test_range_scans_added_lines_and_identities(tmp_path):
    root = tree(tmp_path, {"a.txt": "clean\n"})
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "one")
    (root / "a.txt").write_text("clean\nadded " + MAC + "\n")
    git(root, "commit", "-q", "-am", "two")
    (root / "a.txt").write_text("clean\n")
    git(root, "commit", "-q", "-am", "three", email="someone" + "@" + "corp.io")

    code, out, _ = run("--no-denylist", "--range", "HEAD~2..HEAD", root)
    lines = out.splitlines()
    assert code == 1 and len(lines) == 3
    assert lines[0].endswith(f":a.txt:2: mac-address: {MAC}")          # added in commit two
    assert "author email: email:" in lines[1] and "committer email: email:" in lines[2]
    # the working tree is clean again, but history is what gets pushed
    assert run("--no-denylist", root)[0] == 0
    # a single rev means: everything not yet on a remote (here: all three commits)
    code, out, _ = run("--no-denylist", "--range", "HEAD", root)
    assert code == 1 and len(out.splitlines()) == 3
    code, out, _ = run("--no-denylist", "--range", "HEAD~2..HEAD~1", root)
    assert code == 1 and len(out.splitlines()) == 1


def test_this_repo_is_clean():
    """Built-in patterns always; the private denylist too when this machine has one."""
    code, out, err = run(REPO)
    assert code == 0, out + err


def test_pre_push_hook(tmp_path):
    import shutil
    root = tree(tmp_path, {"a.txt": "clean\n"})
    (root / "tools").mkdir()
    shutil.copy(TOOL, root / "tools" / "privacy_check.py")
    (root / "hooks").mkdir()
    shutil.copy(REPO / "hooks" / "pre-push", root / "hooks" / "pre-push")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "clean")
    clean = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (root / "a.txt").write_text("clean\n" + MAC + "\n")
    git(root, "commit", "-q", "-am", "leak")
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    zero = "0" * 40
    env = {k: v for k, v in os.environ.items() if k != "DUSTY_DENYLIST"}
    env["DUSTY_DENYLIST"] = str(tmp_path / "no-such-denylist")

    def push(line):
        return subprocess.run(["sh", "hooks/pre-push", "origin", "url"], input=line + "\n", text=True,
                              capture_output=True, cwd=root, env=env)

    r = push(f"refs/heads/main {head} refs/heads/main {zero}")            # new branch
    assert r.returncode == 1 and "mac-address" in r.stdout
    r = push(f"refs/heads/main {head} refs/heads/main {clean}")           # update
    assert r.returncode == 1
    r = push(f"refs/heads/main {clean} refs/heads/main {zero}")           # only the clean commit
    assert r.returncode == 0, r.stdout + r.stderr
    r = push(f"refs/heads/main {head} refs/heads/main {'1' * 40}")        # unknown remote tip
    assert r.returncode == 1
    r = push(f"(delete) {zero} refs/heads/old {head}")                    # deleting a ref
    assert r.returncode == 0
