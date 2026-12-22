# Q2 — Cryptographic Replay Testing, Stateful Nonces & Hash-Chain API Chaining (4 points)

**Vinod Gundu** · final-year B.Tech CSE, GITAM University, Visakhapatnam ·
Frugal Testing Generative AI role. AI use is explicitly permitted for this
assignment; the code is deliberately small and explainable.

Public mock gateways (e.g. Restful Booker) do not issue challenge nonces,
validate HMAC headers, or enforce replay protection, so — as the assignment
directs — this is a **localized mock gateway** plus a client that chains
state dynamically across requests. Nothing is hard-coded: every ID, nonce,
salt, and timestamp comes from the previous response.

## Files

| File | Purpose |
|---|---|
| `mock_server.py` | Mock gateway. **Python standard library only** (`http.server`) — no Flask. |
| `test_replay.py` | Client/test: POST → extract header state → sign → PUT → replay at +150 ms → assert. Uses `requests`. |
| `test_edge_cases.py` | 14 negative/edge checks (stdlib only): tampered MAC/body, expired/future timestamp, wrong nonce, unknown id, re-signed nonce reuse, 8-way concurrent replay. |
| `run_demo.py` | Runs all three paths (protected + vulnerable demo + edge cases) on ephemeral ports, writes `run_log.txt`. |
| `run_log.txt` | Captured real execution of all three paths. |

## Protocol

1. **POST `/transactions`** → `201 Created` with state in **response
   headers**: `X-Transaction-Id`, `X-Challenge-Nonce` (single-use, stateful),
   `X-Challenge-Salt`, `X-Server-Timestamp-Us`.
2. **PUT `/transactions/{id}`** — body built **once** as raw bytes
   (canonical JSON, contains the challenge nonce), signed as:

   ```
   X-Frugal-Mac = HMAC-SHA512(key = shared secret,
                              msg = raw_body_bytes
                                    + str(timestamp_us)   # localized µs timestamp
                                    + salt)               # server-issued salt
   X-Frugal-Timestamp-Us = timestamp_us
   ```

   The MAC is over the **raw bytes**, not a re-serialised object — any
   whitespace/key-order change would (correctly) break the signature.
3. **Replay attack** — exactly **150 ms after the first PUT completes**, the
   client resends the **identical packet**: same raw bytes, same timestamp
   header, same `X-Frugal-Mac`. The *measured* interval is logged (never
   rounded to a claimed 150.000 ms).
4. **Assertion layer** — replay rejected with **409 Conflict** (422 also
   accepted as documented rejection) ⇒ PASS. A duplicated success
   (200/201) ⇒ the client logs a **CRITICAL
   `[HIGH-RISK DATA-MUTATION VULNERABILITY]`** alert into the execution logs
   and raises `ReplayVulnerabilityError`.
5. **State proof** — `GET /transactions/{id}` must show
   `mutation_count == 1`: the replay did not mutate state twice.

### Why the server rejects the replay (and why freshness alone can't)

The replay arrives 150 ms later, so its timestamp is still *fresh* and its
MAC is still *valid* — timestamp windows and signatures alone cannot stop
it. What stops it is **single-use state**: the server records the consumed
packet fingerprint (the MAC itself — identical body+timestamp+salt
necessarily produce the identical MAC) under a lock, so the check-and-burn
is atomic even under concurrent replays. Server check order: exists (404) →
timestamp freshness ±10 s (422) → MAC, constant-time `hmac.compare_digest`
(401) → nonce match (422) → **replay check (409)** → apply mutation once.

## Run it

```bash
python3 run_demo.py            # all three paths, writes run_log.txt
python3 test_edge_cases.py     # just the 14 edge cases (stdlib only)

# or manually:
python3 mock_server.py --port 8765
python3 test_replay.py --base-url http://127.0.0.1:8765
```

Shared secret: env `FRUGAL_SHARED_SECRET` (demo default in code; in
production it would come from a KMS/secret manager, never source control).

## Vulnerability demonstration (clearly separated)

```bash
python3 mock_server.py --port 8766 --disable-replay-protection   # or env DISABLE_REPLAY_PROTECTION=1
python3 test_replay.py --base-url http://127.0.0.1:8766 --expect vulnerable
```

This flag disables **only** the replay check (MAC/nonce/freshness still
run), modelling a backend that validates signatures but forgets single-use
nonce state. The identical packet then succeeds twice
(`mutation_count` reaches 2) and the client raises/logs the high-risk
alert. `--expect vulnerable` merely lets the demo harness catch that
expected alert and report it cleanly; without it, the client exits
non-zero, as a real CI gate should. **Never run a real gateway in this
mode.**

