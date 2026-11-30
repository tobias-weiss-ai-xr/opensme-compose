#!/usr/bin/env python3
"""
check_realtime_gate.py — synthetic proof for the gated SSE collection
windows in tests/05-e2e/realtime.py (no network, no live stack).

CI 2026-11-30 flake: "SSE liveness control not received on session B
(saw [], raw_lines=64)". Root cause: with two concurrent streams the
collection window opened at B's `ready` frame while the main thread was
still waiting for A's ready / doing up-to-3 POST retries — the window
could be half-spent or closed before the event existed. The fix opens
each window only when the caller's collect_gate fires (after the POST
succeeded). This check proves, on fake streams:

  1. an event arriving well after `ready` is still collected when the
     gate opens late (the old code misses it — that IS the flake),
  2. the fast path (gate opens immediately) still collects,
  3. a never-opened gate ends the pass cleanly (bounded, ready visible).

Usage: python3 tests/00-static/check_realtime_gate.py
"""

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "05-e2e"))
import realtime as rt  # noqa: E402


class FakeStream:
    """Proper SSE framing: ready at ~0.2s, keep-alives until t=delay,
    then an intercom.created event every tick (until delay+4)."""

    def __init__(self, delay):
        self.delay = delay
        self.t0 = time.time()
        self.status_code = 200
        self.sent_ready = False

    def iter_lines(self, decode_unicode=True):
        while True:
            t = time.time() - self.t0
            if t > self.delay + 4:
                return
            if not self.sent_ready and t >= 0.2:
                yield "event: ready"
                yield "data: {}"
                yield ""
                self.sent_ready = True
                continue
            if t < self.delay:
                yield ": ka"
                yield ""
            else:
                yield "event: intercom.created"
                yield 'data: {"kind": "intercom.created", "note": "x"}'
                yield ""
            time.sleep(0.05)


def run_case(gate_delay, window_s=2.0):
    sink = {}
    gate = threading.Event()
    th = rt.pump(FakeStream(gate_delay), sink, collect_gate=gate,
                 wait_ready_s=2.0, window_s=window_s)

    def main_flow():
        while not sink.get("ready") and time.time() < 6:
            time.sleep(0.05)
        if gate_delay < 60:
            time.sleep(gate_delay)  # simulate slow POST retries
            gate.set()
        # else: gate never opens (bounded by gate_wait_s inside the pump)

    main = threading.Thread(target=main_flow)
    main.start()
    th.join(timeout=30)
    main.join(timeout=610)
    seen = sink.get("seen") or []
    ok = any(e.get("kind") == "intercom.created" for e in seen)
    return ok, sink


def main() -> int:
    errors = []
    ok, sink = run_case(gate_delay=3.0)
    if not ok:
        errors.append(f"late gate: event missed (saw {len(sink.get('seen') or [])} "
                      f"payloads, err={sink.get('error')}) — flake not fixed")
    else:
        print("  ok  late gate (3s of POST retries) still collects the event")

    ok, sink = run_case(gate_delay=0.2)
    if not ok:
        errors.append(f"fast path broken: saw={sink.get('seen')}, err={sink.get('error')}")
    else:
        print("  ok  fast path (immediate gate) collects the event")

    ok, sink = run_case(gate_delay=10**6)
    if ok or not sink.get("ready"):
        errors.append(f"never-opened gate misbehaves: ok={ok}, ready={sink.get('ready')}")
    else:
        print("  ok  never-opened gate ends the pass cleanly (ready visible)")

    if errors:
        for e in errors:
            print(f"  ✗ {e}")
        print("❌ realtime gate check: FAILED")
        return 1
    print("✅ realtime gate check: PASS (gated windows immune to POST-retry drift)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
