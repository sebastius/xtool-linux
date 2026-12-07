#!/bin/bash
# Installs xTool Studio on Linux from the official Windows installer.
#
#   ./install.sh /path/to/xTool-Studio-X64-<version>.exe
#
# What it does:
#   * unpacks the Electron app from the Windows installer
#   * swaps the Windows Electron runtime for the matching official Linux Electron
#   * swaps the Windows native Node modules (serialport, usb) for their Linux builds,
#     and replaces the Windows-only system-rs module with a small JS implementation
#   * runs the Windows-only algorithm server (algo-server) under Wine
#   * installs into ~/.local/share/xtool-studio, with a launcher and menu entry
# No root needed. Works on Debian, Ubuntu, Linux Mint, Arch and derivatives.
set -euo pipefail

KIT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PREFIX="${XTOOL_PREFIX:-$HOME/.local/share/xtool-studio}"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/48x48/apps"

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

EXE="${1:-}"
if [ -z "$EXE" ]; then
  EXE="$(ls -1 "$KIT"/../xTool-Studio-*.exe "$PWD"/xTool-Studio-*.exe 2>/dev/null | sort -V | tail -n1 || true)"
fi
[ -n "$EXE" ] && [ -f "$EXE" ] || die "Usage: $0 /path/to/xTool-Studio-X64-<version>.exe"
EXE="$(readlink -f "$EXE")"

# ---------------------------------------------------------------- dependencies
missing=()
for c in python3 curl unzip tar sha256sum; do command -v "$c" >/dev/null || missing+=("$c"); done
if [ ${#missing[@]} -gt 0 ]; then
  die "Missing tools: ${missing[*]}
  Debian/Ubuntu/Mint: sudo apt install python3 curl unzip tar coreutils
  Arch:               sudo pacman -S --needed python curl unzip tar coreutils"
fi
SEVENZ="$(command -v 7z || command -v 7zz || command -v 7za || true)"
WINE="$(command -v wine || command -v wine64 || true)"
if [ -z "$WINE" ]; then
  warn "Wine not found. The app installs and starts, but designing/processing jobs needs"
  warn "the algorithm server, which runs under Wine. Install it with:"
  warn "  Debian/Ubuntu/Mint: sudo apt install wine"
  warn "  Arch:               sudo pacman -S wine   (enable [multilib] first)"
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/xtool-install.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# ---------------------------------------------------------------- unpack installer
say "Locating the app archive inside $(basename "$EXE")"
OFFSET="$(python3 -I - "$EXE" <<'EOF'
import mmap, struct, sys
f = open(sys.argv[1], 'rb'); m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
sig = b'7z\xbc\xaf\x27\x1c'; i = m.find(sig)
while i != -1:
    nho, nhs = struct.unpack('<QQ', m[i+12:i+28])
    if i + 32 + nho + nhs <= len(m) and nhs > 0:
        print(i); break
    i = m.find(sig, i + 1)
EOF
)"
[ -n "$OFFSET" ] || die "No embedded 7z archive found; is this the xTool Studio Windows installer?"

mkdir -p "$WORK/win"
if [ -n "$SEVENZ" ]; then
  say "Extracting with $(basename "$SEVENZ") (this takes a minute)"
  tail -c +"$((OFFSET + 1))" "$EXE" > "$WORK/app.7z"
  "$SEVENZ" x -y -bso0 -bsp0 -o"$WORK/win" "$WORK/app.7z"
  rm -f "$WORK/app.7z"
else
  say "Extracting with the built-in extractor (7z not installed; this takes a minute or two)"
  python3 -I "$KIT/files/un7z.py" "$EXE" "$OFFSET" "$WORK/win" 2>/dev/null
fi
WIN="$WORK/win"
[ -f "$WIN/resources/app.asar" ] || die "Extraction failed: resources/app.asar missing"

ELECTRON_VER="$(grep -a -o -m1 -E 'Electron/[0-9]+\.[0-9]+\.[0-9]+' "$WIN/xTool Studio.exe" | head -n1 | cut -d/ -f2)"
[ -n "$ELECTRON_VER" ] || die "Could not determine the Electron version"
APP_VER="$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$WIN/resources/tools/algo-server/manifest.json" 2>/dev/null || echo unknown)"
say "xTool Studio $APP_VER, Electron $ELECTRON_VER"

