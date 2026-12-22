#!/usr/bin/env python3
"""
Q2 client / replay test -- Vinod Gundu, GITAM B.Tech CSE (final year),
Frugal Testing Generative AI role. AI use explicitly permitted.

Flow (state is chained dynamically; nothing is hard-coded):
  1. POST /transactions            -> extract ID + nonce + salt + server
                                      timestamp from the RESPONSE HEADERS.
  2. Build the PUT body ONCE as raw bytes, sign it:
        X-Frugal-Mac = HMAC-SHA512(key = shared secret,
                                   msg = raw_body + timestamp_us + salt)
     where timestamp_us is a localized microsecond timestamp.
  3. PUT the signed packet.        -> expect 200.
  4. REPLAY ATTACK: exactly 150 ms after the first PUT completes, resend the
     IDENTICAL packet -- same raw bytes, same timestamp header, same MAC.
     The actual completion->replay interval is measured and logged.
  5. Assertion layer:
       - Replay rejected with 409/422  -> PASS (replay safety boundary holds)
       - Replay returns duplicated success (200/201) -> log a HIGH-RISK
         DATA-MUTATION VULNERABILITY alert and raise ReplayVulnerabilityError.
  6. GET the transaction and verify mutation_count == 1 (protected path):
     proof the replay did not mutate state a second time.

Usage:
  python3 test_replay.py --base-url http://127.0.0.1:8765
  python3 test_replay.py --base-url http://127.0.0.1:8766 --expect vulnerable
      (--expect vulnerable is only for the separated demo against a server
       started with --disable-replay-protection; the alert is still logged
       and raised, then caught here so the demo can report it cleanly.)

Exit code: 0 = expectation met, 1 = expectation violated / vulnerability
found in protected mode.
"""

import argparse
import hashlib
import hmac
import json
import logging
import os
import sys
import time

import requests

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("q2-replay-test")

SHARED_SECRET = os.environ.get(
    "FRUGAL_SHARED_SECRET", "demo-only-shared-secret-change-me"
).encode("utf-8")

REPLAY_DELAY_S = 0.150  # spec: replay within exactly 150 ms of PUT completion


class ReplayVulnerabilityError(RuntimeError):
    """Raised when a replayed packet is accepted a second time."""


def sign(raw_body: bytes, timestamp_us: int, salt: str) -> str:
    """HMAC-SHA512(raw body + microsecond timestamp + salt), hex digest."""
    message = raw_body + str(timestamp_us).encode("ascii") + salt.encode("ascii")
    return hmac.new(SHARED_SECRET, message, hashlib.sha512).hexdigest()


