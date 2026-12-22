#!/usr/bin/env python3
"""
Q2 edge-case / negative tests -- Vinod Gundu, GITAM B.Tech CSE (final
year), Frugal Testing Generative AI role. AI use explicitly permitted.

test_replay.py proves the headline scenario (identical packet replayed
at +150 ms -> 409). This suite attacks every other check in the
gateway's validation order, because a replay defence is only as strong
as the checks around it:

  tampered body, original MAC        -> 401 (MAC is over raw bytes)
  tampered MAC header                 -> 401
  missing MAC header                  -> 401
  expired timestamp (validly signed)  -> 422 (freshness window)
  future timestamp beyond window      -> 422
  wrong nonce (validly signed)        -> 422 (nonce binding)
  unknown transaction id              -> 404
  identical replay                    -> 409 (headline, re-checked)
  RE-SIGNED nonce reuse (new amount,
    new timestamp, new valid MAC)     -> 409 (nonce itself is burned;
                                              fingerprint-only tracking
                                              would miss this)
  8 concurrent identical PUTs         -> exactly one 200, rest 409,
                                         mutation_count == 1 (the
                                         check-and-burn is atomic)
  rejected packets never mutate       -> mutation_count stays 0/1 and
                                         amount is unchanged after
                                         every rejection above

Standard library only (urllib + in-process gateway on an ephemeral
port), so it runs anywhere with no installs:

  python3 test_edge_cases.py
Exit code 0 = all checks passed.
"""

import hashlib
import hmac
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mock_server import Store, make_handler  # noqa: E402

SHARED_SECRET = os.environ.get(
    "FRUGAL_SHARED_SECRET", "demo-only-shared-secret-change-me"
).encode("utf-8")

PASSED = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASSED
    if not condition:
        raise AssertionError(f"FAIL: {name} {detail}")
    PASSED += 1
    print(f"  PASS  {name}" + (f"  ({detail})" if detail else ""))


def sign(raw_body: bytes, timestamp_us: int, salt: str) -> str:
    """Same construction as the gateway: HMAC-SHA512(body+ts+salt)."""
    message = raw_body + str(timestamp_us).encode("ascii") + salt.encode("ascii")
    return hmac.new(SHARED_SECRET, message, hashlib.sha512).hexdigest()


def request(base: str, method: str, path: str,
            body: bytes | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, Any, Any]:
    """One HTTP request; returns (status, parsed_json, headers)."""
    req = urllib.request.Request(base + path, data=body, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read() or b"{}"), resp.headers
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, json.loads(raw or b"{}"), exc.headers


def create_txn(base: str) -> tuple[str, str, str]:
    """POST a transaction; return (id, nonce, salt) from the headers."""
    status, _, headers = request(
        base, "POST", "/transactions",
        body=b'{"amount":1000,"currency":"INR"}',
        headers={"Content-Type": "application/json"})
    assert status == 201, f"setup POST failed: {status}"
    return (headers["X-Transaction-Id"], headers["X-Challenge-Nonce"],
            headers["X-Challenge-Salt"])


