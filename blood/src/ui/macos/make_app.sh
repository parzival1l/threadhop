#!/bin/sh
# Builds the ThreadHop desktop UI (`threadhop.ui.main`) as a release binary and wraps it into
# ThreadHop.app: Contents/MacOS/ThreadHop, Contents/Info.plist, Contents/PkgInfo and, with
# --icon, Contents/Resources/ThreadHop.icns. The bundle is ad-hoc signed unless --sign names
# an identity. macOS only (pkg/ui builds the Metal/AppKit host natively).
#
# Usage: src/ui/macos/make_app.sh [-o OUT_DIR] [--bin PATH] [--icon PNG] [--sign IDENTITY]
#                                 [--bundle-id ID] [--open]
#
#   -o OUT_DIR        where ThreadHop.app goes (default: <blood>/target)
#   --bin PATH        wrap this already-built binary instead of building one
#   --icon PNG        a square PNG (1024x1024 is best) to turn into the app icon
#   --sign IDENTITY   codesign identity (default "-": ad-hoc; "none" skips signing)
#   --bundle-id ID    CFBundleIdentifier (default dev.threadhop.ThreadHop)
#   --open            open the app when done
#
# Needs: Xcode Command Line Tools 16.3+ (clang, codesign, plutil, sips, iconutil) and the
# blood toolchain (`blood` on PATH or in ~/.blood/bin). Run from any directory.
set -eu

die() { printf 'make_app.sh: %s\n' "$*" >&2; exit 1; }
note() { printf '==> %s\n' "$*"; }

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
blood_dir=$(CDPATH= cd -- "$script_dir/../../.." && pwd)
[ -f "$blood_dir/workspace.blood" ] || die "cannot find the blood/ directory (looked in $blood_dir)"

out_dir="$blood_dir/target"
bin=""
icon=""
sign_id="-"
bundle_id="dev.threadhop.ThreadHop"
open_app=0
while [ $# -gt 0 ]; do
    case "$1" in
        -o) [ $# -ge 2 ] || die "-o needs a directory"; out_dir=$2; shift 2 ;;
        --bin) [ $# -ge 2 ] || die "--bin needs a path"; bin=$2; shift 2 ;;
        --icon) [ $# -ge 2 ] || die "--icon needs a PNG"; icon=$2; shift 2 ;;
        --sign) [ $# -ge 2 ] || die "--sign needs an identity"; sign_id=$2; shift 2 ;;
        --bundle-id) [ $# -ge 2 ] || die "--bundle-id needs an ID"; bundle_id=$2; shift 2 ;;
        --open) open_app=1; shift ;;
        -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
done

[ "$(uname -s)" = "Darwin" ] || die "run this on macOS: pkg/ui builds its AppKit/Metal host natively"

# The version in src/ui/package.blood (version: "X.Y.Z").
version=$(sed -n 's/^[[:space:]]*version:[[:space:]]*"\([^"]*\)".*/\1/p' "$blood_dir/src/ui/package.blood" | head -n 1)
[ -n "$version" ] || version="0.1.0"

if [ -z "$bin" ]; then
    blood_cmd=$(command -v blood 2>/dev/null || true)
    [ -n "$blood_cmd" ] || { [ -x "$HOME/.blood/bin/blood" ] && blood_cmd="$HOME/.blood/bin/blood"; }
    [ -n "$blood_cmd" ] || die "blood not found: install it (see blood/AGENTS.md) or pass --bin"
    mkdir -p "$blood_dir/target"
    bin="$blood_dir/target/threadhop-ui"
    note "building threadhop.ui.main (release) -> $bin"
    (cd "$blood_dir" && "$blood_cmd" build threadhop.ui.main --release -o "$bin")
fi
[ -x "$bin" ] || die "no executable at $bin"

# The lowest macOS the binary runs on, from its LC_BUILD_VERSION (falls back to 13.0).
min_os=""
if command -v vtool >/dev/null 2>&1; then
    min_os=$(vtool -show-build "$bin" 2>/dev/null | awk '$1 == "minos" { print $2; exit }')
