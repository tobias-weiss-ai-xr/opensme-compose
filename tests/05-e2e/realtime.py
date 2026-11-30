#!/usr/bin/env python3
"""tests/05-e2e/realtime.py — real-time intercom journey (slice 1).

Two authenticated portal sessions with DISTINCT OIDC identities: one posts a
note and creates a task; the other listens on /api/events. The team note must
arrive over SSE within seconds; the recipient-scoped task event must NOT reach
the other viewer. Only a disabled/unreachable stream (HTTP 204 / transport
error) skips cleanly: with SSE enabled, an inability to establish two distinct
identities or to run the privacy assertion is a hard failure.

Usage:
    python3 tests/05-e2e/realtime.py [domain]   # default: opensme.local
"""

import argparse
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib3
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import Result
import requests

from run import fetch_seeded, load_env_file, portal_login
# Reuse the Identity-provisioning helpers already exercised by the session
# lifecycle journey: two *distinct* OIDC subs are needed for the privacy leg.
from session_lifecycle import provision_user, purge_user

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
T = 15
WINDOW = 3
LOCALISH_SUFFIXES = (".local", ".localhost", ".test", ".invalid")


def install_dns_fallback():
    """Same .local fallback as the sibling journeys (CI runners have no DNS)."""
    original = socket.getaddrinfo

    def patched(host, *args, **kwargs):
        try:
            return original(host, *args, **kwargs)
        except socket.gaierror:
            if (isinstance(host, str)
                    and re.fullmatch(r"[a-zA-Z0-9.-]+", host)
                    and any(host.endswith(s) for s in LOCALISH_SUFFIXES)):
                return original("127.0.0.1", *args, **kwargs)
            raise

    socket.getaddrinfo = patched


def new_session():
    s = requests.Session()
    s.verify = False
    s.trust_env = False
    return s


def safe_cleanup(result, cleanup, what):
    """Run a cleanup step without ever letting it escape the Result-based rc."""
    try:
        cleanup()
    except Exception as exc:
        result.warn(f"{what} cleanup failed ({exc.__class__.__name__}: {exc})")


def safe_close(result, session, what):
    try:
        session.close()
    except Exception as exc:
        result.warn(f"{what} close failed ({exc.__class__.__name__}: {exc})")


def restore_credentials(result, saved):
    """Undo the temporary OIDC login override, one key at a time."""
    for key, value in zip(
        ("E2E_ZITADEL_LOGIN_NAME", "ZITADEL_ADMIN_PASSWORD"), saved
    ):
        try:
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        except Exception as exc:
            result.warn(f"could not restore {key} ({exc.__class__.__name__}: {exc})")


def viewer_sub(session, base):
    """OIDC sub of the signed-in viewer, or None when unreadable."""
    try:
        r = session.get(base + "/api/session", timeout=T)
        if r.status_code != 200:
            return None
        data = r.json()
        return data["user"]["sub"] if data.get("authenticated") else None
    except (requests.RequestException, KeyError, ValueError):
        return None


def open_stream(session, base):
    """Open the authenticated SSE stream (cursor is set at connect time).

    Accept-Encoding: identity — requests defaults to `gzip, deflate`, and a
    gzipped SSE body buffers (Next's compression layer / any intermediary),
    stalling frames behind the first flush. The stream must traverse every
    hop UNCOMPRESSED; SSE frames are tiny and latency-bound.
    """
    r = session.get(base + "/api/events", stream=True,
                    timeout=(5, WINDOW + 2), verify=False,
                    headers={"Accept-Encoding": "identity"})
    # Server-side evidence for delivery stalls: which transformations did
    # each proxy layer claim to apply to this response?
    try:
        print(f"  [sse] status={r.status_code} "
              f"source={r.headers.get('x-events-source')!r} "
              f"referrer-policy={r.headers.get('referrer-policy')!r} "
              f"content-encoding={r.headers.get('content-encoding')!r} "
              f"transfer-encoding={r.headers.get('transfer-encoding')!r}")
    except Exception:
        pass
    return r


def has_kind(payloads, kind, marker=None):
    """True when a collected payload is `kind` (and carries `marker`, if set)."""
    return any(
        p.get("kind") == kind
        and (marker is None or marker in json.dumps(p))
        for p in payloads
    )


