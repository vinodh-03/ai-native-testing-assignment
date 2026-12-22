#!/usr/bin/env python3
"""
Runs ALL Q2 paths for real and captures everything to run_log.txt:
  Path A (protected):  mock server with replay protection ON
                       -> identical replay must be rejected with 409.
  Path B (vulnerable): SEPARATED demo -- same server started with
                       --disable-replay-protection
                       -> identical replay succeeds, client logs/raises the
                          HIGH-RISK DATA-MUTATION VULNERABILITY alert.

  Path C (edge cases): test_edge_cases.py -- tampered MAC/body, expired
                       and future timestamps, wrong nonce, unknown id,
                       re-signed nonce reuse, 8-way concurrent replay.

Paths A/B each use a fresh server on an ephemeral port and a fresh
client subprocess, so no state leaks between paths; Path C runs its
own in-process gateway.  Usage:  python3 run_demo.py
"""

import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))


def run_path(title: str, server_args: list[str],
             client_args: list[str], log_lines: list[str]) -> int:
    def emit(line: str = "") -> None:
        print(line, flush=True)
        log_lines.append(line)

    emit("=" * 72)
    emit(title)
    emit("=" * 72)

    server = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "mock_server.py"),
         "--port", "0"] + server_args,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    # Drain server output in a thread; capture its PORT= line.
    port_holder = {}

    def drain() -> None:
        for line in server.stdout:
            line = line.rstrip("\n")
            emit(f"  {line}")
            if line.startswith("PORT="):
                port_holder["port"] = int(line.split("=", 1)[1])

    drainer = threading.Thread(target=drain, daemon=True)
    drainer.start()

    # Wait for the port announcement (server prints it immediately).
    for _ in range(200):
        if "port" in port_holder:
            break
        threading.Event().wait(0.05)
    port = port_holder["port"]

    try:
        client = subprocess.run(
            [sys.executable, os.path.join(HERE, "test_replay.py"),
             "--base-url", f"http://127.0.0.1:{port}"] + client_args,
            capture_output=True, text=True, timeout=30)
        for line in (client.stdout + client.stderr).splitlines():
            emit(line)
        emit(f"[client exit code: {client.returncode}]")
        return client.returncode
    finally:
        server.terminate()
        server.wait(timeout=5)
        drainer.join(timeout=2)
        emit()


def run_edge_cases(log_lines: list[str]) -> int:
    """Path C: negative/edge suite as a subprocess (own gateway)."""
    def emit(line: str = "") -> None:
        print(line, flush=True)
        log_lines.append(line)

    emit("=" * 72)
    emit("PATH C -- EDGE CASES (test_edge_cases.py): expect all PASS")
    emit("=" * 72)
    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "test_edge_cases.py")],
        capture_output=True, text=True, timeout=60)
    for line in (proc.stdout + proc.stderr).splitlines():
        emit(line)
    emit(f"[edge-case exit code: {proc.returncode}]")
    emit()
    return proc.returncode


def main() -> int:
    log_lines = []
    rc_a = run_path(
        "PATH A -- PROTECTED SERVER (replay protection ON): expect 409",
        server_args=[], client_args=["--expect", "protected"],
        log_lines=log_lines)
    rc_b = run_path(
        "PATH B -- VULNERABILITY DEMO (server --disable-replay-protection): "
        "expect duplicate success + HIGH-RISK alert",
        server_args=["--disable-replay-protection"],
        client_args=["--expect", "vulnerable"],
        log_lines=log_lines)

    rc_c = run_edge_cases(log_lines=log_lines)

    summary = (f"SUMMARY: protected path exit={rc_a} (0=PASS), "
               f"vulnerable-demo path exit={rc_b} (0=alert demonstrated), "
               f"edge-case path exit={rc_c} (0=all PASS)")
    print(summary)
    log_lines.append(summary)

    with open(os.path.join(HERE, "run_log.txt"), "w") as fh:
        fh.write("\n".join(log_lines) + "\n")
    print(f"run_log.txt written ({len(log_lines)} lines)")
    return 0 if rc_a == 0 and rc_b == 0 and rc_c == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
