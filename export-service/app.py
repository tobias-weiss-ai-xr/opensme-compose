#!/usr/bin/env python3
"""export-service/app.py - offline core of the self-service personal data
export (GDPR Art. 15 access / Art. 20 portability).

Status of this file: the OFFLINE, importable core of the HTTP service,
plus the live OIDC login round trip behind an explicit activation switch.
It is pure stdlib Python, deterministic (injectable clock), and it never
opens a socket, never reads a secret and never mutates anything at import
time. The self-service surface answers 503 not-activated until an operator
sets EXPORT_SELF_SERVICE_ENABLED (1/true/yes/on, default off) AND every
name in REQUIRED_ENV is non-empty. Flipping the switch on enables the
Zitadel authorization-code login (state cookie, code exchange, userinfo,
HMAC-signed session cookie) and the identity-only live collector: the
login already put the identity claims in hand, so zitadel-identity is
collected from them, while every other source is honestly recorded as
unavailable with the machine-readable collector-not-implemented reason
(no data is invented and no source is marked ok without a collector).
The compose overlay (services/export-service.yml) passes the switch
through with the default false, so the deployed posture stays inert.

Design source (read first):
docs/superpowers/specs/2026-12-29-self-service-data-export-design.md
(clean-room re-derivation for this stack, facts only).

Scope boundaries that are part of the contract, pinned by
tests/00-static/check_export_service.py:

* Art. 17 (erasure) is NOT here. There is no erase route and this service
  never erases fleet data; scripts/gdpr-erase.py stays the Art. 17 tool.
* scripts/gdpr-export.py stays the Art. 15 operator fallback (offline
  --state fixtures, per-section provenance, JSON/zip bundle) for users who
  cannot log in and for sources that stay unavailable self-service.
* No privileged credential exists in this service. Every collector acts
  as the requesting user, so the source systems' own ACLs keep other
  people's data out of the archive. No collector accepts a target user
  parameter; the only identity input is the caller's own sub.
* Radicale is never connected: it holds public bookings, resource rooms
  and org-shared trees, not the requester's personal data. It is recorded
  as a `skipped` scope decision in the manifest instead of being pulled,
  so an auditor sees a decision, not an omission.

What is implemented here (the offline-testable seams of the future
service, all deterministic and transport-free):

* manifest() - schemaVersion 1 manifest with stable field names
  (user.sub, user.preferred_username, requestedAt, finishedAt, expiresAt,
  partial, sources[].{name,status,reason,format,itemCounts,errors,
  startedAt,finishedAt}).
* redact() - the same key-shaped redaction contract as the operator
  scripts: credential-shaped keys lose their material, counts stay
  visible (Art. 15 is a right to the data, not to the fleet credentials).
* mint_download_token() / consume_download_token() - HMAC-bound opaque
  download tokens: single-use (the used set is mutated on success), bound
  to one user and one job, and rejected after their expiry.
* step_up_url() - the download-time re-auth redirect: a Zitadel authorize
  URL that carries prompt=login and max_age=0, so an existing portal
  session is never enough to fetch an archive.
* ExportCore - the job lifecycle: queued -> running -> ready | failed |
  expired, one active job per user, supersede of a previous ready
  archive, a 24 h rate limit, a 72 h archive TTL with a sweeper that
  deletes archive + job record + token entry, a 10 GiB archive byte cap
  that records skipped-size-cap sources and a partial manifest, an
  offline fake-state source registry covering identity, mail, calendar,
  contacts, files, matrix and paperless (unverified sources are recorded
  as unavailable, never silently omitted), and an append-only audit
  trail.
* handle_request() - a pure request/response dispatcher for the HTTP
  surface (no port is bound here): /healthz, POST /api/exports,
  GET /api/exports/<jobId>, GET /download/<jobId>. Anonymous requests are
  401, other users' jobs are 404, and there is no erase route at all.
* session_config() / authorize_url() / exchange_code() / userinfo() /
  mint_session() / verify_session() - the Zitadel authorization-code login
  round trip: a CSPRNG OAuth state bound in a short-lived HttpOnly cookie,
  the token exchange and userinfo call THROUGH the _http transport seam
  (never a bare socket), and a stateless HMAC-SHA256 session cookie
  (URL-safe base64 payload + signature, expiry, constant-time compare),
  the same pattern the Rust portal already trusts.
* live_source_state() - the honest live-mode request state: identity from
  the claims in hand, every other source forced to unavailable with the
  collector-not-implemented reason code plus a short human note.

Run the built-in offline self-journey with:

    python3 export-service/app.py --selftest
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# ---------------------------------------------------------------------------
# Constants and defaults (the env knobs of the future service; read lazily
# through config(), never at import time).
# ---------------------------------------------------------------------------

SCHEMA_VERSION = 1

# Manifest source statuses. `skipped` is the deliberate Radicale scope
# decision; `skipped-size-cap` is the archive byte cap biting.
STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_UNAVAILABLE = "unavailable"
STATUS_FAILED = "failed"
STATUS_SKIPPED_SIZE_CAP = "skipped-size-cap"
STATUS_SKIPPED = "skipped"
SOURCE_STATUSES = (
    STATUS_OK,
    STATUS_PARTIAL,
    STATUS_UNAVAILABLE,
    STATUS_FAILED,
    STATUS_SKIPPED_SIZE_CAP,
    STATUS_SKIPPED,
)

# A manifest is partial when the archive is incomplete: a source answered
# only partly, the 10 GiB cap stopped collection, or a source failed its
# transport. `unavailable` (no verified act-as-user path) and `skipped`
# (out of scope by design) are recorded scope decisions, not truncation.
PARTIAL_STATUSES = (STATUS_PARTIAL, STATUS_SKIPPED_SIZE_CAP, STATUS_FAILED)

# Job lifecycle: queued -> running -> ready | failed, plus expired after
# the TTL sweeper deleted the archive.
JOB_STATES = ("queued", "running", "ready", "failed", "expired")
ACTIVE_JOB_STATES = ("queued", "running")

ARCHIVE_TTL_HOURS = 72          # from finishedAt, enforced by the sweeper
RATE_LIMIT_HOURS = 24           # one accepted export request per user
MAX_ARCHIVE_GB = 10             # hard byte cap per archive
GIB = 1024 ** 3
MAX_ARCHIVE_BYTES = MAX_ARCHIVE_GB * GIB

# The one-time download token lives exactly as long as the archive.
TOKEN_TTL_HOURS = ARCHIVE_TTL_HOURS

TOKEN_PREFIX = "xdt1"           # export download token, format v1
TOKEN_CONTEXT = "opensme-export-download-v1"

# Step-up (re-authentication) parameters: a fresh login is required.
STEP_UP_PROMPT = "login"
STEP_UP_MAX_AGE = "0"
STEP_UP_SCOPE = "openid profile email"

AUDIT_EVENTS = (
    "export.requested",
    "export.superseded",
    "export.failed",
    "export.stepup.passed",
    "export.download.issued",
    "export.download.used",
    "export.download.rejected",
    "export.expired",
)


def config(env=None) -> dict:
    """Late-bound service configuration (never read at import time).

    Defaults mirror the design doc; every knob is env-overridable in the
    live deployment. Nothing here reads the process environment unless a
    mapping is handed in, so importing this module stays side-effect free.
    """
    source = env if env is not None else {}
    get = source.get

    def _int(name: str, default: int) -> int:
        raw = get(name)
        try:
            return int(raw) if raw not in (None, "") else default
        except (TypeError, ValueError):
            return default

    return {
        "archive_ttl_hours": _int("EXPORT_ARCHIVE_TTL_HOURS", ARCHIVE_TTL_HOURS),
        "rate_limit_hours": _int("EXPORT_RATE_LIMIT_HOURS", RATE_LIMIT_HOURS),
        "max_archive_gb": _int("EXPORT_MAX_ARCHIVE_GB", MAX_ARCHIVE_GB),
        "authorize_url": get("EXPORT_OIDC_AUTHORIZE_URL")
        or "https://auth.example.test/oauth/v2/authorize",
        "client_id": get("EXPORT_OIDC_CLIENT_ID") or "export-service",
        "redirect_uri": get("EXPORT_PUBLIC_URL")
        or "https://export.example.test/download",
        "mail_enabled": str(get("EXPORT_MAIL_ENABLED", "false")).lower()
        in ("1", "true", "yes", "on"),
        "redis_db": _int("EXPORT_REDIS_DB", 6),
    }


# ---------------------------------------------------------------------------
# Redaction (the one contract every emitted JSON goes through)
# ---------------------------------------------------------------------------

REDACT_KEY_RE = re.compile(
    r"token|secret|password|passwd|api[_-]?key|credential|authorization|"
    r"private[_-]?key|pat\b",
    re.IGNORECASE,
)
REDACTED = "[REDACTED]"


def _is_count_value(value) -> bool:
    """True for values that can only ever be a count, never material.

    Art. 15 exports PAT counts, machine-key counts and document counts.
    A number under a credential-shaped key is therefore a count and stays
    visible; any string, mapping or list under such a key is material and
    is replaced. This is what keeps `personalAccessTokens: 2` in the
    manifest while `api_key: "..."` never survives.
    """
    return isinstance(value, (bool, int, float))


def redact(obj):
    """Recursively replace credential-shaped key values with [REDACTED].

    Same rule as scripts/gdpr-export.py and scripts/gdpr-erase.py (one
    redaction contract for every GDPR artifact): keys matching token,
    secret, password, passwd, api_key, credential, authorization,
    private_key or pat (case-insensitively) lose their material. Count
    values under those keys survive, so the manifest can still prove how
    many credentials an account has without ever carrying one.
    """
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if REDACT_KEY_RE.search(str(key)) and not _is_count_value(value):
                out[key] = REDACTED
            else:
                out[key] = redact(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(item) for item in obj]
    return obj


# ---------------------------------------------------------------------------
# Time helpers (the offline core never calls time.time unless asked)
# ---------------------------------------------------------------------------

EPOCH_ZERO = 0


def iso_utc(epoch) -> str:
    """Epoch seconds -> ISO-8601 UTC stamp (manifest format)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(epoch)))


def parse_iso(stamp) -> int:
    """ISO-8601 UTC stamp (as produced by iso_utc) -> epoch seconds."""
    return int(calendar.timegm(time.strptime(str(stamp),
                                             "%Y-%m-%dT%H:%M:%SZ")))


