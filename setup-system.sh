#!/usr/bin/env bash
# One-time system setup for Raspberry Pi Pico (MicroPython) on Fedora.
# Run me with:  sudo ~/pico/setup-system.sh
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="${SUDO_USER:-casey}"

if [ "$EUID" -ne 0 ]; then
  echo "Please run with sudo: sudo $0" >&2
  exit 1
fi

echo "==> Installing Thonny, tkinter and a serial terminal"
dnf install -y thonny python3-tkinter picocom

echo "==> Installing udev rules for Pico (vendor 2e8a)"
install -m 0644 "$DIR/99-raspberry-pi-pico.rules" /etc/udev/rules.d/99-raspberry-pi-pico.rules

echo "==> Fixing /run/media/$TARGET_USER ownership (blocks BOOTSEL drive access)"
# udisks sometimes creates this dir as root:root 0750, so the user cannot
# traverse into an otherwise correctly-mounted Pico drive.
install -d -m 0700 -o "$TARGET_USER" -g "$TARGET_USER" "/run/media/$TARGET_USER"
cat > /etc/tmpfiles.d/run-media-"$TARGET_USER".conf <<EOF
# Keep the removable-media mountpoint owned by $TARGET_USER across reboots.
d /run/media/$TARGET_USER 0700 $TARGET_USER $TARGET_USER -
EOF
chown "$TARGET_USER:$TARGET_USER" "/run/media/$TARGET_USER"

echo "==> Making sure $TARGET_USER is in dialout"
usermod -aG dialout "$TARGET_USER"

echo "==> Reloading udev"
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb --subsystem-match=tty

echo
echo "Done. Log out and back in (or reboot) so the dialout group and udev rules apply."
