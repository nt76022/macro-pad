#!/usr/bin/python3
"""OpenDeck device plugin for the Pico W RGB Keypad Base (host side).

Registers a 4x4 device ("hp-pico") with OpenDeck and owns the Pico serial
port directly; no helper daemon is involved:

  OpenDeck setImage      -> average image colour -> Pico LED (L command)
  OpenDeck setBrightness -> Pico brightness (B command)
  Pico key press/release -> OpenDeck keyDown / keyUp
  Heartbeat              -> H command every second (keeps Pico in host mode)

OpenDeck launches bin/pico-pad-plugin inside its Flatpak sandbox; that wrapper
re-execs this file on the host with /usr/bin/python3 (PIL + pyserial).
"""

import base64
import io
import json
import os
import signal
import socket
import struct
import sys
import threading
import time

import serial
from serial.tools import list_ports

DEVICE_ID = "hp-pico"
DEVICE_NAME = "Pico RGB Keypad"
DEVICE_ROWS = 4
DEVICE_COLS = 4
NUM_KEYS = DEVICE_ROWS * DEVICE_COLS
VID, PID = 0x2E8A, 0x0005
SERIAL_PORT = os.environ.get("PICO_PAD_PORT")
STOP = threading.Event()


def log(*args):
    print("[pico-pad]", *args, flush=True)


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
        self.send_text(json.dumps(obj))

    def recv_text(self):
        """Return next text message, or None on close."""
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
# OpenDeck key images -> LED colours
# --------------------------------------------------------------------------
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
        log("image decode failed: %s" % e)
        return (0, 0, 0)


# --------------------------------------------------------------------------
# Direct serial link to the Pico
# --------------------------------------------------------------------------
def find_port():
    if SERIAL_PORT:
        return SERIAL_PORT
    try:
        for p in list_ports.comports():
            if p.vid == VID and p.pid == PID:
                return p.device
    except Exception:
        pass
    for cand in ("/dev/ttyACM0", "/dev/ttyACM1"):
        if os.path.exists(cand):
            return cand
    return None


class PadLink(threading.Thread):
    def __init__(self, send_event):
        super().__init__(name="pico-serial", daemon=True)
        self.send_event = send_event
        self.lock = threading.Lock()
        self.wlock = threading.Lock()
        self.ser = None
        self.port = None
        self.leds = [(0, 0, 0)] * NUM_KEYS
        self.brightness = 0.6
        self.last_open_log = 0.0

    def _write(self, line):
        with self.wlock:
            if self.ser is None:
                return False
            try:
                self.ser.write((line + "\n").encode())
                return True
            except Exception as e:
                log("serial write failed: %s" % e)
                try:
                    self.ser.close()
                except Exception:
                    pass
                self.ser = None
                return False

    def _init_pad(self):
        # Host mode, no firmware rainbow: OpenDeck owns all 16 LEDs.
        self._write("S 1")
        self._write("A 0")
        self._write("B %.3f" % self.brightness)
        with self.lock:
            leds = list(self.leds)
        for v, rgb in enumerate(leds):
            self._write("L %d %d %d %d" % (v, rgb[0], rgb[1], rgb[2]))

    def _open(self):
        port = find_port()
        if not port:
            now = time.monotonic()
            if now - self.last_open_log > 5.0:
                self.last_open_log = now
                log("no Pico serial port found (waiting)")
            return False
        try:
            self.ser = serial.Serial(port, 115200, timeout=0, write_timeout=1)
        except Exception as e:
            self.ser = None
            now = time.monotonic()
            if now - self.last_open_log > 5.0:
                self.last_open_log = now
                log("cannot open %s: %s" % (port, e))
            return False
        self.port = port
        log("serial connected: %s" % port)
        self._init_pad()
        return self.ser is not None

    def _close(self):
        with self.wlock:
            if self.ser is not None:
                try:
                    self.ser.close()
                except Exception:
                    pass
                self.ser = None
                log("serial disconnected")

    def set_led(self, v, rgb):
        if not (0 <= v < NUM_KEYS):
            return
        rgb = tuple(max(0, min(255, int(x))) for x in rgb)
        with self.lock:
            self.leds[v] = rgb
        self._write("L %d %d %d %d" % (v, rgb[0], rgb[1], rgb[2]))

    def set_all(self, rgb):
        rgb = tuple(max(0, min(255, int(x))) for x in rgb)
        with self.lock:
            self.leds = [rgb] * NUM_KEYS
            leds = list(self.leds)
        for v, c in enumerate(leds):
            self._write("L %d %d %d %d" % (v, c[0], c[1], c[2]))

    def set_brightness(self, pct):
        value = max(0.0, min(1.0, float(pct) / 100.0))
        self.brightness = value
        self._write("B %.3f" % value)

    def shutdown(self):
        self._write("R")
        self._close()

    def run(self):
        next_beat = 0.0
        while not STOP.is_set():
            if self.ser is None:
                if not self._open():
                    time.sleep(0.5)
                    continue
                next_beat = 0.0

            try:
                line = self.ser.readline()
            except Exception as e:
                log("serial read failed: %s" % e)
                self._close()
                continue

            if line:
                text = line.decode(errors="replace").strip()
                if text == "READY":
                    log("pad ready")
                    self._init_pad()
                elif text.startswith("K "):
                    parts = text.split()
                    if len(parts) >= 3:
                        try:
                            v = int(parts[1])
                            pressed = parts[2] == "1"
                        except ValueError:
                            continue
                        if 0 <= v < NUM_KEYS:
                            self.send_event("keyDown" if pressed else "keyUp",
                                            {"device": DEVICE_ID, "position": v})
            else:
                time.sleep(0.01)

            now = time.monotonic()
            if now >= next_beat:
                next_beat = now + 1.0
                self._write("H")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def parse_args(argv):
    opts = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-port", "-pluginUUID", "-registerEvent", "-info"):
            opts[a.lstrip("-")] = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
        else:
            i += 1
    return opts