def stream_frames(stream, on_ready=None, expect=None, marker=None,
                  wait_ready_s=None, window_s=None, collect_gate=None,
                  gate_wait_s=None):
    """ONE single iter_lines pass per streaming HTTP response.

    requests/urllib3 do NOT survive a second `iter_lines()` on the same
    streaming response: once the first generator is abandoned mid-stream
    (e.g. after a `wait_for_ready` pre-pass), the follow-up call sees an
    exhausted/EOF stream and yields nothing (CI 2026-11-29: the portal logged
    every frame delivered, the client read zero raw lines). Everything a leg
    needs therefore happens inside this single pass:

    * readiness: the backend's `ready` frame (emitted only after the cursor
      check is conclusive and a batch read succeeded),
    * `on_ready`: fired ONCE when `ready` lands — e.g. the note POST that the
      listener must precede (cursor at `$`),
    * collection: `event:`/`data:` blocks, parsed as JSON payloads; keep-alive
      comments skipped. `expect`+`marker` short-circuits once the SPECIFIC
      event lands.

    The collect window starts when `on_ready` returns, so its POST retries do
    not eat into the window. A dead connection (read timeout) or the ready
    deadline simply ends the pass with whatever was collected.
    Returns (payloads, ready_seen).
    """
    if wait_ready_s is None:
        wait_ready_s = WINDOW
    if window_s is None:
        window_s = WINDOW
    if gate_wait_s is None:
        # generous: the caller may spend up to 3 POST retries × (T + 2s)
        # before opening the collection gate
        gate_wait_s = 3 * (T + 2) + 10
    payloads = []
    ready = False
    posted = on_ready is None
    end = None
    started = time.time()
    buf = []
    stream_frames.raw_lines = 0
    try:
        for line in stream.iter_lines(decode_unicode=True):
            stream_frames.raw_lines += 1
            if line:
                buf.append(line)
            elif buf:
                block = "\n".join(buf)
                buf = []
                if not block.startswith(":"):  # keep-alive: parse, no proof
                    event = None
                    data = ""
                    for ln in block.splitlines():
                        if ln.startswith("event:"):
                            event = ln[len("event:"):].strip()
                        elif ln.startswith("data:"):
                            data += ln[len("data:"):].strip()
                    if event == "ready":
                        ready = True
                    elif event and data:
                        try:
                            payloads.append(json.loads(data))
                        except json.JSONDecodeError:
                            pass
            # Window/expect checks on EVERY iteration — keep-alive-only
            # stretches must still end the pass once the window closes.
            if ready and not posted:
                posted = True
                if on_ready is not None:
                    on_ready()
                if collect_gate is None:
                    end = time.time() + window_s
                # else: window opens when the caller's gate opens (see
                # collect_gate below) — CI 2026-11-30 flake: with two
                # concurrent streams, B's window used to start at B-ready
                # while the main thread was still waiting for A-ready /
                # doing POST retries, so the window could be half-spent or
                # closed before the event was even created.
            if collect_gate is not None and ready:
                if end is None:
                    if collect_gate.is_set():
                        end = time.time() + window_s
                    elif time.time() > started + wait_ready_s + gate_wait_s:
                        break  # gate never opened — fail via ready/seen
            if end is not None and time.time() > end:
                break
            if expect and has_kind(payloads, expect, marker):
                break
            if not ready and time.time() > started + wait_ready_s:
                break
    except requests.RequestException as exc:
        stream_frames.raw_lines = (
            f"{stream_frames.raw_lines} (interrupted: {exc.__class__.__name__})")
    return payloads, ready


def pump(stream, sink, collect_gate=None, **kwargs):
    """Run stream_frames in its own thread — one pass, one owner per stream.

    Two SSE responses must be read CONCURRENTLY (task leg: B's stream and A's
    actor stream each need a ready-wait + collection). Each thread performs
    exactly one stream_frames pass on its own response; results land in
    `sink` as {"seen": [...], "ready": bool}.
    """
    def run():
        try:
            # Signal readiness the MOMENT the `ready` frame lands, so the
            # main thread can POST before the collection window closes.
            kwargs.setdefault("on_ready", lambda: sink.__setitem__("ready", True))
            seen, ready = stream_frames(stream, collect_gate=collect_gate, **kwargs)
            sink["seen"], sink["ready"] = seen, ready
        except Exception as exc:  # keep the join() bounded
            sink["seen"], sink["ready"] = [], False
            sink["error"] = f"{exc.__class__.__name__}: {exc}"
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th


