# Design: self-service personal data export (GDPR Art. 15 / Art. 20)

- Date: 2026-12-29
- Status: proposal (design only; no code, no compose file, no script changes
  in this commit)
- Scope: openSME-Compose, the single-node Docker Compose distribution
- Task: agentflow T-442
- Companion docs: [COMPLIANCE.md](../../COMPLIANCE.md) (GDPR operator tools),
  [SSO.md](../../SSO.md), [intercom-broker.md](../../intercom-broker.md),
  [calendar.md](../../calendar.md), [opencloud.md](../../opencloud.md)

## Provenance: clean-room adaptation

This document is a **clean-room adaptation** of the openEduSuite design note
`docs/superpowers/specs/2026-11-17-data-export-design.md` in the repository
`hrz--kubernetes--openedusuite--openedusuite`. That reference design is
published under a strong copyleft license (the GNU Affero General Public
License v3) which is not compatible with this repository's Apache-2.0 terms.
It was therefore read **for facts only**: which decisions exist, which
identity paths are plausible, which failure modes matter. Its prose, tables,
headers, code blocks and file layout are **not copied** into this file. Every
statement below is grounded in the openSME-Compose repository itself
(compose files, `docs/`, `scripts/`, `intercom-broker/`, `tests/`) and was
re-derived for this stack's own facts: Zitadel instead of Keycloak, a
single-node Compose deployment instead of Kubernetes, named volumes instead
of PVCs, Tuwunel instead of Synapse, no XWiki, and a Radicale store that
holds no per-user personal data at all. The reference is cited as a
clean-room source only, not copied.

## Problem

openSME-Compose stores one person's personal data across many services on one
host: identity and org membership in Zitadel, mail in Stalwart, calendars and
address books in SOGo6, files in OpenCloud, chat account data in Tuwunel
(Matrix), and scanned documents in Paperless. The procedural answer to a
data-subject request exists and is runnable today, but it is an **operator
tool**: `scripts/gdpr-export.py` (Art. 15 Auskunft) and `scripts/gdpr-erase.py`
(Art. 17 Loeschung) need shell access, `.env` credentials and one month of
Art. 12(3) deadline discipline to run by hand. There is no path a normal
signed-in user can walk alone: no self-service request surface, no uniform
archive layout, no access-controlled download, no expiry on the artifact.

User story (Art. 15 access): as a signed-in user I want to see, in one
machine-readable bundle, everything the fleet holds about me, so that I can
review it.

User story (Art. 20 portability): as a signed-in user I want that bundle in
common, structured, machine-readable formats (`.eml`, `.ics`, `.vcf`,
preserved file paths, JSON) so that I can take it to another controller.

Requirements carried into the design:

1. Any authenticated user can request an export of their own data.
2. Identity is re-confirmed at the moment the archive is **downloaded**, not
   merely at request time.
3. The archive has a documented, stable structure with stable field names.
4. Another person's data is never in the archive.
5. The download is access-controlled, single-use and unavailable after
   expiry.
6. Scope, format, retention period and deletion behavior are documented in
   this spec and re-stated operator-side.

## Decisions

