#!/usr/bin/env bash
# Install the OpenDeck plugins (Pico Pad device + Herdr Controls actions).
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -d "$HOME/.var/app/me.amankhanna.opendeck" ]; then
  DEST="$HOME/.var/app/me.amankhanna.opendeck/config/opendeck/plugins"
else
  DEST="${XDG_CONFIG_HOME:-$HOME/.config}/opendeck/plugins"
fi

mkdir -p "$DEST"
for SRC in "$BASE"/*.sdPlugin; do
  [ -d "$SRC" ] || continue
  NAME="$(basename "$SRC")"
  rm -rf "$DEST/$NAME"
  cp -r "$SRC" "$DEST/$NAME"
  rm -rf "$DEST/$NAME/bin/__pycache__"
  if [ -d "$DEST/$NAME/bin" ]; then
    chmod +x "$DEST/$NAME/bin/"* 2>/dev/null || true
  fi
  echo "Installed OpenDeck plugin to $DEST/$NAME"
done

echo "Restart OpenDeck to load plugins: flatpak kill me.amankhanna.opendeck && flatpak run me.amankhanna.opendeck"
