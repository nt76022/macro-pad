# Pico W + Pimoroni RGB Keypad Base - Herdr macro pad firmware
#
# Talks to host/herdr_pad.py over the USB serial port with a small line
# protocol.  If the host stops talking for HOST_TIMEOUT_MS the pad falls back
# to the standalone rainbow demo, so it still works without the daemon.
#
# Host -> Pico:
#   L <vis> <r> <g> <b>   set LED for visual key 0-15 (r,g,b 0-255)
#   S <1|2>               active layer (key 16 rainbow runs forwards on 1,
#                         backwards on 2)
#   A <0|1> [key]         rainbow animation on <key> (default 15) when 1;
#                         0 = host controls that LED
#   B <brightness>        global brightness 0.0-1.0
#   H                     heartbeat (keeps host mode alive)
#   R                     leave host mode (back to rainbow)
# Pico -> Host:
#   READY                 once at boot / after reset
#   K <vis> <1|0>         visual key pressed (1) / released (0)

import sys
import time
import select
import picokeypad

ROTATION = 270        # 0 = plug at top; 270 = Pico on the left (this board)
BRIGHTNESS = 0.6
POLL_MS = 15
HOST_TIMEOUT_MS = 5000
RAINBOW_MS = 3000
IDLE_VALUE = 0.12


def hsv_to_rgb(h, s, v):
    """h in 0..1, s/v in 0..1 -> (r, g, b) in 0..255."""
    i = int(h * 6) % 6
    f = h * 6 - int(h * 6)
    p = int(v * (1 - s) * 255)
    q = int(v * (1 - f * s) * 255)
    t = int(v * (1 - (1 - f) * s) * 255)
    big = int(v * 255)
    return [(big, t, p), (q, big, p), (p, big, t),
            (p, q, big), (t, p, big), (big, p, q)][i]


def phys(vis):
    """Visual key number (upright as you look at it) -> physical pad index."""
    row, col = divmod(vis, 4)
    if ROTATION == 90:
        return col * 4 + (3 - row)
    if ROTATION == 180:
        return (3 - row) * 4 + (3 - col)
    if ROTATION == 270:
        return (3 - col) * 4 + row
    return row * 4 + col


keypad = picokeypad.PicoKeypad()
keypad.set_brightness(BRIGHTNESS)
NUM = keypad.get_num_pads()

leds = [(0, 0, 0)] * NUM      # visual index -> (r, g, b)
host_active = False
layer = 1
layer_anim = True
anim_key = NUM - 1
last_host = time.ticks_ms()
last_anim = 0
held = 0

poll = select.poll()
poll.register(sys.stdin, select.POLLIN)


def show():
    for v in range(NUM):
        keypad.illuminate(phys(v), *leds[v])
    keypad.update()


print("READY")
show()

while True:
    now = time.ticks_ms()

    # --- buttons: report edges to host, remember state for the fallback ---
    states = keypad.get_button_states()
    changed = states ^ held
    if changed:
        for v in range(NUM):
            bit = 1 << phys(v)
            if changed & bit:
                print("K %d %d" % (v, 1 if states & bit else 0))
        held = states

    # --- lines from host ---
    try:
        if poll.poll(0):
            line = sys.stdin.readline()
            if line:
                parts = line.split()
                if parts:
                    cmd = parts[0]
                    if cmd == 'L' and len(parts) >= 5:
                        v = int(parts[1])
                        if 0 <= v < NUM:
                            leds[v] = (int(parts[2]), int(parts[3]), int(parts[4]))
                            last_host = now
                            host_active = True
                            if v != anim_key or not layer_anim:
                                show()
                    elif cmd == 'S' and len(parts) >= 2:
                        layer = 2 if int(parts[1]) == 2 else 1
                        last_host = now
                        host_active = True
                    elif cmd == 'A' and len(parts) >= 2:
                        layer_anim = int(parts[1]) != 0
                        if len(parts) >= 3:
                            try:
                                nv = int(parts[2])
                            except ValueError:
                                nv = anim_key
                            if 0 <= nv < NUM and nv != anim_key:
                                leds[anim_key] = (0, 0, 0)
                                anim_key = nv
                        last_host = now
                        host_active = True
                        show()
                    elif cmd == 'B' and len(parts) >= 2:
                        keypad.set_brightness(float(parts[1]))
                        last_host = now
                        host_active = True
                        show()
                    elif cmd == 'H':
                        last_host = now
                        host_active = True
                    elif cmd == 'R':
                        host_active = False
    except Exception:
        pass

    # --- host mode: key 16 always runs the rainbow (direction = layer) ---
    if host_active and time.ticks_diff(now, last_host) > HOST_TIMEOUT_MS:
        host_active = False
    if host_active:
        if layer_anim and time.ticks_diff(now, last_anim) >= 30:
            last_anim = now
            hue = (now % RAINBOW_MS) / RAINBOW_MS
            if layer == 2:
                hue = 1.0 - hue
            v = anim_key
            leds[v] = hsv_to_rgb(hue, 1.0, 1.0 if states & (1 << phys(v)) else 0.55)
            show()
    # --- fall back to the standalone rainbow when no host is talking ---
    elif time.ticks_diff(now, last_anim) >= 30:
        last_anim = now
        for v in range(NUM):
            if v == NUM - 1:
                hue = (now % RAINBOW_MS) / RAINBOW_MS
                rgb = hsv_to_rgb(hue, 1.0, 1.0 if states & (1 << phys(v)) else 0.55)
            elif states & (1 << phys(v)):
                rgb = hsv_to_rgb(v / NUM, 0.55, 1.0)
            else:
                rgb = hsv_to_rgb(v / NUM, 0.9, IDLE_VALUE)
            leds[v] = rgb
        show()

    time.sleep_ms(POLL_MS)