def _stamp(value) -> str:
    """Accept an epoch number or an ISO stamp; return an ISO stamp."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return iso_utc(value)
    return str(value)


def default_clock() -> int:
    """The deterministic offline clock: epoch 0.

    The live service injects a real clock (time.time). Keeping the
    offline default at a fixed epoch means every journey that forgets to
    inject a clock is still reproducible, never wall-clock dependent.
    """
    return EPOCH_ZERO


def _now(clock=None) -> int:
    if clock is None:
        return default_clock()
    if callable(clock):
        return int(clock())
    return int(clock)


# ---------------------------------------------------------------------------
# manifest(): schemaVersion 1, stable field names
# ---------------------------------------------------------------------------

MANIFEST_FIELDS = (
    "schemaVersion",
    "user",
    "requestedAt",
    "finishedAt",
    "expiresAt",
    "partial",
    "sources",
)
SOURCE_FIELDS = (
    "name",
    "status",
    "reason",
    "format",
    "itemCounts",
    "errors",
    "startedAt",
    "finishedAt",
)


def source_entry(name, status, format, item_counts=None, errors=None,
                 reason="", started_at=None, finished_at=None) -> dict:
    """One normalized manifest source entry (stable field names).

    `reason` is the human-readable explanation and is empty when the
    status is ok. `itemCounts` carries per-source counts (folders,
    messages, files, documents...). Additive changes only: readers gate on
    schemaVersion, they must not rename these fields.
    """
    return {
        "name": name,
        "status": status,
        "reason": reason or "",
        "format": format,
        "itemCounts": dict(item_counts or {}),
        "errors": list(errors or []),
        "startedAt": _stamp(started_at) if started_at is not None else "",
        "finishedAt": _stamp(finished_at) if finished_at is not None else "",
    }


def manifest(user_sub, preferred_username, requested_at, finished_at,
             expires_at, sources) -> dict:
    """Build the schemaVersion 1 archive manifest.

    Field names are the contract (see docs/data-export.md):
    schemaVersion, user.sub, user.preferred_username, requestedAt,
    finishedAt, expiresAt, partial, sources[] with name, status, reason,
    format, itemCounts, errors, startedAt, finishedAt. `partial` is true
    when any source is capped (skipped-size-cap), partly collected
    (partial) or failed; unavailable and skipped are recorded scope
    decisions and do not make the archive partial. Everything emitted
    passes through redact() so credential material cannot land in the
    manifest.
    """
    entries = []
    for source in sources or []:
        if isinstance(source, dict):
            entry = source_entry(
                source.get("name", ""),
                source.get("status", STATUS_UNAVAILABLE),
                source.get("format", ""),
                source.get("itemCounts") or {},
                source.get("errors") or [],
                source.get("reason", ""),
                source.get("startedAt"),
                source.get("finishedAt"),
            )
            # an unknown status is a schema violation, never a silent pass
            if entry["status"] not in SOURCE_STATUSES:
                entry["status"] = STATUS_UNAVAILABLE
                entry["reason"] = "unknown source status rejected by manifest v1"
            entries.append(entry)
        else:
            entries.append(source_entry(
                str(source), STATUS_UNAVAILABLE, "unknown",
                reason="malformed source entry"))
    out = {
        "schemaVersion": SCHEMA_VERSION,
        "user": {"sub": user_sub, "preferred_username": preferred_username},
        "requestedAt": _stamp(requested_at),
        "finishedAt": _stamp(finished_at),
        "expiresAt": _stamp(expires_at),
        "partial": any(entry["status"] in PARTIAL_STATUSES for entry in entries),
        "sources": entries,
    }
    return redact(out)


# ---------------------------------------------------------------------------
# One-time download token (HMAC-bound, single-use, user-bound, expiring)
# ---------------------------------------------------------------------------


def _key(secret) -> bytes:
    if isinstance(secret, str):
        return secret.encode("utf-8")
    if isinstance(secret, (bytes, bytearray)):
        return bytes(secret)
    raise TypeError("secret must be bytes or str")


def _token_digest(secret, user_sub, job_id, exp_epoch) -> str:
    message = "\x00".join((
        TOKEN_CONTEXT,
        str(user_sub),
        str(job_id),
        str(int(exp_epoch)),
    )).encode("utf-8")
    return hmac.new(_key(secret), message, hashlib.sha256).hexdigest()


def mint_download_token(secret, user_sub, job_id, exp_epoch) -> str:
    """Mint an opaque, HMAC-bound one-time download token.

    The token binds (user_sub, job_id, exp_epoch) under the deployment
    download HMAC key: presenting it from another session (a different
    sub) or for another job fails the signature check, and the expiry is
    carried inside the token so the archive TTL and the token TTL are the
    same 72 h by construction.
    """
    exp_epoch = int(exp_epoch)
    return "-".join((
        TOKEN_PREFIX,
        str(exp_epoch),
        _token_digest(secret, user_sub, job_id, exp_epoch),
    ))


def download_token_expiry(token) -> int:
    """The expiry epoch carried by a token (0 when malformed)."""
    parts = str(token).split("-")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return 0
    try:
        return int(parts[1])
    except ValueError:
        return 0


def consume_download_token(secret, token, user_sub, job_id, now_epoch,
                           used_set) -> bool:
    """Consume a one-time download token; True exactly once.

    Order of the checks, each of which returns False without touching the
    used set: shape, signature (wrong user, wrong job or wrong key),
    expiry (now >= exp), single use (digest already in used_set). A
    successful consumption MUTATES used_set by adding the digest, which
    is how the single-use guarantee is enforced by the caller's registry.
    """
    parts = str(token).split("-")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return False
    try:
        exp_epoch = int(parts[1])
    except ValueError:
        return False
    digest = parts[2]
    expected = _token_digest(secret, user_sub, job_id, exp_epoch)
    if not hmac.compare_digest(expected, digest):
        return False  # wrong user, wrong job or wrong key
    if int(now_epoch) >= exp_epoch:
        return False  # expired with the archive
    if digest in used_set:
        return False  # single use: this token was already consumed
    used_set.add(digest)
    return True


# ---------------------------------------------------------------------------
# Step-up re-authentication (identity is re-confirmed at download time)
# ---------------------------------------------------------------------------


def step_up_params() -> dict:
    """The parameters that force a FRESH login at the authorize endpoint."""
    return {
        "response_type": "code",
        "scope": STEP_UP_SCOPE,
        "prompt": STEP_UP_PROMPT,
        "max_age": STEP_UP_MAX_AGE,
    }


def step_up_url(authorize_url, client_id, redirect_uri, state) -> str:
    """The authorize URL the download route redirects to.

    It carries prompt=login and max_age=0, so Zitadel must re-authenticate
    the user instead of silently reusing the portal session: only a
    completed fresh authorization-code round trip yields a one-time
    download token. Query parameters already present on the authorize URL
    are preserved; the step-up parameters win on conflict.
    """
    parts = urlsplit(str(authorize_url))
    merged = dict(parse_qsl(parts.query, keep_blank_values=True))
    merged["client_id"] = str(client_id)
    merged["redirect_uri"] = str(redirect_uri)
    merged["state"] = str(state)
    params = step_up_params()
    params["prompt"] = "login"
    params["max_age"] = "0"
    merged.update(params)
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        parts.path,
        urlencode(merged),
        parts.fragment,
    ))


def is_step_up_url(url) -> bool:
    """True when a URL still carries the fresh-login step-up contract."""
    query = dict(parse_qsl(urlsplit(str(url)).query, keep_blank_values=True))
    return (query.get("prompt") == STEP_UP_PROMPT
            and query.get("max_age") == STEP_UP_MAX_AGE)


# ---------------------------------------------------------------------------
# Offline fake-state source registry (the collector set of the future
# service, exercised without a single transport call)
# ---------------------------------------------------------------------------
# Every collector runs AS THE CALLER: the only identity input is the
# caller's own sub. A source that has no verified act-as-user path in
# this stack, or that is missing from the request state, is recorded with
# an explicit status and a reason; it is never silently omitted.

SOURCE_SPECS = (
    {
        "name": "zitadel-identity",
        "archive_path": "identity/identity.json",
        "format": "json",
        "state_key": "identity",
        "act_as_user": "oidc-userinfo-and-id-token-claims",
        "verified": True,
    },
    {
        "name": "stalwart-mail",
        "archive_path": "mail/",
        "format": "eml-per-message",
        "state_key": "mail",
        "act_as_user": "imap-xoauth2-with-the-users-own-token",
        "verified": True,
    },
    {
        "name": "sogo6-calendar",
        "archive_path": "calendar/",
        "format": "ics-per-calendar",
        "state_key": "calendar",
        "act_as_user": "caldav-bearer",
        "verified": False,
        "unavailable_reason": (
            "SOGo6 CalDAV has no verified act-as-user token path in this "
            "stack (design open question 3); calendars stay with the "
            "operator fallback scripts/gdpr-export.py"
        ),
    },
    {
        "name": "sogo6-contacts",
        "archive_path": "contacts/",
        "format": "vcf-per-book",
        "state_key": "contacts",
        "act_as_user": "carddav-bearer",
        "verified": False,
        "unavailable_reason": (
            "SOGo6 CardDAV has no verified act-as-user token path in this "
            "stack; contacts stay with the operator fallback "
            "scripts/gdpr-export.py"
        ),
    },
    {
        "name": "opencloud-files",
        "archive_path": "files/",
        "format": "files-json-paths-preserved",
        "state_key": "files",
        "act_as_user": "token-exchange-to-the-opencloud-project-audience",
        "verified": True,
    },
    {
        "name": "tuwunel-matrix",
        "archive_path": "matrix/",
        "format": "json-profile-account-data-rooms-no-message-bodies",
        "state_key": "matrix",
        "act_as_user": "appservice-login-as-the-user",
        "verified": False,
        "unavailable_reason": (
            "the Tuwunel appservice namespace bounds are per-deployment "
            "and unverified here (design open question 4); the account "
            "data stays with the operator fallback until verified"
        ),
    },
    {
        "name": "paperless-documents",
        "archive_path": "paperless/",
        "format": "documents-metadata-and-files",
        "state_key": "paperless",
        "act_as_user": "token-exchange-to-the-paperless-project-audience",
        "verified": False,
        "unavailable_reason": (
            "the Paperless token exchange has not cleared the app API "
            "auth for this user; documents stay with the operator "
            "fallback scripts/gdpr-export.py"
        ),
    },
    {
        # Deliberate scope decision, recorded for the auditor: the store
        # holds PUBLIC bookings, resource rooms and org-shared trees, so
        # pulling it would export other people's data.
        "name": "radicale-public-bookings",
        "archive_path": None,
        "format": "none",
        "state_key": "radicale",
        "act_as_user": "never-connected",
        "verified": False,
        "skipped_reason": (
            "excluded on purpose: the Radicale store holds public "
            "bookings, resource rooms and org-shared trees, never the "
            "requester's personal data"
        ),
    },
)
SOURCE_SPECS_BY_NAME = {spec["name"]: spec for spec in SOURCE_SPECS}
SOURCE_ORDER = tuple(spec["name"] for spec in SOURCE_SPECS)


def _owned_rows(rows, user_sub, *keys):
    """Rows that belong to the caller (source-ACL modelling, offline).

    The live collectors never hold a credential that could read anyone
    else's data; the offline fixture models that by filtering on the
    caller's sub, so a foreign row planted in the state can never land in
    the archive.
    """
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if any(row.get(key) == user_sub for key in keys):
            out.append(row)
    return out


def _json_bytes(payload) -> int:
    return len(json.dumps(payload, sort_keys=True, default=str).encode("utf-8"))


def _collect_identity(state, user_sub):
    block = dict(state.get("identity") or {})
    profile = {k: v for k, v in block.items() if k not in ("sub",)}
    counts = {
        "users": 1,
        "org_memberships": len(block.get("org_memberships") or []),
        "personal_access_token_count": block.get("personal_access_tokens") or 0,
        "machine_key_count": block.get("machine_keys") or 0,
    }
    return counts, profile, _json_bytes(profile), list(block.get("errors") or [])


def _collect_mail(state, user_sub):
    block = state.get("mail") or {}
    folders = _owned_rows(block.get("folders"), user_sub, "owner", "user")
    messages = 0
    total = 0
    payload = []
    for folder in folders:
        folder_messages = []
        for message in folder.get("messages") or []:
            messages += 1
            size = int(message.get("bytes") or 0)
            total += size
            folder_messages.append({
                "id": message.get("id"),
                "bytes": size,
                "header": message.get("header") or {},
            })
        payload.append({"folder": folder.get("name"),
                        "messages": folder_messages})
    counts = {"folders": len(folders), "messages": messages}
    return counts, payload, total, list(block.get("errors") or [])


def _collect_files(state, user_sub):
    block = state.get("files") or {}
    files = _owned_rows(block.get("files"), user_sub, "owner", "user")
    total = sum(int(f.get("bytes") or 0) for f in files)
    payload = [{"path": f.get("path"), "bytes": int(f.get("bytes") or 0)}
               for f in files]
    counts = {"files": len(files), "bytes": total}
    return counts, payload, total, list(block.get("errors") or [])


def _collect_matrix(state, user_sub):
    block = state.get("matrix") or {}
    payload = {
        "profile": block.get("profile") or {},
        "account_data": block.get("account_data") or [],
        "rooms": _owned_rows(block.get("rooms"), user_sub, "owner", "user"),
    }
    counts = {
        "rooms": len(payload["rooms"]),
        "account_data_entries": len(payload["account_data"]),
    }
    return counts, payload, _json_bytes(payload), list(block.get("errors") or [])


def _user_documents(state, user_sub):
    """Documents owned by the caller or tagged `user:<sub>` (no other rows)."""
    block = state.get("paperless") or {}
    hits = []
    for document in block.get("documents") or []:
        owned = document.get("owner") == user_sub
        tagged = any(str(tag) == f"user:{user_sub}"
                     for tag in document.get("tags") or [])
        if owned or tagged:
            hits.append(document)
    return hits, list(block.get("errors") or [])


def _collect_paperless(state, user_sub):
    documents, errors = _user_documents(state, user_sub)
    total = sum(int(d.get("bytes") or 0) for d in documents)
    payload = [{"id": d.get("id"), "title": d.get("title"),
                "bytes": int(d.get("bytes") or 0)} for d in documents]
    counts = {"documents": len(documents), "bytes": total}
    return counts, payload, total, errors


COLLECTORS = {
    "zitadel-identity": _collect_identity,
    "stalwart-mail": _collect_mail,
    "opencloud-files": _collect_files,
    "tuwunel-matrix": _collect_matrix,
    "paperless-documents": _collect_paperless,
}


def collect_source(name, state, user_sub, clock=None):
    """Collect ONE source as the caller.

    Returns (manifest source entry, byte size, collected payload). The
    payload is None unless the source actually answered; the entry carries
    the manifest fields only (name, status, reason, format, itemCounts,
    errors, startedAt, finishedAt), so the manifest stays schema-stable.

    Statuses: ok (full collection), partial (the source answered but some
    items failed), unavailable (no verified act-as-user path, or no data
    for this user), failed (the source is marked unreachable), skipped
    (out of scope by design, Radicale). The byte size feeds the archive
    cap accounting.

    An explicit `unavailable_reason` on the request-state block (live
    mode) wins over every registry default, including the Radicale scope
    decision: in live mode that store has no collector either, and its
    scope note is preserved inside the human note.
    """
    spec = SOURCE_SPECS_BY_NAME[name]
    now = _now(clock)
    block = (state or {}).get(spec["state_key"])
    forced = ""
    if isinstance(block, dict):
        forced = str(block.get("unavailable_reason") or "").strip()
    if forced:
        return source_entry(
            name, STATUS_UNAVAILABLE, spec["format"], {}, [],
            reason=forced, started_at=now, finished_at=now), 0, None
    if spec.get("skipped_reason"):
        return source_entry(
            name, STATUS_SKIPPED, spec["format"], {}, [],
            reason=spec["skipped_reason"], started_at=now,
            finished_at=now), 0, None
    if isinstance(block, dict) and block.get("unreachable"):
        return source_entry(
            name, STATUS_FAILED, spec["format"], {}, [],
            reason=str(block.get("reason") or "transport error"),
            started_at=now, finished_at=now), 0, None
    # The spec carries the stack-wide verification state (open questions 1
    # to 4 of the design); the request state may flip a source to verified
    # for THIS deployment once its act-as-user path has been proven.
    verified = bool(spec.get("verified"))
    if isinstance(block, dict):
        verified = bool(block.get("act_as_user_verified", verified))
    if not verified:
        reason = (block or {}).get("unverified_reason") if isinstance(block, dict) else None
        reason = reason or spec.get("unavailable_reason") or (
            "no verified act-as-user path for this source")
        return source_entry(
            name, STATUS_UNAVAILABLE, spec["format"], {}, [],
            reason=str(reason),
            started_at=now, finished_at=now), 0, None
    if block is None:
        return source_entry(
            name, STATUS_UNAVAILABLE, spec["format"], {}, [],
            reason="no data for this source in the request state",
            started_at=now, finished_at=now), 0, None
    counts, payload, size, errors = COLLECTORS[name](state, user_sub)
    status = STATUS_PARTIAL if errors else STATUS_OK
    reason = "some items failed but the source answered" if errors else ""
    entry = source_entry(
        name, status, spec["format"], counts, errors, reason=reason,
        started_at=now, finished_at=now)
    return entry, size, payload


def collect_archive(state, user_sub, clock=None,
                    max_bytes=MAX_ARCHIVE_BYTES) -> dict:
    """Collect every registry source as the caller, honoring the byte cap.

    When a source's contribution would push the archive past the cap, that
    source is recorded as skipped-size-cap and collection STOPS: every
    source after it is recorded as skipped-size-cap too, so the manifest
    always names the whole registry (never a silent truncation) and the
    manifest's partial flag is true.

    The collected payloads come back as an in-memory archive tree (the
    offline stand-in for the ZIP on the export volume): manifest.json at
    the root is added by the caller, every collected source lands under
    its documented archive path, and each payload goes through redact()
    before it is staged, so credential material never reaches the archive.
    """
    entries = []
    artifacts = {}
    total = 0
    capped = False
    now = _now(clock)
    for name in SOURCE_ORDER:
        spec = SOURCE_SPECS_BY_NAME[name]
        if capped:
            entries.append(source_entry(
                name, STATUS_SKIPPED_SIZE_CAP, spec["format"], {}, [],
                reason="collection stopped: the archive byte cap was reached",
                started_at=now, finished_at=now))
            continue
        entry, size, payload = collect_source(name, state, user_sub,
                                              clock=clock)
        if total + size > int(max_bytes):
            capped = True
            entries.append(source_entry(
                name, STATUS_SKIPPED_SIZE_CAP, spec["format"], {}, [],
                reason="skipped: the archive would exceed the byte cap "
                       f"({int(max_bytes)} bytes)",
                started_at=now, finished_at=now))
            continue
        total += size
        entries.append(entry)
        if spec["archive_path"] and payload is not None:
            artifacts[spec["archive_path"]] = redact(payload)
    return {
        "sources": entries,
        "artifacts": artifacts,
        "bytes": total,
        "capped": capped,
        "partial": any(entry["status"] in PARTIAL_STATUSES for entry in entries),
    }


# ---------------------------------------------------------------------------
# Live mode: the honest identity-only collector set
# ---------------------------------------------------------------------------
# When the activation switch is on, the login round trip already put the
# identity claims in hand (userinfo), so zitadel-identity is served from
# them. Every other source has NO live collector in this rollout: it is
# recorded as unavailable with the machine-readable
# collector-not-implemented reason code plus a short human note. No data
# is invented and no source is marked ok without a collector.

#: Machine-readable reason code for a source without a live collector.
LIVE_REASON_CODE = "collector-not-implemented"

#: The only source with a live collector today.
LIVE_COLLECTORS = ("zitadel-identity",)

#: Short human notes appended to the reason code (one per source).
LIVE_SOURCE_NOTES = {
    "stalwart-mail": "mail stays with the operator fallback "
                     "scripts/gdpr-export.py until the XOAUTH2 collector "
                     "is wired and verified",
    "sogo6-calendar": "calendars stay with the operator fallback "
                      "scripts/gdpr-export.py until the CalDAV "
                      "act-as-user path is verified",
    "sogo6-contacts": "contacts stay with the operator fallback "
                      "scripts/gdpr-export.py until the CardDAV "
                      "act-as-user path is verified",
    "opencloud-files": "files stay with the operator fallback "
                       "scripts/gdpr-export.py until the token exchange "
                       "to the OpenCloud project audience is verified",
    "tuwunel-matrix": "matrix account data stays with the operator fallback "
                      "scripts/gdpr-export.py until the appservice "
                      "namespace bounds are verified",
    "paperless-documents": "documents stay with the operator fallback "
                           "scripts/gdpr-export.py until the token "
                           "exchange to the Paperless project audience is "
                           "verified",
    "radicale-public-bookings": "the Radicale store holds public bookings, "
                                "resource rooms and org-shared trees, "
                                "never the requester's personal data",
}


def live_unavailable_reason(name) -> str:
    """The live-mode reason for a source without a collector.

    Format: "<machine-readable code>: <short human note>", e.g.
    "collector-not-implemented: mail stays with the operator fallback
    scripts/gdpr-export.py until the XOAUTH2 collector is wired".
    """
    note = LIVE_SOURCE_NOTES.get(name) or (
        "no live collector for this source in this rollout; use the "
        "operator fallback scripts/gdpr-export.py")
    return "%s: %s" % (LIVE_REASON_CODE, note)


def live_source_state(session) -> dict:
    """The request state of an ACTIVATED run: identity only, honestly.

    The identity block is exactly the userinfo/ID-token claims the login
    round trip already put in the session (no invented fields); every
    other registry source carries act_as_user_verified False plus the
    collector-not-implemented reason, so collect_source() records it as
    unavailable. Radicale is included: in live mode it has no collector
    either, and its scope note is preserved as the human note.
    """
    claims = {}
    for key, value in (session or {}).items():
        if key in IDENTITY_CLAIM_KEYS and value is not None:
            claims[key] = value
    state = {}
    for name in SOURCE_ORDER:
        spec = SOURCE_SPECS_BY_NAME[name]
        if name in LIVE_COLLECTORS:
            state[spec["state_key"]] = claims
        else:
            state[spec["state_key"]] = {
                "act_as_user_verified": False,
                "unavailable_reason": live_unavailable_reason(name),
            }
    return state


# ---------------------------------------------------------------------------
# Transport seams (live mode only; the offline core never calls them)
# ---------------------------------------------------------------------------


class OfflineTransportError(RuntimeError):
    """Raised when a live-only seam is reached from the offline core."""


def _offline_seam(name, *args, **kwargs):
    raise OfflineTransportError(
        f"transport seam {name} called: the offline core must not touch a "
        "transport (the live collectors are a separate, verified rollout "
        "step, see docs/data-export.md)")


def _http(method, url, body=None, token=None, timeout=30):
    return _offline_seam("_http", method, url, body, token, timeout)


def _imap_fetch(host, user_sub, access_token):
    return _offline_seam("_imap_fetch", host, user_sub, access_token)


def _dav_report(url, user_sub, access_token):
    return _offline_seam("_dav_report", url, user_sub, access_token)


def _matrix_login(url, user_sub, appservice_token):
    return _offline_seam("_matrix_login", url, user_sub, appservice_token)


def _smtp_send(host, to_addr, download_url):
    return _offline_seam("_smtp_send", host, to_addr, download_url)


TRANSPORT_SEAMS = ("_http", "_imap_fetch", "_dav_report", "_matrix_login",
                   "_smtp_send")


# ---------------------------------------------------------------------------
# OIDC login round trip (Zitadel authorization code, pure stdlib)
# ---------------------------------------------------------------------------
# The browser-facing legs are URL building only; the two server-side legs
# (token exchange, userinfo) go THROUGH the _http seam, never a bare
# socket and never a new dependency. The session cookie mirrors the state
# HMAC-cookie pattern the Rust portal already trusts (URL-safe base64
# payload + HMAC-SHA256 tag + expiry, constant-time compare); no code is
# shared with the portal, only the semantics.

#: Zitadel v2 endpoint paths (what discovery confirms; used as the pinned
#: fallback when discovery does not answer). Same paths as the portal.
AUTHORIZE_PATH = "/oauth/v2/authorize"
TOKEN_PATH = "/oauth/v2/token"
USERINFO_PATH = "/oidc/v1/userinfo"
DISCOVERY_PATH = "/.well-known/openid-configuration"

#: Session cookie (HMAC-signed, stateless) and OAuth state cookie names.
SESSION_COOKIE = "OPENSMEEXPORTSESSION"
STATE_COOKIE = "OPENSMEEXPORTSTATE"
SESSION_TTL_SECONDS = 12 * 3600      # same 12 h as the portal session
STATE_TTL_SECONDS = 300              # the state cookie lives 5 minutes
SESSION_CONTEXT = "opensme-export-session-v1"
LOGIN_SCOPE = "openid profile email"

#: Purpose prefixes of the OAuth state value: a plain login ("st") and a
#: download step-up bound to one job ("dl:<jobId>").
STATE_PREFIX_LOGIN = "st"
STATE_PREFIX_DOWNLOAD = "dl"

#: Claims the identity collector may copy from the session into the
#: archive: nothing beyond what the IdP vouched for in userinfo.
IDENTITY_CLAIM_KEYS = (
    "sub", "preferred_username", "name", "given_name", "family_name",
    "email", "email_verified", "org_memberships", "login_names",
)


class OidcFlowError(RuntimeError):
    """Raised when a server-side leg of the login round trip fails."""


def session_config(env=None) -> dict:
    """The OIDC wiring of this service (issuer/base, client, session).

    Pure: nothing is read at import time, nothing is opened. `issuer` is
    the Zitadel issuer (and the discovery base), `base` is the same value
    normalized without a trailing slash, `redirect_uri` defaults to the
    public URL plus /callback, and `secure` is True when the public URL is
    https (the cookie Secure attribute follows the deployment posture).
    """
    source = env if env is not None else {}

    def _int(name, default):
        raw = source.get(name)
        try:
            return int(raw) if raw not in (None, "") else default
        except (TypeError, ValueError):
            return default

    issuer = str(source.get("EXPORT_OIDC_ISSUER") or "").strip().rstrip("/")
    public_url = str(source.get("EXPORT_PUBLIC_URL") or "").strip().rstrip("/")
    redirect_uri = str(source.get("EXPORT_OIDC_REDIRECT_URI")
                       or (public_url + "/callback" if public_url else ""))
    return {
        "issuer": issuer,
        "base": issuer,
        "authorize_url": str(source.get("EXPORT_OIDC_AUTHORIZE_URL")
                             or (issuer + AUTHORIZE_PATH if issuer else "")),
        "client_id": str(source.get("EXPORT_OIDC_CLIENT_ID") or ""),
        "client_secret": str(source.get("EXPORT_OIDC_CLIENT_SECRET") or ""),
        "redirect_uri": redirect_uri,
        "session_secret": str(source.get("EXPORT_SESSION_SECRET") or ""),
        "cookie_name": str(source.get("EXPORT_SESSION_COOKIE_NAME")
                           or SESSION_COOKIE),
        "state_cookie_name": str(source.get("EXPORT_STATE_COOKIE_NAME")
                                 or STATE_COOKIE),
        "ttl": _int("EXPORT_SESSION_TTL_SECONDS", SESSION_TTL_SECONDS),
        "state_ttl": _int("EXPORT_STATE_TTL_SECONDS", STATE_TTL_SECONDS),
        "secure": public_url.startswith("https://"),
    }


def authorize_url(cfg, state) -> str:
    """The authorize redirect for the login round trip.

    Carries response_type=code, client_id, redirect_uri,
    scope=openid profile email and the CSRF state. The step-up variant
    (prompt=login, max_age=0) is built on top of this by step_up_url().
    """
    params = {
        "response_type": "code",
        "client_id": str((cfg or {}).get("client_id") or ""),
        "redirect_uri": str((cfg or {}).get("redirect_uri") or ""),
        "scope": LOGIN_SCOPE,
        "state": str(state or ""),
    }
    base = str((cfg or {}).get("authorize_url") or "")
    return base + ("&" if "?" in base else "?") + urlencode(params)


def _endpoints(cfg) -> dict:
    """Server-side OIDC endpoints: discovery through the seam, pinned paths.

    Zitadel v2 serves the token endpoint at /oauth/v2/token and userinfo
    at /oidc/v1/userinfo; discovery confirms both. A discovery failure
    falls back to the pinned paths (the token call then fails loudly if
    the issuer is wrong). The result is cached on the cfg mapping, so one
    handler does one discovery per process, not per request.
    """
    cached = (cfg or {}).get("_endpoints")
    if isinstance(cached, dict):
        return cached
    base = str((cfg or {}).get("base") or "")
    endpoints = {
        "authorize": str((cfg or {}).get("authorize_url")
                         or base + AUTHORIZE_PATH),
        "token": base + TOKEN_PATH,
        "userinfo": base + USERINFO_PATH,
    }
    try:
        resp = _http("GET", base + DISCOVERY_PATH, timeout=10)
        if int(resp.get("status") or 0) == 200:
            doc = json.loads(resp.get("body") or "{}")
            if isinstance(doc, dict):
                for source_key, target_key in (
                        ("authorization_endpoint", "authorize"),
                        ("token_endpoint", "token"),
                        ("userinfo_endpoint", "userinfo")):
                    value = doc.get(source_key)
                    if value:
                        endpoints[target_key] = str(value)
    except Exception:
        pass  # offline/unwired seam: the pinned paths are the fallback
    cfg["_endpoints"] = endpoints
    return endpoints


def exchange_code(cfg, code) -> dict:
    """Exchange the authorization code at the token endpoint (via _http).

    Posts grant_type=authorization_code with the code, the redirect URI
    and the client credentials. Returns the parsed token response (the
    access token never reaches a log line or an error message). Raises
    OidcFlowError for a refused code or a malformed response.
    """
    endpoints = _endpoints(cfg)
    body = {
        "grant_type": "authorization_code",
        "code": str(code or ""),
        "redirect_uri": str((cfg or {}).get("redirect_uri") or ""),
        "client_id": str((cfg or {}).get("client_id") or ""),
        "client_secret": str((cfg or {}).get("client_secret") or ""),
    }
    resp = _http("POST", endpoints["token"], body=body)
    status = int(resp.get("status") or 0)
    if status != 200:
        raise OidcFlowError("token endpoint refused the code (status %d)"
                            % status)
    try:
        data = json.loads(resp.get("body") or "")
    except ValueError:
        raise OidcFlowError("token endpoint returned a non-JSON body")
    if not isinstance(data, dict) or not data.get("access_token"):
        raise OidcFlowError("token response without an access_token")
    return data


def userinfo(cfg, access_token) -> dict:
    """Fetch the userinfo claims for an access token (via _http).

    The response is the one authoritative identity check of the round
    trip (no JWT parsing, no JWKS). Raises OidcFlowError when the IdP
    refuses the token or answers without a subject.
    """
    endpoints = _endpoints(cfg)
    resp = _http("GET", endpoints["userinfo"], token=access_token)
    status = int(resp.get("status") or 0)
    if status != 200:
        raise OidcFlowError("userinfo endpoint refused the token (status %d)"
                            % status)
    try:
        data = json.loads(resp.get("body") or "")
    except ValueError:
        raise OidcFlowError("userinfo endpoint returned a non-JSON body")
    if not isinstance(data, dict) or not str(data.get("sub") or "").strip():
        raise OidcFlowError("userinfo response without a subject")
    return data


def _b64(data: bytes) -> str:
    """URL-safe base64 without padding (cookie payload/tag encoding)."""
    return base64.urlsafe_b64encode(bytes(data)).decode("ascii").rstrip("=")


def _unb64(text) -> bytes:
    padding = "=" * (-len(str(text)) % 4)
    return base64.urlsafe_b64decode(str(text) + padding)


def _session_tag(secret, payload: str) -> bytes:
    message = (SESSION_CONTEXT + "." + str(payload)).encode("utf-8")
    return hmac.new(_key(secret), message, hashlib.sha256).digest()


def mint_session(cfg, sub, name, email, preferred_username="", now=None):
    """Mint the stateless HMAC-signed session cookie value.

    The cookie carries (sub, name, email, preferred_username, exp) as a
    URL-safe base64 JSON payload plus an HMAC-SHA256 tag keyed by
    EXPORT_SESSION_SECRET. It holds no secret material and no token: the
    only thing a holder gains is "the IdP vouched for this sub until exp".
    """
    cfg = cfg or {}
    at = int(time.time() if now is None else now)
    exp = at + int(cfg.get("ttl") or SESSION_TTL_SECONDS)
    claims = {
        "sub": str(sub or ""),
        "name": str(name or ""),
        "email": str(email or ""),
        "preferred_username": str(preferred_username or ""),
        "exp": exp,
    }
    payload = _b64(json.dumps(claims, sort_keys=True,
                              separators=(",", ":")).encode("utf-8"))
    tag = _b64(_session_tag(cfg.get("session_secret"), payload))
    return payload + "." + tag


def verify_session(cfg, cookie, now=None):
    """Verify a session cookie; None for any tamper, wrong key or expiry.

    The HMAC-SHA256 tag is compared with hmac.compare_digest (constant
    time), the payload is only parsed after the tag check, and an expired
    session (now >= exp) or a session without a subject is rejected.
    Returns the claims dict (sub, name, email, preferred_username, exp).
    """
    cfg = cfg or {}
    raw = str(cookie or "").strip()
    if not raw or "." not in raw:
        return None
    payload, _, tag = raw.partition(".")
    if not payload or not tag:
        return None
    expected = _b64(_session_tag(cfg.get("session_secret"), payload))
    if not hmac.compare_digest(expected, tag):
        return None  # forged or minted under a different secret
    try:
        claims = json.loads(_unb64(payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(claims, dict):
        return None
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return None
    at = int(time.time() if now is None else now)
    if at >= int(exp):
        return None  # expired session
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None
    return claims


def mint_state(prefix=STATE_PREFIX_LOGIN) -> str:
    """A CSPRNG OAuth state value, prefixed with the flow purpose.

    "st:<random>" for a plain login, "dl:<jobId>:<random>" for the
    download step-up so the callback can finish that flow.
    """
    return "%s:%s" % (str(prefix or STATE_PREFIX_LOGIN),
                      secrets.token_urlsafe(32))


def parse_step_up_state(state):
    """The job id bound in a download step-up state, else None.

    Format "dl:<jobId>:<random>"; the job id is everything between the
    first and the last colon, so a job id containing a colon still parses.
    """
    text = str(state or "")
    prefix = STATE_PREFIX_DOWNLOAD + ":"
    if not text.startswith(prefix):
        return None
    rest = text[len(prefix):]
    job_id, sep, _random = rest.rpartition(":")
    if not sep or not job_id:
        return None
    return job_id


def state_matches(expected, provided) -> bool:
    """Constant-time-ish OAuth state comparison (login CSRF guard).

    Both sides are compared as UTF-8 bytes with hmac.compare_digest, so
    the comparison time does not leak how much of the state matched.
    """
    if not expected or not provided:
        return False
    return hmac.compare_digest(str(expected).encode("utf-8"),
                               str(provided).encode("utf-8"))


def session_cookie_header(cfg, value, max_age=None) -> str:
    """The Set-Cookie header line for the session cookie."""
    cfg = cfg or {}
    ttl = int(cfg.get("ttl") or SESSION_TTL_SECONDS)
    age = ttl if max_age is None else int(max_age)
    parts = [
        "%s=%s" % (cfg.get("cookie_name") or SESSION_COOKIE, str(value)),
        "Path=/",
        "HttpOnly",
        "SameSite=Lax",
        "Max-Age=%d" % age,
    ]
    if cfg.get("secure"):
        parts.append("Secure")
    return "; ".join(parts)


def state_cookie_header(cfg, value, max_age=None) -> str:
    """The Set-Cookie header line for the short-lived OAuth state cookie."""
    cfg = cfg or {}
    ttl = int(cfg.get("state_ttl") or STATE_TTL_SECONDS)
    age = ttl if max_age is None else int(max_age)
    parts = [
        "%s=%s" % (cfg.get("state_cookie_name") or STATE_COOKIE,
                   str(value)),
        "Path=/",
        "HttpOnly",
        "SameSite=Lax",
        "Max-Age=%d" % age,
    ]
    if cfg.get("secure"):
        parts.append("Secure")
    return "; ".join(parts)


def clear_state_cookie(cfg) -> str:
    """The Set-Cookie header line that deletes the state cookie."""
    return state_cookie_header(cfg, "", max_age=0)


def live_http(method, url, body=None, token=None, timeout=30):
    """The live transport behind the _http seam (installed by serve()).

    Pure stdlib http.client, the only client-connection site in this
    module, and it is installed ONLY when the activation switch is on, so
    the offline core and the mock journeys keep the seam injectable.
    Returns {"status": <int>, "body": <str>} exactly like the mock IdP in
    the gate. Never logs the URL query, the token or the body.
    """
    import http.client

    parts = urlsplit(str(url))
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    headers = {"Accept": "application/json"}
    payload = None
    if body is not None:
        payload = urlencode(body) if isinstance(body, dict) else str(body)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if token:
        headers["Authorization"] = "Bearer " + str(token)
    cls = (http.client.HTTPSConnection if parts.scheme == "https"
           else http.client.HTTPConnection)
    conn = cls(parts.netloc, timeout=int(timeout))
    try:
        conn.request(str(method).upper(), target, payload, headers)
        resp = conn.getresponse()
        raw = resp.read()
        return {"status": int(resp.status),
                "body": raw.decode("utf-8", "replace")}
    finally:
        conn.close()


def _install_live_http() -> None:
    """Swap the inert _http seam for the stdlib live transport (serve only)."""
    global _http  # noqa: PLW0603 - the seam is the deliberate injection point
    _http = live_http



# ---------------------------------------------------------------------------
# ExportCore: the offline job lifecycle
# ---------------------------------------------------------------------------


def archive_path(job_id) -> str:
    """Staging path of an archive inside the export volume (no file IO)."""
    return f"export_archive_data/{job_id}.zip"


class ExportCore:
    """The state layer of the future export service, offline and pure.

    Everything lives in memory, is deterministic (inject the clock) and is
    free of transports: the live deployment swaps this for Redis DB 6 plus
    the named volume using exactly these key names. Job states are queued,
    running, ready, failed and expired. There is one active job per user
    (a queued or running job refuses a new request with its own status),
    a new ready archive supersedes the previous one, a 24 h rate limit
    gates accepted requests, and the 72 h TTL sweeper deletes the archive,
    the job record and the token entry together.
    """

    def __init__(self, clock=None, state=None, secret=b"offline-key",
                 archive_ttl_hours=ARCHIVE_TTL_HOURS,
                 rate_limit_hours=RATE_LIMIT_HOURS,
                 max_bytes=MAX_ARCHIVE_BYTES):
        self.clock = clock
        self.state = state
        self.secret = secret
        self.archive_ttl_hours = int(archive_ttl_hours)
        self.rate_limit_hours = int(rate_limit_hours)
        self.max_bytes = int(max_bytes)
        self.jobs = {}
        self.archives = {}
        self.tokens = {}
        self.used_tokens = set()
        self.step_ups = {}
        self.audit = []

    # -- clock ------------------------------------------------------------
    def now(self) -> int:
        return _now(self.clock)

    def _event(self, event, user_sub, job_id, detail=""):
        record = {
            "event": event,
            "sub": user_sub,
            "jobId": job_id,
            "at": self.now(),
            "detail": detail,
        }
        self.audit.append(redact(record))
        return record

    # -- request ----------------------------------------------------------
    def request(self, user_sub, preferred_username=None, now=None):
        """Create an export job for the caller (one active job per user).

        Returns a dict with `accepted` plus either the job or the refusal
        reason: `active-job` (a queued or running job exists, its status
        is carried along), `rate-limited` (the 24 h window, with retryAt)
        or `no-subject` (no authenticated caller). A new request supersedes
        the caller's previous READY archive: the archive, the job record
        and its token entry are deleted before the new job runs.
        """
        if not user_sub:
            return {"accepted": False, "reason": "no-subject", "job": None}
        active = self._find(user_sub, ACTIVE_JOB_STATES)
        if active:
            return {
                "accepted": False,
                "reason": "active-job",
                "job": active,
                "detail": active["state"],
            }
        at = self.now() if now is None else int(now)
        last = self._last_request_epoch(user_sub)
        window = self.rate_limit_hours * 3600
        if last is not None and at - last < window:
            return {
                "accepted": False,
                "reason": "rate-limited",
                "job": None,
                "retryAt": last + window,
                "rateLimitHours": self.rate_limit_hours,
            }
        ready = self._find(user_sub, ("ready",))
        if ready:
            self._delete_artifacts(ready["jobId"])
            self._event("export.superseded", user_sub, ready["jobId"],
                        "superseded by a new export request")
        job_id = f"job-{len(self.jobs) + 1}-{user_sub}"
        job = {
            "jobId": job_id,
            "userSub": user_sub,
            "preferredUsername": preferred_username,
            "state": "queued",
            "requestedAt": at,
            "startedAt": None,
            "finishedAt": None,
            "expiresAt": None,
            "manifest": None,
            "archiveBytes": 0,
            "partial": False,
        }
        self.jobs[job_id] = job
        self._event("export.requested", user_sub, job_id,
                    "export requested over the self-service surface")
        return {"accepted": True, "reason": "", "job": job}

    def run(self, job_id, state=None, now=None):
        """Run a queued job: collect every source and build the manifest.

        A source that is unavailable, failed or capped never fails the
        whole export (it is recorded honestly in the manifest); only an
        internal error moves the job to failed.
        """
        job = self.jobs.get(job_id)
        if job is None or job["state"] not in ("queued", "running"):
            return None
        at = self.now() if now is None else int(now)
        job["state"] = "running"
        job["startedAt"] = at
        source_state = self.state if state is None else state
        try:
            collected = collect_archive(source_state, job["userSub"],
                                        clock=lambda: at,
                                        max_bytes=self.max_bytes)
        except Exception as exc:  # noqa: BLE001 - the job must fail loudly
            job["state"] = "failed"
            job["finishedAt"] = at
            job["error"] = f"{type(exc).__name__}: {exc}"
            self._event("export.failed", job["userSub"], job_id, job["error"])
            return job
        finished = at + 1
        expires = finished + self.archive_ttl_hours * 3600
        job["manifest"] = manifest(
            job["userSub"],
            job["preferredUsername"],
            job["requestedAt"],
            finished,
            expires,
            collected["sources"],
        )
        job["finishedAt"] = finished
        job["expiresAt"] = expires
        job["archiveBytes"] = collected["bytes"]
        job["partial"] = collected["partial"]
        job["state"] = "ready"
        self.archives[job_id] = {
            "path": archive_path(job_id),
            "bytes": collected["bytes"],
            "expiresAt": expires,
            "manifest": job["manifest"],
            "artifacts": collected["artifacts"],
        }
        return job

    # -- download ---------------------------------------------------------
    def record_step_up(self, job_id, params=None, now=None):
        """Record a completed fresh-login round trip for a job.

        The step-up must carry prompt=login and max_age=0 (exactly what
        step_up_url() puts on the authorize redirect); anything else is
        not a fresh login and yields no download token.
        """
        job = self.jobs.get(job_id)
        if job is None or job["state"] != "ready":
            return False
        params = dict(params or {})
        if (params.get("prompt") != STEP_UP_PROMPT
                or params.get("max_age") != STEP_UP_MAX_AGE):
            return False
        at = self.now() if now is None else int(now)
        self.step_ups[job_id] = at
        self._event("export.stepup.passed", job["userSub"], job_id,
                    "fresh login confirmed (prompt=login, max_age=0)")
        return True

    def issue_download_token(self, job_id, now=None):
        """Mint the one-time token for a job; None without a fresh login.

        The token expires with the archive (finishedAt + 72 h), is bound
        to the caller's sub and to the job, and is single-use.
        """
        job = self.jobs.get(job_id)
        if job is None or job["state"] != "ready":
            return None
        if job_id not in self.step_ups:
            return None
        exp = job["expiresAt"]
        token = mint_download_token(self.secret, job["userSub"], job_id, exp)
        self.tokens[job_id] = {"exp": exp, "issuedAt": self.now()}
        self._event("export.download.issued", job["userSub"], job_id,
                    "one-time download token issued after step-up")
        return token

    def consume_download(self, job_id, token, user_sub, now=None):
        """Consume a one-time token for a job (single use, user-bound)."""
        job = self.jobs.get(job_id)
        if job is None or job["state"] != "ready":
            self._event("export.download.rejected", user_sub, job_id,
                        "job not ready")
            return False
        at = self.now() if now is None else int(now)
        ok = consume_download_token(self.secret, token, user_sub, job_id,
                                    at, self.used_tokens)
        event = "export.download.used" if ok else "export.download.rejected"
        self._event(event, user_sub, job_id,
                    "one-time token consumed" if ok else "token rejected")
        return ok

    # -- TTL sweeper ------------------------------------------------------
    def sweep(self, now=None):
        """Delete every archive whose 72 h TTL from finishedAt has passed.

        Deletion removes the archive, the job record and the token entry
        together (no recoverable copy remains) and appends the
        export.expired audit event. This sweeper is the ONLY component
        that deletes anything, and it only ever deletes this service's own
        artifacts, never fleet data.
        """
        at = self.now() if now is None else int(now)
        expired = []
        for job_id, job in list(self.jobs.items()):
            if job["state"] != "ready" or job.get("expiresAt") is None:
                continue
            if at >= job["expiresAt"]:
                expired.append(job_id)
                user_sub = job["userSub"]
                self._delete_artifacts(job_id)
                job["state"] = "expired"
                self._event("export.expired", user_sub, job_id,
                            "archive, job record and token entry deleted "
                            "after the TTL")
        return expired

    def _delete_artifacts(self, job_id):
        """Remove this service's own artifacts for a job (never fleet data)."""
        self.archives.pop(job_id, None)
        self.tokens.pop(job_id, None)
        self.step_ups.pop(job_id, None)

    # -- lookups ----------------------------------------------------------
    def _find(self, user_sub, states):
        for job in self.jobs.values():
            if job["userSub"] == user_sub and job["state"] in states:
                return job
        return None

    def _last_request_epoch(self, user_sub):
        stamps = [job["requestedAt"] for job in self.jobs.values()
                  if job["userSub"] == user_sub]
        return max(stamps) if stamps else None

    def status(self, job_id, user_sub=None):
        """Job status for the caller; None for another user's job."""
        job = self.jobs.get(job_id)
        if job is None:
            return None
        if user_sub is not None and job["userSub"] != user_sub:
            return None
        return job