| Decision | Choice for openSME-Compose |
|---|---|
| Service shape | **Dedicated `export-service`, Python, its own compose overlay.** It is separate from `intercom-broker`: do not extend the hot-path broker (see rationale below). |
| Language / stack | Python with the same stdlib-first discipline as `intercom-broker/app.py` and `scripts/gdpr-export.py`: no new runtime dependencies, no build step, offline-testable seams. |
| Delivery model | **Hybrid**: an in-place page (request, progress, download) on the export host, plus an **optional** e-mail carrying the one-time link. Mail is env-gated and disabled by default. |
| Identity confirmation | **Step-up re-auth once, at download time**: the download route redirects to Zitadel with `prompt=login` and `max_age=0`; the one-time token is only minted after a fresh login. |
| Data-pull model | **Act-as-user everywhere**: Zitadel token exchange to project audiences, Stalwart XOAUTH2 with the user's own token, Matrix appservice login as the user. **No privileged read-anyone credential exists in this service.** |
| Admin semantics | **Admin is an ordinary user.** The org owner exports their own data; there is no on-behalf export, no "export user X" parameter anywhere in the API. |
| Job state store | The existing stack Redis, logical DB 6 (documented choice; 0 is the Celery/SOGo6 pair, 1 Notes, 2 Paperless/ticketing, 5 intercom-broker). An env override allows a dedicated Redis instance if key volume ever justifies one. |
| Archive staging | A **named volume `export_archive_data`** with a 10 GiB default cap per archive. No S3, no Kubernetes PVC: this is a single-node Compose distribution. |
| Erasure | The self-service service **never erases** fleet data. It only deletes its own artifacts (archive file, job record, token registry entry) on expiry. Art. 17 stays with `scripts/gdpr-erase.py`. |
| Operator tools | `scripts/gdpr-export.py` and `scripts/gdpr-erase.py` remain the operator/manual fallback (Art. 15 / Art. 17) and the audit-grade escape hatch when a source is `unavailable` self-service. |

### Rationale vs. alternatives

- *Extend `intercom-broker`* (rejected): the broker is a hot-path OIDC
  reverse proxy on `opensme-net` with its own contract
  (`tests/00-static/check_intercom_broker.py`), sessions, CSRF guard and MCP
  adapter. Bolting a multi-minute file aggregation job, a mailer and a TTL
  lifecycle onto it bloats a component whose failure mode is "every app tile
  in the portal stops working". A separate process fails alone.
- *Per-app native export orchestration* (rejected): each backend exports a
  different subset in a different format with different auth. The Art. 15
  completeness guarantee and the Art. 20 format guarantee would become
  per-backend trust questions. One collector set with one manifest schema is
  auditable.
- *Privileged technical credentials* (rejected): the operator scripts already
  need a PAT and app tokens because they run without a user. A self-service
  path runs **with** the user, so it needs none of them; a "read anyone's
  data" credential inside a user-facing service is a liability with no
  upside here.
- *Portal-side implementation* (rejected): the portal is the Rust SPA/API
  tier (`portal/`); an archive builder with a 72 h lifecycle and a sweeper is
  a batch workload, not a request/response workload, and it must not grow
  the portal's blast radius.

## Architecture

A new optional compose overlay `services/export-service.yml` (design now,
file later) runs one container, `export-service`, on `opensme-net` under the
`export` profile. Single node, `replicas: 1`, no HA ambition: the job runner
is a worker, not a web tier, and the single-node scope is a stated property
of this distribution (see `docs/ROADMAP.md`: cluster mode is out of scope by
design).

Four responsibilities in **one process**:

1. **Web tier** - minimal server-rendered pages (request, job status,
   download). No SPA, no client build step, no JS framework. Anonymous
   requests are 401.
2. **In-process job runner** - a single-replica worker that builds the
   archive source-by-source and updates job state in Redis. No Celery, no
   external queue: one node means one runner, and the queue is a Redis list
   plus a job hash.
3. **TTL sweeper** - a loop (default every 15 min) that deletes expired
   archives, their job records and their one-time-token entries, and appends
   the deletion audit event. It is the only component that deletes anything.
4. **Mailer** (optional, `EXPORT_MAIL_ENABLED`, default `false`) - sends the
   one-time download link to the address from the ID token `email` claim via
   the stack's SMTP relay. Disabled by default; when disabled the in-place
   page is the only delivery path.

```
browser -- https://export.<domain>/ --> traefik (websecure, optional profile)
                                          |-- export-service:8080  (/healthz)
                                                 |-- web tier      (OIDC login)
                                                 |-- job runner    (act-as-user pulls)
                                                 |-- ttl sweeper   (15 min loop)
                                                 '-- mailer        (opt-in)
   state:   redis DB 6 on the shared `redis` service
   staging: named volume export_archive_data (10 GiB default cap)
```

