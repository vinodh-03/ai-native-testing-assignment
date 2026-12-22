# Q1 — Canvas + WebSocket testbed with Fibonacci delay injection

**Candidate:** Vinod Gundu, final-year B.Tech CSE, GITAM University
**Role:** Generative AI, Frugal Testing

A local HTML5-canvas + WebSocket streaming testbed (custom localized
canvas streaming testbed, as permitted), plus a Playwright automation
that intercepts the stream, injects dynamically scaling delay, drives
the canvas purely by watching pixels, and injects a corrupted state
to verify the frontend exception boundary.

## Files

| File | What it is |
|---|---|
| `server.py` | Testbed server, **Python standard library only**. Serves the page over HTTP and runs a hand-written RFC 6455 WebSocket server (handshake + frame codec, client-mask handling, ping/pong, close) on the same port. Pushes the state sequence; answers update requests. |
| `index.html` | Canvas page (vanilla JS). Gray loading tile → green active tile with balance, hover/drag/click handling, strict balance validation, exception-boundary UI (red tile + alert banner). |
| `test_canvas_websocket.py` | Playwright (async Python) automation: interception, delay injection, rAF pixel-coordinate engine, circuit breaker, hover→drag→click chain, corruption injection and assertions. |
| `fibonacci_delay.py` | The delay schedule as a dependency-free module, so it can be unit-tested without a browser. |
| `test_unit.py` | 10 stdlib unit tests: delay schedule/cap, RFC 6455 accept-key vector, frame-length boundaries, masked-frame decoding. |
| `requirements.txt` | `playwright` only; the testbed itself has zero dependencies. |
| `run_log.txt` | Captured output of an actual run. |
| `after_click.png`, `error_boundary.png` | Screenshots taken by the test itself. |

## How to run

```bash
cd q1_canvas_websocket
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium   # one-time browser download

python3 -m unittest test_unit -v        # 10 unit tests, no browser needed
python3 test_canvas_websocket.py        # starts the testbed itself
python3 test_canvas_websocket.py --headed   # watch it in a window
```

To explore the testbed manually instead:

```bash
python3 server.py --port 8765   # then open http://127.0.0.1:8765/
```

Exit code `0` means every check passed; a failed check prints
`[FAIL] ...` and exits `1`.

## Architecture

```mermaid
flowchart LR
    subgraph Testbed["Testbed (stdlib only)"]
        SRV["server.py<br/>HTTP + hand-written<br/>RFC 6455 WebSocket"]
        PAGE["index.html<br/>canvas tile, strict balance<br/>validator, exception boundary"]
        SRV -- "state stream seq 0..5<br/>gray loading -> green active" --> PAGE
    end
    subgraph Automation["Playwright automation"]
        INT["DelayInterceptor<br/>route_web_socket<br/>Fibonacci delay, cap 8s<br/>+ in-transit corruption"]
        PIX["Pixel engine (in-page JS)<br/>rAF scan, gray->green,<br/>repaint-stable centroid"]
        BRK["Circuit breaker<br/>drift / stale-frame guard,<br/>recalibrate from pixels"]
        CHAIN["Hover -> drag 15px -> click<br/>budget 100ms from validation"]
    end
    SRV -. "intercepted" .-> INT -. "delayed / corrupted" .-> PAGE
    PAGE -- "canvas pixels only<br/>(no DOM, no bounding box)" --> PIX
    PIX --> BRK --> CHAIN --> PAGE
```

The key structural choice: the automation never reads the DOM for
coordinates and never asks the server what it sent. Everything it
asserts — readiness, position, error state — is derived from painted
pixels, which is the only surface a real user (or a canvas bug) has.

## Test report (measured, `run_log.txt`)

Fresh run captured in `run_log.txt` (exit 0); chain timing is the range
over 3 consecutive runs on the same machine.

