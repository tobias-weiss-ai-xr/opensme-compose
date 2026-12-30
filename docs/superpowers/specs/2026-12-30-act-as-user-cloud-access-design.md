# Design: account-level act-as-user cloud access (retires the shared WebDAV service account)

- Date: 2026-12-30
- Status: proposal (design only; no code, no compose change, no test change in
  this commit)
- Scope: openSME-Compose, the single-node Docker Compose distribution
- Task: agentflow T-448
- Companion docs: [opencloud.md](../../opencloud.md) (2.1 and 2.1a: the
  bridge, the shared service account, per-user namespaces),
  [intercom-broker.md](../../intercom-broker.md) (the established Zitadel
  token-exchange pattern), [COMPLIANCE.md](../../COMPLIANCE.md) (secret
  rotation, GDPR), [data-export.md](../../data-export.md) and
  [2026-12-29-self-service-data-export-design.md](2026-12-29-self-service-data-export-design.md)
  (the act-as-user model for personal data export), [ROADMAP.md](../../ROADMAP.md)
- Code read for this design (reference, unchanged here):
  `portal/src/cloud.rs`, `portal/src/cloud_routes.rs`, `portal/src/session.rs`,
  `portal/src/config.rs`, `portal/src/logout.rs`, `services/intercom-broker.yml`,
  `scripts/rotate-client-secret.py`

## Provenance: clean-room, reference-only

This document is written from this repository alone. The openEduSuite
intercom/export material that inspired parts of the stack's act-as-user
posture is published under a strong copyleft license that is not compatible
with this repository's Apache-2.0 terms; it is treated as reference-only and
is NOT copied into this file (no prose, tables, code blocks or file layout).
Every statement below is grounded in openSME-Compose itself and was
re-derived for this stack's own facts: Zitadel as the IdP, a single-node
Compose topology, a Rust portal, and the per-user namespace bridge that
already shipped.

## Problem

The portal cloud bridge (`portal/src/cloud.rs` + `portal/src/cloud_routes.rs`)
authenticates the caller through the portal session but talks to OpenCloud
with ONE Basic-auth service account (`CLOUD_WEBDAV_USER` /
`CLOUD_WEBDAV_PASS`, enabled by `OPENCLOUD_ENABLE_BASIC_AUTH=true`). The
per-user namespace change (docs/opencloud.md 2.1a, `bridge_namespace`,
`scoped_to`, `ensure_namespace`, pinned by
`tests/00-static/check_cloud_bridge.py`) fixed tenancy at the BRIDGE level:
every request is scoped into `portal-users/<sha256(prefix + sub)[..32]>`,
`validate_namespace` rejects unsafe namespaces, and `scoped_cloud()` in
`cloud_routes.rs` is the single resolver both the JSON API (`/api/cloud/*`)
and the no-JS picker page (`/files`) use.

What the shared account still exposes after that change:

1. **One credential sees every namespace.** All per-user subtrees live inside
   the service account's own personal space, so the account's ACLs are the
   only real boundary. A leaked `CLOUD_WEBDAV_PASS` (compose env, `.env`
   file, process environment, a copied `docker inspect`) reads, writes and
   deletes EVERY portal user's uploads. The bridge cannot enforce that.
2. **Files uploaded earlier live outside any namespace.** Content written
   before the isolation change sits in the old shared root of the service
   account. It is reachable only through the loud legacy escape hatch
   `CLOUD_BRIDGE_SHARED_ROOT=true`, which exposes the whole service-account
   tree to every signed-in user, or through the OpenCloud web UI as that
   account.
3. **OCS shares are minted as the service account.** `create_share()` /
   `ocs_share_create_public_link()` POST to the OCS v2 shares API with the
   service account's Basic credentials. The public link's owner (and the
   share notification, quota accounting and share listing context) is the
   machine account, not the human who clicked SELECT in the picker. Deleting
   or disabling that account would orphan every link the portal ever minted,
   and no per-user share semantics exist at all.
4. **The portal session cannot act for the user.** `portal/src/session.rs`
   mints a stateless HMAC cookie (`OPENSMEPORTALSESSION`) carrying
   `sub/name/email/exp` only: no IdP access token is stored anywhere, so the
   bridge has nothing to authenticate as the caller with. The one
   authorization code is consumed at login and cannot be replayed.

User story: as a signed-in portal user I want the files I manage through the
portal to live in MY OWN OpenCloud drive, owned by me and shared by me, so
that the portal is a window onto my cloud, not a second silo that a machine
account owns on my behalf.

Operator story: as the operator I want no single cloud credential whose
theft exposes every user's uploads, and I want the portal to hold no
privileged credential at all.

## Decisions

