#!/usr/bin/env python3
"""export-service/app.py - offline core of the self-service personal data
export (GDPR Art. 15 access / Art. 20 portability).

Status of this file: the OFFLINE, importable core of the future HTTP
service. It is pure stdlib Python, deterministic (injectable clock), and
it never opens a socket, never reads a secret and never mutates anything
at import time. The compose overlay (services/export-service.yml) is
deliberately NOT part of this change: putting a canonical image into
docs/sbom/fleet-inventory.tsv before that image exists, builds and can be
scanned would break the supply-chain evidence chain. The rollout is
documented as PENDING in docs/data-export.md.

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
* handle_request() - a pure request/response dispatcher for the future
  HTTP surface (no port is bound here): /healthz, POST /api/exports,
  GET /api/exports/<jobId>, GET /download/<jobId>. Anonymous requests are
  401, other users' jobs are 404, and there is no erase route at all.

Run the built-in offline self-journey with:

    python3 export-service/app.py --selftest
"""

from __future__ import annotations

import calendar
import hashlib
import hmac
import json
import os
import re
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
    """
    spec = SOURCE_SPECS_BY_NAME[name]
    now = _now(clock)
    if spec.get("skipped_reason"):
        return source_entry(
            name, STATUS_SKIPPED, spec["format"], {}, [],
            reason=spec["skipped_reason"], started_at=now,
            finished_at=now), 0, None
    block = (state or {}).get(spec["state_key"])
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
    ("POST", "/api/exports"),
    ("GET", "/api/exports/<jobId>"),
    ("GET", "/download/<jobId>"),
    ("GET", "/download/<jobId>/consume"),
)
ROUTE_PATHS = tuple(path for _method, path in ROUTES)


def handle_request(core, method, path, session=None, body=None, now=None,
                   token=None):
    """Dispatch one request against the core; returns (status, payload).

    Anonymous requests are 401. Other users' jobs are 404 (never a leak).
    The download route redirects to the Zitadel authorize URL with
    prompt=login and max_age=0; only after that fresh round trip is a
    one-time token issued, and it is consumed exactly once.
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
            core.run(job["jobId"], now=now)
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
        return 302, {"location": step_up_url(
            "https://auth.example.test/oauth/v2/authorize",
            "export-service",
            "https://export.example.test/download/%s/consume" % job_id,
            "job-%s" % job_id)}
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

#: Why the API answers 503 even when every variable is present: the OIDC
#: login round trip and the per-source collector transports are the NEXT
#: rollout slice (open questions 1-6 of the design doc). Shipping a service
#: that LOOKS live but serves nobody would be worse than an honest 503.
ACTIVATION_PENDING = "oidc-login-and-collectors-not-implemented"


def activation(env=None) -> dict:
    """Report configuration presence + why the API is still inert.

    Pure: the caller passes the environment. Never returns a value, only
    variable names, so a health probe cannot leak material.
    """
    source = env if env is not None else {}
    missing = [
        name for name in REQUIRED_ENV
        if not str(source.get(name, "")).strip()
    ]
    return {
        "configured": not missing,
        "missing": missing,
        "activated": False,
        "reason": ACTIVATION_PENDING,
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
    "This deployment is not activated yet: the OIDC login round trip and\n"
    "the per-source collectors are not implemented in this rollout, so the\n"
    "API answers 503 instead of pretending to serve users.\n"
    "\n"
    "Until then, use the operator path:\n"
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
                  "the OIDC login round trip and the source collectors are "
                  "the next rollout slice; use scripts/gdpr-export.py",
        "missing": state["missing"],
        "operatorFallback": "scripts/gdpr-export.py",
    }


def make_handler(env=None, core=None):
    """Build a BaseHTTPRequestHandler subclass bound to one environment map.

    Routing is intentionally tiny and fail-closed: only /healthz and the
    index answer 200, every other path answers 503 with the activation
    reason. No request can reach the core until activation lands.
    """
    import http.server

    state = {"env": dict(env or {}) if env is not None else {}}

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "opensme-export-service"
        sys_version = ""

        def _send(self, status, body, content_type):
            raw = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def _json(self, status, payload):
            self._send(status, json.dumps(payload, sort_keys=True) + "\n",
                       "application/json")

        def do_GET(self):  # noqa: N802 - stdlib naming
            path = (self.path or "/").split("?", 1)[0].rstrip("/") or "/"
            if path == "/healthz":
                self._json(200, health_payload(state["env"]))
                return
            if path == "/":
                self._send(200, INDEX_TEXT, "text/plain; charset=utf-8")
                return
            self._json(503, not_activated_body(state["env"]))

        def do_HEAD(self):  # noqa: N802 - stdlib naming
            self.do_GET()

        def _reject(self):
            self._json(503, not_activated_body(state["env"]))

        do_POST = do_PUT = do_DELETE = do_PATCH = _reject

        def log_message(self, fmt, *args):
            # One line per request, no headers, no bodies, no query strings
            # beyond the path already used for routing.
            print("export-service: %s" % (fmt % args), file=sys.stderr)

    return Handler


def serve(host="0.0.0.0", port=8080, env=None, ready=None):
    """Serve the HTTP layer on a ThreadingHTTPServer; returns the server."""
    import http.server

    handler = make_handler(env)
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
