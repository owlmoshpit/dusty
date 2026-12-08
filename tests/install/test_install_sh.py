"""install.sh: POSIX syntax, the commands it runs (with a fake uv), and a real install
in a clean debian:bookworm-slim container (slow, needs podman and network)."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTALL = REPO / "install.sh"
IMAGE = "docker.io/library/debian:bookworm-slim"
ENGINE = os.environ.get("DUSTY_CONTAINER_ENGINE", "podman")


@pytest.mark.parametrize("shell", ["sh", "dash", "bash", "busybox"])
def test_posix_syntax(shell):
    exe = shutil.which(shell)
    if not exe:
        pytest.skip(f"{shell} not installed")
    argv = [exe, "sh", "-n", str(INSTALL)] if shell == "busybox" else [exe, "-n", str(INSTALL)]
    r = subprocess.run(argv, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_body_runs_only_from_main():
    lines, heredoc = [], False
    for ln in INSTALL.read_text().splitlines():
        if heredoc:
            heredoc = ln != "EOF"
            continue
        heredoc = ln.rstrip().endswith("<<EOF")
        if ln and not ln.startswith(("#", " ", "\t")):
            lines.append(ln)
    # Top level: set -eu, helper definitions, main() { ... }, and the final call.
    assert lines[-1] == 'main "$@"'
    assert all(ln.startswith(("set -eu", "say()", "die()", "find_uv()", "main()", "}")) for ln in lines[:-1]), lines


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def sandbox(tmp_path):
    """A fake HOME, a fake uv that logs its arguments, and a minimal PATH."""
    home, fakebin, toolbin = tmp_path / "home", tmp_path / "fakebin", tmp_path / "toolbin"
    for d in (home, fakebin, toolbin):
        d.mkdir()
    log = tmp_path / "uv.log"
    for tool in ("uname", "cat", "chmod", "mkdir", "sh"):
        os.symlink(shutil.which(tool), fakebin / tool)
    _exe(fakebin / "git", "exit 0\n")
    uv_script = f"""echo "$*" >> {log}
if [ "$1 $2 $3" = "tool dir --bin" ]; then echo {toolbin}; exit 0; fi
if [ "$1 $2" = "tool install" ]; then
  printf '#!/bin/sh\\necho dusty 0.0.0-fake\\n' > {toolbin}/dusty; chmod +x {toolbin}/dusty