# ---------------------------------------------------------------- Linux Electron
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/xtool-studio-linux"
mkdir -p "$CACHE"
EZIP="electron-v$ELECTRON_VER-linux-x64.zip"
EURL="https://github.com/electron/electron/releases/download/v$ELECTRON_VER"
if [ ! -f "$CACHE/$EZIP" ]; then
  say "Downloading Linux Electron $ELECTRON_VER"
  curl -fL --progress-bar -o "$CACHE/$EZIP.part" "$EURL/$EZIP"
  mv "$CACHE/$EZIP.part" "$CACHE/$EZIP"
fi
curl -fsSL -o "$WORK/SHASUMS256.txt" "$EURL/SHASUMS256.txt"
want="$(grep " \*$EZIP\$" "$WORK/SHASUMS256.txt" | cut -d' ' -f1)"
have="$(sha256sum "$CACHE/$EZIP" | cut -d' ' -f1)"
if [ -z "$want" ] || [ "$want" != "$have" ]; then
  rm -f "$CACHE/$EZIP"
  die "Checksum mismatch for $EZIP (download removed; run again)"
fi

NEW="$WORK/linux"
mkdir -p "$NEW"
unzip -q "$CACHE/$EZIP" -d "$NEW"
mv "$NEW/electron" "$NEW/xtool-studio"
rm -f "$NEW/resources/default_app.asar"

# ---------------------------------------------------------------- app resources
say "Building the Linux app"
for f in "$WIN/resources/"*; do
  case "$(basename "$f")" in app.asar|app.asar.unpacked) continue ;; esac
  cp -r "$f" "$NEW/resources/"
done
APP="$NEW/resources/app"
python3 -I "$KIT/files/extract_asar.py" "$WIN/resources/app.asar" "$APP"
[ -d "$WIN/resources/app.asar.unpacked" ] && cp -r "$WIN/resources/app.asar.unpacked/." "$APP/"
python3 -I "$KIT/files/patch_app.py" "$APP"

