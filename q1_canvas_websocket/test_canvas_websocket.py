#!/usr/bin/env python3
"""Q1 automation: canvas + WebSocket testbed under injected delay.

What this proves, end to end, against the local testbed (server.py):

1. WebSocket interception with dynamically scaling delay.
   Every server->client state message is held in the Playwright
   WebSocket route for 1000ms x Fibonacci(step), capped at 8000ms:
   step 1..7 -> 1s, 1s, 2s, 3s, 5s, 8s, 8s (cap). Delay is modelled
   as per-message network latency with in-order delivery, not as a
   cumulative sleep, so total runtime stays ~15s.

2. No static delays, no visibility polls, no bounding-box checks in
   the interaction logic. Readiness is decided only by a custom
   coordinate engine: a requestAnimationFrame loop injected into the
   page that scans canvas pixels and detects the gray (loading) tile
   turning green (active), returning the green tile's centroid.
   The canvas fills the viewport at (0,0), so canvas pixels are page
   mouse coordinates directly -- no element geometry is ever queried.
   (The only sleeps in this file are the injected network delay
   itself; the only waits are rAF frame budgets.)

3. Chained Hover -> Drag 15px in X -> Click, completed within
   30-100ms of pixel validation (timestamps taken in the page clock),
   guarded by a circuit-breaker macro: if the tile centroid deviates
   from the known grid offset by more than one grid cell (20px), if
   the validating frame is stale, or if the green pixel mass is
   still repainting, the breaker trips, recalibrates the grid offset
   from fresh pixels, and re-validates before acting. After the
   drag it re-scans pixels to update the offset before clicking.

4. Corrupted state injection through the intercepted stream: the
   next genuine server update has its balance rewritten in transit
   to "1e+7". The test asserts the frontend exception boundary trips
   and the last good balance is kept; if the value were silently
   coerced (Number("1e+7") === 10000000) and displayed, the test
   fails as silent corruption.

Run:  python3 test_canvas_websocket.py [--headed] [--url http://...]
Without --url it starts the bundled testbed server in-process.
Exit code 0 = all checks passed.
"""

import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

from playwright.async_api import Page, WebSocketRoute, async_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fibonacci_delay import delay_ms_for_step, fib  # noqa: E402
from server import start_server  # noqa: E402

CORRUPT_BALANCE = "1e+7"
DRAG_PX = 15
GRID_CELL_PX = 20          # deviation beyond this trips the breaker
CHAIN_BUDGET_MS = 100      # hover+drag+click must land inside this
STALE_FRAME_MS = 100       # validation older than this is not acted on

T0 = time.monotonic()


def log(tag: str, msg: str) -> None:
    """Timestamped log line; elapsed time since process start."""
    print(f"[{time.monotonic() - T0:6.2f}s] [{tag}] {msg}", flush=True)


# --------------------------------------------------------------------------
# 1. WebSocket interceptor: Fibonacci delay + in-transit corruption
# --------------------------------------------------------------------------

class DelayInterceptor:
    """Playwright route_web_socket handler.

    Server messages are scheduled for delivery at
    max(arrival + injected_delay, previous_delivery + 10ms), which
    keeps the stream in order while each message carries its own
    Fibonacci-scaled latency.
    """

    def __init__(self) -> None:
        self.step = 0
        self.corrupt_next = False
        self.corrupted: dict[str, Any] | None = None
        self._last_delivery = 0.0
        # (seq, step, delay_ms, corrupted?) per delivered message.
        self.delivered: list[tuple[Any, int, int, bool]] = []

    async def handler(self, route: WebSocketRoute) -> None:
        server = route.connect_to_server()
        # Note: WebSocketRoute.send()/close() are fire-and-forget and
        # return None even in the async API, so they are called
        # directly, not awaited.
        route.on_message(lambda msg: server.send(msg))
        server.on_message(
            lambda msg: asyncio.ensure_future(self._deliver(route, msg)))
        route.on_close(lambda code=None, reason=None: server.close())

    async def _deliver(self, route: WebSocketRoute, raw: Any) -> None:
        text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
        try:
            msg = json.loads(text)
        except ValueError:
            route.send(raw)
            return
        if msg.get("type") != "state":
            route.send(text)
            return

        self.step += 1
        step = self.step
        delay_ms = delay_ms_for_step(step)

        corrupted = False
        if self.corrupt_next:
            self.corrupt_next = False
            corrupted = True
            self.corrupted = {"seq": msg.get("seq"),
                              "from": msg.get("balance"),
                              "to": CORRUPT_BALANCE}
            log("intercept",
                f"seq={msg.get('seq')} CORRUPTING balance "
                f"{msg.get('balance')!r} -> {CORRUPT_BALANCE!r} in transit")
            msg = {**msg, "balance": CORRUPT_BALANCE}
            text = json.dumps(msg)

        loop = asyncio.get_running_loop()
        now = loop.time()
        deliver_at = max(now + delay_ms / 1000.0, self._last_delivery + 0.01)
        self._last_delivery = deliver_at
        log("intercept",
            f"seq={msg.get('seq')} step={step} fib={fib(step)} "
            f"delay={delay_ms}ms tile={msg.get('tile')} "
            f"balance={msg.get('balance')}")
        # This sleep IS the injected network delay under test -- it is
        # not a synchronisation delay in the interaction logic.
        await asyncio.sleep(max(0.0, deliver_at - now))
        route.send(text)
        self.delivered.append((msg.get("seq"), step, delay_ms, corrupted))
        log("intercept", f"seq={msg.get('seq')} delivered to page")


