# Intercom API broker — openSME-tailored

Status: **contract + implemented optional overlay** — the runtime service is
implemented in `services/intercom-broker.yml` and `intercom-broker/app.py`.
The contract is enforced by `tests/00-static/check_intercom_broker.py`; the
runtime journey is `tests/05-e2e/intercom_broker.py`.

This is **not** the portal's notes/broadcast intercom
(`portal/src/intercom.rs`). It is a separate OIDC reverse-proxy / API broker,
modelled on the openEduSuite `intercom-service` but adapted to openSME's
Zitadel and compose topology.

## Why a broker, not MCP

openSME apps expose REST, WebDAV, CalDAV or app-specific APIs. They are not MCP
servers. A broker gives one authenticated BFF session and injects app-specific
bearer tokens into internal app requests. The broker now implements a minimal
MCP adapter (`/mcp`); OpenWebUI's tool-server connection must still be
registered by an admin, and `services/openwebui.yml` contains no OpenAPI
tool-server connection. MCP is only the tool protocol, not the app-auth layer.

## Architecture

1. User logs in to the broker via **Zitadel OIDC**.
2. The broker stores its own server-side session (Redis).
3. On login it requests project audience scopes:
   - `urn:zitadel:iam:org:project:id:<project-id>:aud`
4. For each app it performs a **Zitadel token exchange**:
   - endpoint `/oauth/v2/token`
   - grant `urn:ietf:params:oauth:grant-type:token-exchange`
   - requested token type `urn:ietf:params:oauth:token-type:jwt`
   - audience = the target **project ID**
5. The proxy strips the broker cookie and injects `Authorization: Bearer …`.
6. Routes are internal compose targets, not public app domains.

## Important Zitadel caveat

The login requests `openid`, `profile`, `email`, `offline_access`, and the
project-audience scopes for the configured apps, so userinfo carries the
identity/email needed for session and Matrix mapping.

Zitadel's token exchange reduces the token audience; it does **not** add a
client ID that was not already present. The subject token must therefore carry
the target project's audience scope from the login request. Apps must accept
the resulting project-audience JWT (or use an app-specific token acquisition
path if they validate only their client ID). This is the main difference from
openEduSuite's Keycloak client-audience exchange and must be verified before
the broker is deployed.

The broker OIDC client must be **confidential** and have the token-exchange
grant enabled. Do not reuse a public PKCE app client for token exchange.

The broker uses Zitadel's **`client_secret_basic`** method: the token endpoint
gets `Authorization: Basic <base64(formUrlEncode(client_id):formUrlEncode(secret))>`.
Zitadel's RFC 8693 token-exchange grant reads client credentials from the
Basic header, not from the form body; a body-only `client_id`/`client_secret`
shape is rejected with `invalid_client`. The registrar branch therefore keeps
`BASIC` and must not set `USE_POST_AUTH` for this app.

## Route contract

| Route | Internal target | Audience |
|---|---|---|
| `/broker/cloud/webdav/*` | `http://opencloud:9200` | `INTERCOM_BROKER_OC_PROJECT_ID` |
| `/broker/opencloud/*` | `http://opencloud:9200` | `INTERCOM_BROKER_OC_PROJECT_ID` |
| `/broker/sogo6/*` | `http://sogo6-server:5000` | `INTERCOM_BROKER_SOGO_PROJECT_ID` |
| `/broker/paperless/*` | `http://paperless-ngx:8000` | `INTERCOM_BROKER_PAPERLESS_PROJECT_ID` |
| `/broker/notes/*` | `http://notes-backend:8000` | `INTERCOM_BROKER_NOTES_PROJECT_ID` |
| `/broker/matrix/*` | `http://synapse:8008` | appservice token; mapping via `INTERCOM_BROKER_MATRIX_USER_MAP` / `INTERCOM_BROKER_MATRIX_USER` |
| `/broker/calendar/*` | `http://calendar:3000` | `INTERCOM_BROKER_CALRS_PROJECT_ID` |
| `/broker/pipeline/*` | `http://pipeline:8091` | `INTERCOM_BROKER_PIPELINE_PROJECT_ID` |
| `/broker/invoice/*` | `http://invoiceninja:80` | app-token: `X-API-TOKEN` = `INVOICENINJA_API_TOKEN` (broker-held) |
| `/broker/store/*` | `http://store:9898` | app-token: `Authorization: Bearer` = `STORE_API_TOKEN` (RaisFast `rf_*`) |
| `/broker/support/*` | `http://nosdesk:8080` | app-token: `Authorization: Bearer` = `NOSDESK_API_TOKEN` |
| `/broker/surveys/*` | `http://limesurvey:8080` | limesurvey-rpc: admin session via `SURVEYS_ADMIN_PASSWORD` (broker-held) |

The generic WebDAV route is backend-switchable via `CLOUD_BACKEND`
(`opencloud` / `nextcloud`), like the openEduSuite `/cloud/webdav/` route.