| Check | Expected | Measured | Verdict |
|---|---|---|---|
| Unit tests (`test_unit.py`) | delay schedule, cap, RFC 6455 codec | 10/10 pass in 0.001 s | ✅ |
| Injected delay schedule | Fibonacci × 1 s, cap 8 s | `[1000, 1000, 2000, 3000, 5000, 8000]` ms, exact match asserted | ✅ |
| Gray→green detection | pixels only, repaint-stable | 254 rAF frames; centroid (434,286) → (454,296) | ✅ |
| Circuit breaker | trip on >20 px drift, recalibrate | tripped once at 21.9 px deviation, re-validated at 3.8 px | ✅ |
| Hover→drag→click chain | ≤ 100 ms from pixel validation | 63.3 ms in logged run; **48.0–63.3 ms over 3 runs** | ✅ |
| Drag distance | 15 ± 3 px in X | +15.3 px measured from pixel centroids | ✅ |
| Click registration | exactly once (drag-end click suppressed) | `clickCount == 1`, event order hover < drag < click | ✅ |
| Balance validator | strict integer string, ≤ 1,000,000 | 15 cases: `0`/`1000000` pass; cap+1, `1e+7`, `99.999`, `-5`, whitespace/sign/hex/`1_000`/`Infinity`, number and `null` wire types all rejected | ✅ |
| Corrupted state `1e+7` | exception boundary, last good balance kept | boundary tripped after 482 rAF frames, 1529 sampled red pixels, displayed balance stayed `1250` | ✅ |
| Total runtime | bounded despite 8 s cap | 13.8 s end to end | ✅ |

## Design

### The stream under test

On WebSocket connect the server pushes five state messages
(`seq 0–4`), spaced 0.4 s apart on the server side: gray *loading*
tile (balance `1000` → `1100`) with the grid offset drifting, then
green *active* tile (balance `1250`) at offset `(+24, +12)`. A later
`request_update` from the page gets a fresh valid state (`1300`)
back — that reply is the message the test corrupts in transit.

The offset drift is deliberate: any test that hard-codes tile
coordinates will click the wrong place. Coordinates must come from
the pixels.

### 1. Interception + Fibonacci delay

`page.route_web_socket("**/ws", handler)` intercepts the real
WebSocket. Client→server messages are forwarded untouched. Each
server→client *state* message is held for

```
delay = min(1000ms × Fibonacci(step), 8000ms)     step = 1, 2, 3, …
      = 1s, 1s, 2s, 3s, 5s, 8s, 8s, …  (cap from step 6)
```

Delivery is scheduled at `max(arrival + delay, previous delivery +
10ms)`: each message carries its own latency like a real network,
while stream order is preserved. This is why the whole run takes
~15 s even though the schedule reaches the 8 s cap — the delays
overlap instead of accumulating. With more messages the cap keeps
any single message at 8 s; runtime then grows with message count
and server pacing, not with Fibonacci growth. The final assertion
checks the delivered schedule equals the expected Fibonacci schedule
exactly.

### 2. Coordinate engine — pixels only, no static waits

The interaction logic contains **no** `wait_for_timeout`/sleeps for
synchronisation, **no** visibility polls, and **no** bounding-box
lookups. (The only sleep in the automation *is* the injected network
delay; the only waits are animation-frame budgets.) Instead, a
JavaScript loop injected into the page runs on
`requestAnimationFrame`, samples the canvas every 4th pixel, and
classifies gray `(128,128,128)` / green `(0,200,80)` / red
`(211,47,47)` pixels by colour distance. It resolves only when:

- a gray loading tile has been seen, then a green tile appears, and
- the green pixel mass is **stable across two consecutive frames**
  (centroid moves < 2 px, count changes < 5%) — this filters out
  mid-repaint frames.

It returns the tile centroid from pixel mass. The canvas fills the
viewport at `(0,0)`, so canvas pixel coordinates *are* page mouse
coordinates — no element geometry is ever queried to translate them.
Frame budgets (e.g. 1800 frames ≈ 30 s) replace time-based timeouts.

### 3. Hover → Drag 15 px → Click, with circuit breaker

Before acting, a circuit-breaker macro validates the fresh pixel
result against the last known grid offset (from the gray tile). It
**trips** — recalibrates the offset from a fresh frame and
re-validates instead of clicking blind — when:

- centroid deviation > 20 px (one grid cell; the stream's drift to
  `(+24,+12)` trips it once, by design),
- the validating frame is stale (> 100 ms old in the page clock), or
- the green mass is still repainting (handled by the stability rule
  above; a vanished tile on re-scan also fails loudly).

Three unsettled attempts open the breaker and fail the test rather
than clicking wrong pixels. Once coordinates are trusted, the chain
runs hover → mouse-down → drag exactly **15 px in X** → mouse-up →
one fresh pixel re-scan to update the grid offset from where the
tile actually landed → click (in place at the drag-end point when
the re-scanned centroid confirms it is on the tile, otherwise at
the centroid). All timestamps
come from the page clock (`performance.now()`), and the test asserts
validation→click completes within **100 ms**, the event order is
hover < drag < click, the measured pixel shift is 15 ± 3 px, and the
click registered exactly once (the page suppresses the synthetic
click a drag ends with, like real UIs).

### 4. Corrupted state + exception boundary

