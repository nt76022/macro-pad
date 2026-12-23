# Pico RGB Keypad Macro Pad for OpenDeck

A 4×4 macro pad built from a **Raspberry Pi Pico W** and a **Pimoroni RGB
Keypad Base**, controlled entirely through
[OpenDeck](https://github.com/nekename/OpenDeck). OpenDeck draws the buttons,
owns the LED colours, and talks to the Pico directly over USB serial — no
background daemon.

The repo contains:

- `pad/main.py` — Pico firmware (Pimoroni MicroPython 1.29.0-2, `picokeypad`).
- `opendeck/com.herdr.pico.sdPlugin/` — OpenDeck device plugin that registers
  the pad as a 4×4 device (`hp-pico`) and drives it over serial.
- `opendeck/com.herdr.actions.sdPlugin/` — extra OpenDeck actions for Herdr
  (**Agent**, **Command**, **Send Key**).
- `opendeck/opendeck-patch/` — patches and build notes for the OpenDeck build
  that adds **right-click → Set colour**.
- `opendeck/install.sh` — installs both OpenDeck plugins.
- `setup-system.sh`, `99-raspberry-pi-pico.rules`, `flash.sh` — optional Linux
  setup helpers for permissions and flashing MicroPython.

## Hardware

- Raspberry Pi Pico W running Pimoroni MicroPython 1.29.0-2 (the build with
  `picokeypad`).
- Pimoroni RGB Keypad Base (16 keys, APA102 LEDs).
- Board orientation: Pico/USB connector on the left, so `ROTATION = 270` in
  `pad/main.py`. Visual keys are numbered row-major, left to right, top to
  bottom:

  ```
   0   1   2   3
   4   5   6   7
   8   9  10  11
  12  13  14  15
  ```

## Install

### 1. Pico firmware

Flash Pimoroni MicroPython 1.29.0-2, then copy the pad firmware:

```bash
mpremote cp pad/main.py :main.py
mpremote reset
```

The firmware talks to the host over `/dev/ttyACM0` at 115200 baud. If nothing
is talking to it for 5 seconds it falls back to the standalone rainbow demo.

### 2. OpenDeck plugins

```bash
opendeck/install.sh
flatpak kill me.amankhanna.opendeck && flatpak run me.amankhanna.opendeck
```

`install.sh` copies both plugins into
`~/.var/app/me.amankhanna.opendeck/config/opendeck/plugins/` (Flatpak) or
`~/.config/opendeck/plugins/` (native). The plugins run their host-side Python
with `flatpak-spawn --host`, so they can open the Pico serial port directly.

### 3. Right-click colour picker (patched OpenDeck)

Stock OpenDeck 2.14.3 only has **Edit / Copy / Delete** on the right-click
menu. The patched build in `opendeck/opendeck-patch/` adds **Set colour** with
12 presets, a custom picker, and **Automatic colour**. It is installed as a
**user Flatpak** with the same app ID (`me.amankhanna.opendeck`), which shadows
the stock Flathub install and shares the same config/profiles/plugins in
`~/.var/app/me.amankhanna.opendeck/`.

To rebuild it from upstream OpenDeck v2.14.3, see
`opendeck/opendeck-patch/README.md`. To return to stock OpenDeck:

```bash
flatpak uninstall --user me.amankhanna.opendeck
```

## Using the pad in OpenDeck

Drag actions onto the **Pico RGB Keypad** device like any other OpenDeck
device. Presses on the physical pad become OpenDeck `keyDown`/`keyUp` events.

### Button colours

Right-click any assigned key → **Set colour**:

- Pick one of the preset swatches or use the custom colour input.
- The colour is written to the action's `background_colour` on all states and
  saved in the profile immediately.
- **Automatic colour** resets it to `#000000`, which tells the plugin to choose
  a colour automatically.

LED colour precedence per key:

1. Non-black `background_colour` set in OpenDeck (right-click → Set colour, or
   the background colour in the Edit dialog).
2. A saturated colour from the rendered key image.
3. A stable colour for the action type: Toggle Action = orange (or the active
   child action's colour), Multi Action = yellow, Device Brightness = warm
   white, Simulate Input = teal, Run Command = green, Open URL = blue, Home
   Assistant = amber, opencodeusage = pink, herdr = cyan; unknown actions hash
   to a stable hue.

**Layer switch:** any **Switch Profile** action key automatically runs the
Pico's firmware rainbow animation instead of a solid colour. It follows
profile changes, moves to the new profile's Switch Profile key, and returns to
normal host control if a profile has no Switch Profile key.

OpenDeck's device brightness slider maps to the Pico LED brightness (clamped to
5–100%).

### Herdr Controls actions

`com.herdr.actions.sdPlugin` adds three actions in OpenDeck's **Herdr**
category (usable on the Pico pad or any other OpenDeck device):

- **Agent** — shows live agent state from `hc ls --json` and runs
  `herdr-app do agent.select --index N` when pressed. Colours: white idle,
  blue working, amber needs input, green done, red error, dark empty, dim red
  when `herdr-core` is unavailable.
- **Command** — runs `herdr-app do <command> [--arg value ...]`, with presets
  in the property inspector (Copy, Paste, Search, New Agent, Split Right,
  Palette, Next Space, …), plus editable command, JSON arguments, label and
  key colour.
- **Send Key** — runs `herdr-app do terminal.send_key --keys <key>` with
  presets for Accept (Enter), Reject (Esc), Stop (Ctrl+C), Save, Undo, Clear,
  Tab and arrows.

Plugin logs are under
`~/.var/app/me.amankhanna.opendeck/data/opendeck/logs/plugins/`.

## Serial protocol (`pad/main.py`)

Host → Pico:

```
L <vis> <r> <g> <b>   set LED for visual key 0-15 (0-255)
S <1|2>               rainbow direction (1 forward, 2 reverse)
A <0|1> [key]         rainbow animation on <key> (default 15) when 1;
                      0 = host controls that LED
B <brightness>        global brightness 0.0-1.0
H                     heartbeat (keeps host mode alive; sent every 1 s)
R                     leave host mode (back to standalone rainbow)
```

Pico → Host:

```
READY                 once at boot / after reset
K <vis> <1|0>         visual key pressed (1) / released (0)
```

## Optional system setup

```bash
sudo ./setup-system.sh      # udev rules, dialout group, BOOTSEL mount perms
./flash.sh /path/to/pimoroni-micropython.uf2   # with the Pico in BOOTSEL mode
```

`flash.sh` looks in `firmware/` for UF2 files (excluded from git). The repo
also keeps the original board files out of git: `backup/`, `firmware/`,
`wifi.py` and environment files are never committed.

## Troubleshooting

- **Pico not detected / no `/dev/ttyACM0`:** run `lsusb | grep 2e8a`. If it
  shows `2e8a:0003 Raspberry Pi RP2 Boot`, the board is in BOOTSEL mode —
  unplug and replug it **without** holding BOOTSEL so MicroPython boots
  (`2e8a:0005`). Check the plugin log for `serial connected: /dev/ttyACM0`.
- **Serial permission errors:** add your user to `dialout` (`setup-system.sh`)
  and log out/in.
- **Lights stay off:** check OpenDeck's brightness slider is above 0 and that
  the Pico Pad plugin is loaded in OpenDeck.
- **Colours don't update after editing the profile:** the plugin watches the
  active profile file by content hash, so changes apply within ~0.5 s; check
  the plugin log for `profile <name>: ...`.
- **Plugin logs:**
  `~/.var/app/me.amankhanna.opendeck/data/opendeck/logs/plugins/com.herdr.pico.sdPlugin.log`
  and `.../com.herdr.actions.sdPlugin.log`.
