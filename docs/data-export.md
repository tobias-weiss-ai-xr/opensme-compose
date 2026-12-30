<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# Self-service personal data export (GDPR Art. 15 / Art. 20)

This page documents the self-service data export: what a signed-in user can
request alone, what the archive looks like, how the download is protected,
how long it lives, and what is still pending. The design is
[docs/superpowers/specs/2026-12-29-self-service-data-export-design.md](superpowers/specs/2026-12-29-self-service-data-export-design.md)
(clean-room re-derivation for this Zitadel + single-node Compose stack).

**Rollout status: the offline core, the deployable HTTP shell and the OIDC
login round trip are implemented; the login is wired behind an explicit
activation switch that ships OFF.** `export-service/app.py` carries the
offline-testable core (manifest builder, redaction, one-time tokens,
step-up URL, job lifecycle, TTL sweeper, rate limit, byte cap, offline
source registry, request dispatcher), the stdlib HTTP shell (`--serve`)
that binds `EXPORT_BIND_PORT`, and the Zitadel authorization-code login
(state cookie, code exchange, userinfo, HMAC-signed session cookie). The
switch is `EXPORT_SELF_SERVICE_ENABLED` (values `1`/`true`/`yes`/`on`,
default **off**), and activation requires it **and** every name in
`REQUIRED_ENV` (`EXPORT_OIDC_ISSUER`, `EXPORT_OIDC_CLIENT_ID`,
`EXPORT_OIDC_CLIENT_SECRET`, `EXPORT_SESSION_SECRET`,
`EXPORT_DOWNLOAD_HMAC_KEY`, `EXPORT_PUBLIC_URL`) to be non-empty, so a
half-configured deployment can never look live.

While the switch is off (the shipped posture in `.env.example` and
`services/export-service.yml`), `GET /healthz` answers 200 with the
activation state (which required variable NAMES are still empty, never a
value), `GET /` points at the operator fallback, and every other path
answers `503 not-activated`. Once activated, `/login` starts the OIDC
round trip, every `/api` and `/download` route requires a verified session
cookie (401, never a 503 that would look like a misconfiguration), and the
live collector serves the **identity source only**: every other source is
honestly recorded as `unavailable` in the manifest with the
machine-readable `collector-not-implemented` reason (see below).

The compose overlay `services/export-service.yml` ships with the image
(`ghcr.io/tobias-weiss-ai-xr/opensme-compose/export-service`, tag from
`export-service/VERSION`), the named volume `export-archive-data`, the
pinned Redis logical DB 6, a non-root read-only container, no Traefik
router and the switch passed through with the default `false`. It is
profile-gated (`--profile export`), so a plain `docker compose up` never
starts it. The image is part of the canonical SBOM inventory and the
scan/VEX evidence chain like every other owned image.

## Activation and the login flow

Turning self-service on is a deliberate operator action, not a
configuration side effect:

1. Create the Zitadel OIDC client for the export service with the redirect
   URI `<EXPORT_PUBLIC_URL>/callback` (the same client is used for the
   plain login and the download step-up; both code deliveries land on
   `/callback`).
2. Set the four secrets: `EXPORT_OIDC_CLIENT_SECRET`,
   `EXPORT_SESSION_SECRET` (HMAC key of the session cookie),
   `EXPORT_DOWNLOAD_HMAC_KEY` (HMAC key of the one-time download token)
   plus `EXPORT_OIDC_ISSUER`, `EXPORT_OIDC_CLIENT_ID` and
   `EXPORT_PUBLIC_URL`.
3. Set `EXPORT_SELF_SERVICE_ENABLED=true`. `/healthz` now reports
   `"activated": true` with the identity-only reason; while anything is
   missing it keeps reporting the NAMES that are missing and every API
   path stays `503 not-activated`.

The login round trip is a plain OIDC authorization-code flow, pure stdlib:

- `GET /login` mints a CSPRNG OAuth `state`, binds it in a short-lived
  (5 minute) `HttpOnly`/`SameSite=Lax`/`Secure` (on https) cookie and
  302-redirects to the Zitadel authorize endpoint with
  `response_type=code`, `client_id`, `redirect_uri`, `scope=openid profile
  email` and the state.
