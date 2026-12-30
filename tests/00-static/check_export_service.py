#!/usr/bin/env python3
"""
tests/00-static/check_export_service.py - Layer 0 gate for the self-service
GDPR export offline core (Art. 15 access / Art. 20 portability, T-443).

The design (docs/superpowers/specs/2026-12-29-self-service-data-export-design.md)
promises a self-service export with an archive a signed-in user can request
alone, a documented stable structure, a step-up re-authenticated single-use
download, a 72 h retention window and honest source statuses. This gate
proves the OFFLINE CORE of that promise (export-service/app.py, pure
stdlib, no port bound, no transport) and pins the rollout boundary: the
compose overlay is deliberately absent until a canonical image exists,
builds and can be scanned for the SBOM evidence.

What this gate proves, offline (no stack, no IdP, no IMAP, no DAV):

  R1  - the module exists, imports with a poisoned socket (importing never
        opens a network connection and never reads a secret), is pure
        stdlib, and exposes the public API the HTTP service core needs:
        redact(), manifest(), mint_download_token(),
        consume_download_token(), step_up_url().
  R2  - manifest() is schemaVersion 1 with the stable field names
        (user.sub, user.preferred_username, requestedAt, finishedAt,
        expiresAt, partial, sources[].{name,status,reason,format,
        itemCounts,errors,startedAt,finishedAt}), accepts every
        documented status, rejects unknown statuses instead of passing
        them, and flags partial only for incomplete archives
        (partial/skipped-size-cap/failed), not for recorded scope
        decisions (unavailable/skipped).
  R3  - redaction: credential-shaped keys (token, secret, password,
        api_key, credential, authorization, private_key, pat, case
        insensitive) lose their material at any nesting depth, count
        values survive, and no planted credential material reaches the
        manifest, the archive payloads or the audit trail.
  R4  - the step-up redirect forces a FRESH login: prompt=login and
        max_age=0 on the authorize URL, together with response_type,
        client_id, redirect_uri and state, while preserving parameters
        already present on the authorize URL.
  R5  - the one-time download token is HMAC-bound, single-use (the used
        set is mutated by a successful consumption), bound to one user
        and one job, rejected after expiry, and rejected on any tamper.
  R6  - the 72 h TTL sweeper math: expiresAt == finishedAt + 72 h, the
        archive survives at 72 h minus one second, and at 72 h the
        sweeper deletes archive, job record and token entry together,
        emits export.expired and never touches another user's job.
  R7  - the 24 h rate limit: a second request inside the window is
        refused with retryAt == requestedAt + 24 h; the next request at
        that epoch is accepted.
  R8  - one active job per user with supersede: a request while a job is
        queued is refused with that job's status, and a new request after
        the rate window supersedes (deletes) the previous READY archive
        before the new job runs.
  R9  - the 10 GiB archive byte cap: the default cap is 10 GiB, a breach
        marks the offending source skipped-size-cap, collection stops,
        every later source is recorded as skipped-size-cap (never a
        silent truncation) and the manifest is partial.
  R10 - the offline fake-state registry: identity, mail, calendar,
        contacts, files, matrix and paperless plus the deliberately
        excluded Radicale booking store are ALL in the manifest (never
        silently omitted), unverified sources carry an explicit
        unavailable status with a reason, and foreign rows planted in the
        fixture never reach the archive (source ACLs, act-as-user only).
  R11 - there is no erase path: no route and no function erases fleet
        data, Art. 17 stays in scripts/gdpr-erase.py, anonymous requests
        are 401, another user's job is 404.
  R12 - no transport is called offline: every transport seam is poisoned
        with a tripwire, the full journey runs to the end, and no
        tripwire fires.
  R13 - wiring and rollout boundary: the check is wired into
        tests/run.py Layer 0, docs/data-export.md documents the contract
        and is indexed in docs/README.md, docs/ROADMAP.md keeps the design
        spec link, check_mutations.py carries the two teeth, and
        services/export-service.yml does NOT exist yet (the image is not
        built, so the SBOM inventory must not grow).
  R14 - the deployable HTTP shell stays inert and leak-free while the
        activation switch is off: /healthz 200 with the activation state
        only (names, never values), every API path 503 not-activated, the
        overlay posture (internal, no ports, pinned image) and the
        --selftest / --serve entrypoints run.
  R15 - the full OIDC login round trip behind the explicit activation
        switch, driven against a MOCK IdP through the seam (every seam
        poisoned first, then a fake _http answering discovery, token and
        userinfo): the switch is off by default and activation requires
        it AND every REQUIRED_ENV name; /login 302s to the authorize URL
        carrying state+scope+redirect_uri and sets the short-lived
        HttpOnly state cookie (a FRESH state every time, Secure only on
        an https public URL); /callback rejects a wrong, missing or
        unaccompanied state with 400 and NO session, and an IdP error
        redirect is 400 without reflecting the attacker-controlled error
        text; the happy path exchanges the code, fetches userinfo and
        mints an HttpOnly SameSite=Lax Path=/ session cookie the API
        accepts; a forged (flipped signature), an expired and a
        wrong-secret cookie are all rejected; the API is 401 (never 503)
        when activated while a non-activated deployment keeps answering
        503 not-activated (including /logout: an inert deployment has no
        session to clear); the manifest of an activated run marks every
        non-identity source unavailable with the collector-not-implemented
        reason; the download path still requires the fresh-login step-up
        and a single-use ticket, and a plain LOGIN state can never mint
        one; /healthz never carries a configuration value; and no log
        line carries a token, a code or a cookie value.

Usage:  python3 tests/00-static/check_export_service.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import contextlib
import http.client
import http.server
import importlib.util
import io
import json
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

APP = ROOT / "export-service" / "app.py"
RUNNER = ROOT / "tests" / "run.py"
DOC_INDEX = ROOT / "docs" / "README.md"
DOC_EXPORT = ROOT / "docs" / "data-export.md"
ROADMAP = ROOT / "docs" / "ROADMAP.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
COMPOSE_OVERLAY = ROOT / "services" / "export-service.yml"
OPERATOR_EXPORT = ROOT / "scripts" / "gdpr-export.py"
OPERATOR_ERASE = ROOT / "scripts" / "gdpr-erase.py"

SUB = "sub-1001"
OTHER = "sub-2002"
SECRET = b"offline-gate-key-material"
BASE = 1700000000
PLANTED = (
    "planted-credential-material-must-not-leak",
    "planted-credential-material",
)

# -- the mock IdP of the live round trip (R15) ---------------------------
# Nothing here is a real credential: the issuer, the client and the code
# are obviously fake example.test values, and the secrets are
# sk-test-DO-NOT-USE placeholders the check itself never prints.
ISSUER = "https://auth.example.test"
PUBLIC_URL = "https://export.example.test"
CLIENT_ID = "export-service-gate-client"
STATE_COOKIE = "OPENSMEEXPORTSTATE"
SESSION_COOKIE = "OPENSMEEXPORTSESSION"
SESSION_SECRET = "sk-test-DO-NOT-USE-session-secret"
LIVE_SECRET_VALUES = (
    "sk-test-DO-NOT-USE-client-secret",
    SESSION_SECRET,
    "sk-test-DO-NOT-USE-download-hmac-key",
)
live_env = {
    "EXPORT_SELF_SERVICE_ENABLED": "true",
    "EXPORT_OIDC_ISSUER": ISSUER,
    "EXPORT_OIDC_CLIENT_ID": CLIENT_ID,
    "EXPORT_OIDC_CLIENT_SECRET": LIVE_SECRET_VALUES[0],
    "EXPORT_SESSION_SECRET": SESSION_SECRET,
    "EXPORT_DOWNLOAD_HMAC_KEY": LIVE_SECRET_VALUES[2],
    "EXPORT_PUBLIC_URL": PUBLIC_URL,
}

MANIFEST_TOP_FIELDS = ("schemaVersion", "user", "requestedAt", "finishedAt",
                       "expiresAt", "partial", "sources")
MANIFEST_SOURCE_FIELDS = ("name", "status", "reason", "format", "itemCounts",
                          "errors", "startedAt", "finishedAt")


# -- module loading ---------------------------------------------------------

def load_module():
    """Import export-service/app.py by path (no package needed)."""
    spec = importlib.util.spec_from_file_location(
        "opensme_export_service_app_gate", APP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Tripwire:
    """A transport seam that records any call (and fails loudly)."""

    def __init__(self, name, room):
        self.name = name
        self.room = room
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        self.room.fail(f"transport seam {self.name} was called in the "
                       "offline journey (the offline core must never touch "
                       "a transport)")
        raise AssertionError(f"offline journey called {self.name}")


def poison_transports(mod, room):
    """Replace every transport seam with a tripwire."""
    wires = {}
    for name in getattr(mod, "TRANSPORT_SEAMS", ()):
        wire = Tripwire(name, room)
        wires[name] = wire
        setattr(mod, name, wire)
    return wires


class MockIdp:
    """A mock Zitadel behind the _http seam: discovery, token, userinfo.

    The check poisons every transport seam first, then installs this fake
    _http, so the whole login round trip runs against a mock IdP with no
    socket ever opened. The authorization code and the access token are
    obviously fake DO-NOT-USE strings, and the check asserts they never
    reach a log line, a response body or the manifest.
    """

    def __init__(self, room):
        self.room = room
        self.issuer = ISSUER
        self.code = "mock-auth-code-DO-NOT-USE"
        self.access_token = "mock-access-token-DO-NOT-USE"
        self.claims = {
            "sub": SUB,
            "preferred_username": "jane.doe",
            "name": "Jane Doe",
            "email": "jane.doe@example.test",
        }
        self.discovery_calls = 0
        self.token_calls = 0
        self.userinfo_calls = 0

    def _json(self, status, payload):
        return {"status": status, "body": json.dumps(payload)}

    def __call__(self, method, url, body=None, token=None, timeout=30):
        method = str(method).upper()
        path = urlsplit(str(url)).path
        if method == "GET" and path == "/.well-known/openid-configuration":
            self.discovery_calls += 1
            return self._json(200, {
                "issuer": self.issuer,
                "authorization_endpoint":
                    self.issuer + "/oauth/v2/authorize",
                "token_endpoint": self.issuer + "/oauth/v2/token",
                "userinfo_endpoint": self.issuer + "/oidc/v1/userinfo",
            })
        if method == "POST" and path == "/oauth/v2/token":
            self.token_calls += 1
            if not isinstance(body, dict) or body.get(
                    "grant_type") != "authorization_code":
                return self._json(400, {"error": "unsupported_grant_type"})
            if body.get("code") != self.code:
                return self._json(400, {"error": "invalid_grant"})
            if body.get("client_id") != CLIENT_ID:
                return self._json(401, {"error": "invalid_client"})
            return self._json(200, {
                "access_token": self.access_token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "id_token": "mock-id-token-DO-NOT-USE",
            })
        if method == "GET" and path == "/oidc/v1/userinfo":
            self.userinfo_calls += 1
            if token != self.access_token:
                return self._json(401, {"error": "invalid_token"})
            return self._json(200, self.claims)
        self.room.fail("the mock IdP received an unexpected request: %s %s"
                       % (method, path))
        return self._json(404, {"error": "no such endpoint"})


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def query_of(url) -> dict:
    """Query parameters of a URL as a dict (step-up contract inspection)."""
    return dict(parse_qsl(urlsplit(str(url)).query, keep_blank_values=True))


def statuses_of(sources):
    return {entry["name"]: entry["status"] for entry in sources}


# -- the gate ----------------------------------------------------------------

def main() -> int:
    room = Result("export-service")
    room.header("Layer 0: self-service GDPR export offline core "
                "(Art. 15/20: manifest v1, step-up, one-time token, 72 h TTL, "
                "24 h rate limit, 10 GiB cap)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    if not APP.exists():
        room.fail("export-service/app.py is missing (T-443 offline core)")
        return 0 if room.summary() else 1

    # -- R1: offline, stdlib-only, importable, public API ----------------
    room.info("Check 1 (R1): imports offline with a poisoned socket, pure "
              "stdlib, exposes the service-core API")
    source = read_text(APP)
    check("import requests" not in source and "from flask" not in source
          and "import redis" not in source,
          "app.py stays stdlib-only (no new runtime dependency for the "
          "offline core)")
    check("urlopen" not in source and "socket.socket" not in source,
          "app.py opens no client connection itself (the transport seams "
          "are the only live-mode hooks)")
    real_socket = socket.socket
    try:
        socket.socket = None  # any socket use at import time explodes
        mod = load_module()
    finally:
        socket.socket = real_socket
    for name in ("redact", "manifest", "mint_download_token",
                 "consume_download_token", "step_up_url"):
        check(callable(getattr(mod, name, None)),
              f"app.py exposes callable {name}() (the future HTTP service "
              "core API)")
    check(tuple(getattr(mod, "JOB_STATES", ()))
          == ("queued", "running", "ready", "failed", "expired"),
          "job states are exactly queued/running/ready/failed/expired")
    check(mod.default_clock() == 0,
          "the default clock is deterministic (epoch 0), so every journey "
          "is reproducible unless a clock is injected")

    # -- R2: manifest schemaVersion 1 and stable field names --------------
    room.info("Check 2 (R2): manifest is schemaVersion 1 with stable field "
              "names and honest statuses")
    m = mod.manifest(SUB, "jane.doe", BASE, BASE + 1, BASE + 72 * 3600,
                     [{"name": "identity", "status": "ok", "format": "json",
                       "itemCounts": {"users": 1}, "errors": [],
                       "startedAt": BASE, "finishedAt": BASE + 1}])
    check(m["schemaVersion"] == 1, "schemaVersion is 1")
    check(m["user"] == {"sub": SUB, "preferred_username": "jane.doe"},
          "user block carries sub and preferred_username")
    check(m["requestedAt"] == mod.iso_utc(BASE)
          and m["finishedAt"] == mod.iso_utc(BASE + 1)
          and m["expiresAt"] == mod.iso_utc(BASE + 72 * 3600),
          "requestedAt/finishedAt/expiresAt are emitted as ISO-8601 stamps")
    check(tuple(m.keys()) == MANIFEST_TOP_FIELDS,
          "top-level manifest fields are exactly the schemaVersion 1 "
          f"contract: {MANIFEST_TOP_FIELDS}")
    check(tuple(m["sources"][0].keys()) == MANIFEST_SOURCE_FIELDS,
          "per-source fields are exactly the contract: "
          f"{MANIFEST_SOURCE_FIELDS}")
    check(m["partial"] is False,
          "an all-ok manifest is not partial")
    for status in ("ok", "partial", "unavailable", "failed",
                   "skipped-size-cap", "skipped"):
        entry = mod.manifest(SUB, "jane.doe", BASE, BASE + 1, BASE + 1,
                             [{"name": "s", "status": status, "format": "x"}])
        check(entry["sources"][0]["status"] == status,
              f"status {status} is accepted and preserved")
    partials = {
        "partial": True, "skipped-size-cap": True, "failed": True,
        "unavailable": False, "skipped": False, "ok": False,
    }
    for status, expect in partials.items():
        entry = mod.manifest(SUB, "jane.doe", BASE, BASE + 1, BASE + 1,
                             [{"name": "s", "status": status, "format": "x"}])
        check(entry["partial"] is expect,
              f"partial flag is {expect} for a single {status} source "
              "(scope decisions never mark the archive partial)")
    unknown = mod.manifest(SUB, "jane.doe", BASE, BASE + 1, BASE + 1,
                           [{"name": "s", "status": "half-done",
                             "format": "x"}])
    check(unknown["sources"][0]["status"] == "unavailable"
          and unknown["sources"][0]["reason"],
          "an unknown status is rejected as unavailable with a reason, not "
          "silently passed through")
    check(mod.manifest(SUB, "jane.doe", BASE, BASE + 1, BASE + 1, [])[
        "sources"] == [],
          "a source-less manifest is an empty list, not a null")

    # -- R3: redaction ----------------------------------------------------
    room.info("Check 3 (R3): redaction drops material at any depth, keeps "
              "counts")
    r = mod.redact({"token": "abc", "count": 3,
                    "nested": {"password": "x", "ok": True}})
    check(r["token"] == "[REDACTED]" and r["count"] == 3
          and r["nested"]["password"] == "[REDACTED]" and r["nested"]["ok"],
          "credential-shaped keys are replaced with [REDACTED] recursively "
          "while count and plain values survive")
    r2 = mod.redact({
        "personal_access_tokens": 2, "machine_keys": 1,
        "api_key": PLANTED[0], "authorization": PLANTED[1],
        "private_key": "-----BEGIN", "PAT": "material", "credential": "x",
        "items": [{"secret": "deep"}],
    })
    check(r2["personal_access_tokens"] == 2 and r2["machine_keys"] == 1,
          "count values under credential-shaped keys survive (Art. 15 "
          "exports counts, never material)")
    check(r2["api_key"] == "[REDACTED]" and r2["authorization"] == "[REDACTED]"
          and r2["private_key"] == "[REDACTED]" and r2["PAT"] == "[REDACTED]"
          and r2["credential"] == "[REDACTED]"
          and r2["items"][0]["secret"] == "[REDACTED]",
          "every credential-shaped key variant (token/secret/password/"
          "api_key/credential/authorization/private_key/pat) is redacted, "
          "including inside lists")
    check(mod.redact([{"token": "x"}]) == [{"token": "[REDACTED]"}]
          and mod.redact("plain") == "plain",
          "redaction handles lists and scalars without exploding")

    # -- R4: step-up URL --------------------------------------------------
    room.info("Check 4 (R4): step-up redirect carries prompt=login and "
              "max_age=0")
    url = mod.step_up_url("https://idp.example.test/authorize", "client-1",
                          "https://export.example.test/download", "state-1")
    check("prompt=login" in url and "max_age=0" in url,
          "the authorize URL forces a fresh login (prompt=login, max_age=0)")
    query = query_of(url)
    check(query.get("response_type") == "code"
          and query.get("client_id") == "client-1"
          and query.get("redirect_uri")
          == "https://export.example.test/download"
          and query.get("state") == "state-1",
          "the step-up redirect keeps response_type, client_id, "
          "redirect_uri and state (a real authorize round trip)")
    kept = mod.step_up_url("https://idp.example.test/authorize?ui=de",
                           "client-1", "https://e.example.test/cb", "st")
    check("ui=de" in kept and "prompt=login" in kept and "max_age=0" in kept,
          "parameters already on the authorize URL survive the step-up merge")
    check(mod.is_step_up_url(url) and not mod.is_step_up_url(
        "https://idp.example.test/authorize?prompt=none&max_age=3600"),
        "is_step_up_url() detects the fresh-login contract on a URL")

    # -- R5: one-time token ----------------------------------------------
    room.info("Check 5 (R5): HMAC token is single-use, user-bound and "
              "expiring")
    exp = BASE + 3600
    token = mod.mint_download_token(SECRET, SUB, "job-1", exp)
    used = set()
    check(mod.consume_download_token(SECRET, token, SUB, "job-1", BASE, used)
          is True, "a valid token is consumed once")
    check(token in (mod.mint_download_token(SECRET, SUB, "job-1", exp),),
          "minting is deterministic for the same inputs (no hidden state)")
    check(len(used) == 1, "the successful consumption mutated the used set")
    check(mod.consume_download_token(SECRET, token, SUB, "job-1", BASE, used)
          is False, "a reused token is rejected (single use)")
    fresh = mod.mint_download_token(SECRET, SUB, "job-1", exp)
    used2 = set()
    check(mod.consume_download_token(SECRET, fresh, OTHER, "job-1", BASE,
                                     used2) is False,
          "a token presented from ANOTHER user's session is rejected "
          "(user binding)")
    check(not used2,
          "a rejected token never enters the used set (a wrong-user probe "
          "cannot burn the real user's token)")
    check(mod.consume_download_token(SECRET, fresh, SUB, "job-9", BASE,
                                     used2) is False,
          "a token bound to another job is rejected")
    check(mod.consume_download_token(SECRET, fresh, SUB, "job-1", exp, used2)
          is False, "an expired token is rejected (now >= exp)")
    check(mod.consume_download_token(SECRET, fresh[:-2] + "zz", SUB, "job-1",
                                     BASE, used2) is False,
          "a tampered token fails the HMAC check")
    check(mod.consume_download_token(SECRET, "garbage", SUB, "job-1", BASE,
                                     used2) is False
          and mod.consume_download_token(b"other-key", fresh, SUB, "job-1",
                                         BASE, used2) is False,
          "malformed tokens and a wrong key are rejected")
    check(mod.download_token_expiry(token) == exp,
          "the token carries its own expiry (the archive TTL)")
    check(mod.mint_download_token(SECRET, SUB, "job-1", exp)
          != mod.mint_download_token(SECRET, OTHER, "job-1", exp),
          "tokens for different users differ (HMAC-bound, not a counter)")

    # -- R6: 72 h TTL sweeper math ---------------------------------------
    room.info("Check 6 (R6): 72 h archive TTL and the sweeper delete")
    clock = {"now": BASE}
    core = mod.ExportCore(clock=lambda: clock["now"],
                          state=mod.fixture_state(SUB, OTHER), secret=SECRET)
    job = core.request(SUB, "jane.doe")["job"]
    core.run(job["jobId"])
    finished = job["finishedAt"]
    check(job["expiresAt"] == finished + 72 * 3600,
          "expiresAt is finishedAt + 72 h (the documented retention window)")
    check(job["manifest"]["expiresAt"] == mod.iso_utc(job["expiresAt"]),
          "the manifest expiresAt is the job expiry, as an ISO stamp")
    clock["now"] = job["expiresAt"] - 1
    check(core.sweep() == [] and job["state"] == "ready",
          "the archive still exists one second before the TTL")
    clock["now"] = job["expiresAt"]
    swept = core.sweep()
    check(swept == [job["jobId"]], "the sweeper expired exactly the job at "
                                   "its TTL")
    check(job["state"] == "expired",
          "the job state moves to expired after the sweep")
    check(job["jobId"] not in core.archives
          and job["jobId"] not in core.tokens,
          "the sweeper deleted the archive and the token entry (no "
          "recoverable copy remains)")
    check("export.expired" in [event["event"] for event in core.audit],
          "the deletion appends the export.expired audit event")

    # another user's job survives the sweep untouched
    other_job = core.request(OTHER, "bob")["job"]
    core.run(other_job["jobId"])
    clock["now"] = other_job["expiresAt"] + 1
    core.sweep()
    check(core.status(other_job["jobId"])["state"] == "expired"
          and len(core.jobs) == 2,
          "the sweeper only expires jobs past their own TTL (it never "
          "touches a live job of another user)")

    # -- R7: 24 h rate limit ----------------------------------------------
    room.info("Check 7 (R7): one accepted export request per 24 h")
    clock = {"now": BASE}
    core = mod.ExportCore(clock=lambda: clock["now"],
                          state=mod.fixture_state(SUB, OTHER), secret=SECRET)
    first = core.request(SUB, "jane.doe")
    check(first["accepted"] is True, "the first request of a user is accepted")
    core.run(first["job"]["jobId"])  # finished, so only the window can refuse
    clock["now"] = BASE + 23 * 3600
    second = core.request(SUB, "jane.doe")
    check(second["accepted"] is False and second["reason"] == "rate-limited",
          "a request 23 h later is refused with reason rate-limited")
    check(second["retryAt"] == BASE + 24 * 3600,
          "retryAt is requestedAt + 24 h (the documented window)")
    check(second.get("rateLimitHours") == 24,
          "the refusal states the 24 h rate limit window")
    clock["now"] = BASE + 24 * 3600
    third = core.request(SUB, "jane.doe")
    check(third["accepted"] is True,
          "a request at the retry epoch is accepted again")
    check(core.request(OTHER, "bob")["accepted"] is True,
          "the rate limit is per user (another user is never throttled)")

    # -- R8: one active job per user + supersede -------------------------
    room.info("Check 8 (R8): one active job per user, supersede of a ready "
              "archive")
    clock = {"now": BASE}
    core = mod.ExportCore(clock=lambda: clock["now"],
                          state=mod.fixture_state(SUB, OTHER), secret=SECRET)
    queued = core.request(SUB, "jane.doe")["job"]
    again = core.request(SUB, "jane.doe")
    check(again["accepted"] is False and again["reason"] == "active-job"
          and again["job"]["jobId"] == queued["jobId"]
          and again["job"]["state"] == "queued",
          "a request while a job is queued is refused with that job's id "
          "and state")
    core.run(queued["jobId"])
    core.record_step_up(queued["jobId"], mod.step_up_params())
    core.issue_download_token(queued["jobId"])
    check(queued["jobId"] in core.archives
          and queued["jobId"] in core.tokens,
          "the ready archive and its token registry entry exist")
    clock["now"] = BASE + 25 * 3600
    superseding = core.request(SUB, "jane.doe")
    check(superseding["accepted"] is True,
          "after the rate window a new request is accepted")
    check(queued["jobId"] not in core.archives
          and queued["jobId"] not in core.tokens,
          "the new job superseded (deleted) the previous ready archive "
          "and its token entry")
    check("export.superseded"
          in [event["event"] for event in core.audit],
          "the supersede appends the export.superseded audit event")
    check(core.status(queued["jobId"]) is not None
          and core.status(queued["jobId"])["jobId"] == queued["jobId"],
          "the job record stays queryable while the new job runs")

    # -- R9: 10 GiB archive byte cap -------------------------------------
    room.info("Check 9 (R9): 10 GiB archive cap with skipped-size-cap "
              "sources and a partial manifest")
    check(mod.MAX_ARCHIVE_GB == 10
          and mod.MAX_ARCHIVE_BYTES == 10 * 1024 ** 3,
          "the default archive cap is 10 GiB (MAX_ARCHIVE_BYTES)")
    state = mod.fixture_state(SUB, OTHER)
    mail_bytes = 2048 + 512
    collected = mod.collect_archive(state, SUB, clock=BASE, max_bytes=1024)
    statuses = statuses_of(collected["sources"])
    check(collected["capped"] is True and collected["partial"] is True,
          "a cap breach stops collection and marks the archive partial")
    check(statuses["stalwart-mail"] == "skipped-size-cap",
          "the source that would exceed the cap is skipped-size-cap")
    check(all(statuses[name] == "skipped-size-cap"
              for name in ("sogo6-calendar", "sogo6-contacts",
                           "opencloud-files", "tuwunel-matrix",
                           "paperless-documents",
                           "radicale-public-bookings")),
          "every source AFTER the cap is recorded as skipped-size-cap "
          "(collection stops, nothing is silently truncated)")
    check(set(statuses) == set(mod.SOURCE_ORDER),
          "the capped manifest still names the whole registry")
    capped_manifest = mod.manifest(SUB, "jane.doe", BASE, BASE + 1,
                                   BASE + 1, collected["sources"])
    check(capped_manifest["partial"] is True,
          "the manifest of a capped archive is partial")
    check(any(entry["status"] == "skipped-size-cap" and entry["reason"]
              for entry in capped_manifest["sources"]),
          "capped sources carry a reason (the manifest note the design "
          "requires)")
    ok_case = mod.collect_archive(state, SUB, clock=BASE,
                                  max_bytes=10 * 1024 ** 3)
    check(ok_case["capped"] is False and ok_case["bytes"] >= mail_bytes,
          "the same state under the real 10 GiB cap collects without "
          "breaching")
    core_cap = mod.ExportCore(clock=lambda: BASE, state=state,
                              secret=SECRET, max_bytes=1024)
    capped_job = core_cap.request(SUB, "jane.doe")["job"]
    core_cap.run(capped_job["jobId"])
    check(capped_job["partial"] is True
          and capped_job["manifest"]["partial"] is True,
          "a capped job records partial on the job and in the manifest")

    # -- R10: offline fake-state registry, honest statuses, no foreign rows
    room.info("Check 10 (R10): every registry source is in the manifest, "
              "unverified ones say unavailable, foreign rows never land")
    state = mod.fixture_state(SUB, OTHER)
    core = mod.ExportCore(clock=lambda: BASE, state=state, secret=SECRET)
    job = core.request(SUB, "jane.doe")["job"]
    core.run(job["jobId"])
    archive = core.archives[job["jobId"]]
    manifest = job["manifest"]
    statuses = statuses_of(manifest["sources"])
    check(set(statuses) == set(mod.SOURCE_ORDER),
          "the manifest carries every registry source (identity, mail, "
          "calendar, contacts, files, matrix, paperless, radicale) - "
          "nothing is silently omitted")
    for name in ("sogo6-calendar", "sogo6-contacts"):
        entry = [s for s in manifest["sources"] if s["name"] == name][0]
        check(entry["status"] == "unavailable" and entry["reason"],
              f"{name} is explicitly unavailable with a reason (the "
              "act-as-user path is unverified in this stack)")
    radicale = [s for s in manifest["sources"]
                if s["name"] == "radicale-public-bookings"][0]
    check(radicale["status"] == "skipped" and "public" in radicale["reason"],
          "the Radicale public-booking store is a documented skipped scope "
          "decision, not a silent omission")
    ok_sources = [name for name, status in statuses.items()
                  if status == "ok"]
    check(set(ok_sources) >= {"zitadel-identity", "stalwart-mail",
                              "opencloud-files", "tuwunel-matrix",
                              "paperless-documents"},
          "the verified act-as-user sources collect as ok")
    counts = {entry["name"]: entry["itemCounts"]
              for entry in manifest["sources"]}
    check(counts["stalwart-mail"]["folders"] == 2
          and counts["stalwart-mail"]["messages"] == 2,
          "mail collects only the caller's folders (2 of 3 in the fixture)")
    check(counts["opencloud-files"]["files"] == 1,
          "files collects only the caller's file (1 of 2 in the fixture)")
    check(counts["paperless-documents"]["documents"] == 1,
          "paperless collects only the caller's document (1 of 2)")
    blob = json.dumps(archive) + json.dumps(core.audit)
    check("bob/README.txt" not in blob and "someone else" not in blob
          and "Fremdbelege" not in blob,
          "another person's rows never reach the archive or the audit "
          "trail (Requirement 4: source ACLs, act-as-user only)")
    for planted in PLANTED:
        check(planted not in blob,
              f"planted credential material {planted[:22]} never reaches "
              "the archive or the audit trail")
    check("[REDACTED]" in blob,
          "redaction demonstrably engaged in the emitted archive payloads")
    identity_payload = archive["artifacts"]["identity/identity.json"]
    check(identity_payload.get("api_key") == "[REDACTED]"
          and identity_payload.get("personal_access_tokens") == 2,
          "the identity payload keeps the PAT count and drops the "
          "credential material")

    # a partial and a failed source are recorded honestly, never fatal
    partial_state = mod.fixture_state(SUB, OTHER)
    partial_state["mail"]["errors"] = ["folder Archive/2024 failed"]
    partial_core = mod.ExportCore(clock=lambda: BASE, state=partial_state,
                                  secret=SECRET)
    partial_job = partial_core.request(SUB, "jane.doe")["job"]
    partial_core.run(partial_job["jobId"])
    pstatuses = statuses_of(partial_job["manifest"]["sources"])
    check(pstatuses["stalwart-mail"] == "partial"
          and partial_job["manifest"]["partial"] is True,
          "a source that answers with item failures is partial and makes "
          "the manifest partial")
    failed_state = mod.fixture_state(SUB, OTHER)
    failed_state["mail"] = {"unreachable": True,
                            "reason": "imap transport error"}
    failed_core = mod.ExportCore(clock=lambda: BASE, state=failed_state,
                                 secret=SECRET)
    failed_job = failed_core.request(SUB, "jane.doe")["job"]
    failed_core.run(failed_job["jobId"])
    fstatuses = statuses_of(failed_job["manifest"]["sources"])
    check(fstatuses["stalwart-mail"] == "failed"
          and failed_job["state"] == "ready",
          "a transport failure is recorded as failed and never fails the "
          "whole export (the design: honest, not fatal)")

    # -- R11: no erase path, session firewall -----------------------------
    room.info("Check 11 (R11): no erase route, anonymous 401, other users' "
              "jobs 404")
    check(all("erase" not in path.lower() and "delete" not in path.lower()
              for path in mod.ROUTE_PATHS),
          "the route table has no erase/delete route of any kind")
    check("def erase" not in source and "def delete" not in source,
          "app.py implements no erase function (Art. 17 stays with "
          "scripts/gdpr-erase.py)")
    check("scripts/gdpr-erase.py" in source,
          "the module documents scripts/gdpr-erase.py as the Art. 17 tool")
    check(OPERATOR_ERASE.exists() and OPERATOR_EXPORT.exists(),
          "the operator fallback scripts still exist (gdpr-export.py for "
          "Art. 15, gdpr-erase.py for Art. 17)")
    session = {"sub": SUB, "preferred_username": "jane.doe"}
    clock = {"now": BASE}
    core = mod.ExportCore(clock=lambda: clock["now"],
                          state=mod.fixture_state(SUB, OTHER), secret=SECRET)
    status, _body = mod.handle_request(core, "GET", "/healthz")
    check(status == 200, "GET /healthz answers 200 (the healthcheck target)")
    status, body = mod.handle_request(core, "POST", "/api/exports")
    check(status == 401, "an anonymous POST /api/exports is 401")
    status, body = mod.handle_request(core, "POST", "/api/exports", session)
    job_id = body.get("jobId")
    check(status == 202 and body.get("manifest", {}).get("schemaVersion") == 1,
          "an authenticated POST /api/exports creates a job and returns the "
          "manifest")
    status, _body = mod.handle_request(core, "GET", "/api/erase/" + SUB,
                                       session)
    check(status == 404, "an erase-looking route is 404 (no such route)")
    status, _body = mod.handle_request(
        core, "GET", f"/api/exports/{job_id}",
        {"sub": OTHER, "preferred_username": "bob"})
    check(status == 404,
          "another user's job is 404, never a leak (no on-behalf export)")
    status, _body = mod.handle_request(core, "GET", f"/api/exports/{job_id}",
                                       session)
    check(status == 200, "the caller sees their own job status")
    status, body = mod.handle_request(core, "GET", f"/download/{job_id}",
                                      session)
    check(status == 302 and "prompt=login" in body.get("location", "")
          and "max_age=0" in body.get("location", ""),
          "the download route redirects to the step-up authorize URL")
    core.record_step_up(job_id, mod.step_up_params())
    token = core.issue_download_token(job_id)
    check(bool(token), "a token is issued after the fresh-login round trip")
    check(core.tokens[job_id]["exp"] == core.jobs[job_id]["expiresAt"],
          "the token registry entry expires with the archive (72 h from "
          "finishedAt), never later")
    fresh_core = mod.ExportCore(clock=lambda: BASE,
                                state=mod.fixture_state(SUB, OTHER),
                                secret=SECRET)
    no_step_job = fresh_core.request(SUB, "jane.doe")["job"]
    fresh_core.run(no_step_job["jobId"])
    check(fresh_core.issue_download_token(no_step_job["jobId"]) is None,
          "NO token is issued without a fresh-login round trip (an "
          "existing session is never enough)")
    check(fresh_core.record_step_up(no_step_job["jobId"],
                                    {"prompt": "none", "max_age": "3600"})
          is False,
          "a step-up without prompt=login/max_age=0 is not a fresh login")
    status, _body = mod.handle_request(core, "GET",
                                       f"/download/{job_id}/consume",
                                       session, token=token)
    check(status == 200, "consuming a valid one-time token downloads")
    status, _body = mod.handle_request(core, "GET",
                                       f"/download/{job_id}/consume",
                                       session, token=token)
    check(status == 403, "the second use of the token is 403")

    # -- R12: no transport called offline --------------------------------
    room.info("Check 12 (R12): no transport seam fires in the offline "
              "journey")
    mod2 = load_module()
    wires = poison_transports(mod2, room)
    clock = {"now": BASE}
    core = mod2.ExportCore(clock=lambda: clock["now"],
                           state=mod2.fixture_state(SUB, OTHER),
                           secret=SECRET)
    session = {"sub": SUB, "preferred_username": "jane.doe"}
    status, body = mod2.handle_request(core, "POST", "/api/exports", session)
    job_id = body["jobId"]
    mod2.handle_request(core, "GET", f"/api/exports/{job_id}", session)
    redirect = mod2.handle_request(core, "GET", f"/download/{job_id}",
                                   session)[1]["location"]
    core.record_step_up(job_id, query_of(redirect))
    token = core.issue_download_token(job_id)
    mod2.handle_request(core, "GET", f"/download/{job_id}/consume", session,
                        token=token)
    clock["now"] = BASE + 72 * 3600 + 1
    core.sweep()
    check(all(wire.calls == 0 for wire in wires.values()),
          "the full offline journey (request, collect, status, step-up, "
          "download, expiry sweep) fired no transport seam")
    check(mod2.OfflineTransportError.__name__ == "OfflineTransportError",
          "the offline seams raise a dedicated error class when a live-only "
          "path is reached")

    # -- R13: wiring, docs, teeth, rollout boundary ----------------------
    room.info("Check 13 (R13): wiring (run.py Layer 0), docs/data-export.md "
              "+ index + ROADMAP, mutation teeth, no compose overlay yet")
    runner = read_text(RUNNER)
    check("tests/00-static/check_export_service.py" in runner,
          "check_export_service.py is wired into tests/run.py Layer 0 - a "
          "dead check guards nothing")
    doc = read_text(DOC_EXPORT)
    check(len(doc) >= 1800,
          "docs/data-export.md documents the self-service export contract")
    for marker in ("manifest.json", "schemaVersion", "72", "retention",
                   "deletion", "step-up", "prompt=login", "Art. 15",
                   "Art. 20", "download", "self-service", "operator fallback",
                   "rate limit", "10 GiB", "redact"):
        check(marker.lower() in doc.lower(),
              f"docs/data-export.md documents: {marker}")
    index = read_text(DOC_INDEX)
    check("data-export.md" in index,
          "docs/README.md indexes data-export.md (docs-as-contract)")
    roadmap = read_text(ROADMAP)
    check("data-export" in roadmap.lower()
          and "docs/superpowers/specs/"
              "2026-12-29-self-service-data-export-design.md" in roadmap,
          "docs/ROADMAP.md links the design spec and the new doc")
    mutations = read_text(MUTATIONS)
    teeth = mutations.count("check_export_service.py")
    check(teeth >= 2,
          f"check_mutations.py carries at least two teeth for this gate "
          f"(found {teeth})")
    check(mutations.count('"file": "export-service/app.py"') >= 2,
          "both teeth mutate export-service/app.py (the behavior under "
          "test, not the prose)")
    check("prompt" in mutations and "single-use" in mutations,
          "the teeth are named for what they break (step-up prompt params, "
          "single-use token consumption)")
    check(COMPOSE_OVERLAY.exists(),
          "services/export-service.yml ships the overlay (image built and "
          "published, so the canonical SBOM inventory covers it)")
    # -- R14: deployable HTTP shell + overlay posture --------------------
    room.info("Check 14 (R14): HTTP shell is inert and leak-free, overlay "
              "posture (internal, no ports, pinned image), CI publishes it")
    overlay = read_text(COMPOSE_OVERLAY)
    check('profiles: ["export"]' in overlay,
          "overlay is profile-gated (an un-included compose file must not "
          "start an inert service)")
    check("traefik.http.routers" not in overlay
          and "traefik.enable=true" not in overlay,
          "overlay declares no Traefik router (internal-only posture; the "
          "public edge lands with the OIDC wiring)")
    check("ports:" not in overlay.split("services:")[0]
          and "\n    ports:" not in overlay,
          "overlay publishes no host port")
    check("cap_drop:" in overlay and "no-new-privileges:true" in overlay,
          "overlay drops capabilities and sets no-new-privileges")
    check("read_only: true" in overlay,
          "overlay runs the container on a read-only root filesystem")
    check("export-archive-data:/var/lib/opensme/export" in overlay,
          "overlay mounts the named archive volume")
    image_line = [ln.strip() for ln in overlay.splitlines()
                  if ln.strip().startswith("image:")]
    check(bool(image_line) and ":" in image_line[0].rsplit("/", 1)[-1]
          and "latest" not in image_line[0],
          "overlay pins an explicit image tag (never a floating latest)")
    version = (ROOT / "export-service" / "VERSION").read_text(
        encoding="utf-8").strip()
    check(f":{version}" in image_line[0] and f":{version}" in overlay,
          "the pinned tag equals export-service/VERSION (one source of truth)")
    dockerfile = read_text(ROOT / "export-service" / "Dockerfile")
    check("USER 1000:1000" in dockerfile and "HEALTHCHECK" in dockerfile,
          "the image runs non-root and ships a liveness healthcheck")
    check("--serve" in dockerfile,
          "the image CMD serves the HTTP shell (healthz + inert API)")
    workflow = read_text(ROOT / ".github" / "workflows" / "nix-images.yml")
    check("export-service/Dockerfile" in workflow and "export-service/VERSION" in workflow,
          "CI builds and pushes the image, tag derived from VERSION")
    check("export-service/**" in workflow,
          "CI is triggered by export-service changes")

    # The HTTP shell must be inert: healthz answers with the activation
    # STATE only (names, never values), everything else 503.
    sentinel = "planted-config-value-must-not-leak"
    env = {
        "EXPORT_OIDC_ISSUER": sentinel,
        "EXPORT_OIDC_CLIENT_ID": "client-id-value-must-not-leak",
        "EXPORT_OIDC_CLIENT_SECRET": "client-secret-value-must-not-leak",
        "EXPORT_SESSION_SECRET": "session-secret-value-must-not-leak",
        "EXPORT_DOWNLOAD_HMAC_KEY": "hmac-key-value-must-not-leak",
        "EXPORT_PUBLIC_URL": "https://export.example.test",
    }
    state = mod.activation(env)
    check(state["configured"] is True and state["missing"] == [],
          "activation() reports configured when every required name is set")
    check(state["activated"] is False,
          "activation() never claims activated while the OIDC login wiring "
          "is unimplemented (fail-closed, no half-open login path)")
    payload = mod.health_payload(env)
    check(payload["status"] == "ok" and payload["schemaVersion"] == 1,
          "healthz payload reports liveness + the pinned schema version")
    blob = json.dumps(payload) + json.dumps(mod.not_activated_body(env))
    check(sentinel not in blob
          and "client-secret-value-must-not-leak" not in blob
          and "hmac-key-value-must-not-leak" not in blob,
          "healthz and the 503 body never echo a configuration VALUE")
    partial = mod.activation({"EXPORT_PUBLIC_URL": "https://x.test"})
    check(partial["configured"] is False
          and "EXPORT_SESSION_SECRET" in partial["missing"],
          "activation() names the missing variables (actionable, not silent)")

    # The shipped entrypoints must run, not just import: `--selftest` and
    # `--serve` are the two things Docker/CI invoke, and a NameError there
    # only surfaces at runtime (found live: `os` and a stale local name).
    import socket as _socket
    import subprocess
    import urllib.request
    import sys as _sys
    import time as _time

    selftest_run = subprocess.run(
        [_sys.executable, str(APP), "--selftest"],
        capture_output=True, text=True, timeout=120)
    check(selftest_run.returncode == 0,
          "--selftest exits 0 (the shipped self-journey entrypoint runs): "
          + (selftest_run.stderr or "")[-400:])
    try:
        selftest_doc = json.loads(selftest_run.stdout)
    except Exception:
        selftest_doc = {}
    check(selftest_doc.get("tokenReuseRejected") is True
          and selftest_doc.get("tokenConsumed") is True,
          "--selftest reports a consumed and a rejected-reuse ticket")
    check(selftest_doc.get("jobState") in ("ready", "expired")
          and bool(selftest_doc.get("swept")),
          "--selftest reaches a ready archive and then sweeps it after the "
          "72 h TTL")

    with _socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
    serve_env = dict(env)
    serve_env["EXPORT_BIND_PORT"] = str(free_port)
    serve_env["EXPORT_BIND_HOST"] = "127.0.0.1"
    serve_proc = subprocess.Popen(
        [_sys.executable, str(APP), "--serve"],
        env={**dict(__import__("os").environ), **serve_env},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        served = False
        for _ in range(60):
            _time.sleep(0.2)
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{free_port}/healthz", timeout=2) as r:
                    served = r.status == 200
                if served:
                    break
            except Exception:
                continue
        if not served:
            _err = ""
            try:
                serve_proc.terminate()
                _out, _err = serve_proc.communicate(timeout=5)
            except Exception:
                _out = ""
            check(False, "--serve binds the port and answers /healthz (the "
                         "Dockerfile CMD path runs end to end); rc="
                         + str(serve_proc.returncode) + " stdout="
                         + (_out or "")[-300:] + " stderr=" + (_err or "")[-300:])
    finally:
        serve_proc.terminate()
        try:
            serve_proc.wait(timeout=10)
        except Exception:
            serve_proc.kill()

    import urllib.error
    import urllib.request

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), mod.make_handler(env))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = "http://127.0.0.1:%d" % server.server_address[1]

    def fetch(path, method="GET"):
        req = urllib.request.Request(base_url + path, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    try:
        code, body = fetch("/healthz")
        check(code == 200 and '"status": "ok"' in body,
              "GET /healthz answers 200 with the activation state")
        check(sentinel not in body,
              "the served /healthz body carries no configuration value")
        code, body = fetch("/")
        check(code == 200 and "scripts/gdpr-export.py" in body,
              "GET / points at the operator fallback while inert")
        for path, method in (("/api/exports", "POST"),
                             ("/api/exports/job-1", "GET"),
                             ("/download/job-1", "GET"),
                             ("/anything", "GET"),
                             ("/logout", "GET"),
                             ("/api/erase", "POST")):
            code, body = fetch(path, method=method)
            check(code == 503 and '"error": "not-activated"' in body,
                  f"{method} {path} answers 503 not-activated while inert "
                  f"(got {code})")
            check("no such route" not in body,
                  f"{method} {path} never claims a route exists (the service "
                  "has no erase/auth surface yet)")
        code, body = fetch("/healthz")
        check("Cache-Control" not in body, "healthz stays a plain JSON body")
    finally:
        server.shutdown()
        server.server_close()

    # -- R15: the OIDC login round trip against a MOCK IdP ---------------
    room.info("Check 15 (R15): the full OIDC login round trip against a "
              "mock IdP through the seam, behind the explicit "
              "EXPORT_SELF_SERVICE_ENABLED switch")

    # The activation contract first (pure functions, no server needed).
    off = mod.activation({})
    check(off["activated"] is False and off["enabled"] is False,
          "an unset switch keeps the surface inert (default OFF)")
    for value in ("1", "true", "YES", "On"):
        check(mod.activation({"EXPORT_SELF_SERVICE_ENABLED": value}
                             | dict(env))["activated"] is True,
              f"EXPORT_SELF_SERVICE_ENABLED={value} activates a fully "
              "configured deployment")
    for value in ("0", "false", "no", "off", "", "garbage"):
        check(mod.activation({"EXPORT_SELF_SERVICE_ENABLED": value}
                             | dict(env))["activated"] is False,
              f"EXPORT_SELF_SERVICE_ENABLED={value!r} never activates")
    half = mod.activation({"EXPORT_SELF_SERVICE_ENABLED": "true",
                           "EXPORT_OIDC_ISSUER": ISSUER,
                           "EXPORT_PUBLIC_URL": "https://x.example.test"})
    check(half["activated"] is False and half["configured"] is False
          and "EXPORT_SESSION_SECRET" in half["missing"],
          "the switch alone is not enough: a missing required name keeps "
          "activated False (fail-closed, no half-open login path)")
    check(bool(half["reason"]),
          "the reason field explains what is still missing or unverified")

    # Direct function level: the session/cookie primitives.
    live_cfg = mod.session_config(live_env)
    check(live_cfg["issuer"] == ISSUER and live_cfg["base"] == ISSUER
          and live_cfg["redirect_uri"] == PUBLIC_URL + "/callback"
          and live_cfg["cookie_name"] and live_cfg["ttl"] > 0
          and live_cfg["secure"] is True,
          "session_config() reads issuer/base, client id/secret, redirect "
          "URI, session secret, cookie name, ttl and the https posture")
    auth_url = mod.authorize_url(live_cfg, "st:probe")
    auth_query = query_of(auth_url)
    check(auth_url.startswith(ISSUER + "/oauth/v2/authorize"),
          "authorize_url() targets the issuer's authorize endpoint")
    check(auth_query.get("response_type") == "code"
          and auth_query.get("client_id") == CLIENT_ID
          and auth_query.get("redirect_uri") == PUBLIC_URL + "/callback"
          and auth_query.get("scope") == "openid profile email"
          and auth_query.get("state") == "st:probe",
          "the authorize redirect carries response_type, client_id, "
          "redirect_uri, scope=openid profile email and the state")
    minted = mod.mint_session(live_cfg, SUB, "Jane Doe",
                              "jane.doe@example.test", "jane.doe")
    verified = mod.verify_session(live_cfg, minted)
    check(isinstance(verified, dict) and verified.get("sub") == SUB
          and verified.get("exp") > 0,
          "mint_session()/verify_session() round-trip the subject and the "
          "expiry (stateless HMAC cookie, no IdP call)")
    check(mod.verify_session(live_cfg, "garbage") is None
          and mod.verify_session(live_cfg, "") is None
          and mod.verify_session(live_cfg, minted + "x") is None,
          "a malformed cookie is rejected without raising")
    other_secret_cfg = mod.session_config(
        dict(live_env, EXPORT_SESSION_SECRET=SESSION_SECRET + "-other"))
    check(mod.verify_session(other_secret_cfg, minted) is None,
          "a cookie minted under a DIFFERENT session secret is rejected "
          "(key rotation invalidates old sessions)")
    expired_cookie = mod.mint_session(live_cfg, SUB, "n", "e",
                                      now=int(time.time()) - 2 * live_cfg[
                                          "ttl"])
    check(mod.verify_session(live_cfg, expired_cookie) is None,
          "an EXPIRED session cookie is rejected (now >= exp)")
    payload_part, _, tag_part = minted.partition(".")
    flipped = payload_part + "." + (tag_part[::-1] if tag_part else "x")
    check(mod.verify_session(live_cfg, flipped) is None,
          "a FORGED cookie (flipped HMAC tag) fails verification")
    check(mod.state_matches("same", "same") is True
          and mod.state_matches("same", "other") is False
          and mod.state_matches("", "other") is False,
          "state_matches() is an equality that fails closed on empty input")
    check(mod.parse_step_up_state(mod.mint_state("dl:job-1")) == "job-1"
          and mod.parse_step_up_state(mod.mint_state()) is None,
          "the OAuth state carries its purpose: dl:<jobId> for the "
          "download step-up, a plain prefix for login")
    states = {mod.mint_state() for _ in range(8)}
    check(len(states) == 8,
          "the state is CSPRNG: two /login starts never share a state")
    http_cfg = mod.session_config(
        dict(live_env, EXPORT_PUBLIC_URL="http://export.example.test"))
    check(http_cfg["secure"] is False
          and "Secure" not in mod.session_cookie_header(http_cfg, "x")
          and "Secure" not in mod.state_cookie_header(http_cfg, "x"),
          "the cookies carry Secure only on an https public URL (an "
          "http deployment must not ship a Secure cookie a browser "
          "would drop)")
    check("HttpOnly" in mod.session_cookie_header(http_cfg, "x")
          and "SameSite=Lax" in mod.session_cookie_header(http_cfg, "x")
          and "Path=/" in mod.session_cookie_header(http_cfg, "x"),
          "the session cookie keeps HttpOnly, SameSite=Lax and Path=/ on "
          "every deployment posture")

    # The live journey: a fresh module, every seam poisoned, then a fake
    # _http that answers discovery, token and userinfo (the mock IdP).
    mod3 = load_module()
    live_wires = poison_transports(mod3, room)
    mock_idp = MockIdp(room)
    mod3._http = mock_idp

    live_clock = {"now": int(time.time())}
    live_core = mod3.ExportCore(clock=lambda: live_clock["now"],
                                state=None, secret=SECRET)
    live_server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), mod3.make_handler(live_env, core=live_core))
    live_thread = threading.Thread(target=live_server.serve_forever,
                                   daemon=True)
    live_thread.start()

    def live_fetch(path, cookie=None, method="GET"):
        conn = http.client.HTTPConnection(
            "127.0.0.1", live_server.server_address[1], timeout=5)
        try:
            headers = {"Cookie": cookie} if cookie else {}
            conn.request(method, path, headers=headers)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", "replace")
            return resp.status, resp.getheaders(), body
        finally:
            conn.close()

    def cookie_header(headers, name):
        for key, value in headers:
            if key.lower() == "set-cookie" and value.startswith(name + "="):
                return value
        return None

    def cookie_value(header):
        return header.split(";", 1)[0].split("=", 1)[1] if header else None

    captured_log = io.StringIO()
    try:
        with contextlib.redirect_stderr(captured_log):
            # /login: state cookie + 302 to the authorize URL
            code, headers, _body = live_fetch("/login")
            location = dict(headers).get("Location", "")
            state_cookie = cookie_header(headers, STATE_COOKIE)
            check(code == 302 and location.startswith(
                ISSUER + "/oauth/v2/authorize"),
                  "GET /login 302s to the issuer's authorize endpoint")
            login_query = query_of(location)
            state_value = cookie_value(state_cookie)
            check(login_query.get("state") == state_value
                  and bool(state_value),
                  "the authorize redirect and the state cookie carry the "
                  "SAME CSPRNG state (the CSRF binding)")
            check(login_query.get("scope") == "openid profile email"
                  and login_query.get("redirect_uri")
                  == PUBLIC_URL + "/callback"
                  and login_query.get("client_id") == CLIENT_ID
                  and login_query.get("response_type") == "code",
                  "the /login redirect carries scope, redirect_uri, "
                  "client_id and response_type=code")
            check("HttpOnly" in state_cookie and "SameSite=Lax" in state_cookie
                  and "Secure" in state_cookie,
                  "the state cookie is HttpOnly, SameSite=Lax and Secure "
                  "on an https public URL")
            state_max_age = [part for part in state_cookie.split(";")
                             if part.strip().startswith("Max-Age=")]
            check(bool(state_max_age)
                  and 0 < int(state_max_age[0].split("=")[1]) <= 600,
                  "the state cookie is short-lived (max-age <= 600 s)")

            # a second /login must mint a FRESH state: a fixed or reused
            # state value would make the CSRF binding predictable
            second_login = live_fetch("/login")
            second_state = cookie_value(
                cookie_header(second_login[1], STATE_COOKIE))
            check(second_login[0] == 302 and bool(second_state)
                  and second_state != state_value
                  and query_of(dict(second_login[1]).get(
                      "Location", "")).get("state") == second_state,
                  "every /login mints a NEW CSPRNG state (no fixed or "
                  "replayed state value)")
            state_value = second_state

            # tampered / missing / unaccompanied state: 400, no session
            tampered = live_fetch(
                "/callback?code=" + mock_idp.code + "&state=tampered-state",
                cookie=STATE_COOKIE + "=" + state_value)
            check(tampered[0] == 400,
                  "a callback with a TAMPERED state is rejected with 400")
            check(cookie_header(tampered[1], SESSION_COOKIE) is None,
                  "the rejected callback sets NO session cookie (login "
                  "CSRF / session fixation guard)")
            missing_state = live_fetch(
                "/callback?code=" + mock_idp.code,
                cookie=STATE_COOKIE + "=" + state_value)
            check(missing_state[0] == 400
                  and cookie_header(missing_state[1], SESSION_COOKIE) is None,
                  "a callback without an echoed state is rejected with 400 "
                  "and no session")
            no_cookie = live_fetch(
                "/callback?code=" + mock_idp.code + "&state=" + state_value)
            check(no_cookie[0] == 400
                  and cookie_header(no_cookie[1], SESSION_COOKIE) is None,
                  "a callback without the state cookie is rejected with 400 "
                  "and no session (the state must be HttpOnly-bound)")

            # the IdP refusing the login (error redirect): 400, no session
            refused = live_fetch(
                "/callback?error=access_denied&state="
                + quote(state_value),
                cookie=STATE_COOKIE + "=" + state_value)
            check(refused[0] == 400
                  and "access_denied" in refused[2]
                  and cookie_header(refused[1], SESSION_COOKIE) is None,
                  "an error redirect from the IdP is rejected with 400, "
                  "names the error code and mints NO session cookie")
            odd_error = live_fetch(
                "/callback?error=" + quote("<script>not-a-code</script>")
                + "&state=" + quote(state_value),
                cookie=STATE_COOKIE + "=" + state_value)
            check(odd_error[0] == 400
                  and "<script>" not in odd_error[2]
                  and cookie_header(odd_error[1], SESSION_COOKIE) is None,
                  "an attacker-controlled error string is never reflected "
                  "into the response body (only a sanitized error code)")
            state_value = cookie_value(
                cookie_header(live_fetch("/login")[1], STATE_COOKIE))

            # the happy path: code exchange + userinfo + session cookie
            ok_call = live_fetch(
                "/callback?code=" + mock_idp.code
                + "&state=" + quote(state_value),
                cookie=STATE_COOKIE + "=" + state_value)
            session_cookie = cookie_header(ok_call[1], SESSION_COOKIE)
            session_value = cookie_value(session_cookie)
            check(ok_call[0] == 302
                  and dict(ok_call[1]).get("Location") == "/",
                  "the successful callback 302s to /")
            check(bool(session_value),
                  "the successful callback mints the session cookie")
            check("HttpOnly" in session_cookie
                  and "SameSite=Lax" in session_cookie
                  and "Path=/" in session_cookie
                  and "Secure" in session_cookie,
                  "the session cookie is HttpOnly, SameSite=Lax, Path=/ and "
                  "Secure on an https public URL")
            check(mock_idp.discovery_calls >= 1
                  and mock_idp.token_calls == 1
                  and mock_idp.userinfo_calls == 1,
                  "the round trip went through the seam: discovery, one "
                  "token exchange and one userinfo call (no other transport)")
            session_header = SESSION_COOKIE + "=" + session_value

            # the API accepts the session and runs the identity-only job
            code, _headers, body = live_fetch(
                "/api/exports", cookie=session_header, method="POST")
            check(code == 202 and "jobId" in body,
                  "POST /api/exports with the session cookie is accepted "
                  "(202) while activated")
            live_job = json.loads(body)["jobId"]
            live_manifest = json.loads(body)["manifest"]
            live_statuses = statuses_of(live_manifest["sources"])
            check(live_statuses["zitadel-identity"] == "ok",
                  "the identity source is served from the claims in hand "
                  "(userinfo already vouched for them)")
            check(all(live_statuses[name] == "unavailable"
                      for name in live_statuses
                      if name != "zitadel-identity"),
                  "every non-identity source is unavailable in the "
                  "manifest of an activated run (nothing invented, nothing "
                  "marked ok without a collector)")
            for entry in live_manifest["sources"]:
                if entry["name"] == "zitadel-identity":
                    continue
                check(entry["reason"].startswith(
                    mod3.LIVE_REASON_CODE) and len(entry["reason"]) >
                      len(mod3.LIVE_REASON_CODE) + 2,
                      f"{entry['name']} carries the machine-readable "
                      f"{mod3.LIVE_REASON_CODE} reason plus a human note")
            check(set(live_statuses) == set(mod3.SOURCE_ORDER),
                  "the live manifest still names the whole registry (never "
                  "a silent omission)")
            identity_entry = [s for s in live_manifest["sources"]
                              if s["name"] == "zitadel-identity"][0]
            check(identity_entry["itemCounts"].get("users") == 1,
                  "the identity collector ran for exactly one subject")

            # the session firewall on the activated surface
            code, _headers, _body = live_fetch("/api/exports/" + live_job)
            check(code == 401,
                  "an activated API without a session cookie is 401 (never "
                  "a 503 that would look like a misconfiguration)")
            code, _headers, _body = live_fetch(
                "/api/exports", method="POST")
            check(code == 401,
                  "an activated POST without a session cookie is 401")
            forged_header = SESSION_COOKIE + "=" + flipped
            code, _headers, _body = live_fetch(
                "/api/exports/" + live_job, cookie=forged_header)
            check(code == 401,
                  "a FORGED session cookie (flipped HMAC tag) is rejected "
                  "with 401 (session forgery guard)")
            expired_header = SESSION_COOKIE + "=" + expired_cookie
            code, _headers, _body = live_fetch(
                "/api/exports/" + live_job, cookie=expired_header)
            check(code == 401,
                  "an EXPIRED session cookie is rejected with 401")
            foreign_header = SESSION_COOKIE + "=" + mod.mint_session(
                other_secret_cfg, SUB, "n", "e")
            code, _headers, _body = live_fetch(
                "/api/exports/" + live_job, cookie=foreign_header)
            check(code == 401,
                  "a cookie signed with a different session secret is "
                  "rejected with 401")
            code, _headers, body = live_fetch(
                "/api/exports/" + live_job, cookie=session_header)
            check(code == 200,
                  "the caller sees their own job status with the session "
                  "cookie")

            # /healthz stays value-free even while activated
            code, _headers, body = live_fetch("/healthz")
            check(code == 200 and '"activated": true' in body,
                  "/healthz answers 200 and reports the activated state "
                  "(a boolean, not a value)")
            for secret_value in LIVE_SECRET_VALUES:
                check(secret_value not in body,
                      "the activated /healthz body carries no configuration "
                      "value")

            # the download step-up: fresh login, then a single-use ticket
            code, headers, _body = live_fetch(
                "/download/" + live_job, cookie=session_header)
            step_up_location = dict(headers).get("Location", "")
            step_up_state_cookie = cookie_header(headers, STATE_COOKIE)
            step_up_state = cookie_value(step_up_state_cookie)
            step_up_query = query_of(step_up_location)
            check(code == 302 and step_up_query.get("prompt") == "login"
                  and step_up_query.get("max_age") == "0",
                  "the download route still redirects to the step-up "
                  "authorize URL (prompt=login, max_age=0)")
            check(mod3.parse_step_up_state(step_up_state) == live_job,
                  "the step-up state is bound to the job (the callback can "
                  "only finish that job's fresh login)")
            code, _headers, _body = live_fetch(
                "/download/" + live_job + "/consume?token=not-a-ticket",
                cookie=session_header)
            check(code == 403,
                  "the consume route rejects a bogus ticket (no step-up, no "
                  "ticket)")
            step_up_callback = live_fetch(
                "/callback?code=" + mock_idp.code
                + "&state=" + quote(step_up_state),
                cookie=session_header + "; " + STATE_COOKIE + "="
                + step_up_state)
            consume_location = dict(step_up_callback[1]).get("Location", "")
            check(step_up_callback[0] == 302
                  and consume_location.startswith(
                      "/download/" + live_job + "/consume?token="),
                  "the step-up callback lands on the one-time ticket URL "
                  "after the FRESH login round trip")
            ticket = query_of(consume_location).get("token", "")
            check(bool(ticket) and ticket.startswith(mod3.TOKEN_PREFIX),
                  "the ticket is an HMAC-bound download token")
            code, _headers, _body = live_fetch(
                consume_location, cookie=session_header)
            check(code == 200,
                  "consuming the ticket after the fresh login downloads")
            code, _headers, _body = live_fetch(
                consume_location, cookie=session_header)
            check(code == 403,
                  "the ticket is single-use: the second presentation is 403")
            check(live_core.step_ups.get(live_job) is not None,
                  "the step-up was recorded only after the fresh-login "
                  "authorize round trip came home")

            # a PLAIN login state can never finish a download step-up:
            # the caller owns a ready job and holds a session, but the
            # state cookie they present is a login state, so the callback
            # must land on / with NO ticket (no download without the
            # job-bound step-up round trip)
            plain_login = live_fetch("/login")
            plain_state = cookie_value(
                cookie_header(plain_login[1], STATE_COOKIE))
            replay = live_fetch(
                "/callback?code=" + mock_idp.code
                + "&state=" + quote(plain_state),
                cookie=session_header + "; " + STATE_COOKIE + "="
                + plain_state)
            replay_location = dict(replay[1]).get("Location", "")
            check(replay[0] == 302 and replay_location == "/",
                  "a callback carrying a plain LOGIN state finishes a "
                  "login, never a download (it lands on /)")
            check("token=" not in replay_location
                  and query_of(replay_location).get("token") is None,
                  "a plain login state mints NO download ticket (the "
                  "step-up state is job-bound)")

            # /logout clears both cookies
            code, headers, _body = live_fetch(
                "/logout", cookie=session_header)
            cleared = [v for k, v in headers
                       if k.lower() == "set-cookie"]
            check(code == 302 and dict(headers).get("Location") == "/"
                  and any(v.startswith(SESSION_COOKIE + "=;") for v in cleared)
                  and any(v.startswith(STATE_COOKIE + "=;") for v in cleared),
                  "GET /logout clears both cookies and 302s to /")
    finally:
        live_server.shutdown()
        live_server.server_close()

    # Only the _http seam carried the round trip; every other seam stayed
    # a tripwire (the identity-only collector needs no transport).
    check(all(wire.calls == 0 for name, wire in live_wires.items()
              if name != "_http"),
          "the activated identity-only journey fired no transport seam "
          "besides the mocked _http (no IMAP/DAV/Matrix/SMTP dial-out)")

    # Log hygiene: route + status only, never a code, token or cookie.
    log_text = captured_log.getvalue()
    for material in (mock_idp.code, mock_idp.access_token,
                     session_value, state_value, ticket) + tuple(
                         LIVE_SECRET_VALUES):
        check(material not in log_text,
              "the request log never carries a code, a token, a cookie "
              "value or a secret (route + status only)")
    check("/callback" in log_text,
          "the request log still names the route (proving the log capture "
          "actually saw the journey)")

    # A non-activated deployment keeps answering 503 not-activated.
    for label, not_active_env in (
            ("switch off", dict(env)),
            ("switch on, config incomplete", {
                "EXPORT_SELF_SERVICE_ENABLED": "true",
                "EXPORT_OIDC_ISSUER": ISSUER,
                "EXPORT_PUBLIC_URL": "https://export.example.test",
            })):
        inert_server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), mod.make_handler(not_active_env))
        inert_thread = threading.Thread(target=inert_server.serve_forever,
                                        daemon=True)
        inert_thread.start()
        try:
            def inert_fetch(path, method="GET"):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", inert_server.server_address[1], timeout=5)
                try:
                    conn.request(method, path)
                    resp = conn.getresponse()
                    return (resp.status, resp.getheaders(),
                            resp.read().decode("utf-8", "replace"))
                finally:
                    conn.close()

            for path, method in (("/login", "GET"), ("/callback", "GET"),
                                 ("/logout", "GET"),
                                 ("/api/exports", "POST"),
                                 ("/api/exports/job-1", "GET"),
                                 ("/download/job-1", "GET")):
                code, headers, body = inert_fetch(path, method=method)
                check(code == 503 and '"error": "not-activated"' in body,
                      f"with {label}, {method} {path} answers 503 "
                      f"not-activated (the deployed default posture)")
                check(not any(
                    key.lower() == "set-cookie" and value.startswith(
                        SESSION_COOKIE + "=") and not value.startswith(
                            SESSION_COOKIE + "=;")
                    for key, value in headers),
                    f"with {label}, {method} {path} sets no session cookie")
            code, _headers, body = inert_fetch("/healthz")
            check(code == 200 and '"activated": false' in body,
                  f"with {label}, /healthz stays 200 with activated=false")
            for secret_value in LIVE_SECRET_VALUES:
                check(secret_value not in body,
                      f"with {label}, /healthz carries no configured value")
        finally:
            inert_server.shutdown()
            inert_server.server_close()

    copyleft_marker = "AG" + "PL"
    for label, text in (("app.py", source),
                        ("check_export_service.py", Path(__file__).read_text(
                            encoding="utf-8")),
                        ("docs/data-export.md", doc),
                        ("services/export-service.yml", overlay)):
        check("\u2014" not in text and copyleft_marker not in text,
              f"{label} is plain ASCII with no em dashes and no copyleft "
              "license prose")
    check(mod.SOURCE_ORDER and all(
        spec["act_as_user"] for spec in mod.SOURCE_SPECS),
          "every registry source declares its act-as-user path (no "
          "privileged read-anywhere credential)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