def second_session(result, base, idp):
    """Log session B in as a DISTINCT throw-away IdP user.

    portal_login() always reads E2E_ZITADEL_LOGIN_NAME/ZITADEL_ADMIN_PASSWORD,
    so the throw-away user (created with the seeded machine PAT) is logged in
    by temporarily overriding those two settings. Returns (session, cleanup,
    error); `error` is None only when B really is a different identity. There
    is deliberately NO shared-admin fallback: with SSE enabled the privacy
    assertion is mandatory, so a setup failure must fail the journey. The
    caller owns `cleanup` and must run it through safe_cleanup().
    """
    session = new_session()

    def noop():
        pass

    try:
        pat = (os.environ.get("E2E_ZITADEL_PAT")
               or load_env_file().get("E2E_ZITADEL_PAT")
               or fetch_seeded("/machinekey/pat"))
    except Exception as exc:
        return None, noop, f"machine PAT lookup failed ({exc.__class__.__name__})"
    if not pat:
        return None, noop, "no seeded machine PAT for user provisioning"

    uname = "e2e-realtime-" + secrets.token_hex(3)
    try:
        uid, pw = provision_user(session, idp, pat, uname)
    except Exception as exc:
        return None, noop, f"user provisioning failed ({exc.__class__.__name__}: {exc})"
    if not uid:
        return None, noop, "user provisioning returned no user id"

    def cleanup():
        purge_user(new_session(), idp, pat, uname)

    saved = (os.environ.get("E2E_ZITADEL_LOGIN_NAME"),
             os.environ.get("ZITADEL_ADMIN_PASSWORD"))
    try:
        os.environ["E2E_ZITADEL_LOGIN_NAME"] = uname
        os.environ["ZITADEL_ADMIN_PASSWORD"] = pw
    except Exception as exc:
        result.warn(f"login override failed ({exc.__class__.__name__}: {exc})")
        restore_credentials(result, saved)
        safe_cleanup(result, cleanup, "throw-away IdP user")
        return None, noop, "could not override login credentials"

    try:
        logged_in = portal_login(session, base, idp)
    except Exception as exc:
        logged_in = False
        result.warn(f"distinct user login raised {exc.__class__.__name__}: {exc}")
    finally:
        restore_credentials(result, saved)

    if not logged_in:
        safe_cleanup(result, cleanup, "throw-away IdP user")
        return None, noop, "throw-away user OIDC login failed"
    return session, cleanup, None


