#!/bin/sh
# Install the dusty command:
#   curl -LsSf https://raw.githubusercontent.com/owlmoshpit/dusty/main/install.sh | sh
# It installs uv (https://docs.astral.sh/uv/) with its official installer if uv is
# missing, then runs `uv tool install`. No sudo; nothing outside your home directory.
#   DUSTY_REF=v0.1.0   install that tag or branch instead of main
#   DUSTY_SOURCE=...   install from a local checkout or another URL (for testing)
# Everything runs inside main(), so a download cut short runs nothing.
set -eu

say() { printf 'dusty: %s\n' "$*"; }
die() { printf 'dusty: error: %s\n' "$*" >&2; exit 1; }
find_uv() {
    command -v uv 2>/dev/null && return 0
    for d in "${XDG_BIN_HOME:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
        if [ -n "$d" ] && [ -x "$d/uv" ]; then echo "$d/uv"; return 0; fi
    done
    return 1
}

main() {
    os=$(uname -s); arch=$(uname -m)
    case "$os" in Linux | Darwin) ;; *) die "$os is not supported: use Linux or macOS (WSL on Windows)" ;; esac
    case "$arch" in
        x86_64 | amd64 | aarch64 | arm64) ;;
        *) say "warning: $arch is untested; a 64-bit system works best (Raspberry Pi OS 64-bit)" ;;
    esac

    if ! uv=$(find_uv); then
        say "installing uv (astral.sh/uv)"
        if command -v curl >/dev/null 2>&1; then curl -LsSf https://astral.sh/uv/install.sh | sh
        elif command -v wget >/dev/null 2>&1; then wget -qO- https://astral.sh/uv/install.sh | sh
        else die "curl or wget is needed to install uv"; fi
        uv=$(find_uv) || die "uv was installed but can't be found; open a new terminal and run this again"
    fi

    src=${DUSTY_SOURCE:-git+https://github.com/owlmoshpit/dusty@${DUSTY_REF:-main}}
    if [ -d "$src" ]; then src="file://$(cd "$src" && pwd)"; fi
    say "installing dusty from $src ($os $arch)"
    "$uv" tool install --force --reinstall-package dusty "dusty @ $src"

    bin=$("$uv" tool dir --bin)
    dusty="dusty"
    case ":$PATH:" in
        *":$bin:"*) ;;
        *) dusty="$bin/dusty"
           say "$bin is not on your PATH yet. Open a new terminal, or run: export PATH=\"$bin:\$PATH\""
           say "(\`$uv tool update-shell\` adds it to your shell's startup file for you.)" ;;
    esac
    "$bin/dusty" --version
    cat <<EOF

Next steps:
  $dusty sim demo     two simulated meshes talking (no hardware needed)
  $dusty doctor       check this computer for working with radios
  $dusty setup        flash and configure your radios, set up the base station
  $dusty guide        the user guide in the terminal
EOF
}

main "$@"