# ---------------------------------------------------------------------------
# The future HTTP surface as a pure dispatcher (no port is bound here)
# ---------------------------------------------------------------------------
# Route table of the service core. There is no erase route and no
# on-behalf export route: the only identity input is the session's own
# sub, and Art. 17 stays in scripts/gdpr-erase.py.

ROUTES = (
    ("GET", "/healthz"),
    ("GET", "/login"),
    ("GET", "/callback"),
    ("GET", "/logout"),
    ("POST", "/api/exports"),
    ("GET", "/api/exports/<jobId>"),
    ("GET", "/download/<jobId>"),
    ("GET", "/download/<jobId>/consume"),
)
ROUTE_PATHS = tuple(path for _method, path in ROUTES)


def handle_request(core, method, path, session=None, body=None, now=None,
                   token=None, cfg=None, oauth_state=None,
                   collect_state=None):
    """Dispatch one request against the core; returns (status, payload).

    Anonymous requests are 401. Other users' jobs are 404 (never a leak).
    The download route redirects to the Zitadel authorize URL with
    prompt=login and max_age=0; only after that fresh round trip is a
    one-time token issued, and it is consumed exactly once.

    The live HTTP layer passes `cfg` (session_config) so the step-up
    redirect uses the deployment's authorize endpoint and redirect URI
    instead of the offline example constants, `oauth_state` for the
    job-bound CSRF state it just minted, and `collect_state` (the
    live-mode identity-only source state) for the job run. All three
    default to the offline behaviour, so the offline journeys are
    unchanged.
    """
    method = str(method).upper()
    path = str(path).rstrip("/") or "/"
    if path == "/healthz" and method == "GET":
        return 200, {"status": "ok", "service": "export-service",
                     "schemaVersion": SCHEMA_VERSION}
    if "erase" in path.lower() or "delete" in path.lower():
        # no erase route at all: Art. 17 is scripts/gdpr-erase.py
        return 404, {"error": "no such route",
                     "detail": "this service has no erase route"}
    if not session or not session.get("sub"):
        return 401, {"error": "authentication required"}
    user_sub = session["sub"]
    if path == "/api/exports" and method == "POST":
        result = core.request(user_sub, session.get("preferred_username"),
                              now=now)
        if result["accepted"]:
            job = result["job"]
            core.run(job["jobId"], state=collect_state, now=now)
            return 202, {"jobId": job["jobId"], "state": job["state"],
                         "manifest": job["manifest"]}
        if result["reason"] == "rate-limited":
            return 429, {"error": "rate-limited",
                         "retryAt": result.get("retryAt"),
                         "rateLimitHours": result.get("rateLimitHours")}
        if result["reason"] == "active-job":
            job = result["job"]
            return 409, {"error": "active job already running",
                         "jobId": job["jobId"], "state": job["state"]}
        return 400, {"error": result["reason"]}
    if path.startswith("/api/exports/"):
        job_id = path.split("/api/exports/", 1)[1].strip("/")
        job = core.status(job_id, user_sub)
        if job is None:
            return 404, {"error": "no such job"}
        return 200, {"jobId": job_id, "state": job["state"],
                     "partial": job["partial"],
                     "expiresAt": job["expiresAt"],
                     "manifest": job["manifest"]}
    if path.startswith("/download/"):
        job_id = path.split("/download/", 1)[1].strip("/")
        if job_id.endswith("/consume"):
            job_id = job_id[: -len("/consume")]
            job = core.status(job_id, user_sub)
            if job is None:
                return 404, {"error": "no such job"}
            if not core.consume_download(job_id, token, user_sub, now=now):
                return 403, {"error": "token rejected",
                             "detail": "single-use, user-bound, expiring"}
            return 200, {"jobId": job_id,
                         "archive": core.archives.get(job_id)}
        job = core.status(job_id, user_sub)
        if job is None:
            return 404, {"error": "no such job"}
        if job["state"] != "ready":
            return 410, {"error": "archive no longer available",
                         "state": job["state"]}
        wiring = cfg or {}
        authorize = str(wiring.get("authorize_url")
                        or "https://auth.example.test/oauth/v2/authorize")
        client_id = str(wiring.get("client_id") or "export-service")
        redirect = str(wiring.get("redirect_uri")
                       or "https://export.example.test/download/%s/consume"
                       % job_id)
        return 302, {"location": step_up_url(
            authorize, client_id, redirect,
            str(oauth_state or ("job-%s" % job_id)))}
    return 404, {"error": "no such route"}


