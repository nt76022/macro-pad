#!/usr/bin/env python3
"""OpenDeck action plugin for Herdr.

Runs inside OpenDeck's plugin process (via the wrapper in bin/) and talks to
the OpenDeck websocket. It provides three keypad actions:

  com.herdr.actions.agent    live agent state from `hc ls --json`; press
                             selects the agent with `herdr-app do agent.select`
  com.herdr.actions.command  runs `herdr-app do <command> [--arg value ...]`
  com.herdr.actions.key      runs `herdr-app do terminal.send_key --keys <key>`

All keypad images are generated as tiny SVG data URLs, so the plugin needs
nothing beyond the Python standard library. The host CLI talks to the Herdr
window/core sockets; no direct socket protocol handling is needed here.
"""

import base64
import html
import json
import os
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

PLUGIN_ID = "com.herdr.actions.sdPlugin"
ACTION_AGENT = "com.herdr.actions.agent"
ACTION_COMMAND = "com.herdr.actions.command"
ACTION_KEY = "com.herdr.actions.key"
ACTIONS = {ACTION_AGENT, ACTION_COMMAND, ACTION_KEY}

DEFAULT_COLOR = "#00b4ff"
POLL_SECONDS = 1.0
STOP = threading.Event()
WAKE = threading.Event()

# Codex Micro / Pico Pad state palette.
STATE_COLORS = {
    "idle": "#f2f5f8",
    "working": "#0078ff",
    "blocked": "#ffaa00",
    "done": "#00dc50",
    "error": "#ff2d2d",
    "empty": "#1b2027",
    "loading": "#252b33",
    "offline": "#5a2d2d",
    "unknown": "#6b7280",
}
STATE_LABELS = {
    "idle": "Idle",
    "working": "Working",
    "blocked": "Needs input",
    "done": "Done",
    "error": "Error",
    "empty": "Empty",
    "loading": "...",
    "offline": "No Core",
}

AGENT_KINDS = {
    "opencode", "codex", "claude", "pi", "gemini", "cursor", "devin", "cline",
    "copilot", "amp", "grok", "droid", "kimi", "kiro", "hermes", "kilo",
    "qodercli", "maki", "omp", "mastracode", "agy",
}


def log(*args):
    print("[herdr-actions]", *args, flush=True)


def find_tool(name, env_var):
    override = os.environ.get(env_var)
    if override:
        return override
    found = shutil.which(name)
    if found:
        return found
    local = os.path.expanduser("~/.local/bin/" + name)
    return local if os.path.exists(local) else name


HERDR_APP = find_tool("herdr-app", "HERDR_APP_BIN")
HC = find_tool("hc", "HC_BIN")


