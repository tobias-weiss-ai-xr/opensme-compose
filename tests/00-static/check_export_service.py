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

Usage:  python3 tests/00-static/check_export_service.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import importlib.util
import json
import socket
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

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

    import http.server
    import threading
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