fi
"""
    env = {"HOME": str(home), "PATH": str(fakebin), "LANG": "C"}

    def run(extra_env=None, uv_on_path=True):
        if uv_on_path:
            _exe(fakebin / "uv", uv_script)
        e = dict(env, **(extra_env or {}))
        r = subprocess.run(["/bin/sh", str(INSTALL)], env=e, capture_output=True, text=True, timeout=30)
        calls = log.read_text().splitlines() if log.exists() else []
        return r, calls

    return {"run": run, "home": home, "fakebin": fakebin, "toolbin": toolbin, "uv_script": uv_script, "log": log}


def test_installs_from_github_main_by_default(sandbox):
    r, calls = sandbox["run"]()
    assert r.returncode == 0, r.stderr
    assert "tool install --force --reinstall-package dusty dusty @ git+https://github.com/owlmoshpit/dusty@main" in calls
    assert "dusty 0.0.0-fake" in r.stdout
    for step in ("sim demo", "doctor", "setup"):
        assert step in r.stdout
    # toolbin is not on PATH: say so, and print full paths in the next steps.
    assert "is not on your PATH" in r.stdout
    assert f"{sandbox['toolbin']}/dusty sim demo" in r.stdout


def test_dusty_ref_and_path_hint(sandbox):
    r, calls = sandbox["run"]({"DUSTY_REF": "v9.9.9",
                               "PATH": f"{sandbox['fakebin']}:{sandbox['toolbin']}"})
    assert r.returncode == 0, r.stderr
    assert calls[0].endswith("dusty @ git+https://github.com/owlmoshpit/dusty@v9.9.9")
    assert "not on your PATH" not in r.stdout
    assert "  dusty sim demo" in r.stdout


def test_dusty_source_local_path_and_url(sandbox, tmp_path):
    src = tmp_path / "checkout"
    src.mkdir()
    r, calls = sandbox["run"]({"DUSTY_SOURCE": str(src)})
    assert r.returncode == 0, r.stderr
    assert calls[0].endswith(f"dusty @ file://{src}")
    r, calls = sandbox["run"]({"DUSTY_SOURCE": "https://example.org/dusty.tar.gz"})
    assert calls[-2].endswith("dusty @ https://example.org/dusty.tar.gz")


def test_installs_uv_when_missing(sandbox):
    # A fake curl serves an "astral installer" that drops uv into ~/.local/bin, which
    # is not on PATH: install.sh must still find it there.
    local_bin = sandbox["home"] / ".local" / "bin"
    installer = (f"mkdir -p {local_bin}\ncat > {local_bin}/uv <<'UV'\n#!/bin/sh\n"
                 f"{sandbox['uv_script']}UV\nchmod +x {local_bin}/uv\n")
    (sandbox["fakebin"] / "astral.sh").write_text(installer)
    _exe(sandbox["fakebin"] / "curl", f'cat {sandbox["fakebin"]}/astral.sh\n')
    r, calls = sandbox["run"](uv_on_path=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "installing uv" in r.stdout
    assert any(c.startswith("tool install") for c in calls)


def test_needs_curl_or_wget(sandbox):
    r, _ = sandbox["run"](uv_on_path=False)
    assert r.returncode != 0
    assert "curl or wget is needed" in r.stderr


def test_needs_git_for_the_github_source(sandbox):
    (sandbox["fakebin"] / "git").unlink()
    r, calls = sandbox["run"](uv_on_path=False)
    assert r.returncode != 0 and "sudo apt install git" in r.stderr
    assert calls == [] and "installing uv" not in r.stdout
    r, calls = sandbox["run"]({"DUSTY_SOURCE": "https://example.org/dusty.tar.gz"})
    assert r.returncode == 0, r.stderr


def test_failed_install_says_what_to_do(sandbox):
    _exe(sandbox["fakebin"] / "uv", 'if [ "$1 $2" = "tool install" ]; then echo "error: no such ref" >&2; exit 2; fi\n')
    r, _ = sandbox["run"]({"DUSTY_REF": "v9.9.9"}, uv_on_path=False)
    assert r.returncode == 1
    assert r.stderr.strip().splitlines()[-1].startswith("dusty: error: could not install dusty")


def test_refuses_unsupported_os(sandbox):
    (sandbox["fakebin"] / "uname").unlink()
    _exe(sandbox["fakebin"] / "uname", 'if [ "$1" = "-s" ]; then echo SunOS; else echo sparc; fi\n')
    r, calls = sandbox["run"]()
    assert r.returncode != 0 and "SunOS is not supported" in r.stderr
    assert calls == []


# --- the real thing, in a clean container ------------------------------------------

def _image_missing() -> str | None:
    if not shutil.which(ENGINE):
        return f"{ENGINE} not found"
    r = subprocess.run([ENGINE, "image", "exists", IMAGE], capture_output=True)
    return None if r.returncode == 0 else f"image {IMAGE} not present (tests never pull)"


def _export_checkout(dest: Path) -> None:
    """Tracked and untracked-but-not-ignored files only: no .venv, caches or site/dist."""
    r = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others",
                        "--exclude-standard"], capture_output=True, check=True)
    for rel in filter(None, r.stdout.decode().split("\0")):
        src = REPO / rel
        if src.is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / rel)


CONTAINER_SCRIPT = r"""
set -u
apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends curl ca-certificates >/dev/null \
  || { echo "@@APT_FAILED"; exit 3; }