### Storage and capacity

- **Redis logical DB 6** holds: job records, the one-active-job-per-user
  index, the rate-limit window, the one-time download token registry
  (single-use, delete-on-read) and the sweeper's cursor. All keys carry an
  `export:` prefix so the prefix scan is a complete inventory for ops. The
  choice is documented because the shared instance already hands out DBs 0,
  1, 2 and 5; if export key volume or eviction policy ever matters,
  `EXPORT_REDIS_URL` points the service at its own instance without a code
  change.
- **Named volume `export_archive_data`** (not a bind mount, not S3): archives
  are written there and streamed from there. Worst-case occupancy is
  `users-with-live-archive x 10 GiB`, bounded by the 72 h TTL, the
  one-active-job-per-user rule and the 24 h rate limit. Default cap 10 GiB
  per archive (`EXPORT_MAX_ARCHIVE_GB`); exceeding it aborts collection with
  a partial archive and a manifest note, never a silent truncation.

### Why these bounds

The capacity argument is re-derived, not inherited: with one live archive per
user, a 72 h TTL and a 24 h rate limit, the volume holds at most one archive
per user who requested in the last three days. A single node with a 10 GiB
per-archive cap therefore needs no object storage dependency and no
volume-expansion story.

## Identity and data-pull paths

Login is the stack's standard pattern (see `docs/SSO.md`): OIDC authorization
code flow with PKCE against Zitadel, a **confidential** client
(`scripts/zitadel-client.sh --app` gains an `export-service` kind), scopes
`openid profile email` plus the project-audience scopes of every source that
needs a token exchange. Identity key: `sub` (primary), with `loginName` and
`email` carried for readability in the manifest and for the Matrix localpart
mapping. Server-side calls to the IdP use the proven backchannel pin
(`extra_hosts: <ZITADEL_DOMAIN>:host-gateway`) exactly like
`services/intercom-broker.yml` and `mail/sogo6.yml`.

Every source is pulled **as the user**. "Other people's data is excluded"
(Requirement 4) is enforced by the **source systems' ACLs**, not by
export-service filtering: the collectors never hold a credential that could
read anyone else's data. A source that cannot be reached for this user is
recorded honestly in the manifest and never fails the whole export.