- `GET /callback` verifies that the echoed `state` equals the state cookie
  (constant-time comparison). A tampered, missing or unaccompanied state
  is a crafted callback (login CSRF / session fixation) and is rejected
  with `400` and **no** session cookie. An error redirect from the
  identity provider (`?error=access_denied` and friends) is also `400`
  with no session: only the sanitized error code is echoed, never the
  attacker-controlled `error_description` text. On a state match the
  service exchanges the code at the token endpoint and calls userinfo
  **through the `_http` transport seam** (never a bare socket, no new
  dependency), then mints
  its own stateless HMAC-SHA256 session cookie (`HttpOnly`,
  `SameSite=Lax`, `Path=/`, `Secure` on https, 12 h TTL) and redirects to
  `/`.
- `GET /logout` clears both cookies and redirects to `/`. It is part of
  the activated surface: while the switch is off there is no session to
  clear, so `/logout` answers the same `503 not-activated` as every other
  API path.
- Every `/api` and `/download` route then requires the verified session
  cookie; a missing, forged, expired or wrong-secret cookie is `401`.

The download path keeps the fresh-login step-up: `GET /download/<jobId>`
redirects to the authorize endpoint with `prompt=login` and `max_age=0`
(so an existing session is never enough) and a state bound to that job.
When that fresh round trip comes home, the callback records the step-up
for the caller's own job, mints the one-time ticket and lands on
`GET /download/<jobId>/consume?token=<ticket>`, which is single-use,
user-bound and expiry-bound (see below). The state carries its purpose:
only a step-up state (`dl:<jobId>`) can finish a download, so a callback
carrying a plain login state lands on `/` and mints no ticket.

## Scope

The self-service export answers "what does the fleet hold about me" (Art. 15
access) in common machine-readable formats (Art. 20 portability). Any
authenticated user exports **their own** data. There is no on-behalf export:
no API surface takes a target user, the admin is an ordinary user, and every
collector acts as the caller, so the source systems' own ACLs keep other
people's data out of the archive.

Art. 17 (erasure) is **not** part of the self-service path. The service has
no erase route at all and never erases fleet data; it only deletes its own
artifacts (archive, job record, token entry) on expiry. Erasure stays in
`scripts/gdpr-erase.py`.

| Source | Archive content | Status in the manifest |
|---|---|---|
| Identity profile (Zitadel) | `identity/identity.json` (profile, org memberships, PAT/machine-key counts) | `ok` in live mode (claims already in hand) |
| Mail (Stalwart) | `mail/<folder>/`, one `.eml` per message | `unavailable` (`collector-not-implemented`) until the XOAUTH2 path is wired |
| Calendars (SOGo6) | `calendar/<calendar>.ics` | `unavailable` (`collector-not-implemented`) until the DAV act-as-user path is verified |
| Contacts (SOGo6) | `contacts/<book>.vcf` | `unavailable` (`collector-not-implemented`) until verified |
| Files (OpenCloud) | `files/...` with paths preserved, plus a files JSON index | `unavailable` (`collector-not-implemented`) until the token exchange is wired |
| Chat account data (Tuwunel/Matrix) | `matrix/` profile, account data, room list; **no message bodies** | `unavailable` (`collector-not-implemented`) until the appservice namespace is verified |
| Documents (Paperless) | `paperless/` metadata + files owned by or tagged for the user | `unavailable` (`collector-not-implemented`) until the token exchange is wired |
| Radicale public bookings | nothing | `unavailable` (`collector-not-implemented`, the scope note is the human note) |

### Why only identity is exported today

The login round trip already put the identity claims in hand (userinfo), so
the identity collector runs without any additional transport: it exports
exactly what the IdP vouched for, nothing invented. Every other source has
**no live collector in this rollout**: the manifest records each one as
`unavailable` with a reason string that begins with the machine-readable
`collector-not-implemented` code plus a short human note pointing at the
operator fallback. No source is marked `ok` without a collector, no data is
fabricated, and `unavailable`/`skipped` remain recorded scope decisions
(the archive is not flagged `partial` for them). Users who need those
sources today use `scripts/gdpr-export.py`.

### Why Radicale is excluded

