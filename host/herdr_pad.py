#!/usr/bin/env python3
"""herdr_pad.py - use the Pico W RGB keypad as a Codex Micro-style pad for Herdr.

Pico side: ~/pico/pad/main.py (line protocol over USB serial: K/L/B/H).

Two layers, cycled with key 16 (bottom-right, visual index 15):

Layer 1 - home:
    0-3    AI agent slots 1-4 (LED = state, press = agent.select --index N)
    4-11   8 macros from config.json (action / keys / cmd)
    12-14  smart-home buttons from config.json (shell commands)
    15     layer switch

Layer 2 - dev / Codex Micro style:
    0-5    AI agent slots 1-6 (LED = state, press = agent.select --index N)
    6      Accept  (Enter)
    7      Reject  (Esc)
    8      Stop    (Ctrl+C)
    9      New agent (tab.new running NEW_AGENT_ARGV)
    10     Palette (app.palette)
    11     Search  (terminal.search)
    12     Split right
    13     Split down
    14     Zoom
    15     layer switch

Agent LED colours follow the Codex Micro legend:
    blue working/thinking, amber blocked/requires input, green done/complete,
    white idle, red error, off empty.

config.json (next to this script) holds the macros and smart-home commands and
is reloaded automatically when it changes.  --dry-run logs commands instead of
running them.

The daemon also serves a small local HTTP API (127.0.0.1:7317 by default) so
the Herdr "pico" mod can display and drive the pad:
    GET  /status
    POST /layer       {"layer": 1|2}
    POST /press       {"key": 0..15}
    POST /brightness  {"value": 0.05..1.0}
"""

import argparse
import base64
import copy
import io
import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import serial
from serial.tools import list_ports

VID, PID = 0x2E8A, 0x0005
NUM_KEYS = 16
LAYER_KEY = 15
DEFAULT_HTTP_PORT = int(os.environ.get("HERDR_PAD_HTTP_PORT", "7317"))
DEFAULT_BRIGHTNESS = 0.6

NEW_AGENT_ARGV = ["opencode"]   # installed on this box; swap for ["codex"] etc.
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

AGENT_KINDS = {
    "opencode", "codex", "claude", "pi", "gemini", "cursor", "devin", "cline",
    "copilot", "amp", "grok", "droid", "kimi", "kiro", "hermes", "kilo",
    "qodercli", "maki", "omp", "mastracode", "agy",
}

# Codex Micro agent-key legend: idle white, thinking blue, complete green,
# requires input amber, error red, unassigned off.
STATE_COLORS = {
    "working": (0, 120, 255),     # blue: thinking / working
    "blocked": (255, 170, 0),     # amber: requires input
    "done":    (0, 220, 80),      # green: complete (unread)
    "idle":    (255, 255, 255),   # white: idle
    "error":   (255, 45, 45),     # red: error
}
UNKNOWN_COLOR = (120, 120, 120)
EMPTY_COLOR = (0, 0, 0)

# Key 16 shows which layer is active.
LAYER_COLORS = {1: (0, 180, 255), 2: (200, 0, 255)}

DEFAULT_CONFIG = {
    "macros": {
        "4":  {"label": "Copy",  "action": "terminal.copy",  "color": [0, 110, 110]},
        "5":  {"label": "Paste", "action": "terminal.paste", "color": [0, 110, 110]},
        "6":  {"label": "Save",  "keys": "ctrl+s",           "color": [0, 110, 110]},
        "7":  {"label": "Undo",  "keys": "ctrl+z",           "color": [0, 110, 110]},
        "8":  {"label": "Clear", "keys": "ctrl+l",           "color": [0, 110, 110]},
        "9":  {"label": "Enter", "keys": "enter",            "color": [0, 110, 110]},
        "10": {"label": "Esc",   "keys": "esc",              "color": [0, 110, 110]},
        "11": {"label": "Tab",   "keys": "tab",              "color": [0, 110, 110]},
    },
    "smart_home": {
        "12": {"label": "Lights", "cmd": "", "color": [150, 90, 0]},
        "13": {"label": "Scene",  "cmd": "", "color": [150, 90, 0]},
        "14": {"label": "Media",  "cmd": "", "color": [150, 90, 0]},
    },
    # While OpenDeck is in control, this key keeps the Pico rainbow animation
    # (use -1 to let OpenDeck control every key's LED).
    "opendeck": {
        "rainbow_key": 14,
    },
}

