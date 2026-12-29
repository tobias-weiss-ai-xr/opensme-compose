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

**Rollout status: the offline core and the deployable HTTP shell are
implemented; the OIDC login wiring is the next slice.** `export-service/app.py`
carries the offline-testable core (manifest builder, redaction, one-time
tokens, step-up URL, job lifecycle, TTL sweeper, rate limit, byte cap,
offline source registry, request dispatcher) plus a stdlib HTTP shell
(`--serve`) that binds `EXPORT_BIND_PORT`. The shell is deliberately
**inert**: `GET /healthz` answers 200 with the activation state (which
required variable NAMES are still empty, never a value), `GET /` points at
the operator fallback, and every other path answers `503 not-activated`.
There is no half-open login path: the OIDC round trip and the per-source
collector transports (design open questions 1 to 6) are the next slice, so
the service cannot pretend to serve a user before it can authenticate one.

The compose overlay `services/export-service.yml` ships with the image
(`ghcr.io/tobias-weiss-ai-xr/opensme-compose/export-service`, tag from
`export-service/VERSION`), the named volume `export-archive-data`, the
pinned Redis logical DB 6, a non-root read-only container and no Traefik
router. It is profile-gated (`--profile export`), so a plain
`docker compose up` never starts it. Once the image is published it enters
the canonical SBOM inventory and the scan/VEX evidence chain like every
other owned image.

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
| Identity profile (Zitadel) | `identity/identity.json` (profile, org memberships, PAT/machine-key counts) | `ok` |
| Mail (Stalwart) | `mail/<folder>/`, one `.eml` per message | `ok` after the XOAUTH2 path is verified |
| Calendars (SOGo6) | `calendar/<calendar>.ics` | `unavailable` until the DAV act-as-user path is verified |
| Contacts (SOGo6) | `contacts/<book>.vcf` | `unavailable` until verified |
| Files (OpenCloud) | `files/...` with paths preserved, plus a files JSON index | `ok` after the token exchange is verified |
| Chat account data (Tuwunel/Matrix) | `matrix/` profile, account data, room list; **no message bodies** | `ok` after the appservice namespace is verified |
| Documents (Paperless) | `paperless/` metadata + files owned by or tagged for the user | `ok` or `unavailable` |
| Radicale public bookings | nothing | `skipped` by design (see below) |

### Why Radicale is excluded

The Radicale store is an internal-only CalDAV store for public bookings,
resource rooms and org-shared trees; it holds no per-user personal data that
Art. 15 or Art. 20 requires to be exported. Pulling it would export other
people's public bookings. The manifest records the exclusion as a `skipped`
entry with a reason string, so an auditor sees a scope decision instead of an
omission.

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
stack, or no data for this user), `failed` (transport error, recorded
honestly and never fatal to the whole export), `skipped-size-cap` (the 10 GiB
archive cap stopped collection), `skipped` (out of scope by design, e.g.
Radicale). `partial` at the top level is true when any source is `partial`,
`failed` or `skipped-size-cap`; `unavailable` and `skipped` are recorded
scope decisions and do not make the archive partial. A source is never
silently omitted: the manifest always names the whole registry.

Supported formats: `.eml` per message (mail), `.ics` per calendar,
`.vcf` per address book, preserved file paths plus a JSON index for files,
and JSON for identity, matrix account data and paperless metadata.

## Download: step-up and the one-time token

Identity is re-confirmed at the moment of download, not only at request time.
The download route redirects to the Zitadel authorize endpoint with
`prompt=login` and `max_age=0`, which forces a fresh login: an existing
portal session is deliberately not enough. Only after that fresh
authorization-code round trip is a one-time download token minted.

The token is HMAC-bound (`EXPORT_DOWNLOAD_HMAC_KEY`) over the user's `sub`,
the job id and the expiry, so it is:

- **single-use**: it is deleted on first successful use; a second
  presentation is rejected;
- **user-bound**: presenting it from another session (a different `sub`) is
  rejected;
- **expiring**: it expires with the archive, never later;
- **opaque**: it carries no user data, only an HMAC.

No anonymous downloads, no reusable links. The optional e-mail delivery of
the link (`EXPORT_MAIL_ENABLED`, default `false`) is opt-in and off by
default; the in-place page is always the primary path.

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
transport seam fires. Two mutation teeth in
`tests/00-static/check_mutations.py` keep the gate honest: one drops the
step-up prompt parameters, one disables the single-use token accounting.

## Pending rollout (not in the offline core)

The following are intentionally still open and are the next rollout step:

1. build and publish the `export-service` image (pinned, versioned) and add
   the scan evidence to the SBOM inventory;
2. `services/export-service.yml` compose overlay under the `export` profile
   (Redis DB 6 state, named volume `export_archive_data`, `/healthz`, IdP
   backchannel pin, non-root hardening) plus the optional `export-edge`
   router;
3. the live collectors behind the transport seams, each flipping its source
   from `unavailable` to `ok` only after its act-as-user path is verified
   (the design's open questions 1 to 4);
4. the e-mail delivery path (opt-in) and the e2e journey in the
   `tests/05-e2e/` style.

Until then, the operator tools remain the runnable export path.