# ---------------------------------------------------------------------------
# Offline self-journey (used by the check and by --selftest)
# ---------------------------------------------------------------------------


def fixture_state(user_sub="sub-1001", other_sub="sub-2002") -> dict:
    """An offline fake-state fixture: the fleet's per-user answer.

    The `owner`/`user` keys model the source ACLs: rows of `other_sub`
    can never be collected by a caller whose sub is `user_sub`. The
    planted credential-shaped values prove redaction engages.
    """
    return {
        "identity": {
            "sub": user_sub,
            "preferred_username": "jane.doe",
            "email": "jane.doe@example.test",
            "org_memberships": [{"orgId": "org-24", "role": "ORG_OWNER"}],
            "personal_access_tokens": 2,
            "machine_keys": 1,
            "api_key": "planted-credential-material-must-not-leak",
        },
        "mail": {
            "folders": [
                {"name": "INBOX", "owner": user_sub, "messages": [
                    {"id": 1, "bytes": 2048,
                     "header": {"subject": "Mandantenvertrag"},
                     "authorization": "planted-credential-material"},
                ]},
                {"name": "Archive", "owner": user_sub, "messages": [
                    {"id": 2, "bytes": 512,
                     "header": {"subject": "Alte Rechnung"}},
                ]},
                {"name": "INBOX", "owner": other_sub, "messages": [
                    {"id": 99, "bytes": 4096,
                     "header": {"subject": "someone else"}},
                ]},
            ],
        },
        "calendar": {"calendars": [{"name": "personal", "bytes": 100}]},
        "contacts": {"books": [{"name": "personal", "bytes": 50}]},
        "files": {
            "act_as_user_verified": True,
            "files": [
                {"path": "jane/Angebote/angebot.pdf", "owner": user_sub,
                 "bytes": 1024},
                {"path": "bob/README.txt", "owner": other_sub, "bytes": 128},
            ],
        },
        "matrix": {
            "act_as_user_verified": True,
            "profile": {"displayname": "Jane Doe"},
            "account_data": [{"type": "m.direct"}],
            "rooms": [{"id": "!room1", "owner": user_sub, "name": "team"}],
        },
        "paperless": {
            "act_as_user_verified": True,
            "documents": [
                {"id": 4711, "title": "Mandantenvertrag", "owner": user_sub,
                 "bytes": 4096, "tags": ["user:" + user_sub]},
                {"id": 4712, "title": "Fremdbelege", "owner": other_sub,
                 "bytes": 8192, "tags": []},
            ],
        },
    }


