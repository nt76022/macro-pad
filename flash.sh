#!/usr/bin/env bash
# Flash MicroPython firmware onto a Pico in BOOTSEL mode.
#
#   1. Hold BOOTSEL, plug the Pico in, release -> a USB drive appears.
#   2. Run:  ~/pico/flash.sh pico        (or: picow, pico2, pico2w)
#      or:   ~/pico/flash.sh /path/to/some.uf2
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FW="$DIR/firmware"

usage() {
  cat <<EOF
Usage: $(basename "$0") <board|file.uf2>

Boards:
  pico    Raspberry Pi Pico (RP2040)
  picow   Raspberry Pi Pico W (RP2040 + WiFi)
  pico2   Raspberry Pi Pico 2 (RP2350)
  pico2w  Raspberry Pi Pico 2 W (RP2350 + WiFi)

Put the board in BOOTSEL mode first: hold the BOOTSEL button while plugging
in USB, then release. A drive named RPI-RP2 or RP2350 will appear.
EOF
}

[ $# -eq 1 ] || { usage; exit 1; }

case "$1" in
  pico)   uf2=$(ls "$FW"/RPI_PICO-*.uf2 2>/dev/null | tail -1) ;;
  picow)  uf2=$(ls "$FW"/RPI_PICO_W-*.uf2 2>/dev/null | tail -1) ;;
  pico2)  uf2=$(ls "$FW"/RPI_PICO2-*.uf2 2>/dev/null | tail -1) ;;
  pico2w) uf2=$(ls "$FW"/RPI_PICO2_W-*.uf2 2>/dev/null | tail -1) ;;
  -h|--help) usage; exit 0 ;;
  *) uf2="$1" ;;
esac

[ -n "${uf2:-}" ] && [ -f "$uf2" ] || { echo "Firmware not found: ${1}" >&2; usage; exit 1; }

mount_point=""
for d in "/run/media/$USER/RPI-RP2" "/run/media/$USER/RP2350" \
         "/media/$USER/RPI-RP2" "/media/$USER/RP2350" \
         /mnt/RPI-RP2 /mnt/RP2350; do
  if [ -d "$d" ]; then mount_point="$d"; break; fi
done

if [ -z "$mount_point" ]; then
  echo "No Pico in BOOTSEL mode found." >&2
  echo "Hold BOOTSEL while plugging in USB, then run this again." >&2
  echo "Currently mounted removable drives:" >&2
  ls -1 /run/media/"$USER" 2>/dev/null || true
  exit 1
fi

echo "Flashing $(basename "$uf2") -> $mount_point"
cp "$uf2" "$mount_point"/
sync
echo "Done. The Pico reboots on its own into MicroPython."
echo "Open Thonny, or run: mpremote repl"