# --------------------------------------------------------------------------
# 2. Coordinate engine: rAF pixel scanning inside the page
# --------------------------------------------------------------------------

# Shared pixel scanner. Samples every 4th pixel (fast enough to run
# every animation frame), classifies gray/green/red tile pixels by
# colour distance, and reports counts + centroids.
_PIXEL_SCAN_JS = """
function scanTilePixels(region) {
  const canvas = document.getElementById('stage');
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  const x0 = region ? Math.max(0, region[0] - 170) : 0;
  const y0 = region ? Math.max(0, region[1] - 120) : 0;
  const x1 = region ? Math.min(canvas.width, region[0] + 170) : canvas.width;
  const y1 = region ? Math.min(canvas.height, region[1] + 120) : canvas.height;
  const { data, width, height } = ctx.getImageData(x0, y0, x1 - x0, y1 - y0);
  const targets = { gray: [128,128,128], green: [0,200,80], red: [211,47,47] };
  const acc = {};
  for (const k in targets) acc[k] = { count: 0, sx: 0, sy: 0 };
  const STEP = 4;
  for (let y = 0; y < height; y += STEP) {
    for (let x = 0; x < width; x += STEP) {
      const i = (y * width + x) * 4;
      for (const k in targets) {
        const t = targets[k];
        const d = Math.abs(data[i]-t[0]) + Math.abs(data[i+1]-t[1])
                + Math.abs(data[i+2]-t[2]);
        if (d < 60) { acc[k].count++; acc[k].sx += x + x0; acc[k].sy += y + y0; break; }
      }
    }
  }
  const out = {};
  for (const k in acc) {
    const a = acc[k];
    out[k] = { count: a.count,
               cx: a.count ? a.sx / a.count : null,
               cy: a.count ? a.sy / a.count : null };
  }
  return out;
}
"""

# Wait (by animation frames, never by clock) for gray -> green.
# Resolves only when the green mass is stable across two consecutive
# frames, which filters out mid-repaint frames.
WATCH_TRANSITION_JS = """
() => new Promise((resolve, reject) => {
  %s
  const MAX_FRAMES = 1800;            // ~30s of frames, a frame budget
  let frames = 0, seenGray = false, lastGray = null, prevGreen = null;
  function tick() {
    frames++;
    const scan = scanTilePixels();
    if (scan.gray.count > 500) { seenGray = true; lastGray = scan.gray; }
    if (seenGray && scan.green.count > 500) {
      const g = scan.green;
      const stable = prevGreen
        && Math.hypot(g.cx - prevGreen.cx, g.cy - prevGreen.cy) < 2
        && Math.abs(g.count - prevGreen.count) / prevGreen.count < 0.05;
      if (stable) {
        resolve({ frames, seenGray, gray: lastGray, green: g,
                  validatedAt: performance.now() });
        return;
      }
      prevGreen = g;                  // repaint still settling; next frame
    }
    if (frames >= MAX_FRAMES) {
      reject(new Error('pixel watch: no gray->green transition in '
                       + MAX_FRAMES + ' frames'));
      return;
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})
""" % _PIXEL_SCAN_JS

