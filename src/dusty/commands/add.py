# owner: T6
"""`dusty add cam`: install the camera plugin next to dusty.

Plugins are separate packages that register under the ``dusty.plugins`` entry
point group. Adding one means reinstalling the dusty uv tool with the plugin as
an extra requirement, from the same source dusty itself came from:

    uv tool install --force --with "dusty-cam @ git+https://github.com/owlmoshpit/dusty-cam#subdirectory=cli" \\
        "dusty @ <the source this dusty was installed from>"

Without ``--yes`` the command is only printed. The source is worked out from
``DUSTY_SOURCE`` (a local path or URL, as for install.sh), else from the
installed package's PEP 610 ``direct_url.json``, else the GitHub default.
``DUSTY_CAM_SOURCE`` (a local path or URL) replaces the plugin's source.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

DUSTY_DEFAULT = "git+https://github.com/owlmoshpit/dusty@main"
CAM_DEFAULT = "git+https://github.com/owlmoshpit/dusty-cam#subdirectory=cli"
PLUGINS = {"cam": ("dusty-cam", CAM_DEFAULT, "DUSTY_CAM_SOURCE", "dusty cam --help")}
_UNSET = object()


@dataclass(frozen=True)
class Plan:
    argv: list[str]
    dusty_from: str        # human-readable: where the dusty source came from
    dusty_source: str      # the URL or path used for dusty
    plugin_source: str     # the URL or path used for the plugin

    def shell(self) -> str:
        return shlex.join(self.argv)


def _local_dir(src: str) -> Path | None:
    """A local directory named by a plain path or a file:// URL, else None."""
    if src.startswith("file://"):
        p = Path(unquote(urlsplit(src).path))
    elif "://" in src or src.startswith("git+"):
        return None
    else:
        p = Path(src).expanduser()
    return p.resolve() if p.is_dir() else None


def read_direct_url(dist_name: str = "dusty") -> dict | None:
    """The installed distribution's PEP 610 record, or None (index install, or unknown)."""
    from importlib import metadata

    try:
        text = metadata.distribution(dist_name).read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("url") else None


def source_from_direct_url(d: dict) -> tuple[str, bool]:
    """(source, editable) from a PEP 610 record.

    For a git install the *requested* revision is used when there is one, so a
    branch keeps following that branch and a tag stays on that tag, as the
    installer asked; otherwise the exact commit.
    """
    url = d["url"]
    frag = f"#subdirectory={d['subdirectory']}" if d.get("subdirectory") else ""
    vcs = d.get("vcs_info")
    if isinstance(vcs, dict):
        rev = vcs.get("requested_revision") or vcs.get("commit_id") or ""
        return f"{vcs.get('vcs', 'git')}+{url}" + (f"@{rev}" if rev else "") + frag, False
    dir_info = d.get("dir_info")
    if isinstance(dir_info, dict):
        return url + frag, bool(dir_info.get("editable"))
    return url + frag, False


def build_plan(what: str = "cam", *, uv: str = "uv", env: dict | None = None,
               direct_url=_UNSET) -> Plan:
    """The `uv tool install` command for adding a plugin. Pure: reads nothing but
    its arguments (and, if ``direct_url`` is not given, the installed metadata)."""
    env = os.environ if env is None else env
    plugin_name, plugin_default, plugin_var, _ = PLUGINS[what]
    if direct_url is _UNSET:
        direct_url = read_direct_url()

    editable = False
    if env.get("DUSTY_SOURCE"):
        source, origin = env["DUSTY_SOURCE"], "DUSTY_SOURCE"
    elif direct_url:
        source, editable = source_from_direct_url(direct_url)
        origin = "how this dusty was installed"
    else:
        source, origin = DUSTY_DEFAULT, "the default (no install record found)"
    local = _local_dir(source)

    plugin_src = env.get(plugin_var) or plugin_default
    plugin_local = _local_dir(plugin_src)
    if plugin_local and not (plugin_local / "pyproject.toml").is_file() \
            and (plugin_local / "cli" / "pyproject.toml").is_file():
        plugin_local = plugin_local / "cli"       # a whole dusty-cam checkout was given

    argv = [uv, "tool", "install", "--force"]
    if plugin_local and editable:
        argv += ["--with-editable", str(plugin_local)]
        plugin_shown = str(plugin_local)
    elif plugin_local:
        plugin_shown = plugin_local.as_uri()
        argv += ["--with", f"{plugin_name} @ {plugin_shown}"]
    else:
        plugin_shown = plugin_src
        argv += ["--with", f"{plugin_name} @ {plugin_src}"]
    if editable and local:
        argv += ["--editable", str(local)]
        shown = str(local)
    else:
        shown = local.as_uri() if local else source
        argv.append(f"dusty @ {shown}")
    return Plan(argv=argv, dusty_from=origin, dusty_source=shown, plugin_source=plugin_shown)


def _find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    for d in (os.environ.get("XDG_BIN_HOME"), Path.home() / ".local" / "bin", Path.home() / ".cargo" / "bin"):
        if d and (Path(d) / "uv").is_file() and os.access(Path(d) / "uv", os.X_OK):
            return str(Path(d) / "uv")
    return None


def _is_uv_tool_env() -> bool:
    return (Path(sys.prefix) / "uv-receipt.toml").is_file()


def _already_installed(dist_name: str) -> bool:
    from importlib import metadata

    try:
        metadata.distribution(dist_name)
    except metadata.PackageNotFoundError:
        return False
    return True


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "add", help="install an optional part (cam: the camera plugin)",
        description="Install an optional plugin next to dusty. `cam` adds `dusty cam`, the "
                    "camera tools from github.com/owlmoshpit/dusty-cam. Without --yes, the "
                    "install command is only printed.")
    p.add_argument("what", choices=sorted(PLUGINS), help="what to add")
    p.add_argument("-y", "--yes", action="store_true", help="run the install command now")
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    what = args.what
    plugin_name, _, plugin_var, check_cmd = PLUGINS[what]
    uv = _find_uv()
    plan = build_plan(what, uv="uv" if (uv is None or shutil.which("uv")) else uv)
    print(f"dusty add {what}: installs {plugin_name} next to dusty, with uv.")
    print(f"  dusty from:  {plan.dusty_source}  ({plan.dusty_from})")
    print(f"  plugin from: {plan.plugin_source}" + (f"  ({plugin_var})" if os.environ.get(plugin_var) else ""))
    if _already_installed(plugin_name):
        print(f"  {plugin_name} is already installed; this reinstalls it.")
    if not _is_uv_tool_env():
        print(f"  Note: this dusty runs from {sys.prefix}, which is not a `uv tool` install. The "
              "command installs a separate dusty as a uv tool.")
    print()
    if not getattr(args, "yes", False):
        print("Run this, or `dusty add " + what + " --yes` to have dusty run it:")
        print()
        print("  " + plan.shell())
        return 0
    if uv is None:
        print("dusty add: uv not found. Install it first: "
              "curl -LsSf https://astral.sh/uv/install.sh | sh", file=sys.stderr)
        return 1
    print("+ " + plan.shell(), flush=True)
    rc = subprocess.call([uv] + plan.argv[1:])
    if rc == 0:
        print(f"\nDone. Try: {check_cmd}")
    else:
        print(f"\ndusty add: uv exited with status {rc}.", file=sys.stderr)
    return rc