# Layer 2 fixed keys (0-5 are agent slots, 15 is the layer key).
LAYER2_KEYS = {
    6:  {"label": "Accept",  "args": ["terminal.send_key", "--keys", "enter"], "color": (0, 150, 0)},
    7:  {"label": "Reject",  "args": ["terminal.send_key", "--keys", "esc"],   "color": (150, 0, 0)},
    8:  {"label": "Stop",    "args": ["terminal.send_key", "--keys", "ctrl+c"], "color": (140, 70, 0)},
    9:  {"label": "New",     "args": ["tab.new", "--name", "agent", "--argv", json.dumps(NEW_AGENT_ARGV)], "color": (90, 0, 140)},
    10: {"label": "Palette", "args": ["app.palette"],                           "color": (0, 0, 140)},
    11: {"label": "Search",  "args": ["terminal.search"],                       "color": (0, 110, 110)},
    12: {"label": "Split>",  "args": ["pane.split", "--direction", "right"],    "color": (0, 90, 60)},
    13: {"label": "Splitv",  "args": ["pane.split", "--direction", "down"],     "color": (0, 90, 60)},
    14: {"label": "Zoom",    "args": ["pane.zoom"],                             "color": (120, 110, 0)},
}

# Shared state for the local HTTP API (read by the Herdr "pico" mod).
state_lock = threading.Lock()
published = {
    "connected": False,
    "port": None,
    "layer": 1,
    "brightness": DEFAULT_BRIGHTNESS,
    "agents": [],
    "keys": {},
    "config": CONFIG_PATH,
    "updated_ms": 0,
    "external": False,
}
command_queue = queue.Queue()

# External-control bridge (OpenDeck device plugin): while active the daemon
# stops painting LEDs / handling keys itself and forwards them instead.
EXT_TIMEOUT = 5.0
ext_state = {
    "active": False,
    "client": None,
    "last": 0.0,
    "seq": 0,
    "events": [],
}


def ext_attach(client):
    with state_lock:
        ext_state["active"] = True
        ext_state["client"] = client
        ext_state["last"] = time.monotonic()
        ext_state["events"] = []
        published["external"] = True
        return ext_state["seq"]


def ext_detach():
    with state_lock:
        was = ext_state["active"]
        ext_state["active"] = False
        ext_state["client"] = None
        published["external"] = False
        return was


def ext_push_event(key, pressed):
    with state_lock:
        ext_state["seq"] += 1
        ext_state["events"].append({
            "seq": ext_state["seq"],
            "key": key,
            "pressed": 1 if pressed else 0,
        })
        if len(ext_state["events"]) > 512:
            del ext_state["events"][:-512]
        ext_state["last"] = time.monotonic()


def ext_poll(after):
    with state_lock:
        ext_state["last"] = time.monotonic()
        events = [e for e in ext_state["events"] if e["seq"] > after]
        return events, ext_state["seq"], ext_state["active"]


def ext_touch():
    with state_lock:
        ext_state["last"] = time.monotonic()
        return ext_state["active"]


def average_image_color(data_url):
    """Decode an OpenDeck key image (data URL) to an RGB LED colour."""
    try:
        if not data_url or "," not in data_url:
            return (0, 0, 0)
        from PIL import Image
        raw = base64.b64decode(data_url.split(",", 1)[1])
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        im.thumbnail((24, 24))
        pixels = list(im.getdata())
        lit = [p for p in pixels if max(p) > 30]
        use = lit or pixels
        if not use:
            return (0, 0, 0)
        n = len(use)
        return (
            sum(p[0] for p in use) // n,
            sum(p[1] for p in use) // n,
            sum(p[2] for p in use) // n,
        )
    except Exception as e:
        print("[pad] image decode failed: %s" % e, flush=True)
        return (0, 0, 0)