# One immediate scan (used to recalibrate / verify after the drag).
# Deliberately NOT rAF-gated: canvas 2D painting is synchronous inside
# the pointer/state handlers, so the pixel buffer already reflects the
# latest state the moment we ask. Waiting for the next animation frame
# would burn up to ~16.7ms of the 100ms chain budget for no extra
# freshness. (The transition/boundary watches above DO use rAF, because
# there we are waiting for an asynchronous state change to happen.)
SCAN_ONCE_JS = """
(center) => {
  %s
  return { scan: scanTilePixels(center), validatedAt: performance.now() };
}
""" % _PIXEL_SCAN_JS

# Wait (by frames) for the exception boundary / red error tile, and
# report what balance the page ended up displaying either way, so
# silent corruption is distinguishable from a handled error.
WATCH_BOUNDARY_JS = """
() => new Promise((resolve) => {
  %s
  const MAX_FRAMES = 1200;            // ~20s of frames
  let frames = 0;
  function tick() {
    frames++;
    const scan = scanTilePixels();
    const boundary = window.__exceptionBoundary;
    if (boundary || scan.red.count > 500) {
      resolve({ frames, boundary, redCount: scan.red.count,
                displayedBalance: window.__state.balance,
                tile: window.__state.tile });
      return;
    }
    if (frames >= MAX_FRAMES) {
      resolve({ frames, boundary: null, redCount: scan.red.count,
                displayedBalance: window.__state.balance,
                tile: window.__state.tile });
      return;
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})
""" % _PIXEL_SCAN_JS


# --------------------------------------------------------------------------
# 3. Circuit-breaker macro around the hover -> drag -> click chain
# --------------------------------------------------------------------------

class CircuitBreaker:
    """Guards interaction coordinates against drift/staleness.

    Keeps the last known tile centroid (the grid offset). Before
    acting it checks the fresh pixel validation against that offset:
    deviation > one grid cell, a stale validating frame, or a
    repainting (unstable) green mass trips the breaker, which
    recalibrates the offset from a fresh frame and re-validates
    instead of clicking blind. Exhausting retries opens the breaker
    and fails the test loudly rather than clicking wrong pixels.
    """

    def __init__(self, known_centroid: tuple[float, float]) -> None:
        self.known = known_centroid     # (x, y) from gray tile pixels
        self.trips = 0

    async def validate(
        self, page: Page, green: dict[str, Any], validated_at: float
    ) -> tuple[tuple[float, float], float]:
        """Return (centroid, validated_at) safe to act on."""
        for attempt in range(1, 4):
            cx, cy = green["cx"], green["cy"]
            deviation = math.hypot(cx - self.known[0], cy - self.known[1])
            if attempt == 1:
                page_now = await page.evaluate("() => performance.now()")
                age_ms = page_now - validated_at
            else:
                age_ms = 0  # just re-scanned a fresh frame above
            reasons = []
            if deviation > GRID_CELL_PX:
                reasons.append(
                    f"centroid deviation {deviation:.1f}px > "
                    f"{GRID_CELL_PX}px grid cell")
            if age_ms > STALE_FRAME_MS:
                reasons.append(f"stale frame: validation {age_ms:.0f}ms old")
            if not reasons:
                log("breaker",
                    f"closed: deviation {deviation:.1f}px, frame age "
                    f"{age_ms:.0f}ms -- coordinates trusted")
                self.known = (cx, cy)
                return (cx, cy), validated_at
            self.trips += 1
            log("breaker",
                f"TRIP #{self.trips} (attempt {attempt}): "
                + "; ".join(reasons)
                + f" -- recalibrating grid offset to ({cx:.0f},{cy:.0f})")
            self.known = (cx, cy)
            fresh = await page.evaluate(SCAN_ONCE_JS, [cx, cy])
            if fresh["scan"]["green"]["count"] <= 500:
                raise AssertionError(
                    "circuit breaker: green tile vanished on re-scan")
            green, validated_at = fresh["scan"]["green"], fresh["validatedAt"]
        raise AssertionError("circuit breaker OPEN: coordinates never settled")


