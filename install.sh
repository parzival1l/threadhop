#!/bin/sh
# ThreadHop installer: builds the ThreadHop MCP server from source and installs it as
# ~/.local/bin/threadhop-mcp. It never edits an agent's config; it prints what to add.
#
#   curl -fsSL https://raw.githubusercontent.com/parzival1l/threadhop/main/install.sh | sh
#   curl -fsSL .../install.sh | sh -s -- --with-app     # also build ThreadHop.app (macOS)
#   curl -fsSL .../install.sh | sh -s -- --uninstall
#
# Steps: check the C compiler Blood links with, clone or update the repo into
# ~/.local/share/threadhop, install the Blood toolchain version pinned in its
# workspace.blood (into ~/.blood), build the release server and copy it to ~/.local/bin.
#
# Options:
#   --with-app    also build the desktop app and copy ThreadHop.app to ~/Applications (macOS)
#   --uninstall   remove threadhop-mcp, the checkout and the app (not Blood, not the cache)
#   -h, --help    show this help
#
# Environment:
#   THREADHOP_REF      git branch or tag to install       (default: main)
#   THREADHOP_REPO     git URL to clone                   (default: the GitHub repo; a
#                      file:// URL installs from a local checkout)
#   THREADHOP_DIR      where the checkout lives           (default: ~/.local/share/threadhop)
#   THREADHOP_BIN_DIR  where threadhop-mcp goes           (default: ~/.local/bin)
#   BLOOD_CC           the clang Blood should link with   (default: clang on PATH)
set -eu

REPO=${THREADHOP_REPO:-https://github.com/parzival1l/threadhop.git}
REF=${THREADHOP_REF:-main}
DIR=${THREADHOP_DIR:-$HOME/.local/share/threadhop}
BIN_DIR=${THREADHOP_BIN_DIR:-$HOME/.local/bin}
APP_DIR=$HOME/Applications
BIN=$BIN_DIR/threadhop-mcp

say() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
usage: install.sh [--with-app] [--uninstall]
  --with-app    also build the desktop app and copy ThreadHop.app to ~/Applications (macOS)
  --uninstall   remove threadhop-mcp, the checkout and the app (not Blood, not the cache)
environment: THREADHOP_REF (default main), THREADHOP_REPO (git URL; file:// works),
             THREADHOP_DIR (~/.local/share/threadhop), THREADHOP_BIN_DIR (~/.local/bin), BLOOD_CC
EOF
}

with_app=0
uninstall=0
while [ $# -gt 0 ]; do
    case "$1" in
        --with-app) with_app=1 ;;
        --uninstall) uninstall=1 ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
    shift
done

# --- Uninstall -----------------------------------------------------------------------------

if [ "$uninstall" = 1 ]; then
    if [ -e "$BIN" ]; then rm -f "$BIN"; say "removed $BIN"; fi
    if [ -d "$APP_DIR/ThreadHop.app" ]; then rm -rf "$APP_DIR/ThreadHop.app"; say "removed $APP_DIR/ThreadHop.app"; fi
    if [ -d "$DIR" ]; then
        [ -f "$DIR/workspace.blood" ] || [ -d "$DIR/.git" ] || die "$DIR does not look like a ThreadHop checkout; not removing it"
        rm -rf "$DIR"
        say "removed $DIR"
    fi
    cat <<EOF

ThreadHop is uninstalled. Left in place:
  - the Blood toolchain in ~/.blood (remove it with: rm -rf ~/.blood)
  - the search index in ${XDG_CACHE_HOME:-~/.cache}/threadhop (safe to delete; it is rebuilt on demand)
  - client configs: remove the "threadhop" entry yourself, e.g. claude mcp remove --scope user threadhop
EOF
    exit 0
fi

# --- Platform and C compiler ---------------------------------------------------------------

command -v git >/dev/null 2>&1 || die "git is required"
command -v curl >/dev/null 2>&1 || die "curl is required"

os=$(uname -s)
arch=$(uname -m)
case "$os $arch" in
    "Darwin arm64"|"Linux x86_64"|"Linux aarch64") ;;
    *) die "no Blood toolchain for $os $arch (supported: macOS arm64, Linux x86_64, Linux arm64)" ;;
esac
if [ "$with_app" = 1 ] && [ "$os" != Darwin ]; then
    die "--with-app builds a macOS app bundle; on Linux build the UI by hand (see AGENTS.md)"
fi

# Major version of the clang at $1, or empty.
clang_major() {
    "$1" --version 2>/dev/null | sed -n 's/.*clang version \([0-9][0-9]*\).*/\1/p' | head -n 1
}

if [ "$os" = Darwin ]; then
    # Blood links with Apple clang from the Xcode Command Line Tools; the pinned toolchain
    # needs Apple clang 17+, which ships with Xcode / Command Line Tools 16.3.
    xcode-select -p >/dev/null 2>&1 || die "Xcode Command Line Tools are missing.
  Install them with: xcode-select --install   (16.3 or newer), then re-run this installer."
    cc=${BLOOD_CC:-clang}
    major=$(clang_major "$cc")
    if [ -z "$major" ] || [ "$major" -lt 17 ]; then
        die "Blood needs Apple clang 17+ (Xcode Command Line Tools 16.3+); found: $("$cc" --version 2>/dev/null | head -n 1)
  Update via System Settings > Software Update, or: softwareupdate --list
  (or set BLOOD_CC to an upstream clang 18+)."
    fi