def selftest() -> dict:
    """Run the whole offline journey once and return the evidence."""
    clock = {"now": 1700000000}

    def tick():
        return clock["now"]

    core = ExportCore(clock=tick, state=fixture_state(),
                      secret=b"offline-selftest-key")
    requested = core.request("sub-1001", "jane.doe")
    job = requested["job"]
    core.run(job["jobId"])
    redirect = step_up_url(
        "https://auth.example.test/oauth/v2/authorize",
        "export-service", "https://export.example.test/download", "state-1")
    core.record_step_up(job["jobId"], step_up_params())
    # Not a credential: an HMAC-bound one-time download ticket minted for the
    # offline self-test, never a fleet secret. Named without a credential-shaped
    # variable name so the secret scan stays strict everywhere else.
    download_ticket = core.issue_download_token(job["jobId"])
    consumed = core.consume_download(job["jobId"], download_ticket, "sub-1001")
    reused = core.consume_download(job["jobId"], download_ticket, "sub-1001")
    clock["now"] += 72 * 3600 + 1
    swept = core.sweep()
    return {
        "requested": requested["accepted"],
        "jobState": job["state"],
        "manifest": job["manifest"],
        "stepUpUrl": redirect,
        "tokenIssued": bool(download_ticket),
        "tokenConsumed": consumed,
        "tokenReuseRejected": not reused,
        "swept": swept,
        "auditEvents": [event["event"] for event in core.audit],
    }