echo "@@INSTALL"
sh /src/install.sh 2>&1; echo "@@RC install $?"
export PATH="$HOME/.local/bin:$PATH"
echo "@@VERSION"; dusty --version 2>&1; echo "@@RC version $?"
echo "@@HELP"; dusty --help 2>&1; echo "@@RC help $?"
echo "@@GUIDE"; dusty guide 2>&1; echo "@@RC guide $?"
echo "@@BOARD"; dusty guide heltec-v4 >/tmp/board.txt 2>&1; rc=$?; head -20 /tmp/board.txt; echo "@@RC board $rc"
echo "@@SIM"; dusty sim demo >/tmp/sim.txt 2>&1; rc=$?; tail -40 /tmp/sim.txt; echo "@@RC sim $rc"
echo "@@WHEEL"; "$(uv tool dir)/dusty/bin/python" -c '
import dusty
e, c = dusty.examples_dir(), dusty.catalog_dir()
print("examples", e, (e / "demo.fake.json").is_file(), (e / "station.example.toml").is_file())
print("catalog", c, (c / "boards.toml").is_file(), (c / "meshcore.lock.toml").is_file())
' 2>&1; echo "@@RC wheel $?"
echo "@@END"
"""


def _sections(text: str) -> tuple[dict[str, str], dict[str, int]]:
    secs, rcs, cur = {}, {}, None
    for line in text.splitlines():
        if line.startswith("@@RC "):
            _, name, code = line.split()
            rcs[name] = int(code)
        elif line.startswith("@@"):
            cur = line[2:].strip().lower()
            secs[cur] = ""
        elif cur:
            secs[cur] += line + "\n"
    return secs, rcs


@pytest.mark.slow
@pytest.mark.integration
def test_install_in_clean_container(tmp_path):
    reason = _image_missing()
    if reason:
        pytest.skip(reason)
    src = tmp_path / "src"
    _export_checkout(src)
    assert (src / "install.sh").is_file() and not (src / ".venv").exists()
    name = f"dusty-test-install-{uuid.uuid4().hex[:8]}"
    argv = [ENGINE, "run", "--rm", "--pull=never", "--name", name,
            "-v", f"{src}:/src:ro", "-e", "DUSTY_SOURCE=/src", IMAGE, "sh", "-c", CONTAINER_SCRIPT]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=900)
    finally:
        subprocess.run([ENGINE, "rm", "-f", "--ignore", name], capture_output=True)
    out = r.stdout + r.stderr
    secs, rcs = _sections(r.stdout)
    if "@@APT_FAILED" in out:
        pytest.skip("no network in the container (apt-get failed)")
    assert rcs.get("install") == 0, out[-4000:]
    assert "installing dusty from file:///src" in secs["install"]
    assert "Next steps:" in secs["install"] and "is not on your PATH" in secs["install"]
    assert rcs.get("version") == 0 and secs["version"].startswith("dusty "), out[-3000:]
    assert rcs.get("help") == 0 and "station" in secs["help"] and "guide" in secs["help"]
    assert rcs.get("guide") == 0 and "quickstart" in secs["guide"]
    assert "heltec-v4" in secs["guide"]                     # the nested boards/ pages shipped
    assert rcs.get("board") == 0 and "Heltec" in secs["board"]
    assert rcs.get("sim") == 0, secs.get("sim")              # the demo's own exit status
    assert "Crossed to the other mesh, each transmitted once (3)" in secs["sim"], secs["sim"]
    assert "PROBLEM" not in secs["sim"]
    # examples/ and catalog/ ship inside the installed wheel, not read from /src.
    assert rcs.get("wheel") == 0, secs.get("wheel")
    wheel = dict(line.split(" ", 1) for line in secs["wheel"].splitlines() if line.strip())
    for kind, data in (("examples", "_examples"), ("catalog", "_catalog")):
        assert f"/site-packages/dusty/{data} True True" in " " + wheel[kind], secs["wheel"]
