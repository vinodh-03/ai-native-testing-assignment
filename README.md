# Section A — Testing what the happy path can't see

**Candidate:** Vinod Gundu, final-year B.Tech CSE, GITAM University,
Visakhapatnam · **Role:** Generative AI, Frugal Testing.
AI use is explicitly permitted for this assignment; the code is kept
small and explainable so every line can be defended in an interview.

**Thesis.** Each question in this section removes one surface that
ordinary test automation relies on — Q1 removes the DOM (a canvas has
no elements to select, and its data arrives over a WebSocket that can
be delayed and corrupted in transit), Q2 removes the assumption that a
validly signed, fresh request is a legitimate one (a captured packet
replayed 150 ms later is both), and Q3 removes page-JavaScript
visibility itself (a closed shadow root is sealed by platform design).
The common technique is to stop asserting on the convenient surface
and start asserting on the real one: painted pixels instead of
selectors, single-use server state instead of signature validity, and
the browser's own accessibility/driver channels instead of page-side
traversal — with every claim backed by a captured run, not a
description of one.

## Questions → technique → evidence

| Q | What breaks naive automation | Technique | Measured evidence (in `run_log.txt`) |
|---|---|---|---|
| [Q1 — Canvas + WebSocket](q1_canvas_websocket/README.md) | No DOM to select; coordinates drift; stream delay grows; corrupted balance `1e+7` is valid JS number syntax | Playwright WebSocket interception with Fibonacci delay (cap 8 s); rAF pixel-coordinate engine (gray→green, repaint-stable); circuit breaker on drift/stale frames; in-transit corruption vs exception boundary | Delay schedule `[1000,1000,2000,3000,5000,8000]` ms exact; breaker tripped at 21.9 px drift; hover→drag 15 px→click in **48–63 ms** (budget 100 ms, 3 runs); boundary held last good balance `1250`; 10/10 unit tests |
| [Q2 — Crypto replay](q2_crypto_replay/README.md) | Replay at +150 ms is still fresh *and* validly signed — freshness and MAC checks alone pass it | Header-chained state (id/nonce/salt/ts); HMAC-SHA512 over raw body + µs timestamp + salt; server burns the **nonce itself** under a lock; vulnerable mode isolates the one missing check | Protected: replay **409** at measured **150.112 ms**, `mutation_count == 1`. Vulnerable demo: duplicate 200, CRITICAL alert raised. **14/14 edge cases**: tampered MAC/body, expired/future ts, wrong nonce, re-signed nonce reuse, 8-way concurrent replay (exactly one wins) |
| [Q3 — Sealed shadow DOM](q3_shadow_dom/README.md) | `host.shadowRoot` is `null` for closed roots; obfuscated class regenerates per reload | Layered escalation: (1) recursive open-root traversal scored on role + `data-qa-state`, never class, with sealed-boundary reporting; (2) CDP accessibility tree / DOM pierce via `backendDOMNodeId`; (3) pre-load `attachShadow` instrumentation (own pages only). Plus Q3(b) accessibility-tree CoT system prompt | **19/19 Node tests**; real Chromium: plain demo `sealed` at `payment-terminal` (`shadowRoot === null` confirmed), `?instrument=1` found + clicked; locked-token button never treated as target; ambiguity refuses to guess |

## How to run everything

Each folder is self-contained and starts its own servers on ephemeral
ports. Total wall time ≈ 20 seconds.

```bash
# Q1 — needs Playwright + Chromium for the end-to-end run
cd q1_canvas_websocket
python3 -m unittest test_unit -v          # 10 unit tests, stdlib only
pip install -r requirements.txt && python -m playwright install chromium
python3 test_canvas_websocket.py          # ~14 s, exit 0 = all checks pass
cd ..

# Q2 — gateway and edge tests are stdlib-only; client uses requests
cd q2_crypto_replay
python3 run_demo.py                       # protected + vulnerable + edge paths
cd ..

# Q3 — Node for unit tests; Playwright only for the browser check
cd q3_shadow_dom
node test_node.js                         # 19 checks, no installs
python3 browser_check.py                  # headless Chromium demo check
cd ..
```

Every `run_log.txt` is captured output of an actual run of the code as
submitted (regenerated after the final code change in each folder),
and every number in the tables above comes from those logs.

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