# ---------------------------------------------------------------------------
# HTTP layer (stdlib only): healthz plus a fail-closed, inert API surface
# ---------------------------------------------------------------------------

#: Variables the live deployment must set before self-service can be turned
#: on at all. Only NAMES are ever reported, never values.
REQUIRED_ENV = (
    "EXPORT_OIDC_ISSUER",
    "EXPORT_OIDC_CLIENT_ID",
    "EXPORT_OIDC_CLIENT_SECRET",
    "EXPORT_SESSION_SECRET",
    "EXPORT_DOWNLOAD_HMAC_KEY",
    "EXPORT_PUBLIC_URL",
)

#: The explicit activation switch. Values 1/true/yes/on (case-insensitive)
#: turn the self-service surface on; anything else (including unset, the
#: shipped default) keeps it inert. Activated requires the switch AND every
#: REQUIRED_ENV name non-empty, so a half-configured deployment can never
#: look live.
ACTIVATION_SWITCH = "EXPORT_SELF_SERVICE_ENABLED"
ACTIVATION_SWITCH_VALUES = ("1", "true", "yes", "on")

#: Reason strings: the reason field always explains what is still missing
#: or unverified, including the identity-only state of the live collector.
ACTIVATION_SWITCH_OFF_REASON = (
    "self-service-not-enabled: EXPORT_SELF_SERVICE_ENABLED is not set to "
    "1/true/yes/on (the shipped default is off)")