def run_journey(result, a, b, base):
    try:
        probe = open_stream(b, base)
    except requests.RequestException as exc:
        result.skip(f"SSE endpoint unreachable ({exc.__class__.__name__}) — journey skipped")
        return 0
    status = probe.status_code
    probe.close()
    if status == 204:
        if os.environ.get("EVENTS_ENABLED") == "1":
            # This journey was launched WITH events demanded (CI sets
            # EVENTS_ENABLED=1 job-wide); a 204 means the running portal
            # lost its enablement (e.g. recreated by an intermediate
            # journey with a scrubbed shell) — a boot regression to fail,
            # never a legitimate polling-fallback skip.
            result.fail("SSE endpoint disabled (HTTP 204) despite EVENTS_ENABLED=1 "
                        "— portal booted without event bus enablement")
            return 1
        result.skip("SSE endpoint disabled (HTTP 204) — polling fallback, journey skipped")
        return 0
    if status != 200:
        # CI sets EVENTS_ENABLED=1 for this job, so anything other than 204 is
        # a proxy/auth/cap regression, not an intentionally disabled feature.
        result.fail(f"SSE endpoint returned HTTP {status}; expected 200 with EVENTS_ENABLED=1")
        return 1
    result.ok("SSE endpoint reachable (EVENTS_ENABLED)")

    # The privacy filter compares OIDC subs. Without two readable, different
    # subs the task leg cannot prove anything — fail, never skip.
    sub_a, sub_b = viewer_sub(a, base), viewer_sub(b, base)
    if sub_a is None or sub_b is None:
        result.fail(f"OIDC sub not readable from /api/session (A={sub_a!r}, B={sub_b!r})")
        return 1
    if sub_a == sub_b:
        result.fail(f"both portal sessions share the same OIDC sub ({sub_a!r})")
        return 1
    result.ok("two distinct OIDC identities confirmed")

    # A fresh connection starts its XREAD cursor at `$`, so the listener must
    # be attached BEFORE the POST — otherwise the event is published while no
    # reader is connected and the assertion fails for the wrong reason.
    note = "realtime journey " + str(int(time.time()))
    sent = {}
    try:
        with open_stream(b, base) as stream:
            if stream.status_code != 200:
                result.fail(f"note leg SSE stream HTTP {stream.status_code} — delivery assertion cannot run")
                return 1

            def post_note():
                # Retry transient non-201s: the shared entrypoint rate-limit
                # bucket (avg 100/s, burst 200, per source IP) can still be
                # refilling after the rate-limit journey's 1000-req flood —
                # a 429/5xx here is environment noise, not a product regression.
                for attempt in range(3):
                    sent["r"] = a.post(base + "/api/intercom",
                                       json={"text": note, "kind": "info"}, timeout=T)
                    if sent["r"] is not None and sent["r"].status_code == 201:
                        break
                    time.sleep(2)

            # ONE single pass on B's stream: ready-wait → POST → collect.
            # (A second iter_lines on the same response reads nothing —
            # abandoned-generator EOF, the 2026-11-29 CI regression.)
            seen, ready = stream_frames(stream, on_ready=post_note,
                                        expect="intercom.created")
    except requests.RequestException as exc:
        result.fail(f"note leg request failed: {exc.__class__.__name__}")
        return 1
    if not ready:
        result.fail(f"note leg SSE reader never became live "
                    f"(raw_lines={getattr(stream_frames, 'raw_lines', '?')})")
        return 1
    r = sent.get("r")
    if r is None or r.status_code != 201:
        # Never trust Response truthiness here: requests makes every
        # >=400 response FALSY (`bool(r) == r.ok`), which misreported
        # real HTTP errors as "no response".
        body = ""
        if r is not None:
            body = (r.text or "")[:200]
        result.fail(f"note post failed: HTTP {r.status_code if r is not None else 'no response'}"
                    + (f" — {body}" if body else ""))
        return 1
    kinds = [e.get("kind") for e in seen]
    (result.ok if "intercom.created" in kinds else result.fail)(
        "intercom.created event delivered across sessions"
        if "intercom.created" in kinds
        else f"intercom.created event missing (saw {kinds}, "
             f"raw_lines={getattr(stream_frames, 'raw_lines', '?')})"
    )

    # Prove THIS stream is live before trusting the absence of task.created:
    # a witness Team event from A must reach B first. A dead/non-200 stream
    # would otherwise make "no leak" pass vacuously.
    marker = "sse-liveness-" + secrets.token_hex(6)
    control = {}
    created = {}
    actor_seen = []
    try:
        with open_stream(b, base) as stream, open_stream(a, base) as actor_stream:
            if stream.status_code != 200 or actor_stream.status_code != 200:
                result.fail(f"task leg SSE streams not healthy (B={stream.status_code}, "
                            f"A={actor_stream.status_code}) — privacy assertion cannot run")
                return 1
            # ONE pass per response, read CONCURRENTLY (a second iter_lines
            # on the same response reads nothing — abandoned-generator EOF).
            # Collection windows are GATED: they open only after the main
            # thread actually POSTed the events, so POST retries or a slow
            # sibling ready cannot eat the window (CI 2026-11-30 flake).
            b_sink, a_sink = {}, {}
            gate_b, gate_a = threading.Event(), threading.Event()
            tb = pump(stream, b_sink, collect_gate=gate_b,
                      wait_ready_s=WINDOW * 3, window_s=WINDOW * 3)
            ta = pump(actor_stream, a_sink, collect_gate=gate_a,
                      wait_ready_s=WINDOW * 3, window_s=WINDOW * 3)
            deadline = time.time() + WINDOW * 2
            while time.time() < deadline:
                if b_sink.get("ready") and a_sink.get("ready"):
                    break
                time.sleep(0.2)
            if not (b_sink.get("ready") and a_sink.get("ready")):
                result.fail("task leg SSE readers never became live — privacy assertion "
                            f"cannot run (B ready={b_sink.get('ready')}, "
                            f"A ready={a_sink.get('ready')}, B err={b_sink.get('error')}, "
                            f"A err={a_sink.get('error')})")
                return 1
            # Same transient-retry rationale as the note leg above.
            for attempt in range(3):
                control["r"] = a.post(base + "/api/intercom",
                                      json={"text": "control " + marker, "kind": "info"},
                                      timeout=T)
                if control["r"] is not None and control["r"].status_code == 201:
                    break
                time.sleep(2)
            if control["r"] is None or control["r"].status_code != 201:
                code = control["r"].status_code if control["r"] is not None else "no response"
                result.fail(f"liveness control note failed: HTTP {code}")
                return 1
            # Open B's collection window only now — the control event is
            # actually in flight.
            gate_b.set()
            # TaskCreate requires `assignee`; recipients are the actor's sub,
            # the stamped author (A's email) and this unrelated assignee —
            # never B's identity.
            for attempt in range(3):
                created["r"] = a.post(base + "/api/tasks",
                                      json={"title": "realtime-private",
                                            "assignee": "realtime-journey@example.invalid"},
                                      timeout=T)
                if created["r"] is not None and created["r"].status_code == 201:
                    break
                time.sleep(2)
            if created["r"] is None or created["r"].status_code != 201:
                code = created["r"].status_code if created["r"] is not None else "no response"
                result.fail(f"task creation failed: HTTP {code}")
                return 1
            # Open A's collection window after the task event exists.
            gate_a.set()
            tb.join(timeout=WINDOW * 3 + 5)
            ta.join(timeout=WINDOW * 3 + 5)
            control_seen = b_sink.get("seen") or []
            actor_seen = a_sink.get("seen") or []
            seen2 = control_seen
            if not has_kind(control_seen, "intercom.created", marker):
                kinds_seen = [e.get("kind") for e in control_seen]
                result.fail(f"SSE liveness control not received on session B "
                            f"(saw {kinds_seen}, raw_lines={getattr(stream_frames, 'raw_lines', '?')}, "
                            f"B thread_alive={tb.is_alive()}, A thread_alive={ta.is_alive()}, "
                            f"gates set=(B={gate_b.is_set()}, A={gate_a.is_set()}), "
                            f"B err={b_sink.get('error')})")
                return 1
            result.ok("SSE liveness control delivered before privacy assertion")
    except requests.RequestException as exc:
        result.fail(f"task leg request failed: {exc.__class__.__name__}")
        return 1
    r = created.get("r")
    if r is None or r.status_code != 201:
        result.fail(f"task creation failed (HTTP {r.status_code if r is not None else 'no response'})"
                    " — privacy assertion cannot run")
        return 1
    # A silent XADD failure would make "not leaked" pass vacuously — there
    # would be no task event to filter at all.
    if not has_kind(actor_seen, "task.created"):
        result.fail(f"actor A did not receive its own task.created (saw "
                    f"{[e.get('kind') for e in actor_seen]}) — privacy assertion would be vacuous")
        return 1
    result.ok("actor receives own task.created before privacy assertion")
    kinds2 = [e.get("kind") for e in seen2]
    (result.ok if "task.created" not in kinds2 else result.fail)(
        "private task event not leaked"
        if "task.created" not in kinds2
        else f"task.created leaked to another session ({kinds2})"
    )
    return 1 if result.failed else 0


