#!/usr/bin/env python3
"""Headless-browser verification of demo.html (optional, needs Playwright).

The Node suite (test_node.js) validates the traversal algorithm against
a DOM test double; this script validates the part a test double cannot:
that a real browser really seals the closed root, and that the Layer-3
pre-load hook really retains it.

  plain demo.html          -> Layer 1 must report status 'sealed' with
                              the boundary at payment-terminal, and
                              host.shadowRoot must be null in-page.
  demo.html?instrument=1   -> the same search must report 'found' and
                              clicking the located button must trigger
                              the aria-live status inside the sandbox.

Serves this folder on an ephemeral localhost port itself; no manual
http.server needed. Requires: pip install playwright &&
python -m playwright install chromium.

Run:  python3 browser_check.py     Exit code 0 = both modes correct.
"""

import functools
import http.server
import sys
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent


def serve() -> tuple[http.server.ThreadingHTTPServer, int]:
    """Serve this folder on an ephemeral port; return (server, port)."""
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(HERE))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def main() -> int:
    httpd, port = serve()
    base = f"http://127.0.0.1:{port}/demo.html"
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch()
            except Exception as exc:
                if "Executable doesn't exist" not in str(exc):
                    raise
                # Full Chromium build installed without headless shell.
                browser = pw.chromium.launch(channel="chromium")
            page = browser.new_page()

            # -- Plain mode: the closed root must really be sealed. --
            page.goto(base)
            sealed_shadow = page.evaluate(
                "() => document.querySelector('enterprise-portal')"
                ".shadowRoot.querySelector('payment-terminal')"
                ".shadowRoot === null")
            print(f"plain: payment-terminal.shadowRoot === null -> "
                  f"{sealed_shadow}")
            assert sealed_shadow, "closed root unexpectedly reachable"
            page.click("#run-layer1")
            page.wait_for_function(
                "() => document.getElementById('out')"
                ".textContent.includes('status:')")
            out = page.inner_text("#out")
            print("plain demo output:\n" + "\n".join(
                "  " + line for line in out.splitlines()))
            assert "status: sealed" in out, out
            assert "payment-terminal" in out, out

            # -- Instrumented mode: Layer-3 hook retains the root. --
            page.goto(base + "?instrument=1")
            page.click("#run-layer1")
            page.wait_for_function(
                "() => document.getElementById('out')"
                ".textContent.includes('status:')")
            out = page.inner_text("#out")
            print("instrumented demo output:\n" + "\n".join(
                "  " + line for line in out.splitlines()))
            assert "status: found" in out, out
            assert "clicked" in out, out

            browser.close()
    finally:
        httpd.shutdown()
    print("BROWSER CHECK PASSED: sealed without hook, found+clicked with hook")
    return 0


if __name__ == "__main__":
    sys.exit(main())