def find_tool(name):
    p = shutil.which(name)
    if p:
        return p
    cand = os.path.expanduser("~/.local/bin/" + name)
    return cand if os.path.exists(cand) else name


HERDR_APP = find_tool("herdr-app")
HC = find_tool("hc")


def run_cmd(args, dry=False):
    if dry:
        print("[dry-run]", " ".join(args), flush=True)
        return True
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=8)
        if r.returncode != 0:
            msg = (r.stderr or r.stdout).strip().replace("\n", " ")[:200]
            print("[pad] %s -> exit %d: %s" % (" ".join(args[1:3]), r.returncode, msg), flush=True)
            return False
        return True
    except Exception as e:
        print("[pad] %s failed: %s" % (" ".join(args), e), flush=True)
        return False


def do_args(args, dry=False):
    return run_cmd([HERDR_APP, "do", *args], dry=dry)


def load_config():
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH) as f:
            data = json.load(f)
    except FileNotFoundError:
        return cfg
    except Exception as e:
        print("[pad] config.json invalid (%s), using defaults" % e, flush=True)
        return cfg
    for section in ("macros", "smart_home", "opendeck"):
        if isinstance(data.get(section), dict):
            cfg[section].update(data[section])
    return cfg


def opendeck_rainbow_key(cfg):
    """Key index that keeps the Pico rainbow while OpenDeck is active (-1 = none)."""
    try:
        v = int(cfg.get("opendeck", {}).get("rainbow_key", 14))
    except (TypeError, ValueError):
        v = 14
    return v if 0 <= v < NUM_KEYS else None


def anim_cmd(ext_active, cfg):
    """Serial command telling the Pico which key runs the rainbow animation."""
    if ext_active:
        v = opendeck_rainbow_key(cfg)
        return ("A 1 %d\n" % v) if v is not None else "A 0\n"
    return "A 1 %d\n" % LAYER_KEY


