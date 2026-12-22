#!/usr/bin/env python3
"""
Q2 mock gateway -- Cryptographic Replay Testing, Stateful Nonces & Hash-Chain
API Chaining (Frugal Testing, Generative AI role).

Author: Vinod Gundu (final-year B.Tech CSE, GITAM University).
AI use is explicitly permitted for this assignment; this code is kept small and
explainable so every line can be defended in an interview.

Why a local mock?  Public playgrounds (e.g. Restful Booker) do not issue
challenge nonces, validate HMAC headers, or enforce replay protection, so the
assignment allows/requires a localized test server.  This one uses ONLY the
Python standard library (http.server) -- no Flask, no installs.

Protocol implemented here
-------------------------
1. POST /transactions
   -> 201 Created
      Headers: X-Transaction-Id, X-Challenge-Nonce, X-Challenge-Salt,
               X-Server-Timestamp-Us, Location
      The nonce is single-use state held by the server ("stateful nonce").

2. PUT /transactions/{id}
   Headers: X-Frugal-Mac, X-Frugal-Timestamp-Us
   Body:    raw JSON bytes (must contain the issued "challenge_nonce")
   MAC:     HMAC-SHA512(key   = shared secret,
                        msg   = raw_body_bytes
                                + str(timestamp_us).encode("ascii")
                                + salt.encode("ascii"))   -> hex digest
   Server checks, in order:
     a. transaction exists                     -> else 404
     b. timestamp is fresh (within +/-10 s)    -> else 422 (stale packet)
     c. MAC matches (constant-time compare)    -> else 401
     d. nonce is the one issued for this txn   -> else 422
     e. nonce not already consumed             -> else 409 Conflict (REPLAY)
   On success the nonce itself is burned and the mutation is applied
   exactly once (mutation_count increments). Burning the NONCE (not
   just the packet fingerprint) matters: a re-signed packet that
   reuses the nonce with a fresh timestamp and a different amount has
   a different MAC, so fingerprint-only tracking would wave it
   through as a second mutation. test_edge_cases.py proves both the
   identical replay and the re-signed nonce reuse are rejected.

3. GET /transactions/{id}  -> current state (lets the test prove the replay
   did not mutate the record a second time).

Vulnerability demonstration mode (clearly separated, OFF by default):
   --disable-replay-protection   (or env DISABLE_REPLAY_PROTECTION=1)
   skips step (e) only.  MAC/nonce validation still runs, so the ONLY thing
   removed is replay defence -- the identical packet then succeeds twice and
   the client must raise its high-risk alert.  Never use this mode for real.

Shared secret: env FRUGAL_SHARED_SECRET, default is a demo-only value.
In production the secret would come from a KMS/secret manager, never source.
"""

import argparse
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SHARED_SECRET = os.environ.get(
    "FRUGAL_SHARED_SECRET", "demo-only-shared-secret-change-me"
).encode("utf-8")

FRESHNESS_WINDOW_US = 10_000_000  # +/-10 seconds, in microseconds


def compute_mac(raw_body: bytes, timestamp_us: int, salt: str) -> str:
    """HMAC-SHA512 over raw body + microsecond timestamp + salt (hex)."""
    message = raw_body + str(timestamp_us).encode("ascii") + salt.encode("ascii")
    return hmac.new(SHARED_SECRET, message, hashlib.sha512).hexdigest()


class Store:
    """In-memory state. A lock guards it because ThreadingHTTPServer serves
    each request on its own thread; the check-and-burn of a nonce must be
    atomic or two simultaneous replays could both pass step (e)."""

    def __init__(self, replay_protection: bool) -> None:
        self.replay_protection = replay_protection
        self.lock = threading.Lock()
        self.transactions: dict[str, dict[str, Any]] = {}