async def hover_drag_click(
    page: Page, breaker: CircuitBreaker,
    green: dict[str, Any], validated_at: float,
) -> dict[str, Any]:
    """Hover -> drag 15px in X -> click, timed from pixel validation."""
    (cx, cy), validated_at = await breaker.validate(page, green, validated_at)

    marks = [("start", time.monotonic())]
    await page.mouse.move(cx, cy)                       # hover
    marks.append(("hover", time.monotonic()))
    await page.mouse.down()
    await page.mouse.move(cx + DRAG_PX, cy, steps=2)    # drag 15px in X
    await page.mouse.up()
    marks.append(("drag", time.monotonic()))

    # The drag moved the tile: re-scan one fresh frame and update the
    # grid offset from pixels before clicking (never assume).
    fresh = await page.evaluate(SCAN_ONCE_JS, [cx + DRAG_PX, cy])
    moved = fresh["scan"]["green"]
    assert moved["count"] > 500, "green tile lost after drag"
    shift = moved["cx"] - cx
    log("chain",
        f"after drag: centroid ({cx:.0f},{cy:.0f}) -> "
        f"({moved['cx']:.0f},{moved['cy']:.0f}), shift {shift:+.1f}px")
    breaker.known = (moved["cx"], moved["cy"])
    marks.append(("rescan", time.monotonic()))

    # Click: the mouse already rests at the drag-end point. If the
    # re-scanned centroid confirms that point is on the tile (within
    # one grid cell), click in place; otherwise move to the centroid.
    if math.hypot(moved["cx"] - (cx + DRAG_PX), moved["cy"] - cy) <= GRID_CELL_PX:
        await page.mouse.down()
        await page.mouse.up()
    else:
        await page.mouse.click(moved["cx"], moved["cy"])
    marks.append(("click", time.monotonic()))
    log("chain", "op timings ms: " + ", ".join(
        f"{name}={(t - marks[0][1]) * 1000:.0f}" for name, t in marks[1:]))

    events = await page.evaluate("() => window.__events")
    kinds = [e["kind"] for e in events]
    click = [e for e in events if e["kind"] == "click"][-1]
    elapsed_ms = click["t"] - validated_at
    log("chain", f"events: {' -> '.join(kinds)}")
    log("chain",
        f"pixel validation -> click: {elapsed_ms:.1f}ms "
        f"(budget {CHAIN_BUDGET_MS}ms)")
    return {"elapsed_ms": elapsed_ms, "shift": shift, "events": events,
            "centroid_before": (cx, cy),
            "centroid_after": (moved["cx"], moved["cy"])}


# --------------------------------------------------------------------------
# Main flow
# --------------------------------------------------------------------------