def run_entry(entry, dry=False):
    """Run one macro / smart-home config entry: action, keys or cmd."""
    if not entry:
        print("[pad] key not configured in config.json", flush=True)
        return False
    label = entry.get("label", "?")
    if entry.get("action"):
        return do_args(shlex.split(entry["action"]), dry=dry)
    if entry.get("keys"):
        return do_args(["terminal.send_key", "--keys", entry["keys"]], dry=dry)
    cmd = entry.get("cmd", "")
    if cmd:
        if dry:
            print("[dry-run] sh: %s" % cmd, flush=True)
            return True
        try:
            subprocess.Popen(cmd, shell=True, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print("[pad] ran smart-home '%s'" % label, flush=True)
            return True
        except Exception as e:
            print("[pad] smart-home '%s' failed: %s" % (label, e), flush=True)
            return False
    print("[pad] '%s' has no cmd in %s" % (label, CONFIG_PATH), flush=True)
    return False


def handle_key(v, layer, cfg, dry=False, agents=None):
    """Handle a key press on the given layer. Returns the (possibly new) layer."""
    if v == LAYER_KEY:
        new_layer = 2 if layer == 1 else 1
        print("[pad] layer %d" % new_layer, flush=True)
        return new_layer

    def select_agent(slot, count):
        if agents is not None and slot >= count:
            print("[pad] agent slot %d is empty" % (slot + 1), flush=True)
            return
        if agents is not None and slot >= len(agents):
            print("[pad] agent slot %d is empty" % (slot + 1), flush=True)
            return
        do_args(["agent.select", "--index", str(slot + 1)], dry=dry)

    if layer == 1:
        if 0 <= v <= 3:
            select_agent(v, 4)
        elif 4 <= v <= 11:
            run_entry(cfg["macros"].get(str(v)), dry=dry)
        elif 12 <= v <= 14:
            run_entry(cfg["smart_home"].get(str(v)), dry=dry)
    else:
        if 0 <= v <= 5:
            select_agent(v, 6)
        elif v in LAYER2_KEYS:
            do_args(LAYER2_KEYS[v]["args"], dry=dry)
    return layer


def status_word(term):
    """Return the state word from either hc ls --json shape.

    hc ls --json exposes `status` as a plain word ("working"), while raw
    herdr-core records use an object with a "state" field.
    """
    status = term.get("status")
    if isinstance(status, dict):
        return status.get("state")
    if isinstance(status, str) and status:
        return status
    return None


def poll_agents():
    """Return live agent terminals from herdr-core, in list order."""
    try:
        r = subprocess.run([HC, "ls", "--json"], capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            return []
        data = json.loads(r.stdout)
    except Exception:
        return []
    out = []
    for t in data.get("terminals", []):
        if t.get("state") != "live":
            continue
        name = (t.get("agent") or t.get("app") or "").lower()
        state = status_word(t)
        if name in AGENT_KINDS or state:
            out.append({
                "address": t.get("address"),
                "agent": name or "agent",
                "state": state or "idle",
                "title": t.get("title") or t.get("name") or "",
            })
    return out


def build_leds(layer, agents, cfg):
    """Return {visual_key: (r, g, b)} for the active layer."""
    leds = {}
    if layer == 1:
        slots = 4
        for v in range(slots):
            leds[v] = STATE_COLORS.get(agents[v]["state"], UNKNOWN_COLOR) if v < len(agents) else EMPTY_COLOR
        for v in range(4, 12):
            entry = cfg["macros"].get(str(v), {})
            leds[v] = tuple(entry.get("color", (0, 110, 110)))
        for v in range(12, 15):
            entry = cfg["smart_home"].get(str(v), {})
            leds[v] = tuple(entry.get("color", (150, 90, 0)))
    else:
        slots = 6
        for v in range(slots):
            leds[v] = STATE_COLORS.get(agents[v]["state"], UNKNOWN_COLOR) if v < len(agents) else EMPTY_COLOR
        for v, spec in LAYER2_KEYS.items():
            leds[v] = spec["color"]
    leds[LAYER_KEY] = LAYER_COLORS[layer]
    return leds


def describe_keys(layer, agents, cfg, leds):
    """Human/UI description of every key, including its current LED colour."""
    out = {}

    def rgb(v, fallback=(0, 0, 0)):
        c = leds.get(v) if leds is not None else None
        return list(c if c is not None else fallback)

    def agent_key(v, slot_count):
        if v < len(agents):
            a = agents[v]
            state = a.get("state") or "idle"
            out[str(v)] = {
                "kind": "agent",
                "label": "A%d" % (v + 1),
                "agent": a.get("agent") or "agent",
                "address": a.get("address"),
                "state": state,
                "title": a.get("title") or "",
                "color": rgb(v, STATE_COLORS.get(state, UNKNOWN_COLOR)),
                "hint": "Select agent %d (%s, %s)" % (v + 1, a.get("agent") or "agent", state),
            }
        else:
            out[str(v)] = {
                "kind": "agent",
                "label": "A%d" % (v + 1),
                "state": "empty",
                "color": rgb(v, EMPTY_COLOR),
                "hint": "Agent slot %d (empty)" % (v + 1),
            }

    if layer == 1:
        for v in range(4):
            agent_key(v, 4)
        for v in range(4, 12):
            e = cfg["macros"].get(str(v), {})
            detail = e.get("action") or e.get("keys") or e.get("cmd") or "not configured"
            out[str(v)] = {
                "kind": "macro",
                "label": e.get("label", "Macro"),
                "color": rgb(v, e.get("color", [0, 110, 110])),
                "hint": detail,
            }
        for v in range(12, 15):
            e = cfg["smart_home"].get(str(v), {})
            out[str(v)] = {
                "kind": "smart_home",
                "label": e.get("label", "Home"),
                "color": rgb(v, e.get("color", [150, 90, 0])),
                "hint": e.get("cmd") or "no command configured",
            }
    else:
        for v in range(6):
            agent_key(v, 6)
        for v, spec in LAYER2_KEYS.items():
            out[str(v)] = {
                "kind": "action",
                "label": spec["label"],
                "color": rgb(v, spec["color"]),
                "hint": " ".join(spec["args"]),
            }
    out[str(LAYER_KEY)] = {
        "kind": "layer",
        "label": "LAYER",
        "color": rgb(LAYER_KEY, LAYER_COLORS[layer]),
        "hint": "Switch to layer %d" % (2 if layer == 1 else 1),
    }
    return out


def publish(connected, port, layer, brightness, agents, cfg, leds=None):
    if leds is None:
        leds = build_leds(layer, agents, cfg)
    payload = {
        "connected": connected,
        "port": port,
        "layer": layer,
        "brightness": brightness,
        "agents": copy.deepcopy(agents[:6]),
        "keys": describe_keys(layer, agents, cfg, leds),
        "config": CONFIG_PATH,
        "updated_ms": int(time.time() * 1000),
        "external": ext_state["active"],
    }
    with state_lock:
        published.update(payload)


class PadHTTPHandler(BaseHTTPRequestHandler):
    server_version = "herdr-pad/1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _snapshot(self):
        with state_lock:
            return copy.deepcopy(published)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/status", "/"):
            self._json(200, self._snapshot())
        elif path == "/ext/events":
            try:
                after = int((parse_qs(parsed.query).get("after") or ["0"])[0])
            except ValueError:
                after = 0
            events, seq, active = ext_poll(after)
            self._json(200, {"events": events, "seq": seq, "active": active})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._json(400, {"error": "invalid JSON body"})
            return

        # --- OpenDeck / external-control bridge ---
        if path == "/ext/attach":
            client = str(body.get("client") or "external")
            seq = ext_attach(client)
            print("[pad] external control attached (%s)" % client, flush=True)
            with state_lock:
                connected = published["connected"]
            self._json(200, {"ok": True, "seq": seq, "connected": connected})
            return
        if path == "/ext/detach":
            ext_detach()
            print("[pad] external control detached", flush=True)
            self._json(200, {"ok": True, **self._snapshot()})
            return
        if path == "/ext/image":
            if not ext_touch():
                self._json(409, {"error": "external control not attached"})
                return
            leds_map = {}
            if body.get("all") or "key" not in body:
                leds_map = {v: [0, 0, 0] for v in range(NUM_KEYS)}
            else:
                try:
                    v = int(body.get("key"))
                except (TypeError, ValueError):
                    self._json(400, {"error": "key must be 0..15"})
                    return
                if not (0 <= v < NUM_KEYS):
                    self._json(400, {"error": "key must be 0..15"})
                    return
                img = body.get("image")
                leds_map = {v: list(average_image_color(img)) if img else [0, 0, 0]}
            kind, data = "ext_leds", {"leds": {str(k): v for k, v in leds_map.items()}}
        elif path == "/ext/led":
            if not ext_touch():
                self._json(409, {"error": "external control not attached"})
                return
            try:
                v = int(body.get("key"))
                rgb = [int(body.get("r", 0)), int(body.get("g", 0)), int(body.get("b", 0))]
            except (TypeError, ValueError):
                self._json(400, {"error": "need key and r/g/b"})
                return
            if not (0 <= v < NUM_KEYS):
                self._json(400, {"error": "key must be 0..15"})
                return
            kind, data = "ext_leds", {"leds": {str(v): rgb}}
        elif path == "/layer":
            kind, data = "layer", body
        elif path == "/press":
            kind, data = "press", body
        elif path == "/brightness":
            kind, data = "brightness", body
        else:
            self._json(404, {"error": "not found"})
            return

        with state_lock:
            connected = published["connected"]
        if not connected:
            self._json(503, {"error": "Pico pad is not connected"})
            return

        event = threading.Event()
        box = {}
        command_queue.put((kind, data, event, box))
        if not event.wait(1.5):
            self._json(504, {"error": "pad did not answer"})
            return
        if box.get("error"):
            self._json(400, {"error": box["error"]})
            return
        self._json(200, self._snapshot())


def start_http_server(port):
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), PadHTTPHandler)
    except Exception as e:
        print("[pad] HTTP API on 127.0.0.1:%d unavailable: %s" % (port, e), flush=True)
        return None
    thread = threading.Thread(target=server.serve_forever, name="pad-http", daemon=True)
    thread.start()
    print("[pad] HTTP API listening on http://127.0.0.1:%d" % port, flush=True)
    return server


