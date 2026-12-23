#!/usr/bin/env bash
# Install the Herdr Pico Pad device plugin into OpenDeck (Flatpak or native).
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/com.herdr.pico.sdPlugin"

if [ -d "$HOME/.var/app/me.amankhanna.opendeck" ]; then
  DEST="$HOME/.var/app/me.amankhanna.opendeck/config/opendeck/plugins"
else
  DEST="${XDG_CONFIG_HOME:-$HOME/.config}/opendeck/plugins"
fi

mkdir -p "$DEST"
rm -rf "$DEST/com.herdr.pico.sdPlugin"
cp -r "$SRC" "$DEST/"
chmod +x "$DEST/com.herdr.pico.sdPlugin/bin/pico-pad-plugin"
echo "Installed OpenDeck plugin to $DEST/com.herdr.pico.sdPlugin"
echo "Restart OpenDeck to load it: flatpak kill me.amankhanna.opendeck && flatpak run me.amankhanna.opendeck"