def signed_packet(nonce: str, salt: str, amount: int = 1500,
                  timestamp_us: int | None = None) -> tuple[bytes, dict[str, str]]:
    """Build a canonical raw body + signing headers, as a client would."""
    raw = json.dumps(
        {"challenge_nonce": nonce, "amount": amount, "status": "UPDATED"},
        separators=(",", ":"), sort_keys=True).encode("utf-8")
    ts = timestamp_us if timestamp_us is not None else time.time_ns() // 1000
    return raw, {"Content-Type": "application/json",
                 "X-Frugal-Timestamp-Us": str(ts),
                 "X-Frugal-Mac": sign(raw, ts, salt)}


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0),
                                 make_handler(Store(replay_protection=True)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Q2 edge-case tests against in-process gateway at {base}")
    try:
        # -- MAC integrity -------------------------------------------------
        txn, nonce, salt = create_txn(base)
        raw, headers = signed_packet(nonce, salt)
        tampered = raw.replace(b"1500", b"9999")  # amount changed post-signing
        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               tampered, headers)
        check("tampered body with original MAC -> 401", status == 401,
              f"got {status}")

        bad_mac = dict(headers, **{"X-Frugal-Mac": "0" * 128})
        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               raw, bad_mac)
        check("tampered MAC header -> 401", status == 401, f"got {status}")

        no_mac = {k: v for k, v in headers.items() if k != "X-Frugal-Mac"}
        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               raw, no_mac)
        check("missing MAC header -> 401", status == 401, f"got {status}")

        _, state, _ = request(base, "GET", f"/transactions/{txn}")
        check("rejected packets did not mutate state",
              state["mutation_count"] == 0 and state["amount"] == 1000,
              f"state={state}")

        # -- Freshness window (packets are validly signed) ------------------
        now_us = time.time_ns() // 1000
        raw_old, hdr_old = signed_packet(
            nonce, salt, timestamp_us=now_us - 60_000_000)  # 60 s old
        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               raw_old, hdr_old)
        check("expired timestamp, valid MAC -> 422", status == 422,
              f"got {status}")

        raw_future, hdr_future = signed_packet(
            nonce, salt, timestamp_us=now_us + 60_000_000)  # 60 s ahead
        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               raw_future, hdr_future)
        check("future timestamp beyond window -> 422", status == 422,
              f"got {status}")

        # -- Nonce binding ---------------------------------------------------
        raw_wrong, hdr_wrong = signed_packet("f" * 32, salt)  # not issued
        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               raw_wrong, hdr_wrong)
        check("wrong nonce, valid MAC -> 422", status == 422, f"got {status}")

        # -- Unknown transaction ---------------------------------------------
        raw_any, hdr_any = signed_packet(nonce, salt)
        status, _, _ = request(base, "PUT", "/transactions/txn-doesnotexist",
                               raw_any, hdr_any)
        check("unknown transaction id -> 404", status == 404, f"got {status}")

        # -- Legitimate packet, then both replay shapes -----------------------
        status, body, _ = request(base, "PUT", f"/transactions/{txn}",
                                  raw, headers)
        check("legitimate signed PUT -> 200, mutation_count 1",
              status == 200 and body["mutation_count"] == 1,
              f"got {status} {body}")

        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               raw, headers)  # byte-identical replay
        check("identical replay -> 409", status == 409, f"got {status}")

        # Re-signed reuse: same nonce, different amount, fresh timestamp,
        # therefore a different (valid) MAC. Only burning the nonce
        # itself -- not the packet fingerprint -- stops this.
        raw2, hdr2 = signed_packet(nonce, salt, amount=7777)
        assert hdr2["X-Frugal-Mac"] != headers["X-Frugal-Mac"]
        status, _, _ = request(base, "PUT", f"/transactions/{txn}",
                               raw2, hdr2)
        check("re-signed nonce reuse (new MAC) -> 409", status == 409,
              f"got {status}")

        _, state, _ = request(base, "GET", f"/transactions/{txn}")
        check("state mutated exactly once, amount is the first update",
              state["mutation_count"] == 1 and state["amount"] == 1500,
              f"state={state}")

        # -- Concurrency: identical packets racing -----------------------------
        txn2, nonce2, salt2 = create_txn(base)
        raw3, hdr3 = signed_packet(nonce2, salt2)
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(
                lambda _: request(base, "PUT", f"/transactions/{txn2}",
                                  raw3, hdr3)[0],
                range(8)))
        check("8 concurrent identical PUTs: exactly one wins",
              statuses.count(200) == 1 and statuses.count(409) == 7,
              f"statuses={sorted(statuses)}")
        _, state, _ = request(base, "GET", f"/transactions/{txn2}")
        check("concurrent race mutated state exactly once",
              state["mutation_count"] == 1, f"state={state}")
    finally:
        server.shutdown()

    print(f"\nAll {PASSED} edge-case checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