The Radicale store is an internal-only CalDAV store for public bookings,
resource rooms and org-shared trees; it holds no per-user personal data that
Art. 15 or Art. 20 requires to be exported. Pulling it would export other
people's public bookings. The manifest records the exclusion so an auditor
sees a scope decision instead of an omission: as a `skipped` entry with a
reason string in the offline registry, and in live mode as an
`unavailable` entry whose reason starts with `collector-not-implemented`
and keeps the same scope note as the human note (in live mode that store
has no collector either).

## Archive layout and `manifest.json` (schemaVersion 1)

The archive is one ZIP with `manifest.json` at the root. The manifest schema
is stable: field names may only gain fields additively, readers gate on
`schemaVersion` (currently 1).

```json
{
  "schemaVersion": 1,
  "user": {"sub": "...", "preferred_username": "..."},
  "requestedAt": "ISO-8601",
  "finishedAt": "ISO-8601",
  "expiresAt": "ISO-8601",
  "partial": false,
  "sources": [
    {
      "name": "stalwart-mail",
      "status": "ok | partial | unavailable | failed | skipped-size-cap | skipped",
      "reason": "human-readable, empty when status is ok",
      "format": "eml-per-message",
      "itemCounts": {"folders": 2, "messages": 3401},
      "errors": [],
      "startedAt": "ISO-8601",
      "finishedAt": "ISO-8601"
    }
  ]
}
```

Status meanings: `ok` (full collection), `partial` (the source answered but
some items failed), `unavailable` (no verified act-as-user path in this
stack, no data for this user, or no live collector yet), `failed`
(transport error, recorded honestly and never fatal to the whole export),
`skipped-size-cap` (the 10 GiB archive cap stopped collection), `skipped`
(out of scope by design, e.g. Radicale in the offline registry). `partial`
at the top level is true when any source is `partial`, `failed` or
`skipped-size-cap`; `unavailable` and `skipped` are recorded scope
decisions and do not make the archive partial. A source is never silently
omitted: the manifest always names the whole registry.

The `reason` string is the machine-readable part first: a source without a
live collector begins its reason with `collector-not-implemented` followed
by a short human note (e.g. `collector-not-implemented: mail stays with the
operator fallback scripts/gdpr-export.py until the XOAUTH2 collector is
wired`), so tooling can key on the code and the user still reads why.

Supported formats: `.eml` per message (mail), `.ics` per calendar,
`.vcf` per address book, preserved file paths plus a JSON index for files,
and JSON for identity, matrix account data and paperless metadata.

## Download: step-up and the one-time token

Identity is re-confirmed at the moment of download, not only at request time.
The download route redirects to the Zitadel authorize endpoint with
`prompt=login` and `max_age=0`, which forces a fresh login: an existing
portal session is deliberately not enough. The redirect also carries an
OAuth state bound to that job (in the same short-lived state cookie), so
only the fresh round trip that this download started can finish it. When
that round trip comes home, `/callback` records the step-up for the
caller's own job, mints the one-time token and lands on
`/download/<jobId>/consume?token=<token>`.

The token is HMAC-bound (`EXPORT_DOWNLOAD_HMAC_KEY`) over the user's `sub`,
the job id and the expiry, so it is:

- **single-use**: it is deleted on first successful use; a second
  presentation is rejected;
- **user-bound**: presenting it from another session (a different `sub`) is
  rejected;
- **expiring**: it expires with the archive, never later;
- **opaque**: it carries no user data, only an HMAC.

No token is minted without the completed fresh-login round trip (an
existing session is never enough, and a step-up without `prompt=login` and
`max_age=0` is not a fresh login). No anonymous downloads, no reusable
links. The optional e-mail delivery of the link (`EXPORT_MAIL_ENABLED`,
default `false`) is opt-in and off by default; the in-place page is always
the primary path.

## Retention, rate limit and size cap

- **Retention: 72 h.** The archive expires 72 h after `finishedAt`. The TTL
  sweeper deletes the archive file, the job record and the token registry
  entry together and appends the `export.expired` audit event. No
  recoverable copy remains. This sweeper is the only component that deletes
  anything, and it only deletes this service's own artifacts.
- **Rate limit: 24 h.** One accepted export request per user per 24 h
  (`EXPORT_RATE_LIMIT_HOURS`); a request inside the window is refused with a
  `retryAt` epoch. One active job per user: a request while a job is queued
  or running is refused with that job's status, and a new request after the
  window supersedes (deletes) the previous ready archive.
