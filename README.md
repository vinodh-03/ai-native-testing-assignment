# AI-Native Testing — Canvas, Crypto Replay & Shadow DOM

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-Chromium-2EAD33?logo=playwright&logoColor=white)
![WebSocket](https://img.shields.io/badge/WebSocket-RFC%206455-010101)
![HMAC](https://img.shields.io/badge/HMAC-SHA512-orange)
![Accessibility](https://img.shields.io/badge/Accessibility-Tree-blue)
![Tests](https://img.shields.io/badge/tests-43%20passing-brightgreen)

**By [Vinod Gundu](https://github.com/vinodh-03)** · Final-year B.Tech CSE, GITAM University, Visakhapatnam
Generative AI assignment — Frugal Testing / BuildNexTech. AI tools were explicitly permitted for this assignment; the code is kept small and explainable so I can defend every line in an interview.

> **Testing what the happy path can't see.** Each problem removes one surface ordinary test automation relies on — the DOM, the assumption that a validly signed request is legitimate, and page-JavaScript visibility itself. The fix in all three: stop asserting on the convenient surface, start asserting on the real one.

## At a glance

| Problem | What breaks naive automation | My approach | Measured result |
|---|---|---|---|
| [Q1 — Canvas + WebSocket](q1_canvas_websocket/README.md) | No DOM to select; coordinates drift; stream delay grows; corrupted balance `1e+7` is valid JS | Playwright WebSocket interception, Fibonacci delay, rAF pixel engine, circuit breaker | Delays `[1000,1000,2000,3000,5000,8000]` ms exact · hover→drag→click **48–63 ms** · 10/10 unit tests |
| [Q2 — Crypto replay](q2_crypto_replay/README.md) | A packet replayed at +150 ms is still fresh *and* validly signed | HMAC-SHA512 + single-use nonce burned under lock | Replay rejected **409** at **150.1 ms**, `mutation_count == 1` · 14/14 edge cases |
| [Q3 — Sealed shadow DOM](q3_shadow_dom/README.md) | `host.shadowRoot` is `null`; obfuscated classes regenerate | Role/state-scored traversal, sealed-boundary reporting, CDP accessibility escalation | **19/19 Node tests** · sealed boundary correctly reported in real Chromium |

## Q1 — Dynamic canvas state drifts & async race interception

A live canvas tile streams state over WebSocket. I intercept the socket in Playwright, inject a dynamically scaling Fibonacci delay (1s × step, capped at 8s), poll painted pixels with `requestAnimationFrame` until the tile turns from gray (loading) to green (active), then fire hover → drag 15px → click inside a 100 ms budget. A circuit breaker recalibrates when coordinates drift, and an in-transit corrupted balance (`1e+7`) must trip the frontend exception boundary instead of silently corrupting state.

```mermaid
flowchart LR
    S[Canvas testbed server<br/>hand-written RFC 6455] -->|WebSocket stream| I[Playwright route_web_socket<br/>Fibonacci delay + corruption]
    I --> C[HTML5 canvas tile]
    C --> P[rAF pixel polling<br/>gray to green]
    P --> B{Drift or stale frame?}
    B -->|yes| R[Circuit breaker<br/>recalibrate offsets]
    R --> P
    B -->|no| A[Hover, drag 15px, click<br/>48-63 ms measured]
```

| Check | Result |
|---|---|
| Delay schedule | `[1000, 1000, 2000, 3000, 5000, 8000]` ms — exact |
| Circuit breaker | Tripped at 21.9 px drift, recalibrated to 3.8 px |
| Interaction chain | 48–63 ms over 3 runs (budget 100 ms) |
| Corrupted balance `1e+7` | Exception boundary tripped, last good balance `1250` kept |

![Canvas after click](q1_canvas_websocket/after_click.png)
![Exception boundary](q1_canvas_websocket/error_boundary.png)

## Q2 — Cryptographic replay, stateful nonces & hash-chain chaining

Public mock APIs don't issue nonces or HMAC challenges, so I built a local gateway: POST returns a transaction id, nonce, salt and timestamp in headers; the client PUTs an update signed with `X-Frugal-Mac` = HMAC-SHA512 over the raw body + microsecond timestamp + salt. Then the identical packet is replayed within exactly 150 ms. Freshness and signature checks both pass a replay — only burning the single-use nonce under a lock stops it.

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Local gateway
    C->>G: POST /transactions
    G-->>C: id + nonce + salt + timestamp (headers)
    C->>G: PUT update + X-Frugal-Mac (HMAC-SHA512)
    G-->>C: 200, nonce burned
    C->>G: Replay identical packet at +150 ms
    G-->>C: 409 Conflict, mutation_count stays 1
```

| Check | Result |
|---|---|
| Protected replay | **409** at measured 150.1 ms, exactly one mutation |
| Vulnerable demo (protection off) | Duplicate 200 → CRITICAL vulnerability alert raised |
| Edge cases | 14/14 — tampered body/MAC 401, expired/future ts 422, re-signed nonce reuse 409, 8 concurrent replays → 1×200 + 7×409 |

## Q3 — Sealed shadow DOM pathfinding & accessibility refactoring

Deeply nested shadow roots with regenerating obfuscated classes. My traversal scores candidates on role + accessible name + `data-qa-state` — class names are never consulted, ambiguity is refused rather than guessed, and a closed root is reported honestly as sealed instead of fabricating a find. Escalation path: CDP accessibility tree. The folder also contains a Chain-of-Thought system prompt that forces an LLM to reason only over the accessibility tree (roles, names, aria-live), forbidding IDs, absolute XPaths, text matching and CSS.

```mermaid
flowchart TD
    A[Open shadow roots] --> B[Recursive traversal<br/>role + name + state scoring]
    B --> C{Found unambiguously?}
    C -->|yes| D[Click target]
    C -->|ambiguous| E[Refuse, report candidates]
    C -->|closed root| F[Report sealed boundary]
    F --> G[Escalate: CDP accessibility tree]
```

| Check | Result |
|---|---|
| Node test suite | 19/19 pass |
| Plain demo in Chromium | `sealed` at payment-terminal, `shadowRoot === null` confirmed |
| Instrumented hook | Button found through 4 roots and clicked |
| Locked-token decoy | Never treated as the target |

## How to run

Each folder is self-contained and starts its own servers on ephemeral ports. Total wall time ≈ 20 seconds. Every `run_log.txt` is captured output from an actual run.

```bash
# Q1 — Playwright + Chromium for the end-to-end run
cd q1_canvas_websocket
python3 -m unittest test_unit -v
pip install -r requirements.txt && python -m playwright install chromium
python3 test_canvas_websocket.py

# Q2 — stdlib gateway, requests client
cd ../q2_crypto_replay
python3 run_demo.py

# Q3 — Node tests, Playwright browser check
cd ../q3_shadow_dom
node test_node.js
python3 browser_check.py
```

## Design decisions (shared across questions)

- **Localised testbeds, zero or near-zero dependencies.** Public
  playgrounds don't issue challenge nonces, stream canvas state, or
  seal shadow roots on demand, so each question builds the smallest
  honest replica: Q1's WebSocket server and Q2's gateway are Python
  standard library only (the RFC 6455 handshake/frame codec is
  hand-written and unit-tested against the RFC's own example), Q3's
  traversal is dependency-free JS that runs in browser and Node.
  Nothing is a black box; the only installs are Playwright (Q1/Q3
  browser runs) and `requests` (Q2 client).
- **Assert on the real surface.** Pixels, not DOM state the user
  can't see; server mutation count, not just HTTP status; sealed
  boundary path, not a bare "not found". Each test distinguishes the
  dangerous silent outcome (coerced balance, duplicated mutation,
  wrong button clicked) from the handled one, and fails with a
  distinct, named error for the silent case.
- **Measured, never claimed, timing.** The 150 ms replay interval and
  the 100 ms interaction chain report actual measured values with
  deviations. Where a budget proved flaky under load (Q1 chain at
  153 ms), the fix removed round-trips from the timed window rather
  than relaxing the budget, and the incident is documented in Q1's
  limitations.
- **Fail loudly, refuse to guess.** Circuit breaker opens instead of
  clicking untrusted coordinates; ambiguity in Q3 reports candidates
  instead of clicking the first match on a funds button; replay
  acceptance raises a named vulnerability error instead of logging a
  warning. In all three, a wrong-but-green test is treated as worse
  than a red one.
- **Negative tests around every defence.** Each headline check is
  surrounded by the attacks/faults adjacent to it: 15 balance
  validator cases (boundaries + coercion traps), 14 gateway edge
  cases (tampering, freshness, nonce binding, concurrency), 19
  shadow-DOM cases (locked state, decoys, cycles, late mounting).
  One of these suites caught a real hole in an earlier version of
  Q2 (re-signed nonce reuse) — that is what they are for.

## Limitations (honest)

- **Replicas, not production systems.** The testbeds model the
  mechanisms under test (delay, corruption, nonce state, sealing)
  faithfully, but at toy scale: one tile, one transaction type, one
  exhibit tree, in-memory state. Production versions need shared
  nonce stores (e.g. Redis SET-NX + TTL), colour clustering for
  photographic canvases, and cross-browser driver channels
  (WebDriver BiDi / Marionette) where CDP doesn't reach.
- **Timing budgets are localhost numbers.** Q1's 48–63 ms chain and
  Q2's +0.1 ms replay deviation were measured on loopback, headless
  Chromium, this machine. Loaded CI runners will widen both; the
  logs always print measured values so drift is visible.
- **One claim rests on documentation, not a captured run:** Q3's
  live CDP protocol exchange (`cdp_fallback.js` against a real
  `--remote-debugging-port` Chrome). Its tree-walk logic is unit
  tested and the sealing behaviour it escalates from is
  browser-verified, but the live session itself was not executed
  here. It is labelled as such in the file and in Q3's README.
- **Secrets and instrumentation are demo-scoped.** Q2's shared secret
  has a demo default (env-overridable; production = KMS), and Q3's
  Layer-3 hook is only legitimate pre-load on pages you own. Neither
  pattern should be copied into a real gateway or a third-party site.

---

**Vinod Gundu** · [GitHub](https://github.com/vinodh-03) · [LinkedIn](https://www.linkedin.com/in/vinod-gundu-a4b9733b4) · [Teamdino.in](https://www.teamdino.in)