| Decision | Choice for openSME-Compose |
|---|---|
| Session shape | **Server-side session store (Redis) plus the existing signed cookie as the handle.** The HMAC cookie stays the proof of possession and the fail-closed gate; a per-session Redis record adds the server-side state and the revocation point. Pure stateless cookies stay only as the legacy/shared fallback. |
| Where the IdP access/refresh token lives | **In the server-side session record, sealed with AES-256-GCM under a dedicated `PORTAL_TOKEN_STORE_KEY`.** Never in a cookie, never in a log, never in an error message. |
| Act-as-user mechanism | **Zitadel token exchange** (`urn:ietf:params:oauth:grant-type:token-exchange`, audience = the OpenCloud project id, `client_secret_basic` at the token endpoint): the same pattern the intercom-broker uses for its opencloud, sogo6 and paperless routes and the OpenWebUI MCP bearer path. Per-user Basic accounts and app passwords are rejected (see below). |
| OCS share minting when acting as the user | The share-create POST carries the user's exchanged bearer JWT, so the share is **owned by the signed-in user**; the `path` form field stays the user-relative `/<relative path>`, `shareType=3` (public link) and `permissions=1` (read only) are unchanged, and the returned public URL is unchanged for consumers. |
| Fallback posture and feature switch | **The shared Basic service account stays an explicit, loudly-warned fallback** behind `CLOUD_BRIDGE_AUTH_MODE` = `shared` \| `act-as-user` (ships with the current default `shared`; the default flips only after the live verification checklist passes). Rollback is a one-line env change. |
| Session store location | The shared stack Redis, logical DB 7 (0 Celery/SOGo6, 1 Notes, 2 Paperless/ticketing, 5 intercom-broker, 6 export-service), keys prefixed `portal:session:`, env override `PORTAL_SESSION_REDIS_URL`. The portal already links the `redis` crate for the event bus, so no new runtime dependency is introduced by the store itself. |
| Token refresh | Refresh is OPTIONAL and bounded: `offline_access` is requested only if the measured access-token lifetime is shorter than the 12 h portal session; the refresh token may only be used inside the session window and never extends it. |
| Revocation on logout | `POST /api/logout` keeps the RP-initiated IdP end-session, **plus**: revoke the refresh token at the IdP and delete the Redis session record, so a copied cookie stops working immediately. |
| Drive addressing | The DAV base for act-as-user is derived from `CLOUD_WEBDAV_URL` by truncating at `/remote.php/dav/files` and appending the **server-derived** OpenCloud username (from the verified login claims, stored in the session record). No caller-supplied username exists anywhere in the bridge (unchanged invariant). |
| Migration of existing content | Documented one-off move: namespaces `portal-users/<hash>` under the service account are MOVED into `<user drive>/portal-uploads/` by an operator script with an audit manifest. Accept-and-abandon is the recorded alternative for a deployment that decides not to move. |
| Client to use for the exchange | **Reuse the existing confidential `portal` OIDC client**, with the token-exchange grant enabled and the project-audience scope added to the login request. A dedicated `portal-cloud` client is the documented alternative (then it must join the rotation scope table). |

### Rationale vs. alternatives

- *Per-user Basic accounts* (provision one OpenCloud account per portal user
  and store each password in the portal): rejected. It converts the portal
  into a password vault for every user, couples cloud access to password
  resets, needs `OPENCLOUD_ENABLE_BASIC_AUTH` (a mode whose accounts carry no
  groups claim and need the role-assignment workaround documented in
  opencloud.md 1.1/3.2), and still leaves a per-user credential in the portal
  process environment. It also duplicates the IdP's own job.
- *OpenCloud app passwords*: rejected for the same vault problem, plus an
  unverified API surface (open question) and the same Basic-auth caveats.
- *Keep the shared account and harden it* (shorter secret lifetime, IP
  allowlists): rejected. Rotation reduces exposure time but the blast radius
  stays "every user's files"; no rotation cadence makes a read-everything
  credential acceptable when a per-user path exists.
- *Tokens in the stateless cookie*: rejected. The cookie would grow to JWT
  size, every cookie theft or XSS exfiltration would become cloud file access
  for the token lifetime, and there would be no server-side revocation on
  logout. The cookie keeps only identity claims; secrets live server-side.
- *Reuse the intercom-broker as the cloud path*: rejected. The broker is an
  optional overlay profile with its own session domain, its own cookie and
  no portal session. The portal bridge must work in the base stack, and the
  portal session is the only identity the bridge may trust.

## Architecture

### Session store: choice and key schema

The session stays a signed cookie plus a server-side record:

```
browser --> OPENSMEPORTALSESSION=<payload>.<hmac> (HttpOnly, SameSite=Lax, Secure)
              |  verify_session() (unchanged: HMAC check, exp check) -> 401 on fail
              v
          sha256(cookie value) = Redis key
redis DB 7, hash "portal:session:<sha256(cookie value)>", TTL = session exp
```