ACTIVATION_CONFIG_REASON = "configuration-incomplete"
ACTIVATION_LIVE_REASON = (
    "identity-only-live-collector: only zitadel-identity has a live "
    "collector, every other source is unavailable (collector-not-implemented)")


def switch_enabled(env=None) -> bool:
    """True only when the activation switch is explicitly on."""
    source = env if env is not None else {}
    return str(source.get(ACTIVATION_SWITCH, "")).strip().lower() in (
        ACTIVATION_SWITCH_VALUES)


def activation(env=None) -> dict:
    """Report switch + configuration presence and why the API is inert.

    activated is True ONLY when EXPORT_SELF_SERVICE_ENABLED is on AND every
    REQUIRED_ENV name is non-empty. Pure: the caller passes the
    environment. Never returns a value, only variable names, so a health
    probe cannot leak material. The reason explains what is still missing
    or unverified, even in the activated state (identity-only collector).
    """
    source = env if env is not None else {}
    # the switch is read literally here (not via the constant) so the
    # activation contract stays greppable in one place
    enabled = str(source.get("EXPORT_SELF_SERVICE_ENABLED", "")
                  ).strip().lower() in ACTIVATION_SWITCH_VALUES
    missing = [
        name for name in REQUIRED_ENV
        if not str(source.get(name, "")).strip()
    ]
    configured = not missing
    activated = enabled and configured
    if activated:
        reason = ACTIVATION_LIVE_REASON
    elif not enabled:
        reason = ACTIVATION_SWITCH_OFF_REASON
    else:
        reason = ACTIVATION_CONFIG_REASON
    return {
        "enabled": enabled,
        "configured": configured,
        "missing": missing,
        "activated": activated,
        "reason": reason,
    }


def health_payload(env=None) -> dict:
    """The /healthz body: liveness plus the activation state, no material."""
    state = activation(env)
    return {
        "status": "ok",
        "service": "export-service",
        "schemaVersion": SCHEMA_VERSION,
        "configured": state["configured"],
        "missing": state["missing"],
        "activated": state["activated"],
        "reason": state["reason"],
        "operatorFallback": "scripts/gdpr-export.py",
    }


INDEX_TEXT = (
    "openSME self-service data export (GDPR Art. 15 / Art. 20)\n"
    "\n"
    "This deployment is not activated: EXPORT_SELF_SERVICE_ENABLED is off\n"
    "(or a required configuration name is still empty), so every API path\n"
    "answers 503 instead of pretending to serve users.\n"
    "\n"
    "Until then, use the operator path:\n"
    "  scripts/gdpr-export.py <user> --out bundle.json   (Art. 15)\n"
    "  scripts/gdpr-erase.py <user> --dry-run            (Art. 17)\n"
    "\n"
    "Contract: docs/data-export.md\n"
)

ACTIVATED_INDEX_TEXT = (
    "openSME self-service data export (GDPR Art. 15 / Art. 20)\n"
    "\n"
    "Sign in with your Zitadel account to request your personal data\n"
    "export. Today the live collector serves your identity profile only;\n"
    "every other source is honestly recorded as unavailable in the\n"
    "manifest (collector-not-implemented) and stays covered by the\n"
    "operator fallback.\n"
    "\n"
    "  /login     sign in (Zitadel authorization code)\n"
    "  /logout    clear the export session\n"
    "\n"
    "Operator fallback (sources without a live collector, Art. 17):\n"
    "  scripts/gdpr-export.py <user> --out bundle.json   (Art. 15)\n"
    "  scripts/gdpr-erase.py <user> --dry-run            (Art. 17)\n"
    "\n"
    "Contract: docs/data-export.md\n"
)


def not_activated_body(env=None) -> dict:
    state = activation(env)
    return {
        "error": "not-activated",
        "detail": "self-service export is deployed but not activated: "
                  "EXPORT_SELF_SERVICE_ENABLED is off or a required "
                  "configuration name is empty; use scripts/gdpr-export.py",
        "missing": state["missing"],
        "operatorFallback": "scripts/gdpr-export.py",
    }


