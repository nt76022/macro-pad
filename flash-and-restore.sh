#!/usr/bin/env bash
# Wait for a Pico W in BOOTSEL mode, flash Pimoroni MicroPython 1.29.0,
# then restore everything from ~/pico/backup and install the RGB keypad demo.
set -uo pipefail

HOME_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Prefer Pimoroni's build: same MicroPython version, plus picokeypad & friends.
UF2="$(ls "$HOME_DIR"/firmware/picow-*pimoroni-micropython.uf2 2>/dev/null | tail -1)"
[ -n "$UF2" ] || UF2="$(ls "$HOME_DIR"/firmware/RPI_PICO_W-*.uf2 2>/dev/null | tail -1)"
BACKUP="$HOME_DIR/backup"
ME="${SUDO_USER:-$USER}"

log() { echo "[$(date +%T)] $*"; }

# The pad daemon holds the serial port; let it go before flashing.
systemctl --user stop herdr-pad 2>/dev/null || true

[ -f "$UF2" ] || { log "ERROR: no Pico W firmware in $HOME_DIR/firmware"; exit 1; }
[ -d "$BACKUP" ] || { log "ERROR: no backup in $BACKUP"; exit 1; }

log "Waiting up to 5 min for Pico W in BOOTSEL mode (drive RPI-RP2 or RP2350)..."
mnt=""
for _ in $(seq 1 300); do
  for d in "/run/media/$ME/RPI-RP2" "/run/media/$ME/RP2350" \
           "/media/$ME/RPI-RP2" "/media/$ME/RP2350" /mnt/RPI-RP2 /mnt/RP2350; do
    if [ -d "$d" ]; then mnt="$d"; break 2; fi
  done
  sleep 1
done
if [ -z "$mnt" ]; then
  log "TIMEOUT: never saw the BOOTSEL drive. Nothing was flashed."
  exit 2
fi

log "Found BOOTSEL drive at $mnt -> flashing $(basename "$UF2")"
# The mountpoint's parent can be root-owned (750), which blocks a normal user
# from traversing into the mount. Keep retrying until setup-system.sh fixes it.
cp_ok=""
first_err=1
for _ in $(seq 1 150); do
  if err="$(cp "$UF2" "$mnt"/ 2>&1)"; then cp_ok=1; break; fi
  if [ "$first_err" = 1 ]; then
    log "copy refused: $err"
    log "waiting for $mnt to become writable (run: sudo ~/pico/setup-system.sh)"
    first_err=0
  fi
  sleep 2
done
[ -n "$cp_ok" ] || { log "ERROR: could not write to $mnt after 5 min. Nothing flashed."; exit 3; }
sync
log "UF2 copied. Waiting for the board to reboot into MicroPython 1.29.0..."

# Wait until the CDC serial port shows the NEW firmware version.
acm=""
ok=""
for _ in $(seq 1 60); do
  acm="$(ls /dev/ttyACM* 2>/dev/null | head -1)"
  if [ -n "$acm" ]; then
    if timeout 20 mpremote connect "$acm" exec "
import sys
v = sys.implementation.version
assert (v[0], v[1], v[2]) >= (1, 29, 0), 'old firmware: %r' % (v,)
print('firmware', v)
" 2>/dev/null | grep -q 'firmware'; then
      ok=1; break
    fi
  fi
  sleep 1
done
if [ -z "$ok" ]; then
  log "ERROR: board did not come up with the new firmware (port: ${acm:-none})."
  log "Backup is safe at $BACKUP; flash/restore manually if needed."
  exit 4
fi
log "Board is up on $acm running the new firmware. Restoring files..."

cd "$BACKUP" || exit 5

# Recreate directories, shallowest first.
find . -mindepth 1 -type d | sed 's|^\./||' | awk -F/ '{print NF, $0}' | sort -n | cut -d' ' -f2- |
while IFS= read -r d; do
  timeout 20 mpremote connect "$acm" fs mkdir ":$d" >/dev/null 2>&1 || true
done

# Copy every file back to the same relative path.
fail=0
while IFS= read -r f; do
  rel="${f#./}"
  if timeout 30 mpremote connect "$acm" cp "$f" ":$rel" >/dev/null 2>&1; then
    log "  restored $rel"
  else
    log "  FAILED   $rel"; fail=1
  fi
done < <(find . -type f | sort)
[ "$fail" -eq 0 ] || { log "ERROR: some files failed to restore. Backup is at $BACKUP"; exit 6; }

# RGB keypad firmware becomes the boot program (pad/main.py = host-driven
# Herdr macro pad; examples/rgb_pad.py = standalone rainbow demo).
PAD_SRC="$HOME_DIR/pad/main.py"
[ -f "$PAD_SRC" ] || PAD_SRC="$HOME_DIR/examples/rgb_pad.py"
if [ -f "$PAD_SRC" ]; then
  if timeout 30 mpremote connect "$acm" cp "$PAD_SRC" :main.py >/dev/null 2>&1; then
    log "  installed $(basename "$(dirname "$PAD_SRC")")/$(basename "$PAD_SRC") as :main.py"
  else
    log "  FAILED   installing main.py"; fail=1
  fi
fi

log "Checking that picokeypad is available:"
if timeout 30 mpremote connect "$acm" exec "import picokeypad; k = picokeypad.PicoKeypad(); assert k.get_num_pads() == 16; print('picokeypad ok')" 2>&1 | grep -q 'picokeypad ok'; then
  log "  picokeypad ok"
else
  log "  WARNING: picokeypad missing - did a stock MicroPython UF2 get flashed?"
fi

log "Verifying board contents:"
timeout 30 mpremote connect "$acm" exec "
import os, sys
print('firmware', sys.implementation.version)
def walk(path):
    for e in os.ilistdir(path):
        name, typ = e[0], e[1]
        p = path.rstrip('/') + '/' + name
        if typ == 0x4000:
            print('    dir  ' + p); walk(p)
        else:
            print('%7d  %s' % (os.stat(p)[6], p))
walk('/')
" 2>&1 | grep -v '^$' || true

log "DONE: Pimoroni MicroPython 1.29.0 flashed, $(find . -type f | wc -l) files restored, main.py = RGB keypad demo."