- **Size cap: 10 GiB** per archive (`EXPORT_MAX_ARCHIVE_GB`). On breach the
  runner marks the offending source `skipped-size-cap`, stops collecting,
  records every later source as `skipped-size-cap` too and finishes with a
  partial archive and a manifest note. Never a silent truncation.

## Redaction and the no-credential-material rule

Every JSON the service emits (manifest, archive payloads, audit entries)
passes through the same key-shaped redaction contract as the operator
scripts: keys matching token, secret, password, api_key, credential,
authorization, private_key or pat (case-insensitively) are replaced with
`[REDACTED]`, while count values survive. Art. 15 is a right to the data, not
to the fleet's credentials: the export shows how many PATs an account has,
never a PAT. The service holds no PAT, no appservice token, no admin API key
and inherits none of the broker's static credentials.

## Art. 15 / Art. 20 mapping and the operator fallback

The self-service archive is the Art. 15 access answer and, through its
formats (`.eml`, `.ics`, `.vcf`, preserved file paths, JSON), the Art. 20
portability answer for one signed-in user.

`scripts/gdpr-export.py` (Art. 15, offline `--state` fixtures, per-section
provenance counts, JSON/zip bundle) and `scripts/gdpr-erase.py` (Art. 17,
fail-closed cascade) remain the operator fallback and the audit-grade escape
hatch: a user who cannot log in, a source that stays `unavailable`
self-service, and the erase right are all still covered by the operator
tools. See [COMPLIANCE.md](COMPLIANCE.md) for the operator-side procedure.

## Offline test coverage

`tests/00-static/check_export_service.py` (Layer 0, wired into
`tests/run.py`) proves the whole core offline, with poisoned transport seams
and an injectable clock: the schemaVersion 1 manifest and all source
statuses, redaction (material dropped, counts kept), the step-up URL
(`prompt=login`, `max_age=0`), the single-use user-bound expiring token, the
72 h TTL sweeper math, the 24 h rate limit, the supersede deletion, the
10 GiB cap with `skipped-size-cap` partial handling, the offline fake-state
source registry (including the unavailable and skipped statuses and the
never-collected foreign rows), the absence of any erase route, and that no
transport seam fires.

The same check also drives the full login round trip against a MOCK IdP:
every seam is poisoned first, then a fake `_http` answers discovery, token
and userinfo, and the served HTTP layer runs the journey for real
(authorize redirect with state/scope/redirect_uri, a FRESH state per
`/login`, the tampered and missing state rejections, the IdP error
redirect rejection without reflecting attacker text, the session cookie
the API accepts, the forged/expired/
wrong-secret cookie rejections, the 401-when-activated vs 503-when-inert
posture, the identity-only manifest, the step-up plus single-use ticket
(including that a plain login state mints no ticket),
and a captured request log that must not contain a code, a token, a cookie
value or a secret). Four mutation teeth in
`tests/00-static/check_mutations.py` keep the gate honest: one drops the
step-up prompt parameters, one disables the single-use token accounting,
one skips the OAuth state comparison in the callback (login CSRF), and one
skips the session cookie HMAC verification (session forgery).

## Logging and secret hygiene

The request log carries the method, the query-less path and the status
only: never a token, a cookie value, an authorization code, a secret or a
query string (the callback query carries the code and the state).
`/healthz` reports the activation state and the NAMES of missing
variables, never a value. The token exchange and the userinfo call go
through the `_http` seam, so no other component of this service can dial
out, and the mock IdP in the check proves the seam contract without a
socket.

## Pending rollout (not in the offline core)

The following are intentionally still open and are the next rollout step:

1. the live collectors behind the transport seams (mail over XOAUTH2,
   files and paperless over the Zitadel token exchange, matrix account
   data over the appservice), each flipping its source from
   `unavailable` to `ok` only after its act-as-user path is verified (the
   design's open questions 1 to 4);
2. persisting the job state in Redis DB 6 instead of the in-memory core
   (the compose overlay already pins the logical DB and the named volume);
3. the public edge router (`export-edge`) in front of the internal-only
   service, once the login round trip has been exercised against a real
   user in the activated deployment;
4. the e-mail delivery path (opt-in) and the e2e journey in the
   `tests/05-e2e/` style.

Until a collector is verified, the operator tools remain the runnable
export path for every source except the identity profile.