def main():
    ap = argparse.ArgumentParser(description="real-time events journey")
    ap.add_argument("domain", nargs="?", default="opensme.local")
    args = ap.parse_args()

    install_dns_fallback()
    result = Result("realtime")
    result.header(f"openSME e2e real-time events — domain={args.domain}")

    # Established convention (intercom/broadcast/polls/...): scripts/demo.sh
    # exports PORTAL_DOMAIN=portal.opensme.local; the IdP is auth.<domain>.
    base = f"https://portal.{args.domain}"
    idp = f"https://auth.{args.domain}"

    a = new_session()
    try:
        primary_ok = portal_login(a, base, idp)
    except Exception as exc:
        primary_ok = False
        result.warn(f"primary portal login raised {exc.__class__.__name__}: {exc}")
    if not primary_ok:
        result.fail("primary portal login failed")
        safe_close(result, a, "primary session")
        result.summary()
        return 1

    b, cleanup_b, setup_error = second_session(result, base, idp)
    if b is None:
        result.fail(f"distinct second session unavailable: {setup_error}")
        safe_cleanup(result, cleanup_b, "throw-away IdP user")
        safe_close(result, a, "primary session")
        result.summary()
        return 1
    result.ok("two portal sessions established (distinct identities)")

    try:
        rc = run_journey(result, a, b, base)
    except Exception as exc:
        result.fail(f"journey error: {exc.__class__.__name__}: {exc}")
        rc = 1
    finally:
        safe_cleanup(result, cleanup_b, "throw-away IdP user")
        safe_close(result, a, "primary session")
        safe_close(result, b, "secondary session")
    result.summary()
    return rc


if __name__ == "__main__":
    sys.exit(main())