- The cookie value is unforgeable without `LOGIN_SESSION_COOKIE_SECRET`, so
  its digest is an unguessable, stable handle. No new cookie name, no cookie
  migration step, and the fail-closed property is unchanged: a signed cookie
  without a store record is treated as signed out in act-as-user mode.
- The record is written at login (the callback already has the token
  response) and deleted on logout, on explicit revocation and by TTL.

```
portal:session:<sha256(cookie)>        (Redis hash, DB 7, TTL = session exp)
  schema     1            (record version; readers refuse unknown versions)
  sub        string       (mirrors the cookie claim; audit identity)
  name       string
  email      string
  exp        unix secs    (session expiry; the Redis TTL equals this)
  iat        unix secs
  oc_user    string       (OpenCloud drive owner, from the verified login
                           claims; the ONLY source of the DAV path segment)
  idp_at     sealed       (AES-256-GCM blob: the subject access token)
  idp_rt     sealed       (AES-256-GCM blob: refresh token; only present
                           when offline_access was requested and granted)
  dav_at     sealed       (AES-256-GCM blob: cached exchanged DAV token)
  dav_exp    unix secs    (exchanged token expiry minus 60 s skew)
  ex_count   integer      (exchange counter for the rate-limit window)
  ex_window  unix secs    (start of the current exchange window)
```

### Token lifecycle (mint, cache, refresh, revoke)

1. **Login**: the authorization-code exchange (`/oauth/v2/token`,
   `client_secret_post` as today for the code grant) now also requests
   `urn:zitadel:iam:org:project:id:<CLOUD_OC_PROJECT_ID>:aud` and
   `offline_access` (the latter only when configured, see Decisions). The
   access token, optional refresh token and the OpenCloud username claim are
   sealed into the session record. `userinfo` stays the identity authority.
2. **Per-request cache**: the bridge uses `dav_at` while `now < dav_exp`.
   On expiry it first refreshes the subject token (only if `idp_rt` exists
   and the session is still valid), then performs one token exchange.
3. **Refresh is bounded**: a refresh may only run inside the live session
   window; it never extends `exp`. If the subject token cannot be refreshed
   or exchanged, the route answers 401 and the record's token fields are
   cleared (identity fields stay so the event carries an actor).
4. **Logout revocation**: `POST /api/logout` keeps the IdP RP-initiated
   end-session (single log-out reaches OpenCloud through the shared IdP
   session), revokes the refresh token at the IdP revocation endpoint with
   `client_secret_basic`, deletes the Redis record, clears the cookies and
   publishes `session.logout.revoked`. A stolen cookie value stops working
   from that instant, which today it does not.
5. **IdP-driven expiry**: the record's TTL is the session TTL (12 h default,
   `SESSION_TTL`); Redis evicts it on schedule, so no sweeper job exists.

### The exchange call shape and the required Zitadel client config

Concrete call (the intercom-broker contract, applied to the portal):

```
POST {IDP base}/oauth/v2/token
Authorization: Basic base64(formUrlEncode(PORTAL_OIDC_CLIENT_ID)
                            : formUrlEncode(PORTAL_OIDC_CLIENT_SECRET))
Content-Type: application/x-www-form-urlencoded

grant_type=urn:ietf:params:oauth:grant-type:token-exchange
&subject_token=<the user's access token from the session record>
&subject_token_type=urn:ietf:params:oauth:token-type:access_token
&requested_token_type=urn:ietf:params:oauth:token-type:jwt
&audience=<CLOUD_OC_PROJECT_ID>
```

Response (HTTP 200, JSON):

```
{"access_token":"<project-audience JWT>",
 "issued_token_type":"urn:ietf:params:oauth:token-type:jwt",
 "token_type":"Bearer",
 "expires_in":3599}
```

Required Zitadel client configuration (all of it on the EXISTING
`portal` confidential client unless the dedicated-client alternative is
chosen):

- token-exchange grant enabled (a confidential web client without it answers
  `unsupported_grant_type`);
- `client_secret_basic` at the token endpoint: Zitadel's RFC 8693 grant
  reads client credentials from the Basic header, and a body-only
  `client_id`/`client_secret` shape is rejected with `invalid_client`
  (the exact caveat documented for the intercom-broker; the code-grant call
  may keep its current form);
- the login authorize request carries the OpenCloud project-audience scope
  `urn:zitadel:iam:org:project:id:<CLOUD_OC_PROJECT_ID>:aud`, because
  **Zitadel's exchange REDUCES the audience and never adds one**: the
  subject token must already carry the target project audience or the
  exchanged JWT will not be accepted by OpenCloud;