def run(base_url: str) -> dict:
    """Execute the full chain. Returns a result dict; raises
    ReplayVulnerabilityError if the replay is accepted."""
    session = requests.Session()

    # -- 1. POST: create transaction, extract state from response headers --
    post = session.post(f"{base_url}/transactions",
                        json={"amount": 1000, "currency": "INR"}, timeout=5)
    log.info("POST /transactions -> %s", post.status_code)
    assert post.status_code == 201, f"POST failed: {post.status_code} {post.text}"

    txn_id = post.headers["X-Transaction-Id"]          # ID from header (spec)
    nonce = post.headers["X-Challenge-Nonce"]          # server challenge token
    salt = post.headers["X-Challenge-Salt"]            # per-transaction salt
    server_ts_us = int(post.headers["X-Server-Timestamp-Us"])
    log.info("extracted from headers: id=%s nonce=%s... salt=%s... "
             "server_ts_us=%d", txn_id, nonce[:8], salt[:8], server_ts_us)

    # -- 2. Build the update packet ONCE (raw bytes are what gets signed) --
    update = {"challenge_nonce": nonce, "amount": 1500, "status": "UPDATED"}
    raw_body = json.dumps(update, separators=(",", ":"),
                          sort_keys=True).encode("utf-8")
    timestamp_us = time.time_ns() // 1000  # localized microsecond timestamp
    mac = sign(raw_body, timestamp_us, salt)
    headers = {
        "Content-Type": "application/json",
        "X-Frugal-Timestamp-Us": str(timestamp_us),
        "X-Frugal-Mac": mac,
    }
    log.info("signed packet: ts_us=%d mac=%s... body=%s",
             timestamp_us, mac[:16], raw_body.decode())

    # -- 3. First (legitimate) PUT -----------------------------------------
    url = f"{base_url}/transactions/{txn_id}"
    first = session.put(url, data=raw_body, headers=headers, timeout=5)
    put_completed_at = time.perf_counter()
    log.info("PUT (original) -> %s %s", first.status_code, first.text.strip())
    assert first.status_code == 200, \
        f"original PUT should succeed, got {first.status_code}"

    # -- 4. Replay: identical packet, exactly 150 ms after completion ------
    # Sleep only the remaining time so scheduling overhead does not push the
    # replay late; then measure the REAL interval and log it (never claim
    # 150.000 ms -- report what actually happened).
    remaining = REPLAY_DELAY_S - (time.perf_counter() - put_completed_at)
    if remaining > 0:
        time.sleep(remaining)
    replay_started_at = time.perf_counter()
    interval_ms = (replay_started_at - put_completed_at) * 1000.0
    # Same raw_body bytes object, same headers dict: byte-identical payload
    # with identical timestamp and identical X-Frugal-Mac.
    replay = session.put(url, data=raw_body, headers=headers, timeout=5)
    log.info("PUT (REPLAY, identical packet) -> %s %s",
             replay.status_code, replay.text.strip())
    log.info("measured replay interval: %.3f ms after PUT completion "
             "(target 150 ms, deviation %+.3f ms)",
             interval_ms, interval_ms - 150.0)

    # -- 5. Assertion layer --------------------------------------------------
    if replay.status_code in (409, 422):
        log.info("PASS: backend identified the replay and rejected it "
                 "with HTTP %s", replay.status_code)
    elif replay.status_code in (200, 201):
        alert = (
            "[HIGH-RISK DATA-MUTATION VULNERABILITY] Replay attack succeeded: "
            f"identical signed packet for transaction {txn_id} was accepted "
            f"twice (duplicate HTTP {replay.status_code}). The backend failed "
            "to enforce single-use nonce / replay protection, so a captured "
            "packet can re-apply a financial mutation. "
            f"Replay interval was {interval_ms:.3f} ms."
        )
        log.critical(alert)  # into the execution testing logs (spec)
        raise ReplayVulnerabilityError(alert)
    else:
        raise AssertionError(
            f"unexpected replay response: {replay.status_code} {replay.text}")

    # -- 6. State proof: mutation applied exactly once -----------------------
    state = session.get(url, timeout=5).json()
    log.info("final state: %s", state)
    assert state["mutation_count"] == 1, \
        f"mutation_count must be 1, got {state['mutation_count']}"

    return {"txn_id": txn_id, "interval_ms": interval_ms,
            "replay_status": replay.status_code, "state": state}


def main() -> int:
    parser = argparse.ArgumentParser(description="Q2 replay test client")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--expect", choices=["protected", "vulnerable"],
                        default="protected",
                        help="'vulnerable' only for the separated demo run "
                             "against --disable-replay-protection server")
    args = parser.parse_args()

    try:
        result = run(args.base_url.rstrip("/"))
    except ReplayVulnerabilityError:
        if args.expect == "vulnerable":
            log.info("DEMONSTRATION CONFIRMED: vulnerability alert was "
                     "raised as designed against the unprotected mock.")
            return 0
        log.critical("TEST FAILED: replay vulnerability present.")
        return 1

    if args.expect == "vulnerable":
        log.error("expected the unprotected mock to accept the replay, "
                  "but it was rejected -- demo setup is wrong")
        return 1
    log.info("RESULT: PASS (replay rejected, interval %.3f ms)",
             result["interval_ms"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