# native modules: fetch the Linux prebuilds of exactly the bundled versions
npm_fetch() {  # name version -> extracted package dir
  local name="$1" ver="$2" base tgz meta sha
  base="${name##*/}"
  tgz="$CACHE/$base-$ver.tgz"
  if [ ! -f "$tgz" ]; then
    curl -fsSL -o "$tgz.part" "https://registry.npmjs.org/$name/-/$base-$ver.tgz"
    mv "$tgz.part" "$tgz"
  fi
  meta="$(curl -fsSL "https://registry.npmjs.org/$name/$ver")"
  sha="$(printf '%s' "$meta" | python3 -I -c 'import json,sys;print(json.load(sys.stdin)["dist"]["shasum"])')"
  if [ "$(sha1sum "$tgz" | cut -d' ' -f1)" != "$sha" ]; then
    rm -f "$tgz"; die "Checksum mismatch for $name@$ver"
  fi
  mkdir -p "$WORK/npm/$base"
  tar xzf "$tgz" -C "$WORK/npm/$base"
  echo "$WORK/npm/$base/package"
}
pkgver() { python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$1/package.json"; }

NM="$APP/node_modules"
for mod in usb @serialport/bindings-cpp; do
  [ -d "$NM/$mod" ] || continue
  ver="$(pkgver "$NM/$mod")"
  say "Fetching Linux build of $mod@$ver"
  src="$(npm_fetch "$mod" "$ver")"
  rm -rf "$NM/$mod/prebuilds"
  mkdir -p "$NM/$mod/prebuilds"
  cp -r "$src/prebuilds/linux-x64" "$NM/$mod/prebuilds/"
done
rm -rf "$NM/@atomm-studio/"system-rs-win32-*
cp "$KIT/files/system-rs-linux.js" "$NM/@atomm-studio/system-rs/index.js"

# algo-server under Wine
ALGO="$NEW/resources/tools/algo-server"
cp "$KIT/files/algo-server-linux-x64" "$KIT/files/sockbridge.py" "$ALGO/"
chmod 755 "$ALGO/algo-server-linux-x64"

# ---------------------------------------------------------------- install
say "Installing to $PREFIX"
mkdir -p "$PREFIX"
rm -rf "$PREFIX/app.old"
[ -d "$PREFIX/app" ] && mv "$PREFIX/app" "$PREFIX/app.old"
mv "$NEW" "$PREFIX/app"
rm -rf "$PREFIX/app.old"
echo "$APP_VER" > "$PREFIX/VERSION"

mkdir -p "$BIN_DIR" "$APPS_DIR" "$ICON_DIR"
cat > "$BIN_DIR/xtool-studio" <<EOF
#!/bin/bash
# xTool Studio (Linux build from the Windows installer)
export XTOOL_WINEPREFIX="\${XTOOL_WINEPREFIX:-$PREFIX/wineprefix}"
exec "$PREFIX/app/xtool-studio" --no-sandbox "\$@"
EOF
chmod 755 "$BIN_DIR/xtool-studio"

python3 -I "$KIT/files/ico2png.py" "$PREFIX/app/resources/app/.vite/renderer/xtool.ico" "$ICON_DIR/xtool-studio.png" \
  2>/dev/null || warn "Could not convert the icon"

cat > "$APPS_DIR/xtool-studio.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=xTool Studio
Comment=Design and control software for xTool laser and cutting machines
Exec=$BIN_DIR/xtool-studio %U
Icon=xtool-studio
Terminal=false
Categories=Graphics;Engineering;
MimeType=x-scheme-handler/xtool;x-scheme-handler/atomm;
StartupWMClass=xTool Studio
EOF
command -v update-desktop-database >/dev/null && update-desktop-database "$APPS_DIR" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q "${ICON_DIR%/48x48/apps}" 2>/dev/null || true

# Wine prefix for the algorithm server (created once, quietly)
if [ -n "$WINE" ] && [ ! -d "$PREFIX/wineprefix" ]; then
  say "Preparing the Wine prefix for the algorithm server"
  WINEPREFIX="$PREFIX/wineprefix" WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=" \
    "$WINE" wineboot -i >/dev/null 2>&1 || warn "wineboot failed; it will be retried on first use"
fi
# A crashing algorithm worker must fail quietly (the server reports HTTP 500), not pop up winedbg
if [ -n "$WINE" ] && [ -d "$PREFIX/wineprefix" ]; then
  WINEPREFIX="$PREFIX/wineprefix" WINEDEBUG=-all \
    "$WINE" reg add 'HKCU\Software\Wine\WineDbg' /v ShowCrashDialog /t REG_DWORD /d 0 /f >/dev/null 2>&1 || true
fi

# serial port access hint
if ! id -nG | grep -qwE 'dialout|uucp'; then
  grp=dialout; getent group uucp >/dev/null && ! getent group dialout >/dev/null && grp=uucp
  warn "For USB/serial connections to a machine, add yourself to the '$grp' group:"
  warn "  sudo usermod -aG $grp \$USER   (then log out and back in)"
fi

case ":$PATH:" in *":$BIN_DIR:"*) ;; *) warn "$BIN_DIR is not on your PATH; start via the app menu or $BIN_DIR/xtool-studio" ;; esac
say "Done. Start 'xTool Studio' from the app menu, or run: xtool-studio"