def main():
    opts = parse_args(sys.argv[1:])
    port = int(opts.get("port", "0"))
    uuid = opts.get("pluginUUID", "com.herdr.pico.sdPlugin")
    if not port:
        log("missing -port argument; cannot connect to OpenDeck")
        return 1

    ws = None
    for attempt in range(10):
        try:
            ws = WS("127.0.0.1", port)
            break
        except Exception as e:
            log("websocket connect failed (%d/10): %s" % (attempt + 1, e))
            time.sleep(0.3)
    if ws is None:
        return 1

    def on_term(signum, frame):
        STOP.set()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    link = PadLink(lambda event, payload: ws.send_json({"event": event, "payload": payload}))
    try:
        ws.send_json({"event": "registerPlugin", "uuid": uuid})
        log("registered plugin %s on port %d" % (uuid, port))

        ws.send_json({
            "event": "registerDevice",
            "payload": {
                "id": DEVICE_ID,
                "name": DEVICE_NAME,
                "rows": DEVICE_ROWS,
                "columns": DEVICE_COLS,
                "encoders": 0,
                "touchpoints": 0,
                "infobars": 0,
                "type": 0,
            },
        })
        log("registered device %s (%dx%d)" % (DEVICE_ID, DEVICE_ROWS, DEVICE_COLS))

        link.start()

        while not STOP.is_set():
            msg = ws.recv_text()
            if msg is None:
                log("OpenDeck closed the websocket")
                break
            try:
                event = json.loads(msg)
            except Exception:
                continue
            ev = event.get("event")
            if ev == "setImage":
                if event.get("device") != DEVICE_ID:
                    continue
                if event.get("controller") not in (None, "Keypad"):
                    continue
                pos = event.get("position")
                image = event.get("image")
                if pos is None:
                    link.set_all((0, 0, 0))
                    continue
                try:
                    v = int(pos)
                except (TypeError, ValueError):
                    continue
                if not (0 <= v < NUM_KEYS):
                    continue
                link.set_led(v, average_image_color(image) if image else (0, 0, 0))
            elif ev == "setBrightness":
                if event.get("device") != DEVICE_ID:
                    continue
                try:
                    link.set_brightness(int(event.get("brightness", 60)))
                except (TypeError, ValueError):
                    pass
            elif ev in ("deviceDidConnect", "deviceDidDisconnect"):
                log("%s: %s" % (ev, event.get("device")))
    except SystemExit:
        pass
    except Exception as e:
        log("fatal: %s" % e)
    finally:
        STOP.set()
        link.shutdown()
        if ws is not None:
            ws.close()
        log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
