"""`dusty add cam`: command construction only. Nothing here runs uv."""

from __future__ import annotations

import subprocess

import pytest
from dusty import cli
from dusty.commands import add

CAM = "dusty-cam @ git+https://github.com/owlmoshpit/dusty-cam#subdirectory=cli"


def plan(direct_url, env=None):
    return add.build_plan("cam", uv="uv", env=env or {}, direct_url=direct_url)


def test_git_install_keeps_the_requested_ref():
    d = {"url": "https://github.com/owlmoshpit/dusty",
         "vcs_info": {"vcs": "git", "requested_revision": "v0.1.0", "commit_id": "0" * 40}}
    p = plan(d)
    assert p.argv == ["uv", "tool", "install", "--force", "--with", CAM,
                      "dusty @ git+https://github.com/owlmoshpit/dusty@v0.1.0"]
    assert p.dusty_from == "how this dusty was installed"


def test_git_install_without_requested_ref_pins_the_commit():
    d = {"url": "https://github.com/owlmoshpit/dusty", "vcs_info": {"vcs": "git", "commit_id": "abc123"}}
    assert plan(d).argv[-1] == "dusty @ git+https://github.com/owlmoshpit/dusty@abc123"


def test_subdirectory_is_kept():
    d = {"url": "https://example.org/mono", "subdirectory": "py/dusty",
         "vcs_info": {"vcs": "git", "requested_revision": "main"}}
    assert plan(d).argv[-1] == "dusty @ git+https://example.org/mono@main#subdirectory=py/dusty"


def test_editable_checkout_stays_editable(tmp_path):
    d = {"url": tmp_path.as_uri(), "dir_info": {"editable": True}}
    assert plan(d).argv == ["uv", "tool", "install", "--force", "--with", CAM,
                            "--editable", str(tmp_path)]


def test_local_non_editable_install(tmp_path):
    d = {"url": tmp_path.as_uri(), "dir_info": {}}
    assert plan(d).argv[-1] == f"dusty @ {tmp_path.as_uri()}"


def test_archive_install():
    d = {"url": "https://example.org/dusty-0.1.0.tar.gz", "archive_info": {}}
    assert plan(d).argv[-1] == "dusty @ https://example.org/dusty-0.1.0.tar.gz"


def test_no_install_record_uses_the_github_default():
    p = plan(None)
    assert p.argv[-1] == "dusty @ git+https://github.com/owlmoshpit/dusty@main"
    assert "default" in p.dusty_from


def test_dusty_source_overrides(tmp_path):
    d = {"url": "https://github.com/owlmoshpit/dusty", "vcs_info": {"vcs": "git", "requested_revision": "main"}}
    assert plan(d, {"DUSTY_SOURCE": str(tmp_path)}).argv[-1] == f"dusty @ {tmp_path.as_uri()}"
    url = "git+https://example.org/fork/dusty@dev"
    p = plan(d, {"DUSTY_SOURCE": url})
    assert p.argv[-1] == f"dusty @ {url}" and p.dusty_from == "DUSTY_SOURCE"


def test_cam_source_local_checkout(tmp_path):
    cam = tmp_path / "dusty-cam"
    (cam / "cli").mkdir(parents=True)
    (cam / "cli" / "pyproject.toml").write_text("[project]\nname = 'dusty-cam'\n")
    p = plan(None, {"DUSTY_CAM_SOURCE": str(cam)})           # the whole checkout: uses cli/
    assert p.argv[4:6] == ["--with", f"dusty-cam @ {(cam / 'cli').as_uri()}"]
    p = plan(None, {"DUSTY_CAM_SOURCE": str(cam / "cli")})
    assert p.argv[4:6] == ["--with", f"dusty-cam @ {(cam / 'cli').as_uri()}"]
    core = tmp_path / "dusty"
    core.mkdir()
    p = plan({"url": core.as_uri(), "dir_info": {"editable": True}}, {"DUSTY_CAM_SOURCE": str(cam)})
    assert p.argv == ["uv", "tool", "install", "--force", "--with-editable", str(cam / "cli"),
                      "--editable", str(core)]


def test_cam_source_url():
    p = plan(None, {"DUSTY_CAM_SOURCE": "git+https://example.org/fork/dusty-cam@dev#subdirectory=cli"})
    assert p.argv[5] == "dusty-cam @ git+https://example.org/fork/dusty-cam@dev#subdirectory=cli"


def test_shell_line_is_quoted():
    assert plan(None).shell() == (
        "uv tool install --force --with "
        "'dusty-cam @ git+https://github.com/owlmoshpit/dusty-cam#subdirectory=cli' "
        "'dusty @ git+https://github.com/owlmoshpit/dusty@main'")


@pytest.fixture
def no_subprocess(monkeypatch):
    calls = []

    def fake_call(argv, *a, **k):
        calls.append(list(argv))
        return 0

    def refuse(*a, **k):
        raise AssertionError("tests must not run uv")

    monkeypatch.setattr(subprocess, "call", fake_call)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(add, "_find_uv", lambda: "/opt/fake/uv")
    return calls


def test_without_yes_only_prints(no_subprocess, capsys):
    assert cli.main(["add", "cam"]) == 0
    out = capsys.readouterr().out
    assert "uv tool install --force --with 'dusty-cam @ " in out
    assert "dusty add cam --yes" in out
    assert no_subprocess == []


def test_with_yes_runs_uv(no_subprocess, capsys, monkeypatch):
    monkeypatch.setenv("DUSTY_SOURCE", "git+https://example.org/dusty@main")
    assert cli.main(["add", "cam", "--yes"]) == 0
    assert no_subprocess == [["/opt/fake/uv", "tool", "install", "--force", "--with", CAM,
                              "dusty @ git+https://example.org/dusty@main"]]
    assert "dusty cam --help" in capsys.readouterr().out


def test_with_yes_and_no_uv(no_subprocess, monkeypatch, capsys):
    monkeypatch.setattr(add, "_find_uv", lambda: None)
    assert cli.main(["add", "cam", "-y"]) == 1
    assert "uv not found" in capsys.readouterr().err
    assert no_subprocess == []


def test_only_known_plugins():
    with pytest.raises(SystemExit):
        cli.main(["add", "nonsense"])