def find_port():
    for p in list_ports.comports():
        if p.vid == VID and p.pid == PID:
            return p.device
    return None


def main():
    ap = argparse.ArgumentParser(description="Herdr macro pad daemon")
    ap.add_argument("--port", help="serial port (default: auto-detect Pico W)")
    ap.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT,
                    help="local HTTP API port for the Herdr pico mod (default: %d)" % DEFAULT_HTTP_PORT)
    ap.add_argument("--no-http", action="store_true", help="do not serve the local HTTP API")
    ap.add_argument("--dry-run", action="store_true", help="log actions instead of running them")
    ap.add_argument("--interval", type=float, default=0.4, help="seconds between agent-state polls")
    args = ap.parse_args()

    httpd = None if args.no_http else start_http_server(args.http_port)

    ser = None
    port_name = None
    leds = {}
    layer = 1
    brightness = DEFAULT_BRIGHTNESS
    agents = []
    last_poll = 0.0
    last_beat = 0.0
    last_agents_key = None
    ext_was_active = False
    cfg = load_config()
    try:
        cfg_mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        cfg_mtime = None

    try:
        while True:
            if ser is None:
                port = args.port or find_port()
                if port:
                    try:
                        ser = serial.Serial(port, 115200, timeout=0, write_timeout=1)
                        port_name = port
                        print("[pad] connected to %s (layer %d)" % (port, layer), flush=True)
                        with state_lock:
                            ext_now = ext_state["active"]
                        ser.write(("S %d\n" % layer).encode())
                        ser.write(anim_cmd(ext_now, cfg).encode())
                        leds = {v: None for v in range(NUM_KEYS)}  # force full resend
                        last_poll = 0.0
                        last_beat = 0.0
                        last_agents_key = None
                        publish(True, port_name, layer, brightness, agents, cfg)
                    except Exception as e:
                        print("[pad] cannot open %s: %s" % (port, e), flush=True)
                if ser is None:
                    time.sleep(1.0)
                    continue

            try:
                now = time.monotonic()

                # --- external control (OpenDeck plugin) state / timeout ---
                timed_out = False
                with state_lock:
                    ext_active = ext_state["active"]
                    if ext_active and now - ext_state["last"] > EXT_TIMEOUT:
                        ext_state["active"] = False
                        ext_state["client"] = None
                        published["external"] = False
                        ext_active = False
                        timed_out = True
                if timed_out:
                    print("[pad] external control timed out, back to Herdr mode", flush=True)
                if ext_active != ext_was_active:
                    ext_was_active = ext_active
                    leds = {v: None for v in range(NUM_KEYS)}
                    last_poll = 0.0
                    try:
                        ser.write(anim_cmd(ext_active, cfg).encode())
                    except Exception:
                        pass
                    print("[pad] external control %s" % ("active" if ext_active else "released"), flush=True)

                # --- commands from the local HTTP API / Herdr pico mod ---
                while True:
                    try:
                        kind, data, event, box = command_queue.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        if kind == "layer":
                            target = int(data.get("layer"))
                            if target not in (1, 2):
                                raise ValueError("layer must be 1 or 2")
                            if target != layer:
                                layer = target
                                ser.write(("S %d\n" % layer).encode())
                                leds = {v: None for v in range(NUM_KEYS)}
                                last_poll = 0.0
                                print("[pad] layer %d (from Herdr)" % layer, flush=True)
                        elif kind == "press":
                            v = int(data.get("key"))
                            if not (0 <= v < NUM_KEYS):
                                raise ValueError("key must be 0..15")
                            new_layer = handle_key(v, layer, cfg, dry=args.dry_run, agents=agents)
                            if new_layer != layer:
                                layer = new_layer
                                ser.write(("S %d\n" % layer).encode())
                                leds = {v: None for v in range(NUM_KEYS)}
                                last_poll = 0.0
                        elif kind == "brightness":
                            value = max(0.05, min(1.0, float(data.get("value"))))
                            brightness = value
                            ser.write(("B %.3f\n" % value).encode())
                        elif kind == "ext_leds":
                            rainbow_v = opendeck_rainbow_key(cfg) if ext_active else None
                            for k, rgb in data.get("leds", {}).items():
                                v = int(k)
                                if not (0 <= v < NUM_KEYS) or v == rainbow_v:
                                    continue
                                rgb = tuple(max(0, min(255, int(x))) for x in rgb)
                                ser.write(("L %d %d %d %d\n" % (v, rgb[0], rgb[1], rgb[2])).encode())
                                leds[v] = rgb
                        else:
                            raise ValueError("unknown command")
                        box["ok"] = True
                    except Exception as e:
                        box["error"] = str(e)
                    finally:
                        publish(True, port_name, layer, brightness, agents, cfg)
                        event.set()

                # --- config hot reload ---
                try:
                    m = os.path.getmtime(CONFIG_PATH)
                except OSError:
                    m = None
                if m != cfg_mtime:
                    cfg_mtime = m
                    cfg = load_config()
                    if not ext_active:
                        leds = {v: None for v in range(NUM_KEYS)}
                        last_poll = 0.0
                    try:
                        ser.write(anim_cmd(ext_active, cfg).encode())
                    except Exception:
                        pass
                    publish(True, port_name, layer, brightness, agents, cfg)
                    print("[pad] config.json reloaded", flush=True)

                # --- key events from the pad ---
                while True:
                    line = ser.readline()
                    if not line:
                        break
                    text = line.decode(errors="replace").strip()
                    if text == "READY":
                        ser.write(("S %d\n" % layer).encode())
                        ser.write(anim_cmd(ext_active, cfg).encode())
                        leds = {v: None for v in range(NUM_KEYS)}
                        last_poll = 0.0
                    elif text.startswith("K "):
                        parts = text.split()
                        if len(parts) >= 3:
                            try:
                                v = int(parts[1])
                                pressed = parts[2] == "1"
                            except ValueError:
                                continue
                            if ext_active:
                                ext_push_event(v, pressed)
                            elif pressed:
                                new_layer = handle_key(v, layer, cfg, dry=args.dry_run, agents=agents)
                                if new_layer != layer:
                                    layer = new_layer
                                    ser.write(("S %d\n" % layer).encode())
                                    leds = {v: None for v in range(NUM_KEYS)}
                                    last_poll = 0.0
                                    publish(True, port_name, layer, brightness, agents, cfg)

                # --- agent state -> LEDs (paused during external control) ---
                if not ext_active and now - last_poll >= args.interval:
                    last_poll = now
                    agents = poll_agents()
                    target = build_leds(layer, agents, cfg)
                    for v, rgb in target.items():
                        if leds.get(v) != rgb:
                            ser.write(("L %d %d %d %d\n" % (v, rgb[0], rgb[1], rgb[2])).encode())
                            leds[v] = rgb
                    publish(True, port_name, layer, brightness, agents, cfg, target)
                    key = (layer, tuple((a["address"], a["state"]) for a in agents))
                    if key != last_agents_key:
                        last_agents_key = key
                        if agents:
                            print("[pad] layer %d agents: %s" % (layer, ", ".join(
                                "%s:%s=%s" % (a["address"], a["agent"], a["state"]) for a in agents)), flush=True)
                        else:
                            print("[pad] layer %d agents: none" % layer, flush=True)

                # --- heartbeat so the pad stays in host mode ---
                if now - last_beat >= 1.0:
                    last_beat = now
                    ser.write(b"H\n")

            except Exception as e:
                print("[pad] serial lost: %s" % e, flush=True)
                publish(False, None, layer, brightness, agents, cfg)
                try:
                    ser.close()
                except Exception:
                    pass
                ser = None
                port_name = None
                time.sleep(0.5)
                continue

            time.sleep(0.02)
    finally:
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
