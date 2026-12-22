#!/usr/bin/env python3
"""Local testbed server for Q1: HTTP page + WebSocket state stream.

Standard library only. The WebSocket server is implemented by hand
(RFC 6455 handshake + frame codec) so the testbed has zero install
dependencies and every byte of the protocol is explainable:

  handshake : Sec-WebSocket-Key -> SHA1(key + GUID) -> base64 accept
  frames    : FIN/opcode byte, length (7/16/64-bit), client frames are
              masked with a 4-byte key and must be unmasked; server
              frames are sent unmasked.

On connect the server pushes a short state sequence. The tile starts
gray ("loading"), the grid offset drifts, then the tile turns green
("active"). The automation intercepts this stream and injects
Fibonacci-scaled delay, so the page sees these messages late.

Run standalone:  python3 server.py [--port 8765]
Then open http://127.0.0.1:8765/ in a browser.
The Playwright script can also import start_server() and run it
in-process on an ephemeral port.
"""

import argparse
import base64
import hashlib
import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
INDEX_HTML = Path(__file__).with_name("index.html")

# State sequence pushed on connect. `offset` drifts so a test that
# hard-codes coordinates (instead of watching pixels) will miss.
# Server-side pacing (0.4s apart) only spaces the *sends*; the delay
# under test is injected later by the Playwright interceptor.
STATE_SEQUENCE = [
    {"type": "state", "seq": 0, "tile": "loading", "balance": "1000",
     "offset": {"x": 0, "y": 0}},
    {"type": "state", "seq": 1, "tile": "loading", "balance": "1000",
     "offset": {"x": 0, "y": 0}},
    {"type": "state", "seq": 2, "tile": "loading", "balance": "1100",
     "offset": {"x": 8, "y": 4}},
    {"type": "state", "seq": 3, "tile": "active", "balance": "1250",
     "offset": {"x": 24, "y": 12}},
    {"type": "state", "seq": 4, "tile": "active", "balance": "1250",
     "offset": {"x": 24, "y": 12}},
]
SEND_INTERVAL_S = 0.4


# --------------------------------------------------------------------------
# Minimal WebSocket framing (text, ping/pong, close)
# --------------------------------------------------------------------------

def ws_accept_key(client_key: str) -> str:
    """RFC 6455 accept value: base64(SHA1(client key + magic GUID))."""
    digest = hashlib.sha1((client_key + WS_GUID).encode()).digest()
    return base64.b64encode(digest).decode()


def encode_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """Server -> client frame: FIN set, never masked."""
    header = bytes([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header += bytes([length])
    elif length < 65536:
        header += bytes([126]) + struct.pack(">H", length)
    else:
        header += bytes([127]) + struct.pack(">Q", length)
    return header + payload


def read_exact(conn: socket.socket, n: int) -> bytes:
    """Read exactly ``n`` bytes or raise ConnectionError on close."""
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("socket closed")
        buf += chunk
    return buf


def read_frame(conn: socket.socket) -> tuple[int, bytes]:
    """Read one client frame. Returns (opcode, payload_bytes)."""
    first, second = read_exact(conn, 2)
    opcode = first & 0x0F
    masked = bool(second & 0x80)
    length = second & 0x7F
    if length == 126:
        length = struct.unpack(">H", read_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", read_exact(conn, 8))[0]
    mask = read_exact(conn, 4) if masked else b"\x00" * 4
    payload = bytearray(read_exact(conn, length)) if length else bytearray()
    if masked:  # client frames are always masked (RFC 6455 §5.3)
        for i in range(len(payload)):
            payload[i] ^= mask[i % 4]
    return opcode, bytes(payload)


class WebSocketConnection:
    """One upgraded connection; sends are lock-guarded because the
    state-pusher thread and the read loop (pong/update replies) can
    write concurrently, and interleaved frame bytes would corrupt
    the stream."""

    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self._send_lock = threading.Lock()

    def send_text(self, text: str) -> None:
        with self._send_lock:
            self.conn.sendall(encode_frame(text.encode()))

    def send_json(self, obj: dict) -> None:
        self.send_text(json.dumps(obj))


# --------------------------------------------------------------------------
# HTTP + upgrade handler
# --------------------------------------------------------------------------

class TestbedHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[server] {fmt % args}", flush=True)

    def do_GET(self) -> None:
        if self.path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
            self._handle_websocket()
        elif self.path in ("/", "/index.html"):
            body = INDEX_HTML.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def _handle_websocket(self) -> None:
        key = self.headers["Sec-WebSocket-Key"]
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", ws_accept_key(key))
        self.end_headers()
        self.close_connection = True

        ws = WebSocketConnection(self.connection)
        print("[server] websocket connected", flush=True)

        def push_sequence() -> None:
            for msg in STATE_SEQUENCE:
                try:
                    ws.send_json(msg)
                except OSError:
                    return
                print(f"[server] sent seq={msg['seq']} tile={msg['tile']} "
                      f"balance={msg['balance']} offset={msg['offset']}", flush=True)
                time.sleep(SEND_INTERVAL_S)

        threading.Thread(target=push_sequence, daemon=True).start()

        # Read loop: answer pings, log clicks, serve update requests.
        # A "request_update" gets a fresh valid state back; the test's
        # interceptor rewrites its balance to a corrupted value in
        # transit, which is how corruption enters through the stream.
        next_seq = len(STATE_SEQUENCE)
        try:
            while True:
                opcode, payload = read_frame(self.connection)
                if opcode == 0x8:          # close
                    self.connection.sendall(encode_frame(b"", opcode=0x8))
                    break
                if opcode == 0x9:          # ping -> pong
                    with ws._send_lock:
                        self.connection.sendall(encode_frame(payload, opcode=0xA))
                    continue
                if opcode != 0x1:          # only text frames are used
                    continue
                try:
                    msg = json.loads(payload.decode())
                except (ValueError, UnicodeDecodeError):
                    continue
                print(f"[server] received {msg}", flush=True)
                if msg.get("type") == "request_update":
                    ws.send_json({"type": "state", "seq": next_seq,
                                  "tile": "active", "balance": "1300",
                                  "offset": {"x": 24, "y": 12}})
                    print(f"[server] sent seq={next_seq} (update reply, "
                          f"balance=1300)", flush=True)
                    next_seq += 1
        except (ConnectionError, OSError):
            pass
        print("[server] websocket closed", flush=True)


def start_server(port: int = 0) -> tuple[ThreadingHTTPServer, int]:
    """Start the testbed in a thread. Returns (httpd, actual_port)."""
    httpd = ThreadingHTTPServer(("127.0.0.1", port), TestbedHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    httpd, port = start_server(args.port)
    print(f"Testbed at http://127.0.0.1:{port}/  (Ctrl+C to stop)", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        httpd.shutdown()


if __name__ == "__main__":
    main()