The test arms the interceptor, asks the page to request an update,
and the interceptor rewrites that genuine server reply's balance
from `"1300"` to **`"1e+7"`** in transit — corruption enters through
the intercepted stream, not through DOM/JS tampering. (It also
arrives after the longest, capped 8 s delay, so the boundary is
exercised under worst-case latency.)

The page validates balance as a strict non-negative integer string
(`/^[0-9]+$/`, safe-integer, ≤ 1,000,000). This matters because
`Number("1e+7") === 10000000` and `Number("99.999") === 99.999`
would otherwise be silently coerced into a corrupted balance. On
invalid input the page trips its exception boundary: red tile, alert
banner naming the rejected value, last good balance kept. The test
watches by rAF for the boundary/red pixels and asserts the raw
corrupted value was rejected and the displayed balance is still
`1250`. If no boundary appears, the test fails explicitly as
**SILENT CORRUPTION** and reports what the page displays instead.
The validator is also checked directly against 15 cases: boundaries
`0` and the `1000000` cap pass, `1000001` fails, and every coercion
trap `Number()` would silently accept (`1e+7`, `99.999`, `-5`,
leading whitespace, `+1250`, `0x10`, `1_000`, `Infinity`, plus
non-string wire types — a raw number and `null`) is rejected.

## What a passing run shows

See `run_log.txt` for the captured real run (exit code 0, ~14 s;
repeated three times with the chain at 48–63 ms each time): the intercepted stream
with per-message Fibonacci delays reaching the 8 s cap, the
gray→green pixel transition and centroids, one circuit-breaker trip
and recalibration, the hover→drag→click chain timing, the in-transit
corruption, and the exception boundary holding the last good
balance. `after_click.png` / `error_boundary.png` are screenshots
the test captured at those moments.

## Design decisions (interview talking points)

- **Why hand-write the WebSocket server?** The testbed then has zero
  dependencies and nothing is a black box: the handshake is
  `base64(SHA1(key + GUID))`, client frames are masked and must be
  unmasked, lengths switch at 126/65536. It also proves the delay
  and corruption happen in Playwright's interception layer, not
  because the server cooperated.
- **Why model delay as latency, not cumulative sleep?** Real network
  delay is per-message; sleeping sequentially in the handler would
  test a throttled server, reorder nothing, and make runtime the
  sum of the schedule. Scheduling each delivery at
  `arrival + delay` with an in-order floor is both realistic and
  keeps the run ~15 s at the 8 s cap.
- **Why pixels instead of selectors?** Canvas has no DOM to select.
  The rAF scanner is the canvas equivalent of an auto-wait: it waits
  for the *rendered* state (gray→green, repaint-stable), so it
  cannot pass on a state the user cannot yet see, and it derives
  coordinates from what is actually painted — which is why offset
  drift doesn't break it.
- **What does the circuit breaker buy?** It separates "coordinates
  are trustworthy" from "click now". Drift, stale frames and
  repaint lag each cause recalibration from fresh pixels with a
  bounded retry budget, and persistent instability fails loudly
  instead of producing a flaky misclick that looks like a product
  bug.
- **Why is `"1e+7"` the interesting corruption?** Because it is
  valid JavaScript number syntax. A frontend that does
  `Number(balance)` silently turns it into 10,000,000 — no crash, no
  log, just wrong money. The strict string validation plus boundary
  turns silent data corruption into a visible, testable failure;
  the test distinguishes the two outcomes explicitly.
## Limitations (honest)

- The pixel scanner samples every 4th pixel and uses fixed target
  colours, so it suits this testbed's flat tiles; a photographic
  canvas would need colour clustering / template matching.
- The 100 ms chain budget is measured on localhost headless Chromium.
  An earlier version of the chain (extra drag dispatch + an
  animation-frame wait before the post-drag re-scan) measured
  85–86 ms idle and **153 ms under CPU load — a real flake**. Removing
  those two round-trips from the timed window (canvas 2D painting is
  synchronous, so the re-scan does not need to wait for a frame)
  brought it to 48–63 ms, but the budget remains machine-dependent:
  on a heavily loaded CI runner it can still exceed 100 ms, which is
  why the measured time and per-op timings are always logged rather
  than hidden behind a pass/fail.
- If only the full Chromium build is installed without the separate
  headless-shell download, the script falls back to running that
  build headlessly (`channel="chromium"`).
- One browser, one tile, one stream — the patterns (intercept,
  pixel-wait, breaker, corruption) are the transferable part; the
  colour thresholds and grid-cell size are testbed-specific.