fi
if [ -z "$min_os" ] && command -v otool >/dev/null 2>&1; then
    min_os=$(otool -l "$bin" 2>/dev/null | awk '$1 == "minos" { print $2; exit }')
fi
[ -n "$min_os" ] || min_os="13.0"

mkdir -p "$out_dir"
app="$out_dir/ThreadHop.app"
note "assembling $app (version $version, macOS $min_os+)"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "$bin" "$app/Contents/MacOS/ThreadHop"
chmod 755 "$app/Contents/MacOS/ThreadHop"
printf 'APPL????' > "$app/Contents/PkgInfo"

icon_entry=""
if [ -n "$icon" ]; then
    [ -f "$icon" ] || die "no icon at $icon"
    command -v sips >/dev/null 2>&1 && command -v iconutil >/dev/null 2>&1 || die "--icon needs sips and iconutil"
    iconset=$(mktemp -d "${TMPDIR:-/tmp}/threadhop-icon.XXXXXX")/ThreadHop.iconset
    mkdir -p "$iconset"
    for s in 16 32 128 256 512; do
        sips -z "$s" "$s" "$icon" --out "$iconset/icon_${s}x${s}.png" >/dev/null
        d=$((s * 2))
        sips -z "$d" "$d" "$icon" --out "$iconset/icon_${s}x${s}@2x.png" >/dev/null
    done
    iconutil -c icns "$iconset" -o "$app/Contents/Resources/ThreadHop.icns"
    rm -rf "$(dirname "$iconset")"
    icon_entry="    <key>CFBundleIconFile</key>
    <string>ThreadHop</string>"
fi

# CFBundleDisplayName/CFBundleName name the app menu ("ThreadHop", not the binary name);
# NSHighResolutionCapable gives the Metal layer Retina backing.
cat > "$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleDisplayName</key>
    <string>ThreadHop</string>
    <key>CFBundleName</key>
    <string>ThreadHop</string>
    <key>CFBundleExecutable</key>
    <string>ThreadHop</string>
    <key>CFBundleIdentifier</key>
    <string>$bundle_id</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleSignature</key>
    <string>????</string>
    <key>CFBundleShortVersionString</key>
    <string>$version</string>
    <key>CFBundleVersion</key>
    <string>$version</string>
$icon_entry
    <key>LSMinimumSystemVersion</key>
    <string>$min_os</string>
    <key>LSApplicationCategoryType</key>
    <string>public.app-category.developer-tools</string>
    <key>NSPrincipalClass</key>
    <string>NSApplication</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSSupportsAutomaticGraphicsSwitching</key>
    <true/>
    <key>NSRequiresAquaSystemAppearance</key>
    <false/>
    <key>NSHumanReadableCopyright</key>
    <string>ThreadHop. Read-only browser for coding-agent session history.</string>
</dict>
</plist>
EOF
if command -v plutil >/dev/null 2>&1; then
    plutil -lint "$app/Contents/Info.plist" >/dev/null || die "Info.plist does not parse"
fi

# Libraries outside the OS would not travel with the bundle.
if command -v otool >/dev/null 2>&1; then
    extra=$(otool -L "$app/Contents/MacOS/ThreadHop" | tail -n +2 | awk '{ print $1 }' | grep -v -e '^/System/' -e '^/usr/lib/' || true)
    [ -z "$extra" ] || printf 'warning: linked outside the OS, not bundled:\n%s\n' "$extra" >&2
fi

if [ "$sign_id" != "none" ]; then
    command -v codesign >/dev/null 2>&1 || die "codesign not found (install Xcode Command Line Tools) or pass --sign none"
    note "signing ($( [ "$sign_id" = "-" ] && echo ad-hoc || echo "$sign_id"))"
    codesign --force --sign "$sign_id" --timestamp=none "$app"
    codesign --verify --strict "$app"
fi

note "done: $app"
printf '    open "%s"\n' "$app"
[ "$open_app" -eq 0 ] || open "$app"