| Source | Identity path (grounded in this repo) | Artifact in the ZIP | Default status |
|---|---|---|---|
| Identity profile | Zitadel OIDC `userinfo` + ID-token claims (sub, loginName, email, **org memberships** and project role claims); the same facts `scripts/gdpr-export.py` collects operator-side, without the PAT | `identity/identity.json` | `ok` |
| Mail (Stalwart) | **IMAP XOAUTH2** with the user's Zitadel access token: `AUTH XOAUTH2` against the Stalwart IMAP listener, the validated sogo6/stalwart path (`SOGO_D_IMAP_AUTH_MECH=xoauth2`; Stalwart validates the token against Zitadel userinfo over the internal IdP backchannel). Token shape/audience must be re-verified (open question) | `mail/<folder>/` one `.eml` per message | `ok` after verification |
| Calendars (SOGo6) | CalDAV against the SOGo6 backend. **Auth uncertainty recorded honestly**: what is verified in this repo is SOGo6 as an OIDC RP (JWT voucher session, `SOGO_OIDC_CLIENT_ID`) and its XOAUTH2 IMAP path to Stalwart. Whether the SOGo6 DAV endpoints accept a bearer/OIDC token from a non-browser client is **not verified**; until it is, this source is `unavailable`, not silently skipped | `calendar/<calendar>.ics` | `unavailable` until verified |
| Contacts (SOGo6) | CardDAV against the same backend, same recorded uncertainty | `contacts/<book>.vcf` | `unavailable` until verified |
| Files (OpenCloud) | **Token exchange to the OpenCloud project audience** (the `intercom-broker` `/broker/opencloud` pattern: Zitadel token exchange, `urn:ietf:params:oauth:grant-type:token-exchange`, audience = the target project ID, subject token must already carry the project-audience scope), then a WebDAV tree walk over the personal space, or the Graph API | `files/...` with paths preserved | `ok` after verification |
| Chat (Tuwunel / Matrix) | **Appservice login as the user**: `POST /_matrix/client/v3/login` with `m.login.application_service` and the AS token, the `intercom-broker` Matrix pattern. v1 exports profile, account data and the room list; **no message bodies** | `matrix/` (profile, account_data, rooms) | `ok` after namespace verification |
| Documents (Paperless) | Documents owned by the user or tagged `user:<email>` (the same selection rule `scripts/gdpr-export.py` uses) via act-as-user token exchange to the Paperless project audience, **or** recorded `unavailable` if the exchange does not clear the app's API auth | `paperless/` (metadata + files) | `ok` or `unavailable` |
| Resource bookings (Radicale) | **Excluded on purpose.** `services/radicale.yml` and `docs/calendar.md` are explicit: the Radicale store is an internal-only CalDAV store holding **public bookings, resource rooms and org-shared trees, never staff/SOGo calendars**. It contains no per-user personal data that Art. 15/20 requires to be exported; pulling it would export other people's public bookings. The manifest records the exclusion as a `skipped` entry with a reason string so an auditor sees a scope decision, not an omission. | none | `skipped` (by design) |

### Boundary statements the collectors must honor

- **Radicale**: never connected to. The booking principal, the `rooms/*` and
  `org-<org>/*` trees are public/shared, not personal data of the requester.
- **Matrix message bodies**: out of scope for v1. Room membership, profile
  and account data answer the Art. 15 question for the account; message
  history is a separate retention and third-party-data problem.
- **No cross-user reads**: no collector may accept a user parameter. The only
  identity input is the caller's own session `sub`.
- **Operator fallback stays**: `scripts/gdpr-export.py` (Art. 15, offline
  `--state` fixtures, redaction, per-section provenance) and
  `scripts/gdpr-erase.py` (Art. 17, fail-closed cascade) remain the
  manual/operator path and cover everything the self-service path cannot (a
  user who cannot log in, a source that stays `unavailable`, the erase
  right). The self-service service has no erase route at all.

## Job lifecycle and archive

`POST /api/exports` (authenticated session) creates a job. States:
`queued -> running -> ready | failed | expired`.

- **One active job per user**: a new request while a job is queued/running
  is rejected with the current job's status. A new **ready** archive
  supersedes (deletes) the user's previous archive before the new job runs.
- **Rate limit**: one export per user per 24 h (`EXPORT_RATE_LIMIT_HOURS`).
- **Size cap**: 10 GiB default (`EXPORT_MAX_ARCHIVE_GB`). On breach the
  runner stops collecting, marks the affected source `skipped-size-cap`,
  and finishes with a partial archive plus a manifest note.
- **TTL**: 72 h default (`EXPORT_ARCHIVE_TTL_HOURS`), from `finishedAt`.

The archive is one ZIP with `manifest.json` at the root. Manifest schema v1
(stable field names, additive changes only, `schemaVersion` gates readers):

```json
{
  "schemaVersion": 1,
  "user": {"sub": "...", "loginName": "...", "email": "..."},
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
      "itemCounts": {"folders": 12, "messages": 3401},
      "errors": [],
      "startedAt": "ISO-8601",
      "finishedAt": "ISO-8601"
    }
  ]
}
```