- the user is authorized for the OpenCloud project (user grant), which is a
  per-deployment fact to verify (open question 3);
- `CLOUD_OC_PROJECT_ID` is the same project id the broker takes as
  `INTERCOM_BROKER_OC_PROJECT_ID`.

### Per-request flow (LIST / PUT / MKCOL / DELETE / download / share)

Every `/api/cloud/*` handler and the `/files` picker page resolve their
client through one resolver (`scoped_cloud()` successor), which in
`act-as-user` mode does:

1. session firewall: verify the cookie, look up the store record
   (401 when either fails; fail-closed, never an anonymous fallback);
2. read the cached `dav_at` or mint one (refresh subject token if possible,
   then exchange; 401 on `invalid_grant`, 502 on transport/IdP 5xx,
   429 when the per-session exchange budget is exhausted);
3. validate the path or name OFFLINE first (400 before any network call;
   `validate_path`, `validate_name`, `cloud_dir_or_root` unchanged);
4. build the client with the DAV base
   `<CLOUD_WEBDAV_URL truncated at /remote.php/dav/files>/<oc_user>` and the
   bearer token; per operation:
   - LIST / metadata: `PROPFIND` Depth 1 with `Authorization: Bearer`;
   - MKCOL: bottom-up MKCOL plan for the RELATIVE directory (parents inside
     the drive only; the drive root itself is never MKCOLed, OpenCloud owns
     it), 405 mapped to 409 "directory already exists";
   - PUT: ensure parents, then `PUT` with content type; size cap and
     `cloud.uploaded` event unchanged;
   - DELETE: `DELETE` (204 / 404 / 409 as today);
   - download: `GET` plus the stored-XSS content-disposition rule (inline
     allowlist, otherwise attachment) unchanged;
   - share: OCS `POST <share_url>` with `OCS-APIRequest: true`,
     `Accept: application/json`, the bearer token and the form
     `path=/<relative path>`, `shareType=3`, `permissions=1`; `cloud.shared`
     event with path + public URL unchanged;
5. map upstream errors through the failure table below; publish the
   existing audit events.

### Traversal guard interaction with a real user drive

`validate_path` / `validate_name` / `dav_url` are unchanged and remain the
gate before any network call: relative paths only, no leading `/`, no empty
segments, no `.`/`..`, per-segment percent-encoding. What changes is what
the base protects: instead of a synthetic namespace inside the service
account, the base is the caller's REAL personal drive. Two consequences the
design locks down:

- The drive path segment comes only from the session record's `oc_user`
  (written at login from verified IdP claims). Nothing in any route, query
  parameter, JSON body or path segment can influence it. The cross-user
  helpers `for_user()` / `user_dav_path()` stay unreachable from bridge
  routes (already pinned by `tests/00-static/check_cloud_bridge.py` C3).
- A blank directory still means "the root collection", which is now the
  user's whole personal space: the picker lists the user's own files, which
  is the point, and the OCS share `path` is the user-relative path under
  their own space, so no absolute `remote.php/...` text is ever taken from
  input (the share path is built by the same guarded builder).

### Failure modes and their HTTP mapping

| Failure | Portal response |
|---|---|
| Cookie invalid/expired, or no session record | 401 (fail-closed; act-as-user never falls back to the shared account silently) |
| Subject token expired/revoked (exchange `invalid_grant`, or DAV 401 on first use) | 401 with `{"error":"cloud session expired, sign in again","code":"cloud-auth-expired"}`; token fields cleared |
| Subject token lacks the project audience | 401 with `code: cloud-auth-audience-missing` (operator signal: fix the client scope) |
| Exchange `invalid_client` / `unsupported_grant_type` | 502 with `code: cloud-auth-misconfigured`, logged ONCE per process (config, not per-user) |
| IdP transport failure or 5xx | 502 |
| Exchange rate limit (per-session budget) | 429 with `Retry-After` |
| DAV transport failure or 5xx | 502 |
| DAV 404 (unknown path, or no drive yet) | 404 (message names the path; a 404 on the drive root carries the "sign in to the cloud once" hint) |
| DAV 405 / 409 / 423 | 409 (exists/locked; the mkdir mapping is unchanged) |
| DAV 401 / 403 (token rejected, no permission) | 401 with `code: cloud-auth-rejected` |
| Other upstream 4xx | 400 (message passthrough, as today) |
| Upload exceeds the size cap | 400 (unchanged) |
| act-as-user half-configured (missing `CLOUD_OC_PROJECT_ID` or `PORTAL_TOKEN_STORE_KEY`) | 503 naming the missing variable NAMES, never values (the export-service activation pattern) |