else
    # Blood on Linux links with clang 16+ (the server needs nothing else; the desktop UI needs
    # clang 19+ and GPU libraries, which this installer does not build).
    cc=""
    for c in ${BLOOD_CC:-} clang clang-22 clang-21 clang-20 clang-19 clang-18 clang-17 clang-16; do
        p=$(command -v "$c" 2>/dev/null) || continue
        m=$(clang_major "$p")
        if [ -n "$m" ] && [ "$m" -ge 16 ]; then cc=$p; major=$m; break; fi
    done
    [ -n "$cc" ] || die "Blood needs clang 16 or newer to link the server, and none was found.
  Debian/Ubuntu: sudo apt-get install clang     (or clang-19 if the default is older)
  Fedora:        sudo dnf install clang
  Arch:          sudo pacman -S clang
  Then re-run, or set BLOOD_CC=/path/to/clang."
    BLOOD_CC=$cc
    export BLOOD_CC
fi
say "C compiler: $cc (clang $major)"

# --- Checkout ------------------------------------------------------------------------------

if [ -d "$DIR/.git" ]; then
    say "updating $DIR to $REF"
    git -C "$DIR" remote set-url origin "$REPO"
else
    if [ -e "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
        die "$DIR exists and is not a git checkout; move it away or set THREADHOP_DIR"
    fi
    say "cloning $REPO ($REF) into $DIR"
    mkdir -p "$DIR"
    git -C "$DIR" init -q
    git -C "$DIR" remote add origin "$REPO"
fi
git -C "$DIR" fetch -q --depth 1 origin "$REF" || die "cannot fetch $REF from $REPO"
git -C "$DIR" checkout -q --force --detach FETCH_HEAD
git -C "$DIR" clean -q -fdx -e target/ -e .blood/
say "checked out $(git -C "$DIR" rev-parse --short HEAD)"
[ -f "$DIR/workspace.blood" ] || die "$REF has no workspace.blood: it is not the Blood version of ThreadHop"

# The v1 Python installer symlinked ~/.local/bin/threadhop into this checkout; that script is gone.
if [ -L "$BIN_DIR/threadhop" ]; then
    case "$(readlink "$BIN_DIR/threadhop")" in
        "$DIR"/*) rm -f "$BIN_DIR/threadhop"; say "removed the v1 launcher symlink $BIN_DIR/threadhop" ;;
    esac
fi

# --- Blood toolchain -----------------------------------------------------------------------

version=$(sed -n 's/^[[:space:]]*toolchain:[[:space:]]*"\([0-9.]*\)".*/\1/p' "$DIR/workspace.blood" | head -n 1)
[ -n "$version" ] || die "cannot read the toolchain version from $DIR/workspace.blood"

if [ -x "$HOME/.blood/toolchains/v$version/blood" ]; then
    say "Blood $version is already installed"
else
    say "installing Blood $version into ~/.blood"
    # Keep an existing default toolchain; the `blood` shim runs the version workspace.blood pins.
    set -- --version "$version"
    [ -e "$HOME/.blood/bin/blood" ] && set -- "$@" --no-default
    curl -fsSL "https://raw.githubusercontent.com/anomalyco/blood/v$version/tools/install/install.sh" \
        | sh -s -- "$@" \
        || die "installing Blood $version failed"
fi
blood=$HOME/.blood/bin/blood
[ -x "$blood" ] || blood=$HOME/.blood/toolchains/v$version/blood
[ -x "$blood" ] || die "Blood was installed but $blood is missing"

# --- Build and install ---------------------------------------------------------------------

say "building the MCP server (release; the first build takes a few minutes)"
(cd "$DIR" && "$blood" build threadhop.server.main --release -o target/threadhop) \
    || die "the build failed; see the output above"

mkdir -p "$BIN_DIR"
cp "$DIR/target/threadhop" "$BIN.tmp.$$"
chmod 755 "$BIN.tmp.$$"
mv -f "$BIN.tmp.$$" "$BIN"
say "installed $BIN"

if [ "$with_app" = 1 ]; then
    say "building ThreadHop.app"
    PATH="$(dirname "$blood"):$PATH" sh "$DIR/src/ui/macos/make_app.sh" -o "$DIR/target" \
        || die "building the app failed; see the output above"
    mkdir -p "$APP_DIR"
    rm -rf "$APP_DIR/ThreadHop.app"
    cp -R "$DIR/target/ThreadHop.app" "$APP_DIR/ThreadHop.app"
    say "installed $APP_DIR/ThreadHop.app"
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) warn "$BIN_DIR is not on your PATH. The client configs below use the full path, so they
  work anyway; to run threadhop-mcp by name, add to your shell profile:
    export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac

# --- Client setup --------------------------------------------------------------------------

cat <<EOF

ThreadHop is installed. Add it to each agent that should see your other sessions
(this installer does not edit any config):

Claude Code
  claude mcp add --scope user threadhop -- $BIN

Codex (~/.codex/config.toml; or: codex mcp add threadhop -- $BIN)
  [mcp_servers.threadhop]
  command = "$BIN"

OpenCode (~/.config/opencode/opencode.jsonc; or: opencode mcp add threadhop --global -- $BIN)
  {
    "mcp": {
      "servers": {
        "threadhop": { "type": "local", "command": ["$BIN"] }
      }
    }
  }
  OpenCode 1.x puts the entry directly under "mcp" instead of "mcp.servers".

Cursor / Grok Build (~/.cursor/mcp.json), Antigravity (~/.gemini/config/mcp_config.json;
or: agy mcp add threadhop $BIN), and any other stdio MCP client:
  {
    "mcpServers": {
      "threadhop": { "command": "$BIN" }
    }
  }

Grok Build CLI: grok mcp add threadhop -- $BIN

To update, run the installer again. To uninstall:
  curl -fsSL https://raw.githubusercontent.com/parzival1l/threadhop/main/install.sh | sh -s -- --uninstall
EOF