# --------------------------------------------------------------------------
# Minimal RFC6455 WebSocket client (text frames, masked client -> server)
# --------------------------------------------------------------------------
class WS:
    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=10)
        self.sock.settimeout(None)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET / HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n" % (host, port, key)
        )
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake closed")
            resp += chunk
        head, rest = resp.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("websocket handshake failed: %r" % head[:120])
        self.buf = rest
        self.wlock = threading.Lock()

    def _recv_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self.buf)))
            if not chunk:
                raise ConnectionError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send_frame(self, opcode, payload=b""):
        mask = os.urandom(4)
        n = len(payload)
        header = bytearray([0x80 | opcode])
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self.wlock:
            self.sock.sendall(bytes(header) + masked)

    def send_text(self, text):
        self._send_frame(0x1, text.encode())

    def send_json(self, obj):
        self.send_text(json.dumps(obj, separators=(",", ":")))

    def recv_text(self):
        """Return the next text message, or None when the socket closes."""
        fragments = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = b1 & 0x80
            opcode = b1 & 0x0F
            masked = b2 & 0x80
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            payload = self._recv_exact(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:  # close
                try:
                    self._send_frame(0x8)
                except Exception:
                    pass
                return None
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode in (0x1, 0x2, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode(errors="replace")
                continue

    def close(self):
        try:
            self._send_frame(0x8)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
# Key image rendering (SVG data URLs)
# --------------------------------------------------------------------------
def parse_color(value):
    if not isinstance(value, str):
        return None
    s = value.strip()
    if s.startswith("#"):
        s = s[1:]
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return None
    try:
        int(s, 16)
    except ValueError:
        return None
    return "#" + s.lower()


def ink_for(color):
    """Pick dark or light ink for a hex background."""
    s = parse_color(color) or DEFAULT_COLOR
    r = int(s[1:3], 16)
    g = int(s[3:5], 16)
    b = int(s[5:7], 16)
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return "#071018" if lum > 150 else "#ffffff"


def esc(value):
    return html.escape(str(value), quote=True)


def truncate(text, limit):
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def wrap_label(label, max_chars=10, max_lines=2):
    words = str(label).split()
    if not words:
        return [""]
    lines = []
    current = ""
    for word in words:
        while len(word) > max_chars:
            if current:
                lines.append(current)
                current = ""
            lines.append(word[:max_chars])
            word = word[max_chars:]
        candidate = (current + " " + word).strip() if current else word
        if len(candidate) <= max_chars:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        kept = lines[:max_lines]
        kept[-1] = truncate(" ".join(lines[max_lines - 1:]), max_chars)
        lines = kept
    return lines


def svg_data_uri(svg):
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return "data:image/svg+xml;base64," + b64


def frame_svg(color):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144" viewBox="0 0 144 144">'
        '<rect x="0" y="0" width="144" height="144" rx="18" fill="%s"/>'
        '<rect x="4" y="4" width="136" height="136" rx="14" fill="none" '
        'stroke="#ffffff" stroke-opacity="0.16" stroke-width="2"/>' % color
    )


def static_svg(label, subtitle, color):
    bg = parse_color(color) or DEFAULT_COLOR
    ink = ink_for(bg)
    label = str(label).strip() or "Herdr"
    subtitle = truncate(subtitle, 19)
    if len(label) <= 8:
        lines = [label]
        font_size = 27
        baselines = [80]
    else:
        lines = wrap_label(label, max_chars=10, max_lines=2)
        font_size = 20
        baselines = [58, 82] if len(lines) == 2 else [72]
    parts = [frame_svg(bg)]
    parts.append(
        '<text x="72" y="21" text-anchor="middle" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
        'font-size="9" font-weight="700" letter-spacing="1.2" fill="%s" fill-opacity="0.62">HERDR</text>'
        % ink
    )
    for line, baseline in zip(lines, baselines):
        parts.append(
            '<text x="72" y="%d" text-anchor="middle" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
            'font-size="%d" font-weight="700" fill="%s">%s</text>'
            % (baseline, font_size, ink, esc(line))
        )
    if subtitle:
        parts.append(
            '<text x="72" y="121" text-anchor="middle" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
            'font-size="11" font-weight="600" fill="%s" fill-opacity="0.76">%s</text>'
            % (ink, esc(subtitle))
        )
    parts.append("</svg>")
    return svg_data_uri("".join(parts))


def agent_svg(label, state, agent_name):
    color = STATE_COLORS.get(state, STATE_COLORS["unknown"])
    ink = ink_for(color)
    if state in ("empty", "loading"):
        ink = "#aeb7c2"
    label = truncate(label, 14) or "A?"
    state_text = STATE_LABELS.get(state) or str(state or "unknown").replace("_", " ").title()
    state_text = truncate(state_text, 14)
    state_size = 25 if len(state_text) <= 8 else (20 if len(state_text) <= 11 else 17)
    parts = [frame_svg(color)]
    parts.append(
        '<text x="72" y="29" text-anchor="middle" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
        'font-size="16" font-weight="700" fill="%s" fill-opacity="0.82">%s</text>'
        % (ink, esc(label))
    )
    parts.append(
        '<text x="72" y="82" text-anchor="middle" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
        'font-size="%d" font-weight="700" fill="%s">%s</text>'
        % (state_size, ink, esc(state_text))
    )
    if agent_name and state not in ("empty", "loading", "offline"):
        parts.append(
            '<text x="72" y="121" text-anchor="middle" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
            'font-size="12" font-weight="600" fill="%s" fill-opacity="0.78">%s</text>'
            % (ink, esc(truncate(agent_name, 16)))
        )
    parts.append("</svg>")
    return svg_data_uri("".join(parts))


def humanize_command(command):
    tail = str(command).split(".")[-1].strip()
    return tail.replace("_", " ").title() or "Command"


def humanize_key(keys):
    names = {
        "enter": "Enter", "esc": "Esc", "escape": "Esc", "tab": "Tab",
        "space": "Space", "backspace": "Backspace", "delete": "Delete",
        "up": "Up", "down": "Down", "left": "Left", "right": "Right",
        "home": "Home", "end": "End", "pageup": "Page Up", "pagedown": "Page Down",
    }
    text = str(keys).strip()
    if not text:
        return "Key"
    if text.lower() in names:
        return names[text.lower()]
    parts = []
    for piece in text.split("+"):
        low = piece.strip().lower()
        if low in ("ctrl", "control"):
            parts.append("Ctrl")
        elif low == "shift":
            parts.append("Shift")
        elif low == "alt":
            parts.append("Alt")
        elif low == "meta" or low == "cmd" or low == "super":
            parts.append("Meta")
        elif len(low) == 1:
            parts.append(low.upper())
        else:
            parts.append(names.get(low, piece.strip().capitalize()))
    return "+".join(parts)


# --------------------------------------------------------------------------
# Herdr helpers
# --------------------------------------------------------------------------
def status_word(term):
    status = term.get("status")
    if isinstance(status, dict):
        return status.get("state")
    if isinstance(status, str) and status:
        return status
    return None


def fetch_agents():
    """Return (agent list, core_ok) from `hc ls --json`."""
    if not HC:
        return [], False
    try:
        result = subprocess.run(
            [HC, "ls", "--json"],
            capture_output=True, text=True, timeout=4,
        )
        if result.returncode != 0:
            log("hc ls failed (%d): %s" % (result.returncode, (result.stderr or result.stdout).strip()[:160]))
            return [], False
        data = json.loads(result.stdout)
    except Exception as exc:
        log("hc ls error: %s" % exc)
        return [], False

    agents = []
    for term in data.get("terminals", []):
        if term.get("state") != "live":
            continue
        name = (term.get("agent") or term.get("app") or "").lower()
        state = status_word(term)
        if name in AGENT_KINDS or state:
            agents.append({
                "address": term.get("address"),
                "agent": name or "agent",
                "state": state or "idle",
                "title": term.get("title") or term.get("name") or "",
            })
    return agents, True


def format_arg(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def build_do_command(command, args):
    """Build the argv for `herdr-app do`, or raise ValueError."""
    if isinstance(command, str):
        tokens = shlex.split(command)
    else:
        tokens = list(command or [])
    if not tokens:
        raise ValueError("empty command")
    argv = [HERDR_APP, "do", *tokens]
    if args is None:
        args = {}
    if isinstance(args, str):
        raw = args.strip()
        args = json.loads(raw) if raw else {}
    if isinstance(args, dict):
        for key, value in args.items():
            if value is None:
                continue
            key = str(key).lstrip("-")
            if not key:
                continue
            argv += ["--" + key, format_arg(value)]
    elif isinstance(args, (list, tuple)):
        argv += [str(item) for item in args]
    else:
        raise ValueError("arguments must be a JSON object")
    return argv


def run_herdr_do(command, args, timeout=10):
    """Run `herdr-app do`; return (ok, message)."""
    try:
        argv = build_do_command(command, args)
    except Exception as exc:
        log("invalid command %r: %s" % (command, exc))
        return False, str(exc)

    log("run:", " ".join(shlex.quote(part) for part in argv[2:]))
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log("timeout running:", " ".join(argv[2:]))
        return False, "timeout"
    except Exception as exc:
        log("run failed:", exc)
        return False, str(exc)

    out = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    if result.returncode != 0:
        msg = (err or out or "exit %d" % result.returncode).replace("\n", " ")[:220]
        log("command failed (%d): %s" % (result.returncode, msg))
        return False, msg
    if out.startswith("{"):
        try:
            parsed = json.loads(out)
            if isinstance(parsed, dict) and parsed.get("error"):
                log("command error:", parsed["error"])
                return False, str(parsed["error"])
        except Exception:
            pass
    return True, out


# --------------------------------------------------------------------------
# Plugin event loop and renderer
# --------------------------------------------------------------------------
def parse_settings(event):
    payload = event.get("payload") or {}
    settings = payload.get("settings")
    if isinstance(settings, dict):
        return settings
    if isinstance(settings, str) and settings.strip():
        try:
            parsed = json.loads(settings)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def parse_index(value):
    try:
        index = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, min(99, index))


class HerdrPlugin:
    def __init__(self, ws):
        self.ws = ws
        self.lock = threading.RLock()
        self.instances = {}
        self.agents = []
        self.core_ok = None  # None = not polled yet, True/False = last poll result
        self.last_poll = 0.0

    # -- OpenDeck outgoing messages -------------------------------------
    def send(self, obj):
        try:
            self.ws.send_json(obj)
        except Exception as exc:
            log("send failed:", exc)

    def send_image(self, context, inst, image):
        if inst.get("last_image") == image:
            return
        inst["last_image"] = image
        self.send({
            "event": "setImage",
            "context": context,
            "payload": {"image": image, "state": 0},
        })

    def send_alert(self, context):
        self.send({"event": "showAlert", "context": context})

    # -- Rendering -------------------------------------------------------
    def render(self, context, inst):
        try:
            if inst["action"] == ACTION_AGENT:
                self.render_agent(context, inst)
            elif inst["action"] == ACTION_COMMAND:
                self.render_command(context, inst)
            elif inst["action"] == ACTION_KEY:
                self.render_key(context, inst)
        except Exception as exc:
            log("render %s failed: %s" % (inst.get("action"), exc))

    def render_command(self, context, inst):
        settings = inst.get("settings") or {}
        command = str(settings.get("command") or "terminal.copy").strip() or "terminal.copy"
        label = str(settings.get("label") or "").strip() or humanize_command(command)
        color = parse_color(settings.get("color")) or DEFAULT_COLOR
        image = static_svg(label, command, color)
        self.send_image(context, inst, image)

    def render_key(self, context, inst):
        settings = inst.get("settings") or {}
        keys = str(settings.get("keys") or "enter").strip() or "enter"
        label_override = str(settings.get("label") or "").strip()
        label = label_override or humanize_key(keys)
        color = parse_color(settings.get("color")) or DEFAULT_COLOR
        subtitle = keys if label_override or label.lower() != keys.lower() else "send key"
        image = static_svg(label, subtitle, color)
        self.send_image(context, inst, image)

    def render_agent(self, context, inst):
        settings = inst.get("settings") or {}
        index = parse_index(settings.get("index", 1))
        label = str(settings.get("label") or "").strip() or "A%d" % index
        with self.lock:
            agents = list(self.agents)
            core_ok = self.core_ok

        if core_ok is None:
            state = "loading"
            agent_name = ""
        elif not core_ok:
            state = "offline"
            agent_name = ""
        elif 0 <= index - 1 < len(agents):
            agent = agents[index - 1]
            state = str(agent.get("state") or "idle").lower()
            if state not in STATE_COLORS or state in ("empty", "loading", "offline"):
                state = "unknown"
            agent_name = agent.get("agent") or ""
        else:
            state = "empty"
            agent_name = ""
        image = agent_svg(label, state, agent_name)
        with self.lock:
            self.send_image(context, inst, image)

    # -- Polling ---------------------------------------------------------
    def poll_once(self):
        agents, ok = fetch_agents()
        with self.lock:
            changed = (agents != self.agents) or (ok != self.core_ok)
            self.agents = agents
            self.core_ok = ok
            self.last_poll = time.monotonic()
            targets = [
                (ctx, inst) for ctx, inst in self.instances.items()
                if inst.get("action") == ACTION_AGENT
            ]
        if changed:
            for ctx, inst in targets:
                self.render_agent(ctx, inst)

    def poll_loop(self):
        while not STOP.is_set():
            with self.lock:
                has_agent = any(
                    inst.get("action") == ACTION_AGENT
                    for inst in self.instances.values()
                )
            if has_agent:
                try:
                    self.poll_once()
                except Exception as exc:
                    log("poll failed: %s" % exc)
            WAKE.wait(POLL_SECONDS)
            WAKE.clear()
        log("poller stopped")

    # -- Incoming OpenDeck events ---------------------------------------
    def handle_event(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("event")
        context = event.get("context")
        action = event.get("action")
        if not isinstance(context, str) or not context:
            return

        if kind == "willAppear":
            if action not in ACTIONS:
                return
            settings = parse_settings(event)
            with self.lock:
                self.instances[context] = {
                    "action": action,
                    "context": context,
                    "device": event.get("device"),
                    "settings": settings,
                    "last_image": None,
                }
                inst = self.instances[context]
            self.render(context, inst)
            if action == ACTION_AGENT:
                WAKE.set()
            return

        if kind == "willDisappear":
            with self.lock:
                self.instances.pop(context, None)
            return

        if kind == "didReceiveSettings":
            settings = parse_settings(event)
            with self.lock:
                inst = self.instances.get(context)
                if inst is None:
                    if action not in ACTIONS:
                        return
                    inst = {
                        "action": action,
                        "context": context,
                        "device": event.get("device"),
                        "settings": settings,
                        "last_image": None,
                    }
                    self.instances[context] = inst
                else:
                    inst["settings"] = settings
                inst = dict(inst)
            self.render(context, inst)
            if inst.get("action") == ACTION_AGENT:
                WAKE.set()
            return

        if kind == "keyDown":
            settings = parse_settings(event)
            with self.lock:
                inst = self.instances.get(context)
                if inst is None:
                    if action not in ACTIONS:
                        return
                    inst = {
                        "action": action,
                        "context": context,
                        "device": event.get("device"),
                        "settings": settings,
                        "last_image": None,
                    }
                    self.instances[context] = inst
                elif settings:
                    inst["settings"] = settings
                snapshot = dict(inst)
            snapshot["settings"] = dict(snapshot.get("settings") or {})
            threading.Thread(
                target=self.handle_press,
                args=(context, snapshot),
                name="herdr-press",
                daemon=True,
            ).start()
            return

        if kind == "propertyInspectorDidAppear":
            return

        # keyUp, titleParametersDidChange, device events, etc. are ignored.

    # -- Key presses -----------------------------------------------------
    def handle_press(self, context, inst):
        action = inst.get("action")
        settings = inst.get("settings") or {}
        ok = False
        try:
            if action == ACTION_AGENT:
                index = parse_index(settings.get("index", 1))
                with self.lock:
                    count = len(self.agents)
                    core_ok = self.core_ok
                if core_ok is False:
                    log("press agent A%d: herdr-core unavailable" % index)
                    ok = False
                elif index > count:
                    log("press agent A%d: slot is empty (%d agent%s)" % (
                        index, count, "" if count == 1 else "s"))
                    ok = False
                else:
                    ok, _ = run_herdr_do("agent.select", {"index": index})

            elif action == ACTION_COMMAND:
                command = str(settings.get("command") or "terminal.copy").strip()
                args = settings.get("args")
                if args is None:
                    args = {}
                elif isinstance(args, str):
                    raw = args.strip()
                    try:
                        args = json.loads(raw) if raw else {}
                    except Exception as exc:
                        log("invalid args JSON: %s" % exc)
                        args = None
                        ok = False
                if args is not None:
                    ok, _ = run_herdr_do(command, args)

            elif action == ACTION_KEY:
                keys = str(settings.get("keys") or "enter").strip() or "enter"
                ok, _ = run_herdr_do("terminal.send_key", {"keys": keys})

            else:
                log("unknown action:", action)
        except Exception as exc:
            log("press failed:", exc)
            ok = False

        if not ok:
            self.send_alert(context)

    def shutdown(self):
        STOP.set()
        WAKE.set()


def parse_args(argv):
    opts = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-port", "-pluginUUID", "-registerEvent", "-info"):
            if i + 1 < len(argv):
                opts[arg[1:]] = argv[i + 1]
                i += 2
                continue
        i += 1
    return opts


def main():
    opts = parse_args(sys.argv[1:])
    try:
        port = int(opts.get("port", "0"))
    except ValueError:
        port = 0
    uuid = opts.get("pluginUUID", PLUGIN_ID)
    if not port:
        log("missing -port argument; cannot connect to OpenDeck")
        return 1

    ws = None
    for attempt in range(10):
        try:
            ws = WS("127.0.0.1", port)
            break
        except Exception as exc:
            if attempt == 0:
                log("websocket connect failed, retrying: %s" % exc)
            time.sleep(0.3)
    if ws is None:
        log("could not connect to OpenDeck websocket on port %d" % port)
        return 1

    def on_term(_signum, _frame):
        STOP.set()
        WAKE.set()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    plugin = HerdrPlugin(ws)
    try:
        ws.send_json({"event": "registerPlugin", "uuid": uuid})
        log("registered %s on port %d (herdr-app=%s, hc=%s)" % (uuid, port, HERDR_APP, HC))
        threading.Thread(target=plugin.poll_loop, name="herdr-poll", daemon=True).start()

        while not STOP.is_set():
            msg = ws.recv_text()
            if msg is None:
                log("OpenDeck closed the websocket")
                break
            try:
                event = json.loads(msg)
            except Exception:
                continue
            try:
                plugin.handle_event(event)
            except Exception as exc:
                log("event %r failed: %s" % (event.get("event") if isinstance(event, dict) else "?", exc))
    except SystemExit:
        pass
    except Exception as exc:
        log("fatal: %s" % exc)
    finally:
        plugin.shutdown()
        try:
            ws.close()
        except Exception:
            pass
        log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