Field-name stability is a Requirement 3 deliverable: `schemaVersion`,
`user.sub`, `requestedAt`, `finishedAt`, `expiresAt`, `partial`, and per
source `name`, `status`, `reason`, `format`, `itemCounts`, `errors`,
`startedAt`, `finishedAt` are the contract. Statuses mean: `ok` (full
collection), `partial` (some items failed but the source answered),
`unavailable` (no per-user path exists or auth is not verified for this
stack), `failed` (transport error), `skipped-size-cap` (cap hit), `skipped`
(out of scope by design, e.g. Radicale).

## Security

- **Step-up (Requirement 2)**: the download button and any mailed link land
  on `/download/<jobId>`, which first redirects to Zitadel's authorize
  endpoint with `prompt=login` and `max_age=0`. Only a completed fresh login
  (a new authorization-code round trip) yields the one-time token. An
  existing portal session is deliberately not enough.
- **One-time download (Requirement 5)**:
  `GET /download/<jobId>?token=<HMAC>` where the HMAC is computed over
  `sub + jobId + expiry` with `EXPORT_DOWNLOAD_HMAC_KEY`. The token is
  stored in Redis under the job, is **single-use** (deleted on first
  successful use), is bound to the requesting `sub` (a token presented from
  a different session is rejected), and expires with the archive. No
  anonymous downloads, no reusable links.
- **Retention (Requirement 6)**: 72 h TTL, enforced by the sweeper.
  Deletion is: unlink the archive file, delete the job record and the token
  registry entry, append the audit event. No recoverable copy remains.
- **Redaction**: every JSON the service emits (manifest, identity section,
  audit entries) goes through the same key-shaped redaction contract as
  `scripts/gdpr-export.py`: keys matching `token`, `secret`, `password`,
  `api_key`, `credential`, `authorization`, `private_key`, `pat` become
  `[REDACTED]`. Counts stay visible (PAT count, machine-key count, document
  count); credential material never does. Art. 15 is a right to the data,
  not to the fleet's credentials.
- **No cross-user data**: enforced by source ACLs because every collector
  authenticates as the caller. The service holds no PAT, no app token, no
  admin API key, and inherits none of the broker's static credentials.
- **Audit log**: append-only JSONL (one file per deployment, volume-mounted)
  with events: `export.requested`, `export.stepup.passed`,
  `export.download.issued`, `export.download.used`,
  `export.download.rejected`, `export.expired` (sweeper deletion),
  `export.superseded`, `export.failed`. Each event carries `sub`, `jobId`,
  a timestamp and a short detail string; each detail string is redacted
  before writing.
- **Secrets**: only `EXPORT_OIDC_CLIENT_SECRET`,
  `EXPORT_SESSION_SECRET`, `EXPORT_DOWNLOAD_HMAC_KEY` and (opt-in)
  `EXPORT_SMTP_*`. All from `.env`, never echoed, never logged; a missing
  one is a boot failure in strict mode, mirroring the broker's
  fail-fast-config discipline.

## Deployment

Design only in this commit; the eventual `services/export-service.yml`
follows the shape of `services/intercom-broker.yml`:

- **Profile**: `export` (opt-in overlay via `COMPOSE_FILE`). Include:
  `COMPOSE_FILE="docker-compose.yml:services/export-service.yml"` then
  `docker compose --profile export up -d`.
- **Image**: pinned digest/tag from the repo's registry namespace
  (`ghcr.io/tobias-weiss-ai-xr/opensme-compose/export-service:<version>`),
  never `:latest`.
