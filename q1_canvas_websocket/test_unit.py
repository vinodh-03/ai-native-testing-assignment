#!/usr/bin/env python3
"""Fast unit tests for Q1's pure logic -- no browser, no Playwright.

Covers the two pieces that must be exactly right before any end-to-end
run means anything:

1. The Fibonacci delay schedule (values, cap, monotonicity), imported
   from the dependency-free ``fibonacci_delay`` module.
2. The hand-written RFC 6455 codec in ``server.py``: the accept-key
   handshake against the RFC's own worked example, frame length
   encoding at the 125/126 and 65535/65536 boundaries, and decoding a
   masked client frame (clients must mask; servers must not).

The balance-validator rules live in the page (index.html) and are
checked in-browser by test_canvas_websocket.py, including boundary
values (0, the 1,000,000 cap, cap+1) and coercion traps
("0x10", "1_000", "Infinity", a raw number instead of a string).

Run:  python3 -m unittest test_unit -v     (standard library only)
"""

import socket
import struct
import unittest

from fibonacci_delay import DELAY_CAP_MS, delay_ms_for_step, fib
from server import encode_frame, read_frame, ws_accept_key


class TestFibonacciDelay(unittest.TestCase):
    def test_fib_values(self) -> None:
        self.assertEqual([fib(n) for n in range(9)],
                         [0, 1, 1, 2, 3, 5, 8, 13, 21])

    def test_fib_rejects_negative(self) -> None:
        with self.assertRaises(ValueError):
            fib(-1)

    def test_delay_schedule_exact(self) -> None:
        # The schedule the end-to-end run asserts on the wire.
        self.assertEqual([delay_ms_for_step(s) for s in range(1, 7)],
                         [1000, 1000, 2000, 3000, 5000, 8000])

    def test_delay_cap_never_exceeded(self) -> None:
        # The cap is the bounded-latency guarantee: steps far beyond
        # the test stream must still hold a message at most 8 s.
        for step in range(1, 51):
            self.assertLessEqual(delay_ms_for_step(step), DELAY_CAP_MS)
        self.assertEqual(delay_ms_for_step(50), DELAY_CAP_MS)

    def test_delay_monotonic_non_decreasing(self) -> None:
        delays = [delay_ms_for_step(s) for s in range(1, 21)]
        self.assertEqual(delays, sorted(delays))

    def test_delay_step_is_one_based(self) -> None:
        with self.assertRaises(ValueError):
            delay_ms_for_step(0)


class TestWebSocketCodec(unittest.TestCase):
    def test_accept_key_matches_rfc6455_example(self) -> None:
        # RFC 6455 section 1.3 worked example.
        self.assertEqual(
            ws_accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_encode_frame_short_length(self) -> None:
        frame = encode_frame(b"hi")
        self.assertEqual(frame, bytes([0x81, 2]) + b"hi")  # FIN+text, len 2

    def test_encode_frame_length_boundaries(self) -> None:
        # 125 is the largest 7-bit length; 126 switches to 16-bit,
        # 65536 switches to 64-bit (RFC 6455 section 5.2).
        self.assertEqual(encode_frame(b"x" * 125)[1], 125)
        frame126 = encode_frame(b"x" * 126)
        self.assertEqual(frame126[1], 126)
        self.assertEqual(struct.unpack(">H", frame126[2:4])[0], 126)
        frame_big = encode_frame(b"x" * 65536)
        self.assertEqual(frame_big[1], 127)
        self.assertEqual(struct.unpack(">Q", frame_big[2:10])[0], 65536)

    def test_read_frame_unmasks_client_frame(self) -> None:
        # Build a masked client text frame exactly as a browser sends
        # it, then check the server codec recovers the payload.
        payload = b'{"type":"hello"}'
        mask = b"\x01\x02\x03\x04"
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        wire = bytes([0x81, 0x80 | len(payload)]) + mask + masked
        left, right = socket.socketpair()
        try:
            left.sendall(wire)
            opcode, decoded = read_frame(right)
        finally:
            left.close()
            right.close()
        self.assertEqual(opcode, 0x1)
        self.assertEqual(decoded, payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)
