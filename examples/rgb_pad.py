# Pimoroni RGB Keypad Base - default demo
# 16 buttons in a 4x4 grid, each with its own APA102 LED.
#
# Requires Pimoroni's MicroPython build (the one with `picokeypad`).
# Written for the PicoKeypad class API in Pimoroni MicroPython 1.29:
#   keypad = picokeypad.PicoKeypad()
#   keypad.set_brightness(), illuminate(), update(), get_button_states()
#
# Key 16 (bottom-right as you look at it) is special: its LED cycles through
# the whole rainbow continuously, brighter while held.
#
# ROTATION: how the pad is turned in your hand relative to the Pico's
# default orientation. On this board, with the Pico on the left, the
# correct setting is 270. All colours and key numbers below are in *visual*
# positions, so they stay upright no matter how the board sits.
#
# Visual key numbering, left to right, top to bottom:
#     0  1  2  3
#     4  5  6  7
#     8  9 10 11
#    12 13 14 15

import time
import picokeypad

ROTATION = 270        # 0 = plug at top; 270 = Pico on the left (this board)
BRIGHTNESS = 0.6      # 0.0 - 1.0, applies to every LED
IDLE_VALUE = 0.12     # how dim the "not pressed" rainbow is
POLL_MS = 20
RAINBOW_MS = 3000     # key 16 (bottom-right) completes a full hue cycle in this time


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
    """Map a visual key number (0-15, upright as you look at it) to the
    physical pad index for the configured ROTATION."""
    row, col = divmod(vis, 4)
    if ROTATION == 90:    # board turned so the USB plug is on the left
        return col * 4 + (3 - row)
    if ROTATION == 180:
        return (3 - row) * 4 + (3 - col)
    if ROTATION == 270:
        return (3 - col) * 4 + row
    return row * 4 + col  # 0


keypad = picokeypad.PicoKeypad()
keypad.set_brightness(BRIGHTNESS)
NUM_PADS = keypad.get_num_pads()
print("RGB Keypad: %dx%d, %d pads, rotation %d" %
      (keypad.get_width(), keypad.get_height(), NUM_PADS, ROTATION))

# Boot sweep so you can see it is alive.
for i in range(NUM_PADS):
    keypad.illuminate(phys(i), *hsv_to_rgb(i / NUM_PADS, 0.8, 1.0))
    keypad.update()
    time.sleep_ms(40)
time.sleep_ms(200)

held = 0
while True:
    states = keypad.get_button_states()
    changed = states ^ held

    for i in range(NUM_PADS):
        p = phys(i)
        if i == NUM_PADS - 1:
            # Key 16 (bottom-right): animated rainbow, always cycling.
            hue = (time.ticks_ms() % RAINBOW_MS) / RAINBOW_MS
            rgb = hsv_to_rgb(hue, 1.0, 1.0 if states & (1 << p) else 0.55)
        elif states & (1 << p):
            # Pressed: full brightness version of its own colour.
            rgb = hsv_to_rgb(i / NUM_PADS, 0.55, 1.0)
        else:
            # Idle: dim rainbow so the grid layout stays readable.
            rgb = hsv_to_rgb(i / NUM_PADS, 0.9, IDLE_VALUE)
        keypad.illuminate(p, *rgb)

        if changed & (1 << p):
            print("key %2d %s" % (i, "down" if states & (1 << p) else "up"))

    keypad.update()
    held = states
    time.sleep_ms(POLL_MS)