How expired/insufficient tokens surface to the UI: the JSON `code` field is
the contract. `app.js` and the SSR picker treat `cloud-auth-expired` as
"sign in again" (link to `/api/auth`), `cloud-auth-audience-missing` and
`cloud-auth-misconfigured` as an operator-facing banner, and everything else
as today. No token material, no IdP response body and no Authorization
header value ever reach a response or a log line.

## Session and token storage

**What is stored** (and nothing else): the identity mirror
(`sub`, `name`, `email`, `exp`, `iat`), the OpenCloud drive owner
(`oc_user`), the sealed subject access token, the sealed optional refresh
token, the sealed cached exchanged DAV token with its expiry, the exchange
rate-limit window, and the schema version. No CSRF state (the existing
short-lived state cookie keeps that job), no picker state, no file cache.

**For how long**: the record's Redis TTL equals the session expiry (12 h
default, `SESSION_TTL`), and the refresh token may only be used inside that
window. Nothing survives the session. If `offline_access` is not configured
(the default posture until token lifetimes are measured), no refresh token
is stored at all and the session dies with the subject access token.

**Encrypted with what key**: `idp_at`, `idp_rt` and `dav_at` are sealed with
AES-256-GCM (random 96-bit nonce per value, nonce stored with the blob)
under `PORTAL_TOKEN_STORE_KEY`: 32 bytes, vault-sourced like the other
portal secrets, never in the repository, never in a committed `.env`
template value, never logged. It is a SEPARATE trust root from
`LOGIN_SESSION_COOKIE_SECRET` on purpose: forging a cookie and decrypting
the store are different failures and must not share one key. A missing,
short or placeholder key disables act-as-user mode (fail-closed, 503 naming
the variable) rather than storing plaintext. Implementation note: this adds
one RustCrypto crate (`aes-gcm`, the same family as the portal's existing
`hmac`/`sha2`); the alternative "plaintext in Redis plus network trust" is
rejected, and if the dependency is refused the fallback is to store no
refresh token and no cached DAV token (re-exchange per request), never
plaintext.

**What is never logged**: the cookie value, the session-store key, the
sealed blobs, any raw token, the `Authorization` header value, the exchange
request body, the IdP token response body, `oc_user` in debug dumps of the
whole record. What IS logged: `sub`, the route, the operation, upstream
status codes, the error `code`, the exchange failure reason class
(`invalid_grant` vs `invalid_client` vs transport) without bodies, and the
redaction contract of the rest of the stack applies
(`token`/`secret`/`password`/`credential`-shaped keys become `[REDACTED]`).

**How a leaked Redis dump is bounded**: a dump alone yields the identity
mirror (facts the browser cookie already carries) and sealed blobs that are
useless without `PORTAL_TOKEN_STORE_KEY`. Even with the key, the exposure
is bounded to: each affected user's own cloud access, only until that
user's session expiry (<= 12 h), with the refresh token usable only inside
the same window, and the cached DAV token already expiring in minutes to
hours. There is no read-anyone capability in the store: no key exists that
is not derived from a specific user's own login. The remaining risk
(identities in the dump) is the same one the stateless cookie already
accepts, and the dump cannot be used to forge cookies.

**Why the current stateless cookie is insufficient**: it holds
`sub/name/email/exp` only, so the bridge cannot authenticate to OpenCloud as
the caller without a per-user credential (which is exactly what the shared
service account was). The alternatives are all worse: putting the tokens in
the cookie makes every cookie theft a cloud-read capability and cannot be
revoked on logout; asking the browser to forward its IdP token makes the
portal trust a client-supplied bearer token (a token-injection surface) and
still gives no revocation; minting per-user Basic accounts turns the portal
into a password vault. A server-side record keyed by the already-unforgeable
cookie value is the smallest change that gives the bridge a per-user token
with a revocation point and no new trust in the browser.

## Token exchange

The concrete request/response is in Architecture. The additional contract
points:

**Which project audiences are needed**: exactly one for the portal bridge,
the OpenCloud project (`CLOUD_OC_PROJECT_ID`, the same id the
intercom-broker's opencloud route uses). If a deployment also wants the
bridge to reach other resource servers later, each one needs its own
project-audience scope at LOGIN (not per request), because the exchange can
only reduce what the subject token already carries.

**What breaks if the user's token lacks the audience**: Zitadel does not add
the audience during exchange, so either the exchange fails (the token is
issued without the OpenCloud audience) or it succeeds with a JWT OpenCloud
rejects. Either way every cloud route degrades to the auth-failure row of
the mapping table: 401 with `cloud-auth-audience-missing`, a clear
operator signal instead of a silent fallback. The failure is per-user-class,
not per-path: LIST, PUT, MKCOL, DELETE, download and share all refuse
rather than half-work, and the shared-account fallback is never engaged
implicitly (it is a deployment switch, not an error path).

**How expired/insufficient tokens surface to the UI**: the JSON `code`
contract above (`cloud-auth-expired`, `cloud-auth-audience-missing`,
`cloud-auth-misconfigured`, `cloud-auth-rejected`). The picker page and
`app.js` show a "sign in again" action for expiry and an operator banner for
configuration classes; the intercom/polls attachment flows keep their
existing local-upload fallback semantics, which are unchanged by this
design.

**Client authentication**: `client_secret_basic` (Basic header with the
form-url-encoded client id and secret) for the token-exchange call and the
refresh/revocation calls, exactly the intercom-broker caveat. The existing
authorization-code call may keep its current form; only the exchange-class
calls need the Basic header.

**Caching and rate**: the exchanged JWT is cached per session until
`dav_exp`; a per-session exchange budget (default 10 per rolling 60 s
window) plus a process-wide circuit breaker (30 s pause after an
`invalid_client` or IdP 5xx burst, answering 502) keep the IdP out of a
request-storm loop. Every exchange attempt is counted in the record so the
window is per-user, not per-IP.

## Migration

Goal state: the bridge addresses real user drives and the shared service
account is no longer the portal's cloud identity.

1. **Per-user namespaces to real user drives.** In `act-as-user` mode the
   DAV base is the user's own personal space, so `bridge_namespace`
   scoping becomes redundant and is simply not applied (the resolver
   branches on the auth mode). The namespace helpers stay in the codebase
   while the migration runs because the shared fallback still needs them.
2. **Existing `portal-users/<hash>` content.** The default policy is a
   **documented one-off move**: an operator script (design; file lands with
   the implementation, `scripts/cloud-bridge-backfill.py`) that:
   - enumerates the IdP users with the IAM service-account PAT the
     `scripts/gdpr-*.py` tools already use;
   - for each user computes `bridge_namespace(sub)` with the same domain
     separator and checks the namespace exists under the service-account
     tree;
   - MOVEs the subtree contents into `<user drive>/portal-uploads/` with
     WebDAV MOVE, preserving inner relative paths, never overwriting an
     existing target (collision: skip and log);
   - is idempotent (re-running only moves what is left) and writes a JSONL
     manifest (`from`, `to`, `status`, timestamp, actor) as the audit
     artifact.
     The mapping is derivable because the namespace is a pure function of
     `sub`; no portal-side mapping table is needed.
   The **accept-and-abandon** alternative is recorded for deployments that
   prefer to leave the old tree where it is (reachable only as the service
   account in the OpenCloud web UI) and abandon it: that decision must be
   written down per deployment, because the content then stays invisible to
   the users who uploaded it. Silence is not a policy.
3. **`CLOUD_BRIDGE_SHARED_ROOT` retirement.** The flag is removed (code,
   `.env.example`, docs, the main.rs boot warning) only after the backfill
   window closes. While act-as-user is on, a set
   `CLOUD_BRIDGE_SHARED_ROOT` is ignored with a boot warning (it has no
   meaning without the shared account's tree).
4. **The service account itself.** The Basic account stays enabled
   throughout: it is the fallback credential AND the owner of the
   pre-migration OCS shares. It is retired only when the picker's public
   share links question (open question 6) is answered; retiring it earlier
   would orphan every link minted before the switch. Note the account is
   ALSO used by the `limesurvey-cloud-sync` sidecar, so `CLOUD_WEBDAV_*`
   stay in `.env`/compose for that consumer; only the portal stops reading
   them in act-as-user mode.
5. **Rollback.** Flip `CLOUD_BRIDGE_AUTH_MODE` back to `shared` (one env
   change, one restart). Content created in user drives during the
   act-as-user window stays there and remains visible in the OpenCloud web
   UI, but the old bridge does not see it; namespaces not yet moved are
   still served exactly as before. Because the backfill manifest records
   `from`/`to`, a reverse pass is mechanical if a deployment wants it, but
   the default rollback posture is "accept the split, re-run forward later".
   The rollback window closes when the service account is retired.

## Security

- **Least privilege: the portal must not gain a read-anyone capability.**
  The act-as-user path removes the only cloud credential whose theft read
  every namespace, and replaces it with per-user tokens the portal can only
  obtain for the user whose login produced them. The bridge holds
  no privileged credential of any kind: no service-account password, no PAT,
  no machine key, no impersonation scope, no admin API token. The exchange
  client has no Zitadel role or scope that mints tokens for other subjects.
  If any future support/admin flow needs cross-user cloud access, it must
  go through the operator tools (`scripts/gdpr-export.py`), never the
  portal.
- **Share-creation semantics.** Shares minted in act-as-user mode are owned
  by the signed-in user: the OCS POST authenticates with the user's
  exchanged JWT, so ownership, notifications, quota accounting and share
  listing (`ocs_share_list`) all happen in the user's context. Public links
  stay read-only (`permissions=1`, `shareType=3`); the picker's SELECT
  still returns a public share URL, which is what the intercom/polls
  attachment allowlists accept. Pre-migration links remain owned by the
  service account until it is retired (see Migration 4).
- **Audit events.** The existing event bus carries the new kinds:
  `cloud.auth.mode` (boot: the effective mode and, in shared mode, the
  warning), `cloud.token.exchange` (per exchange: success/failure class,
  never token material), `session.logout.revoked` (store deletion plus
  refresh revocation), alongside the existing `cloud.uploaded`,
  `cloud.mkdir`, `cloud.deleted` and `cloud.shared`. Every event carries the
  actor `sub` and the tenant, as the bus already requires.
- **Secret rotation for the client.** The exchange reuses the existing
  `portal` confidential client, which is already in the rotation scope
  table in docs/COMPLIANCE.md: one command
  (`scripts/rotate-client-secret.py <client> --yes --out-file <vault>`),
  90-day cadence, single-secret cutover, vault-only hand-over. If the
  dedicated `portal-cloud` client alternative is chosen instead, it MUST be
  added to that table and registered via `scripts/zitadel-client.sh --app
  portal-cloud`; enabling the token-exchange grant does not change the
  rotation mechanics. `PORTAL_TOKEN_STORE_KEY` follows the same
  vault-sourced discipline; rotating it means generating a new key and
  letting the sealed records expire with their sessions (documented as
  "rotation = new key + forced re-login", since the blobs are per-key and
  per-session).
- **Rate limits.** Per-session exchange budget (default 10 per 60 s) with a
  429 answer, the process-wide IdP circuit breaker, and the unchanged
  upload size cap (`intercom::MAX_UPLOAD`). The upload/list routes stay
  behind the session firewall, so anonymous pressure never reaches the IdP
  or the cloud.

## Testing

Offline-first, layered like the rest of the repo (static, unit, router,
then live):

1. **Offline unit tests (portal, no sockets)**:
   - store: seal/unseal round trip; a wrong or rotated key fails closed;
     a missing/weak key disables act-as-user (503 naming the variable);
     the Redis key is the cookie-value digest (two cookies never collide
     in tests; a signed cookie without a record is 401); TTL math equals
     the session expiry; the schema version gate refuses unknown records.
   - exchange client: the request form is exactly the contract (grant type,
     subject_token_type, requested_token_type, audience) and rides
     `client_secret_basic`; response parsing; error classes
     (`invalid_grant` -> 401, `invalid_client` -> 502, transport -> 502,
     budget -> 429); error strings carry no token material.
   - DAV client: the bearer header is set and NO Basic header is sent in
     act-as-user mode; the DAV base is derived from the session record's
     `oc_user` only (property test: no request input can change it); the
     traversal guard suite (`dav_url`, `validate_path`, `validate_name`,
     `encode_segment`) is reused unchanged against the new base.
2. **Router tests (in-process, `tower` oneshot, mock IdP + mock DAV behind
   the injectable `http` client, the existing `with_client` seam)**: happy
   paths for LIST / metadata / MKCOL / PUT / DELETE / download / share with
   the bearer token; expired subject token -> 401 plus record cleared;
   audience missing -> 401 with the right code; DAV 401 -> 401; DAV 404 ->
   404; mkdir 405 -> 409; logout deletes the record; and the shared-mode
   branch still passes the existing router tests unchanged (the switch is
   a branch, both sides green).
3. **Static-gate additions** (extend
   `tests/00-static/check_cloud_bridge.py`, the file that already pins the
   tenancy contract): (a) no `basic_auth` call and no `CLOUD_WEBDAV_PASS`
   read on the act-as-user path; (b) the authorize URL carries the project
   audience scope; (c) the exchange call uses `client_secret_basic`; (d)
   the store fields go through the seal helper; (e) the boot warning for
   shared mode; (f) `.env.example` documents the new names with safe
   defaults (`CLOUD_BRIDGE_AUTH_MODE=shared` initially, empty
   `CLOUD_OC_PROJECT_ID`, empty `PORTAL_TOKEN_STORE_KEY`).
4. **Mutation teeth** (the `tests/00-static/check_mutations.py` pattern, at
   least two, all four listed): drop the audience scope from the authorize
   URL; swap the DAV bearer header back to Basic auth; store the token
   unsealed; skip the session-record deletion on logout. Each must turn the
   gate red.
5. **Live verification plan** (reference host, non-prod first, recorded as
   the checklist that gates the default flip): sign in through the portal;
   list, upload, mkdir, delete and download through `/files` and
   `/api/cloud/*` as the user; confirm the files appear in the user's drive
   in the OpenCloud web UI under the same identity; mint a share link and
   open it anonymously; copy the cookie before logout and prove it fails
   after logout; flip `CLOUD_BRIDGE_AUTH_MODE` both ways and confirm the
   boot warnings; run the backfill on a seeded namespace and inspect the
   manifest; watch the Redis keys expire. A self-contained mock journey in
   the `tests/05-e2e/intercom_broker.py` style (mock OIDC issuer + mock
   WebDAV/OCS) covers the same flow in CI without a stack.

## Open questions

Each of these gates a step of the rollout; the design fails closed (401/503
with a code) rather than guessing:

1. **Does OpenCloud accept a project-audience JWT on WebDAV?** The broker
   forwards the same token class to OpenCloud API routes, but the
   `/remote.php/dav/files/...` surface under a *new* client is not verified
   in this repo. Which validation the ocis proxy applies (issuer, audience,
   introspection) decides whether one exchange suffices or a
   per-surface token shape is needed.
2. **Does the OCS shares API accept the same JWT** for share create and
   share list as the authenticated user, and is `path` the user-relative
   path under that identity?
3. **What exactly does the Zitadel client need?** Token-exchange grant,
   `client_secret_basic`, the project-audience scope on the login request,
   and whether a per-user project grant is required when the portal client
   lives in a different project than the OpenCloud app.
4. **Token lifetimes**: the measured Zitadel access-token TTL versus the
   12 h portal session, and the refresh-token lifetime for a confidential
   web client. This decides whether `offline_access` is configured at all.
5. **Refresh viability**: whether refresh + re-exchange inside the session
   window works with this client shape, or whether the design should ship
   with "no refresh, session dies with the access token" (the smaller
   store).
6. **Effect on the picker's public share links**: what happens to the
   pre-migration links owned by the service account when that account is
   disabled or deleted? This gates the account retirement, not the rollout.
7. **Drive bootstrap**: does the bearer path trigger OpenCloud's
   autopprovision for a user who never signed in to the web UI, or does the
   drive not exist until a first web login (in which case the 404-with-hint
   UX is the documented behavior)?
8. **Username stability**: the DAV path needs the OpenCloud user id derived
   from `preferred_username` (the claim mapping in `opencloud.yml`); verify
   that the claim is stable across renames and identical to the id OpenCloud
   uses in the DAV path.
9. **LimeSurvey sidecar**: it shares `CLOUD_WEBDAV_*`; whether it migrates
   to act-as-user later or keeps the service account is a separate task
   (explicitly out of scope here).

## Acceptance criteria

1. With `CLOUD_BRIDGE_AUTH_MODE=act-as-user`, every `/api/cloud/*` route and
   the `/files` picker authenticates to OpenCloud with a bearer token
   minted for the signed-in user; no `CLOUD_WEBDAV_PASS` is read anywhere on
   that path.
2. The shared Basic service account remains an explicit, loudly-warned
   fallback behind the switch, and rolling back is a one-line env change
   with the documented split-content posture.
3. The portal session gains a server-side store: logout revokes it (a
   copied cookie stops working), and no token material ever appears in a
   cookie, a log line, an error message or an audit event.
4. The store is sealed with AES-256-GCM under a dedicated key and
   TTL-bounded to the session; a leaked Redis dump alone yields no usable
   cloud credential and no read-anyone capability.
5. OCS shares are minted by the user; the public URL the picker returns is
   unchanged for consumers; pre-migration links stay owned by the service
   account until its retirement is gated by open question 6.
6. Existing `portal-users/<hash>` content is either moved into the user's
   drive by the documented one-off backfill (with a JSONL manifest) or the
   deployment records an explicit accept-and-abandon decision;
   `CLOUD_BRIDGE_SHARED_ROOT` is retired after the migration window.
7. Offline unit and router tests with a mock IdP and a mock DAV, the static
   gate extensions and at least two mutation teeth are green in CI, and the
   live verification checklist is recorded before the default flips.

## Non-goals

- Migrating the `limesurvey-cloud-sync` sidecar off the shared
  `CLOUD_WEBDAV_*` account (separate task; the vars stay for it).
- Any cross-user or admin "view user X's drive" capability in the portal:
  cross-subject access stays with the operator tools.
- Changing the intercom-broker, the export-service or their token shapes;
  this design only reuses the pattern they established.
- Any compose change, new image, new public endpoint or new service in this
  commit: the deliverable is this design plus the roadmap pointer.
- Rewriting historical polls/intercom share links; only future links are
  user-owned.
- Replacing the stateless cookie for the SHARED fallback mode, or adding
  step-up authentication/MFA to the portal session.