## Architecture

```mermaid
sequenceDiagram
    participant C as Client (test_replay.py)
    participant G as Mock gateway (mock_server.py)
    C->>G: POST /transactions
    G-->>C: 201 + headers: id, challenge nonce, salt, server ts (µs)
    Note over C: build body ONCE as raw bytes<br/>MAC = HMAC-SHA512(secret, body + ts_µs + salt)
    C->>G: PUT /transactions/{id} (signed packet)
    G->>G: exists? fresh ±10s? MAC (constant-time)?<br/>nonce match? nonce not consumed?
    G-->>C: 200, mutation_count=1, nonce burned
    Note over C: wait exactly 150 ms from PUT completion
    C->>G: PUT identical packet (same bytes, ts, MAC) — REPLAY
    alt replay protection on
        G-->>C: 409 Conflict (nonce already consumed)
        C->>G: GET state -> mutation_count == 1 ✅ PASS
    else protection disabled (demo only)
        G-->>C: 200 duplicate success, mutation_count=2
        Note over C: CRITICAL high-risk alert logged + raised
    end
```

## Test report (measured, `run_log.txt`)

Fresh execution of `python3 run_demo.py` (all paths exit 0):

| Path | Scenario | Measured | Verdict |
|---|---|---|---|
| A — protected | identical replay at +150 ms | rejected **409** `replay detected: nonce already consumed`; interval **150.112 ms** (deviation +0.112 ms); final `mutation_count == 1` | ✅ PASS |
| B — vulnerable demo | same packet, protection disabled | duplicate **200**, `mutation_count == 2`; interval **150.152 ms**; **CRITICAL `[HIGH-RISK DATA-MUTATION VULNERABILITY]`** alert logged and raised | ✅ demonstrated |
| C — edge cases | 14 negative/concurrency checks | **14/14 pass** (table below) | ✅ |

Edge-case detail (`test_edge_cases.py`, each packet otherwise valid):

| Attack / fault | Expected | Got |
|---|---|---|
| Body tampered after signing (amount 1500→9999) | 401 | 401 ✅ |
| MAC header tampered / missing | 401 | 401 ✅ |
| Expired timestamp (−60 s), valid MAC | 422 | 422 ✅ |
| Future timestamp (+60 s), valid MAC | 422 | 422 ✅ |
| Wrong nonce, valid MAC | 422 | 422 ✅ |
| Unknown transaction id | 404 | 404 ✅ |
| Identical replay | 409 | 409 ✅ |
| **Re-signed nonce reuse** (new amount/ts/MAC) | 409 | 409 ✅ |
| 8 concurrent identical PUTs | exactly one 200 | 1×200, 7×409, `mutation_count == 1` ✅ |
| State after every rejection | unmutated | `mutation_count` 0 before, 1 after, amount = first update ✅ |

## Design decisions

- **State in response headers, chained dynamically.** ID, nonce, salt
  and server timestamp are extracted from the POST response headers —
  nothing is hard-coded, so the test survives any gateway that issues
  fresh state per transaction (the hash-chain requirement).
- **MAC over raw bytes, body built once.** Re-serialising JSON before
  verifying would let whitespace/key-order differences pass or fail
  spuriously; signing the exact wire bytes is what real gateways do.
- **Burn the nonce, not just the fingerprint** (see Protocol above) —
  the difference between stopping a captured packet and stopping
  nonce reuse generally.
- **Check order is deliberate:** cheap existence/freshness checks
  first, constant-time MAC comparison before nonce disclosure, replay
  check last so a replayed-but-tampered packet is reported as an
  integrity failure, not masked as a replay.
- **Measured timing, never claimed timing.** The 150 ms interval is
  scheduled from PUT completion and the actual deviation is logged
  (+0.112 ms / +0.152 ms above) instead of asserting a fictional
  exact 150.000 ms.
- **The vulnerable mode disables exactly one check.** MAC, freshness
  and nonce binding still run, isolating replay protection as the
  single variable between Path A and Path B.

## Limitations (honest)

- In-memory, single-process mock: nonce state would live in a shared store
  (e.g. Redis with atomic SET-NX + TTL) behind a real multi-instance
  gateway; the lock here models that atomicity locally.
- The 150 ms timing is measured client-side from PUT completion to replay
  dispatch on loopback; on a real network, jitter makes "exactly 150 ms"
  a target with measured deviation — which is why the actual interval is
  logged rather than asserted as exact.
- HMAC key management, TLS, and client authentication are out of scope for
  the mock; the demo secret must never be reused anywhere real.