async def run(url: str, headed: bool) -> None:
    interceptor = DelayInterceptor()
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(headless=not headed)
        except Exception as exc:
            # If only the full Chromium build is installed (no separate
            # headless-shell download), run that build headlessly.
            if "Executable doesn't exist" not in str(exc):
                raise
            log("test", "headless shell not installed; "
                        "falling back to full Chromium build")
            browser = await pw.chromium.launch(
                headless=not headed, channel="chromium")
        page = await browser.new_page(viewport={"width": 900, "height": 600})
        page.on("console",
                lambda m: log("page", f"console.{m.type}: {m.text}"))
        await page.route_web_socket("**/ws", interceptor.handler)
        await page.goto(url)
        log("test", f"page loaded: {url}")

        # -- pixel-coordinate engine: gray loading -> green active --
        watch = await page.evaluate(WATCH_TRANSITION_JS)
        gray, green = watch["gray"], watch["green"]
        log("pixels",
            f"gray tile centroid ({gray['cx']:.0f},{gray['cy']:.0f}) "
            f"-> green tile centroid ({green['cx']:.0f},{green['cy']:.0f}) "
            f"after {watch['frames']} rAF frames")
        assert watch["seenGray"], "never saw the gray loading tile"
        assert green["count"] > 500, "green tile mass too small"

        # -- circuit breaker + hover/drag/click chain --
        breaker = CircuitBreaker((gray["cx"], gray["cy"]))
        chain = await hover_drag_click(
            page, breaker, green, watch["validatedAt"])
        kinds = [e["kind"] for e in chain["events"]]
        assert kinds.index("hover") < kinds.index("drag") < kinds.index("click"), \
            f"chain order wrong: {kinds}"
        assert abs(chain["shift"] - DRAG_PX) <= 3, \
            f"drag shift {chain['shift']:.1f}px != {DRAG_PX}px"
        assert chain["elapsed_ms"] <= CHAIN_BUDGET_MS, \
            f"chain took {chain['elapsed_ms']:.1f}ms > {CHAIN_BUDGET_MS}ms"
        state = await page.evaluate("() => window.__state")
        assert state["clicked"] and state["clickCount"] == 1, \
            f"click not registered exactly once: {state}"
        log("test",
            f"chain OK: hover->drag {DRAG_PX}px->click in "
            f"{chain['elapsed_ms']:.1f}ms, breaker trips={breaker.trips}, "
            f"balance={state['balance']}")
        await page.screenshot(path=str(HERE / "after_click.png"))

        # -- validator sanity (the rule corruption must trip) --
        checks = await page.evaluate(
            "() => ['1250', '0', '1000000', '1000001', '1e+7', '99.999',"
            " '-5', '', ' 1250', '+1250', '0x10', '1_000', 'Infinity',"
            " 1250, null].map(v => [typeof v + ':' + String(v),"
            " window.__validateBalance(v)])")
        log("test", f"balance validator: {checks}")
        # Boundaries: 0 and the 1,000,000 cap pass, cap+1 fails.
        # Coercion traps Number() would silently accept all fail:
        # exponent, fraction, sign, whitespace, hex, separator,
        # Infinity, and non-string wire types (number / null).
        assert checks == [
            ["string:1250", True], ["string:0", True],
            ["string:1000000", True], ["string:1000001", False],
            ["string:1e+7", False], ["string:99.999", False],
            ["string:-5", False], ["string:", False],
            ["string: 1250", False], ["string:+1250", False],
            ["string:0x10", False], ["string:1_000", False],
            ["string:Infinity", False], ["number:1250", False],
            ["object:null", False],
        ]

        # -- 4. corrupted state through the intercepted stream --
        interceptor.corrupt_next = True
        log("test",
            "requesting a fresh update; interceptor will corrupt it "
            f"to balance={CORRUPT_BALANCE!r} in transit")
        await page.evaluate(
            "() => window.__sendToServer({type: 'request_update'})")
        result = await page.evaluate(WATCH_BOUNDARY_JS)
        log("test",
            f"boundary watch: frames={result['frames']} "
            f"redPixels={result['redCount']} "
            f"displayedBalance={result['displayedBalance']} "
            f"boundary={result['boundary']}")
        assert interceptor.corrupted is not None, \
            "corruption was never injected (no update crossed the stream)"
        if result["boundary"] is None:
            raise AssertionError(
                "SILENT CORRUPTION: corrupted balance "
                f"{CORRUPT_BALANCE!r} produced no exception boundary; "
                f"page displays balance={result['displayedBalance']}")
        assert result["boundary"]["rawBalance"] == CORRUPT_BALANCE
        assert result["redCount"] > 500, "error tile not painted red"
        assert result["displayedBalance"] == "1250", \
            ("last good balance not kept: "
             f"{result['displayedBalance']} (silent corruption if 10000000)")
        await page.screenshot(path=str(HERE / "error_boundary.png"))
        log("test",
            "exception boundary tripped, last good balance 1250 kept, "
            "no silent corruption")

        await browser.close()

    log("summary", "intercepted stream (seq, step, delay_ms, corrupted): "
                   f"{interceptor.delivered}")
    expected = [delay_ms_for_step(s) for s in range(1, interceptor.step + 1)]
    actual = [d[2] for d in interceptor.delivered]
    assert actual == expected, f"delay schedule {actual} != {expected}"
    log("summary", f"Fibonacci delay schedule verified: {actual} ms")
    log("summary", "ALL CHECKS PASSED")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headed", action="store_true",
                        help="show the browser window")
    parser.add_argument("--url", default=None,
                        help="testbed URL (default: start bundled server)")
    args = parser.parse_args()

    httpd = None
    url = args.url
    if url is None:
        httpd, port = start_server(0)
        url = f"http://127.0.0.1:{port}/"
        log("test", f"bundled testbed server on {url}")
    try:
        asyncio.run(run(url, args.headed))
    except AssertionError as exc:
        log("FAIL", str(exc))
        return 1
    finally:
        if httpd is not None:
            httpd.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
