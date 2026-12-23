# Herdr Macro Pad

A Raspberry Pi Pico W + [Pimoroni RGB Keypad Base](https://shop.pimoroni.com/products/pimoroni-rgb-keypad-base)
turned into a Codex-Micro-style controller for Herdr.
The pad shows live AI-agent state on its LEDs and drives Herdr actions, dev
shortcuts, macros and Home Assistant scenes from 16 keys across two layers.

```
 [A1] [A2] [A3] [A4]      Layer 1 (home)
 [M1] [M2] [M3] [M4]      agents 1-4 · 8 macros · 3 smart-home keys
 [M5] [M6] [M7] [M8]
 [SH1][SH2][SH3][LAYER]   key 16 switches layers (rainbow, direction = layer)
```

## How it works

- **Pico** (`pad/main.py`, installed as `main.py`): scans the 4×4 keypad,
  sends key events over USB serial and accepts LED colours + layer/heartbeat
  commands from the host. If the host stops talking for 5 s it falls back to
  the standalone rainbow demo.
- **Host daemon** (`host/herdr_pad.py`, `herdr-pad.service`): polls
  `hc ls --json` for live agents, paints LEDs by state, maps key presses to
  `herdr-app do ...` commands, runs macros/smart-home commands from
  `host/config.json`, and serves a small local HTTP API on `127.0.0.1:7317`.
- **Herdr mod** (`herdr-mod/pico/`): optional native Herdr overlay/sidebar that
  mirrors the 4×4 pad and lets you click keys, switch layers and change
  brightness from inside Herdr.

### Key layout

**Layer 1 — home**

| Keys | Function |
| --- | --- |
| 1–4 (visual 0–3) | AI agent slots 1–4: LED = state, press = `agent.select --index N` |
| 5–12 (visual 4–11) | 8 macros from `config.json` (Copy, Paste, Save, Undo, Clear, Enter, Esc, Tab) |
| 13–15 (visual 12–14) | Smart-home keys (Lights, Scene, Media) via Home Assistant REST |
| 16 (visual 15) | Layer switch — rainbow forwards on layer 1, backwards on layer 2 |

**Layer 2 — dev / Codex Micro style**

| Keys | Function |
| --- | --- |
| 1–6 (visual 0–5) | AI agent slots 1–6: LED = state, press = `agent.select --index N` |
| 7 (visual 6) | Accept — Enter |
| 8 (visual 7) | Reject — Esc |
| 9 (visual 8) | Stop — Ctrl+C |
| 10 (visual 9) | New agent tab (`NEW_AGENT_ARGV`, default `opencode`) |
| 11 (visual 10) | Command palette |
| 12 (visual 11) | Search |
| 13 (visual 12) | Split right |
| 14 (visual 13) | Split down |
| 15 (visual 14) | Zoom pane |
| 16 (visual 15) | Layer switch (rainbow) |

Agent LED legend: white = idle, blue = working, green = done, amber = blocked /
needs input, red = error, off = empty slot. Key 16 brightens while held.

### Serial protocol (Pico ↔ host)

Host → Pico:

```
L <vis> <r> <g> <b>   set LED for visual key 0-15 (0-255)
S <1|2>               active layer (key 16 rainbow direction)
A <0|1> [key]         rainbow animation on <key> (default 16) / host-controlled (0)
B <brightness>        global brightness 0.0-1.0
H                     heartbeat (keeps host mode alive)
R                     leave host mode (back to rainbow)
```

Pico → host:

```
READY                 once at boot / after reset
K <vis> <1|0>         visual key pressed (1) / released (0)
```

Visual keys are numbered row-major, left to right, with the Pico/USB connector
on the left (`ROTATION = 270` in `pad/main.py`):

```
 0  1  2  3
 4  5  6  7
 8  9 10 11
12 13 14 15
```

## Setup

### 1. Pico firmware

The Pimoroni RGB Keypad Base needs `picokeypad`, which ships in
[Pimoroni's MicroPython build](https://github.com/pimoroni/pimoroni-pico/releases)
(e.g. `picow-v1.29.0-2-pimoroni-micropython.uf2`). Stock MicroPython will
import-fail on `picokeypad`.

1. Hold **BOOTSEL**, plug the Pico in, release — a `RPI-RP2` drive appears.
2. Copy the Pimoroni UF2 to that drive; the board reboots into MicroPython.
3. With the board connected and the daemon stopped (`systemctl --user stop
   herdr-pad`), install the pad firmware as `main.py`:

   ```bash
   mpremote cp pad/main.py :main.py
   mpremote reset
   ```

If you keep the scripts in `~/pico`, `flash.sh` and `flash-and-restore.sh`
automate flashing from a `firmware/` directory and restoring `backup/`.

### 2. Host daemon

Requirements on the Linux host: Python 3 with `pyserial`, and the Herdr CLI
(`herdr-app`, `hc`). Then:

```bash
mkdir -p ~/.config/systemd/user
cp host/herdr-pad.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now herdr-pad
journalctl --user -u herdr-pad -f
```

Useful commands:

```bash
systemctl --user status herdr-pad
systemctl --user stop herdr-pad      # stop before mpremote / flashing
systemctl --user start herdr-pad
```

The daemon auto-detects the Pico W (USB VID `2e8a`, PID `0005`) or takes
`--port /dev/ttyACM0`. `--dry-run` logs commands instead of running them.

### 3. Configuration

`host/config.json` holds the layer-1 macros and smart-home commands and is
**hot-reloaded** when saved (no restart needed):

```json
{
  "macros": {
    "4": {"label": "Copy", "action": "terminal.copy", "color": [0, 110, 110]},
    "6": {"label": "Save", "keys": "ctrl+s", "color": [0, 110, 110]}
  },
  "smart_home": {
    "12": {"label": "Lights", "cmd": "~/pico/host/ha.sh light.toggle light.living_room", "color": [150, 90, 0]}
  }
}
```

Each macro/smart-home entry supports one of:

- `"action"`: arguments for `herdr-app do ...` (e.g. `"terminal.copy"`)
- `"keys"`: sent via `herdr-app do terminal.send_key --keys <keys>`
- `"cmd"`: arbitrary shell command, run detached

`NEW_AGENT_ARGV` (default `["opencode"]`) and `STATE_COLORS` live at the top of
`host/herdr_pad.py`.

### 4. Home Assistant smart-home keys

Keys 13–15 call `host/ha.sh <service> <entity_id> [extra-json]`, which POSTs
to the Home Assistant REST API. Credentials live in `~/.config/herdr-pad.env`
(chmod 600), loaded by the systemd unit via `EnvironmentFile=`:

```bash
HA_URL=http://homeassistant.local:8123
HA_TOKEN=...        # HA -> Profile -> Security -> Long-lived access tokens
```

Restart the service after editing the env file. Default bindings:

```json
"12": {"label": "Lights", "cmd": "~/pico/host/ha.sh light.toggle light.living_room"},
"13": {"label": "Scene",  "cmd": "~/pico/host/ha.sh scene.turn_on scene.movie_night"},
"14": {"label": "Media",  "cmd": "~/pico/host/ha.sh media_player.media_play_pause media_player.living_room"}
```

Edit the entity IDs in `config.json` to match your setup. `ha.sh` logs every
call to `~/.local/state/herdr-pad/ha.log` (OK/FAIL + HTTP status), so you can
test it directly from a shell.

### 5. Herdr mod (optional)

Copy `herdr-mod/pico/` to `~/.config/herdr-app/mods/pico/`. It talks to the
daemon's local HTTP API on `127.0.0.1:7317`:

```bash
curl -s http://127.0.0.1:7317/status | python3 -m json.tool
curl -s -X POST -H 'content-type: application/json' -d '{"layer":2}' http://127.0.0.1:7317/layer
curl -s -X POST -H 'content-type: application/json' -d '{"key":15}'  http://127.0.0.1:7317/press
curl -s -X POST -H 'content-type: application/json' -d '{"value":0.6}' http://127.0.0.1:7317/brightness
```

Open it from Herdr's command palette (**Pico Pad**) or **Alt+Shift+P**.
Change the port with `HERDR_PAD_HTTP_PORT` or `--http-port`; disable the API
with `--no-http`.

### 6. OpenDeck (primary control)

The Pico pad can be controlled entirely through
[OpenDeck](https://github.com/nekename/OpenDeck), appearing as a 4×4
**Pico RGB Keypad** device (`hp-pico`):

```bash
systemctl --user disable --now herdr-pad   # free /dev/ttyACM0 (OpenDeck-only)
opendeck/install.sh                        # copy plugin into OpenDeck's plugins/ dir
flatpak kill me.amankhanna.opendeck && flatpak run me.amankhanna.opendeck
```

The plugin runs `bin/pico-pad-host.py` on the host (via `flatpak-spawn --host`)
and owns `/dev/ttyACM0` directly — no daemon. It maps OpenDeck brightness to
the pad and forwards Pico key presses as OpenDeck `keyDown`/`keyUp`.

**Right-click a key → Set colour** to pick the button's LED colour. The patched
OpenDeck build (installed as a user Flatpak with the same app ID, shadowing the
stock Flathub build and sharing its config/profiles) adds this item to the
right-click menu: 12 preset swatches, a custom colour picker, and **Automatic
colour**. It writes `background_colour` on all states of the key's action via
OpenDeck's own `set_state` command, so the choice is saved in the profile.
Sources, patches and rebuild notes are in `opendeck/opendeck-patch/`; to return
to stock OpenDeck run `flatpak uninstall --user me.amankhanna.opendeck`.

LED colour resolution (per key):

1. A non-black action `background_colour` set in OpenDeck is used directly
   (right-click → Set colour, or the background colour in the Edit dialog).
2. Otherwise a saturated colour from the rendered key image is used.
3. Otherwise the action gets a stable colour: Toggle Action = orange (or the
   active child action's colour), Multi Action = yellow, Device Brightness =
   warm white, Simulate Input = teal, Run Command = green, Open URL = blue,
   Home Assistant = amber, opencodeusage = pink, herdr = cyan; unknown actions
   hash to a stable hue.

Any **Switch Profile** key (the layer-switch button) runs the Pico's firmware
rainbow animation instead of a solid colour — it follows profile switches
automatically (first Switch Profile key in the active profile).

The profile starts blank so you can drag any OpenDeck action onto the 16 keys.
To go back to the Herdr layers instead, stop OpenDeck, remove/disable this
plugin, and `systemctl --user enable --now herdr-pad`. Plugin logs:
`~/.var/app/me.amankhanna.opendeck/data/opendeck/logs/plugins/com.herdr.pico.sdPlugin.log`.

## Troubleshooting

- **Board in BOOTSEL / no `/dev/ttyACM0`**: the daemon logs
  `connected: False` in `/status` and retries every second. Re-flash and reset
  the board; stop `herdr-pad` first so it releases the port.
- **Keys log `no Herdr window`**: open `herdr-app`; commands work immediately
  once the window/socket is up.
- **Agent slots stay white/off**: install the Herdr integration for your agent
  (`hc integration install opencode`, etc.) so it reports `status`.
- **Pad shows rainbow while daemon is running**: no heartbeat reached the Pico
  for 5 s — check `journalctl --user -u herdr-pad`.
- **OpenDeck says no Pico serial port**: check `lsusb | grep 2e8a`. If it shows
  `2e8a:0003 Raspberry Pi RP2 Boot`, the board is in BOOTSEL mode — unplug and
  replug it without holding BOOTSEL so MicroPython boots (`2e8a:0005`,
  `/dev/ttyACM0`). Also check OpenDeck's brightness slider is above 0.
- **Port permission errors**: add your user to `dialout` (see
  `setup-system.sh`) and log out/in.