- **Traefik**: an **optional** `export-edge` profile adds the router
  `Host(`export.${OPENSME_DOMAIN}`)` on `websecure` with the stack's
  `mytlschallenge` resolver, `traefik.docker.network=opensme-net`, the
  shared security-headers middleware, and no other path. Without the edge
  profile the service is internal-only (the broker's default posture).
- **Env names** (single `.env` source, no values in the compose file):
  `EXPORT_OIDC_CLIENT_ID`, `EXPORT_OIDC_CLIENT_SECRET`,
  `EXPORT_SESSION_SECRET`, `EXPORT_DOWNLOAD_HMAC_KEY`,
  `EXPORT_REDIS_URL` (default `redis://:${REDIS_PASSWORD}@redis:6379/6`),
  `EXPORT_PUBLIC_URL`, `EXPORT_ARCHIVE_TTL_HOURS` (72),
  `EXPORT_RATE_LIMIT_HOURS` (24), `EXPORT_MAX_ARCHIVE_GB` (10),
  `EXPORT_MAIL_ENABLED` (`false`), `EXPORT_SMTP_HOST`/`_PORT`/`_FROM`,
  plus the per-app project IDs (`EXPORT_OC_PROJECT_ID`,
  `EXPORT_SOGO_PROJECT_ID`, `EXPORT_PAPERLESS_PROJECT_ID`) and internal
  target URLs (`EXPORT_OPENCLOUD_URL`, `EXPORT_SOGO6_URL`,
  `EXPORT_PAPERLESS_URL`, `EXPORT_MATRIX_URL`, `EXPORT_IMAP_HOST`).
  No privileged credential of any kind.
- **Volume**: the named volume `export_archive_data` plus a bind for the
  audit JSONL. Both join `scripts/backup.sh --volumes` once implemented.
- **Network / backchannel**: `opensme-net` only, plus the IdP backchannel
  pin `extra_hosts: "${ZITADEL_DOMAIN}:${IDP_HOST_GATEWAY:-host-gateway}"`
  (the pattern proven on intercom-broker, sogo6 and paperless: Docker's
  embedded DNS answers the public IdP FQDN with the Zitadel container's
  plain port, which breaks TLS-shaped discovery and token calls).
- **Hardening**: `init: true`, `cap_drop: ALL`, `no-new-privileges`, log
  caps, non-root user, resource limits, and `/healthz` for the compose
  healthcheck (also the probe target for the edge).
- **Mailer disabled by default**: `EXPORT_MAIL_ENABLED=false` ships; a
  deployment that wants the e-mail path sets it plus the SMTP vars.

## Testing

Layered like the rest of the repo (static -> unit -> e2e), offline-first:

1. **Offline unit tests (no transport)**: the collector, manifest and
   lifecycle logic run against fake state fixtures, the same
   `--state <fixture.json>` idea as `scripts/gdpr-export.py`. Every
   transport (IdP token endpoint, IMAP, DAV, Matrix, Graph, SMTP) is a seam
   the tests stub, and the tests assert **no network call happens** when a
   fixture is present.
   - manifest builder: stable field names, all six statuses, per-source
     `itemCounts`, cap -> `skipped-size-cap` plus `partial: true`;
   - one-time-token semantics: single use, binding to `sub`, wrong-user
     rejection, expiry equal to archive expiry;
   - step-up gate: no token issued without a fresh-login round trip;
   - TTL math: 72 h; the sweeper removes file + record + token entry;
   - rate limit: 24 h window;
   - supersede: a ready archive is deleted when a new job starts;
   - ACL exclusion: collectors authenticate as the caller, no collector
     accepts a target user, and the tests assert the outbound request
     shapes carry only the caller's identity.
2. **Static contract gate**: a new Layer-0 check (the
   `check_intercom_broker.py` / `check_gdpr_erase.py` pattern) pins the
   compose overlay shape (profile, image pin, no `:latest`, no host ports,
   no privileged credential env, named volume, `/healthz`, IdP backchannel
   pin, mailer default off) and the manifest schema (field names,
   `schemaVersion`, statuses). It fails on drift.
3. **Mutation teeth**: at least two mutations in
   `tests/00-static/check_mutations.py` (the established pattern) that flip
   a real behavior and prove the gate goes red: one that drops the step-up
   parameters from the download redirect, one that disables the sweeper's
   file deletion (or the single-use token delete). A gate without teeth is
   documentation.
4. **E2E (documented)**: a self-contained journey in the
   `tests/05-e2e/intercom_broker.py` style - mock OIDC issuer, mock IMAP,
   mock DAV, mock Matrix - proving login -> request -> step-up -> download
   -> manifest and artifact verification -> expiry with a shortened TTL.
   The live-browser variant is documented as a manual runbook step because
   it needs the real Zitadel login UI container.

## Open questions to verify before implementation

Each of these blocks a collector's `ok` status; until verified the source
ships as `unavailable` in the manifest rather than being claimed.

1. **Zitadel token-exchange audiences / client config per app**: which
   concrete project IDs the export client's subject token must carry for
   OpenCloud, SOGo6 and Paperless, and whether the export client needs the
   token-exchange grant plus `client_secret_basic` exactly like the broker
   (Zitadel's exchange reduces the audience; it does not add one).
2. **Stalwart XOAUTH2 token shape/audience**: which token the IMAP `AUTH
   XOAUTH2` path accepts from a non-SOGo6 client, and whether the internal
   IdP backchannel (issuer override, userinfo validation) accepts it
   unchanged. The sogo6 path is validated; a second client is not.
3. **SOGo6 DAV user-auth feasibility**: can the SOGo6 CalDAV/CardDAV
   surface authenticate a bearer/OIDC token directly (vs. the browser
   voucher session)? If not, calendars and contacts stay `unavailable`
   self-service and remain covered by the operator script.
4. **Tuwunel appservice namespace bounds**: confirm the appservice
   registration's local-user namespace and sender localpart actually cover
   the users to be impersonated, so the AS token is not a de-facto
   read-anyone credential. The registrations are deployment-rendered into
   the read-only mounted appservice directory, so this is per-deployment.
5. **Paperless API token exchange**: whether a project-audience JWT is
   accepted by the Paperless API (the forked OIDC image's session path is
   verified, the API path is not).
6. **OpenCloud Graph vs. WebDAV**: which surface gives the complete personal
   space enumeration (including shares received) under one token.
7. **Capacity sizing**: real archive sizes per source on a reference host,
   to confirm the 10 GiB cap and the volume default.
8. **Optional e-mail**: whether any deployment wants the mailed link at all,
   and which relay it should use.

## Acceptance criteria

1. A signed-in user can request an export from `export.<domain>` (or the
   internal page); one active job per user; 24 h rate limit.
2. Download requires step-up re-auth; the link is single-use and dies with
   the archive (72 h default).
3. The ZIP contains `manifest.json` plus per-source artifacts exactly as in
   the table above; `unavailable` and `skipped` sources are recorded with a
   reason, never silently omitted.
4. No export path can read another user's data; collectors authenticate as
   the caller and the tests prove it.
5. Radicale is never contacted; the manifest documents the exclusion.
6. Redaction applies to every emitted JSON; counts survive, material does
   not.
7. The sweeper deletes file + job record + token entry and appends the
   audit event; the audit JSONL covers request, step-up, download, expiry.
8. `scripts/gdpr-export.py` and `scripts/gdpr-erase.py` are unchanged and
   remain the operator fallback; the self-service service has no erase
   route.
9. The static contract gate and its mutation teeth are green in CI.

## Non-goals

- Direct cloud-to-cloud transfer (Art. 20(2)): the archive is the
  deliverable.
- Message bodies in Matrix rooms in v1; third-party content is exported only
  where the mailbox or drive is the user's own.
- Erasure, correction or restriction (Art. 16/17/18) from the self-service
  path: those stay with the operator scripts.
- Exporting another user's data by an admin or operator from this service.
- Multi-node/cluster operation, HA, or horizontal scaling of the runner.
- Radicale public bookings, resource rooms or org-shared trees.
- Any change to `scripts/`, `services/`, compose files or code in this
  commit: this task is the design document plus the roadmap move only.
