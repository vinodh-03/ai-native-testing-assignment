#!/usr/bin/env python3
"""Fibonacci delay schedule for the Q1 WebSocket interceptor.

Kept in its own dependency-free module (no Playwright import) so the
schedule can be unit-tested in milliseconds by ``test_unit.py`` without
launching a browser:

    delay(step) = min(BASE_DELAY_MS * Fibonacci(step), DELAY_CAP_MS)
    step = 1, 2, 3, ...  ->  1000, 1000, 2000, 3000, 5000, 8000, 8000, ...

The cap is the safety property: however long the stream runs, no single
message is ever held longer than ``DELAY_CAP_MS``, so worst-case latency
is bounded and total runtime grows with message count, not with
Fibonacci growth.
"""

BASE_DELAY_MS = 1000
DELAY_CAP_MS = 8000


def fib(n: int) -> int:
    """Return the n-th Fibonacci number (fib(1) == fib(2) == 1).

    Iterative, O(n) time / O(1) space; n is a small stream step here,
    so there is no need for memoisation or matrix exponentiation.
    """
    if n < 0:
        raise ValueError(f"fib() is defined for n >= 0, got {n}")
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a


def delay_ms_for_step(step: int) -> int:
    """Injected latency in ms for the 1-based stream ``step``, capped."""
    if step < 1:
        raise ValueError(f"stream steps are 1-based, got {step}")
    return min(BASE_DELAY_MS * fib(step), DELAY_CAP_MS)
