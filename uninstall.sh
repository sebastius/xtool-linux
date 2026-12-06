#!/bin/bash
# Removes xTool Studio installed by install.sh. Your settings and projects in
# ~/.config/xTool Studio are kept unless you pass --purge.
set -eu
PREFIX="${XTOOL_PREFIX:-$HOME/.local/share/xtool-studio}"
rm -rf "$PREFIX"
rm -f "$HOME/.local/bin/xtool-studio" \
      "${XDG_DATA_HOME:-$HOME/.local/share}/applications/xtool-studio.desktop" \
      "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/48x48/apps/xtool-studio.png"
if [ "${1:-}" = "--purge" ]; then
  rm -rf "$HOME/.config/xTool Studio" "${XDG_CACHE_HOME:-$HOME/.cache}/xtool-studio-linux"
fi
echo "xTool Studio removed."