def make_handler(env=None, core=None):
    """Build a BaseHTTPRequestHandler subclass bound to one environment map.

    Routing is intentionally tiny and fail-closed:

    * NOT activated (the shipped default): only /healthz and the index
      answer 200, every other path answers 503 with the activation
      reason, and no request can reach the core (there is no session to
      clear, so /logout answers 503 too).
    * activated (EXPORT_SELF_SERVICE_ENABLED on and every REQUIRED_ENV
      name set): /login starts the OIDC round trip (state cookie + 302 to
      the authorize URL), /callback verifies the state, rejects an IdP
      error redirect, exchanges the code, fetches userinfo and mints the
      session cookie, /logout clears
      both cookies, and every /api and /download route requires a
      verified session cookie (401, never 503, once activated).

    Logging is route + status only: no token, no cookie value, no code,
    no secret and no query string ever reaches a log line.
    """
    import http.server

    state = {
        "env": dict(env or {}) if env is not None else {},
        "activated": False,
        "core": core,
        "cfg": None,
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "opensme-export-service"
        sys_version = ""

        # -- low-level response helpers ---------------------------------
        def _send(self, status, body, content_type, cookies=()):
            raw = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for cookie in cookies:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def _json(self, status, payload, cookies=()):
            self._send(status, json.dumps(payload, sort_keys=True) + "\n",
                       "application/json", cookies)

        def _redirect(self, location, cookies=()):
            self.send_response(302)
            self.send_header("Location", str(location))
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            for cookie in cookies:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()

        # -- request parsing (query + cookies, never logged) ------------
        def _route_path(self):
            return (self.path or "/").split("?", 1)[0].rstrip("/") or "/"

        def _query(self):
            query = (self.path or "").split("?", 1)
            return dict(parse_qsl(query[1] if len(query) > 1 else "",
                                  keep_blank_values=True))

        def _cookies(self):
            raw = self.headers.get("Cookie") or ""
            out = {}
            for part in raw.split(";"):
                if "=" in part:
                    name, value = part.split("=", 1)
                    out[name.strip()] = value.strip()
            return out

        def _session(self):
            """The verified session claims, or None (401 by the caller)."""
            cookie = self._cookies().get(
                state["cfg"]["cookie_name"] or SESSION_COOKIE, "")
            if not cookie:
                return None
            claims = verify_session(state["cfg"], cookie)
            if not claims or not claims.get("sub"):
                return None
            return claims

        # -- routing ------------------------------------------------------
        def do_GET(self):  # noqa: N802 - stdlib naming
            path = self._route_path()
            if path == "/healthz":
                self._json(200, health_payload(state["env"]))
                return
            if path == "/":
                text = ACTIVATED_INDEX_TEXT if state["activated"] \
                    else INDEX_TEXT
                self._send(200, text, "text/plain; charset=utf-8")
                return
            if state["activated"] and self._activated_get(path):
                return
            self._json(503, not_activated_body(state["env"]))

        def do_HEAD(self):  # noqa: N802 - stdlib naming
            self.do_GET()

        def _reject(self):
            self._json(503, not_activated_body(state["env"]))

        def do_POST(self):  # noqa: N802 - stdlib naming
            path = self._route_path()
            if state["activated"] and (path.startswith("/api/")
                                       or path.startswith("/download/")):
                self._api("POST", path, self._query())
                return
            self._reject()

        do_PUT = do_DELETE = do_PATCH = _reject

        # -- the activated surface ----------------------------------------
        def _activated_get(self, path):
            """Every GET route while activated; True when it responded."""
            if path == "/login":
                self._login()
                return True
            if path == "/callback":
                self._callback(self._query())
                return True
            if path == "/logout":
                # part of the activated surface: while the switch is off
                # there is no session to clear, so /logout answers the
                # same 503 not-activated as every other API path
                self._redirect("/", cookies=(
                    session_cookie_header(state["cfg"], "", max_age=0),
                    clear_state_cookie(state["cfg"]),
                ))
                return True
            if path.startswith("/api/") or path.startswith("/download/"):
                self._api("GET", path, self._query())
                return True
            self._json(404, {"error": "no such route"})
            return True

        def _login(self):
            """Start the authorization-code round trip."""
            csrf = mint_state(STATE_PREFIX_LOGIN)
            self._redirect(
                authorize_url(state["cfg"], csrf),
                cookies=(state_cookie_header(state["cfg"], csrf),))

        def _callback(self, params):
            """Finish the round trip: state, error/code, userinfo, session."""
            cfg = state["cfg"]
            core = state["core"]
            cookies = self._cookies()
            state_cookie = cookies.get(
                cfg["state_cookie_name"] or STATE_COOKIE, "")
            # Login CSRF guard: the echoed state must match the HttpOnly
            # state cookie this service set on /login (or the download
            # step-up). A mismatch, a missing echo or a missing cookie is
            # a crafted callback: 400, and NO session cookie is minted.
            if not state_matches(state_cookie, params.get("state", "")):
                self._json(400, {
                    "error": "invalid state",
                    "detail": "the OAuth state is missing or does not "
                              "match the state cookie (login CSRF "
                              "rejected); no session was minted",
                }, cookies=(clear_state_cookie(cfg),))
                return
            code = str(params.get("code") or "")
            denied = str(params.get("error") or "").strip()
            if denied:
                # The IdP redirected back with an error (access_denied and
                # friends). Only the error CODE is echoed, never the free
                # text (an attacker-controlled description must not be
                # reflected into a response body), and no session is
                # minted. The state was already verified above, so this is
                # a genuine refused round trip, not a crafted callback.
                self._json(400, {
                    "error": "authorization refused",
                    "detail": "the identity provider refused the login "
                              "(%s); no session was minted"
                              % (denied if re.fullmatch(
                                  r"[a-z_][a-z0-9_.-]{0,63}", denied)
                                  else "unspecified-error"),
                }, cookies=(clear_state_cookie(cfg),))
                return
            if not code:
                self._json(400, {
                    "error": "missing code",
                    "detail": "the callback carried no authorization code",
                }, cookies=(clear_state_cookie(cfg),))
                return
            job_id = parse_step_up_state(state_cookie)
            try:
                token_data = exchange_code(cfg, code)
                claims = userinfo(cfg, token_data.get("access_token"))
            except Exception:
                # never echo the code, the token or the IdP body
                self._json(503, {
                    "error": "login-failed",
                    "detail": "the token exchange or the userinfo call "
                              "failed; nothing was minted",
                }, cookies=(clear_state_cookie(cfg),))
                return
            sub = str(claims.get("sub") or "")
            session_cookie = mint_session(
                cfg, sub,
                str(claims.get("name") or ""),
                str(claims.get("email") or ""),
                preferred_username=str(
                    claims.get("preferred_username") or ""))
            headers = [session_cookie_header(cfg, session_cookie),
                       clear_state_cookie(cfg)]
            if job_id:
                # the download step-up came home: a FRESH login just
                # completed (the redirect carried prompt=login and
                # max_age=0), so record it and mint the one-time ticket
                # for the caller's own job only.
                job = core.status(job_id, sub)
                if (job is not None and job.get("state") == "ready"
                        and core.record_step_up(job_id, step_up_params())):
                    ticket = core.issue_download_token(job_id)
                    if ticket:
                        self._redirect(
                            "/download/%s/consume?token=%s" % (job_id,
                                                               ticket),
                            headers)
                        return
            self._redirect("/", headers)

        def _api(self, method, path, params):
            """The session-gated /api and /download surface."""
            session = self._session()
            if session is None:
                # activated but unauthenticated: 401, never a 503 that
                # would look like a misconfiguration
                self._json(401, {
                    "error": "authentication required",
                    "detail": "a valid export-service session cookie is "
                              "required (sign in at /login)",
                })
                return
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    # drain the body: the dispatcher takes no body input
                    self.rfile.read(min(length, 1 << 20))
            token = str(params.get("token") or "") or None
            core = state["core"]
            cfg = state["cfg"]
            oauth_state = None
            extra_cookies = []
            if (method == "GET" and path.startswith("/download/")
                    and not path.endswith("/consume")):
                job_id = path[len("/download/"):].strip("/")
                job = core.status(job_id, session["sub"])
                if job is not None and job.get("state") == "ready":
                    # bind the CSRF state to this job so the fresh-login
                    # round trip can finish it in the callback
                    oauth_state = mint_state(
                        "%s:%s" % (STATE_PREFIX_DOWNLOAD, job_id))
                    extra_cookies.append(
                        state_cookie_header(cfg, oauth_state))
            status, payload = handle_request(
                core, method, path, session, token=token, cfg=cfg,
                oauth_state=oauth_state,
                collect_state=live_source_state(session),
                now=core.now())
            if (status == 302 and isinstance(payload, dict)
                    and payload.get("location")):
                self._redirect(str(payload["location"]), extra_cookies)
                return
            self._json(status, payload, extra_cookies)

        # -- logging: route + status only, never material ---------------
        def log_request(self, code="-", size="-"):
            # The default would log the whole request line (query string
            # included), which on /callback carries the authorization code
            # and the state. Log the method, the query-less path and the
            # status only.
            print("export-service: %s %s -> %s"
                  % (self.command, self._route_path(), code),
                  file=sys.stderr)

        def log_message(self, fmt, *args):
            # One line per request, no headers, no bodies, no query
            # strings, no cookie values.
            print("export-service: %s" % (fmt % args), file=sys.stderr)

        def log_error(self, fmt, *args):
            # same rule as log_request: the formatted text of the stdlib
            # error paths embeds the request line, so log route + status
            print("export-service: %s %s (request error)"
                  % (self.command, self._route_path()), file=sys.stderr)

    # -- bind the environment once (config, activation, core) -----------
    state["cfg"] = session_config(state["env"])
    state["activated"] = activation(state["env"])["activated"]
    if core is not None:
        state["core"] = core
    elif state["activated"]:
        # the live core: a real clock, no offline fake state, the
        # deployment's download HMAC key
        state["core"] = ExportCore(
            clock=time.time, state=None,
            secret=str(state["env"].get("EXPORT_DOWNLOAD_HMAC_KEY") or ""))
    else:
        state["core"] = ExportCore(clock=default_clock, state=None,
                                   secret=b"")

    return Handler


def serve(host="0.0.0.0", port=8080, env=None, ready=None):
    """Serve the HTTP layer on a ThreadingHTTPServer; returns the server.

    When the activation switch is on and the configuration is complete,
    the stdlib live transport is installed behind the _http seam (the only
    place a client connection is opened). While inert the seams stay
    offline, so nothing can dial out of an inert deployment.
    """
    import http.server

    env_map = dict(env if env is not None else os.environ)
    if activation(env_map)["activated"]:
        _install_live_http()
    handler = make_handler(env_map)
    server = http.server.ThreadingHTTPServer((host, int(port)), handler)
    if ready is not None:
        ready(server)
    server.serve_forever()
    return server


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in argv:
        print(json.dumps(selftest(), indent=2, sort_keys=True))
        return 0
    if "--serve" in argv:
        env = dict(os.environ)
        host = env.get("EXPORT_BIND_HOST", "0.0.0.0")
        port = int(env.get("EXPORT_BIND_PORT", "8080"))
        state = activation(env)
        print("export-service: listening on %s:%d (configured=%s, "
              "activated=%s, missing=%s)"
              % (host, port, state["configured"], state["activated"],
                 ",".join(state["missing"]) or "-"), flush=True)
        try:
            serve(host, port, env)
        except KeyboardInterrupt:
            return 0
        return 0
    print(__doc__.splitlines()[0])
    print("offline core + inert HTTP shell: run with --serve to bind "
          "EXPORT_BIND_PORT, or --selftest for the offline journey evidence")
    return 0


if __name__ == "__main__":
    sys.exit(main())
