# Blink - MicroPython on Raspberry Pi Pico
# Copy to the board as main.py (or run from Thonny with the Run button).

import time
from machine import Pin

# "LED" is the on-board LED: plain Pico, Pico W (active low), Pico 2, Pico 2 W.
led = Pin("LED", Pin.OUT)

while True:
    led.toggle()
    time.sleep(0.5)