Matrix is a different path: Synapse's client-server API needs a Matrix user
token, so the broker uses an application-service login, not the Zitadel
project-audience JWT. `services/synapse-setup.sh` now emits
`/data/appservice.yaml` when `SYNAPSE_APPSERVICE_AS_TOKEN` is set (the same
value as `INTERCOM_BROKER_MATRIX_AS_SECRET`). The appservice has `url: null`
(no push endpoint), `sender_localpart: _broker`, and a non-exclusive `@.*`
local-user namespace for broker logins. If the AS token is empty,
`/broker/matrix/*` returns 502. Use
`INTERCOM_BROKER_MATRIX_USER_MAP` (JSON email/sub → localpart) or
`INTERCOM_BROKER_MATRIX_USER` (single service user). Only provisioned Matrix
users in the appservice namespace can be logged in.

## App-token class (static credentials)

JWT-class apps above authenticate per user via Zitadel token exchange. Business
apps whose REST API has no OIDC resource server get the **app-token class**
instead: the broker forwards a static credential from ITS OWN environment
(single `.env` source, never a browser-supplied token; errors name the
variable, values are never echoed).

- **Invoice Ninja** (`kind: app-token`): the same `INVOICENINJA_API_TOKEN`
  that bootstrap/datev-export use rides as `X-API-TOKEN` on every
  `/broker/invoice/*` call. No `Authorization` header is sent.
- **Store / RaisFast** (`kind: app-token`): an admin-created scoped API
  token (`rf_*`, `/api/v1/tokens` in the embedded admin) rides as
  `Authorization: Bearer` — upstream discriminates API tokens from JWTs
  by the `rf_` prefix (`crates/core/src/middleware/auth.rs
  resolve_bearer`).
- **Support / nosdesk** (`kind: app-token`): an admin-created API token
  (Admin → API Tokens: named, scoped, expiring, assigned to a service
  user) rides as `Authorization: Bearer`
  (`backend/src/middleware/api_token.rs`).