def make_handler(store: Store) -> type[BaseHTTPRequestHandler]:
    """Build a request-handler class bound to ``store`` (closure, so
    tests can run several isolated gateways in one process)."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        # Quieter, single-line request log to stderr.
        def log_message(self, fmt: str, *args: object) -> None:
            print(f"[server] {self.command} {self.path} -> {fmt % args}",
                  flush=True)

        def _send_json(self, status: int, payload: dict[str, Any],
                       extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length else b""

        # ---- POST /transactions : create + issue challenge -------------
        def do_POST(self) -> None:
            if self.path != "/transactions":
                return self._send_json(404, {"error": "not found"})
            raw = self._read_body()
            try:
                data = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return self._send_json(400, {"error": "invalid JSON"})

            txn_id = "txn-" + uuid.uuid4().hex[:16]
            nonce = secrets.token_hex(16)   # 128-bit single-use challenge
            salt = secrets.token_hex(16)    # per-transaction MAC salt
            server_ts_us = time.time_ns() // 1000

            with store.lock:
                store.transactions[txn_id] = {
                    "id": txn_id,
                    "amount": data.get("amount"),
                    "currency": data.get("currency", "INR"),
                    "status": "CREATED",
                    "nonce": nonce,
                    "salt": salt,
                    "used_fingerprints": set(),
                    "nonce_consumed": False,
                    "mutation_count": 0,
                }

            self._send_json(
                201,
                {"id": txn_id, "status": "CREATED",
                 "challenge_nonce": nonce},
                extra_headers={
                    "X-Transaction-Id": txn_id,
                    "X-Challenge-Nonce": nonce,
                    "X-Challenge-Salt": salt,
                    "X-Server-Timestamp-Us": str(server_ts_us),
                    "Location": f"/transactions/{txn_id}",
                },
            )

        # ---- PUT /transactions/{id} : signed update --------------------
        def do_PUT(self) -> None:
            prefix = "/transactions/"
            if not self.path.startswith(prefix):
                return self._send_json(404, {"error": "not found"})
            txn_id = self.path[len(prefix):]
            raw = self._read_body()  # exact bytes; MAC is over these bytes

            with store.lock:
                txn = store.transactions.get(txn_id)
                if txn is None:
                    return self._send_json(404, {"error": "unknown transaction"})

                # (b) freshness of the client's microsecond timestamp
                ts_header = self.headers.get("X-Frugal-Timestamp-Us", "")
                try:
                    ts_us = int(ts_header)
                except ValueError:
                    return self._send_json(
                        422, {"error": "missing/invalid X-Frugal-Timestamp-Us"})
                now_us = time.time_ns() // 1000
                if abs(now_us - ts_us) > FRESHNESS_WINDOW_US:
                    return self._send_json(422, {"error": "stale timestamp"})

                # (c) MAC validation, constant-time comparison
                presented_mac = self.headers.get("X-Frugal-Mac", "")
                expected_mac = compute_mac(raw, ts_us, txn["salt"])
                if not hmac.compare_digest(presented_mac, expected_mac):
                    return self._send_json(401, {"error": "invalid X-Frugal-Mac"})

                # (d) body must carry the nonce issued for this transaction
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    return self._send_json(400, {"error": "invalid JSON"})
                if data.get("challenge_nonce") != txn["nonce"]:
                    return self._send_json(422, {"error": "nonce mismatch"})

                # (e) REPLAY CHECK: has this nonce already been spent?
                # Two attack shapes land here:
                #   * identical replay -- same bytes/timestamp/MAC, still
                #     "fresh" at +150 ms, so freshness cannot stop it;
                #   * re-signed reuse -- same nonce, new timestamp and
                #     amount, hence a NEW valid MAC. Fingerprint-only
                #     tracking would miss this; burning the nonce itself
                #     catches both. (The fingerprint set is kept as
                #     defence-in-depth / audit of packets seen.)
                # The check-and-burn runs under store.lock, so concurrent
                # replays cannot both pass: exactly one wins.
                fingerprint = presented_mac
                if store.replay_protection and (
                        txn["nonce_consumed"]
                        or fingerprint in txn["used_fingerprints"]):
                    return self._send_json(409, {
                        "error": "replay detected: nonce already consumed",
                        "id": txn_id,
                        "mutation_count": txn["mutation_count"],
                    })

                # Apply the mutation exactly once and burn the nonce.
                txn["nonce_consumed"] = True
                txn["used_fingerprints"].add(fingerprint)
                txn["amount"] = data.get("amount", txn["amount"])
                txn["status"] = data.get("status", "UPDATED")
                txn["mutation_count"] += 1
                result = {"id": txn_id, "status": txn["status"],
                          "amount": txn["amount"],
                          "mutation_count": txn["mutation_count"]}

            self._send_json(200, result)

        # ---- GET /transactions/{id} : inspect state --------------------
        def do_GET(self) -> None:
            prefix = "/transactions/"
            if not self.path.startswith(prefix):
                return self._send_json(404, {"error": "not found"})
            txn_id = self.path[len(prefix):]
            with store.lock:
                txn = store.transactions.get(txn_id)
                if txn is None:
                    return self._send_json(404, {"error": "unknown transaction"})
                snapshot = {k: txn[k] for k in
                            ("id", "amount", "currency", "status",
                             "mutation_count")}
            self._send_json(200, snapshot)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Q2 mock gateway")
    parser.add_argument("--port", type=int, default=8765,
                        help="port to bind (0 = pick a free ephemeral port)")
    parser.add_argument("--disable-replay-protection", action="store_true",
                        help="VULNERABILITY DEMO ONLY: accept replayed packets")
    args = parser.parse_args()

    protection = not (
        args.disable_replay_protection
        or os.environ.get("DISABLE_REPLAY_PROTECTION") == "1"
    )
    store = Store(replay_protection=protection)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(store))

    mode = "PROTECTED (replay -> 409)" if protection else \
        "!!! VULNERABLE DEMO MODE: replay protection DISABLED !!!"
    print(f"[server] listening on http://127.0.0.1:{server.server_address[1]}"
          f"  mode={mode}", flush=True)
    # Machine-readable line so run_demo.py can discover an ephemeral port.
    print(f"PORT={server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