- **LimeSurvey** (`kind: limesurvey-rpc`): RemoteControl JSON-RPC needs an
  admin session key INSIDE the body. The broker acquires it once per session
  from `INTERCOM_BROKER_SURVEYS_ADMIN_USER`/`_PASSWORD` (defaulting to the
  portal's `SURVEYS_ADMIN_PASSWORD`), caches it, and injects it into each
  call's `params` (list form: `params[0]`; dict form: `sSessionKey`).
  `get_session_key` itself is NOT exposed — the admin credential stays
  server-side, same trust model as the portal's signed-in LS client, but
  centralized and metric-observable.

Empty credential = that bridge is disabled: calls return 502 naming the
variable; the broker still boots.

## Compose wiring (implemented optional overlay)

`services/intercom-broker.yml` now implements the runtime. It is optional:
include it via `COMPOSE_FILE` and `--profile broker`. It:

- runs on `opensme-net`;
- has **no public Traefik router by default**;
- uses a pinned image, not `:latest`;
- receives `ISSUER_BASE_URL`, broker OIDC client id/secret, session secret,
  Redis URL, exact allowed origins, body-size cap, and internal app target URLs;
- is reachable from `opensme-webui`/portal only on the internal network.

## Public edge and browser login

The overlay has **no Traefik router by default**. That is intentional: the
broker is internal infrastructure for portal/OpenWebUI-side calls. A browser
login needs an explicit edge router or a portal-side proxy whose public
`/callback` URI is registered in the Zitadel client. Without that, the
`/login` redirect points at `broker.<domain>/callback`, which is not served.
Register the chosen public callback with `scripts/zitadel-client.sh --app
intercom-broker` and add the router explicitly; do not expose the broker
unauthenticated. The broker marks session cookies `Secure` automatically when
`INTERCOM_BROKER_PUBLIC_URL` is HTTPS; `INTERCOM_BROKER_SESSION_COOKIE_SECURE`
is an explicit override. The local/test default is false.

Browser-facing hardening:

- `INTERCOM_BROKER_ALLOWED_ORIGINS` is an exact comma-separated allowlist, not a
  catch-all regex. CORS credentials are only returned for those origins.
- State-changing `/broker/*` requests (`POST`, `PUT`, `PATCH`, `DELETE`, `MKCOL`,
  `COPY`, `MOVE`) require an allowed `Origin` header. This is a CSRF-style
  origin guard, not a bearer-token substitute.
- On top of the origin guard, `/broker/*` mutations require a double-submit
  CSRF token: login (`/callback`) issues a per-session random token via the
  JS-readable `INTERCOM_BROKER_CSRF` cookie (`SameSite=Strict`), and every
  mutation must echo it in the `X-CSRF-Token` header (constant-time compare).
  Missing or wrong tokens are rejected with `403`. `/mcp` stays
  bearer-authenticated and is unaffected. Logout clears the CSRF cookie.
- `INTERCOM_BROKER_MAX_BODY_BYTES` caps request bodies (Flask `413`).
- Memory-session fallback has a TTL and `INTERCOM_BROKER_MEMORY_SESSION_MAX`
  cap, so a Redis outage cannot grow an unbounded session map.

## OpenWebUI / MCP adapter

OpenWebUI native MCP requires `WEBUI_SECRET_KEY`, `ENABLE_TOOL_SERVERS`, an
admin-registered Streamable-HTTP endpoint, and a capable model. The broker now
implements a minimal MCP adapter at `/mcp`:

- protocol `2025-03-26`;
- Zitadel bearer auth (`Authorization: Bearer <access token>`);
- tool `broker_request` with `app`, `method`, `path`, `body`;
- default allowed methods `GET`, `HEAD`, `PROPFIND` (`INTERCOM_BROKER_MCP_ALLOWED_METHODS`);
  per-app POST allowance (`post_allowance`): `invoice` + `surveys` speak
  POST-convention RPCs even for reads; `store` + `support` get POST as a
  deliberate write allowance (order capture, ticket creation) — both ride
  scoped app tokens, so the app side can narrow what the AI may do;
- app keys `opencloud`, `sogo6`, `paperless`, `notes`, `matrix`, `calendar`,
  `pipeline`, `invoice`, `surveys`, `store`, `support`;
- discovery at `/.well-known/oauth-protected-resource`.

### KI-Chat recipes (what the AI can now answer)

With the OpenWebUI tool-server connection configured, the signed-in user can
ask in natural language:

- "Wie viele offene Rechnungen gibt es?" — `invoice` GET
  `/api/v1/invoices?status=2` (broker attaches `X-API-TOKEN`);
- "Erstelle ein Angebot für Kunde X" — `invoice` POST `/api/v1/quotes`;
- "Welche Umfragen sind aktiv?" — `surveys` POST `/admin/remotecontrol`
  `list_surveys` (broker injects the session key);
- "Welche Bestellungen sind heute eingegangen?" — `store` GET
  `/api/v1/orders` (RaisFast bearer token);
- "Öffne ein Ticket beim Hersteller zu Rechnung 2041" — `support` POST
  `/api/tickets` (nosdesk bearer token, scoped to the service user);
- "Zeig mir die Dateiablage von Kunde Y" — `opencloud` GET via the WebDAV
  route (unchanged).

Ninja/LS/store/nosdesk admin power rides these tokens; the broker is
internal-only and the MCP path is bearer-authenticated per user, so every
call is attributable and rate-limited. Treat the app tokens as admin
secrets — they always were.

The MCP token must carry the target project-audience scopes, because the
broker still performs Zitadel token exchange. Configure OpenWebUI MCP OAuth
2.1 (Static) with the Zitadel OAuth server, the `openwebui-mcp` client (register
with `scripts/zitadel-client.sh --app openwebui-mcp`), connection ID
`intercom-broker`, and custom scopes including the app project audiences.
The broker is not an MCP server for arbitrary tools; `broker_request` is the
single adapter tool.

## Hardening baseline (2026-12-02, ported from the openEduSuite intercom campaigns)

- **Fail-fast config** (`INTERCOM_BROKER_STRICT=1`, set by the compose
  overlay): a half-configured deployment exits 2 at boot naming the missing
  variables — secret values are never echoed. Off by default so tests and
  gradual rollouts can boot permissively.
- **Security headers** on every response: `nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, HSTS when the session cookie is secure or
  the edge signalled TLS.
- **Fixed-window rate limit** (default 30 req/60s/IP, env-tunable) on the
  unauthenticated entry points `/login`, `/callback`, `/mcp`; 429 carries
  `Retry-After`. In-process per replica — same documented caveat as the
  logout jti cache (single internal instance today).
- **`/metrics`** (stdlib, no new dependencies): request counter by path-class/
  method/status-class plus a latency histogram; cardinality capped at two
  path segments. Internal-only service; scrape freely inside the network.
- **Graceful shutdown**: SIGTERM/SIGINT close the redis pool and exit 0; a
  second signal exits 1 immediately.

Contract: B9 in `tests/00-static/check_intercom_broker.py`; journey coverage
IB12–IB15 in `tests/05-e2e/intercom_broker.py`.

## Verification

Static contract:

```sh
python3 tests/00-static/check_intercom_broker.py
```

Runtime journey (`tests/05-e2e/intercom_broker.py`) verifies, self-contained
with a mock OIDC issuer and mock app:

- broker health and anonymous route handling (401);
- login redirect carries project audience scope(s);
- login → callback sets a session cookie;
- token exchange produces per-app project-audience JWTs;
- token endpoint authenticates with `client_secret_basic`;
- proxy routes for OpenCloud, generic WebDAV and SOGo6 work;
- upstream `Set-Cookie` is stripped (app cookies do not leak to the browser);
- Matrix appservice login and a proxied Matrix request work;
- MCP `initialize`, `tools/list`, `tools/call`, and bearer-token rejection work;
- CORS preflight and logout/session clearing work;
- exact-origin CORS rejection and Origin-required broker mutations work.
