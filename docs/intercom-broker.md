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
bearer tokens into internal app requests. OpenWebUI can consume that broker through a configured OpenAPI tool server
or an MCP adapter; neither adapter is implemented in `services/openwebui.yml`
yet, and MCP is only the tool protocol, not the app-auth layer.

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

The generic WebDAV route is backend-switchable via `CLOUD_BACKEND`
(`opencloud` / `nextcloud`), like the openEduSuite `/cloud/webdav/` route.

Matrix is a different path: Synapse's client-server API needs a Matrix user
token, so the broker uses an application-service login, not the Zitadel
project-audience JWT. `services/synapse.yml` currently has no appservice
configuration, and `INTERCOM_BROKER_MATRIX_AS_SECRET` defaults to empty, so
`/broker/matrix/*` returns 502 until an appservice and a user mapping are
configured. Use `INTERCOM_BROKER_MATRIX_USER_MAP` (JSON email/sub → localpart)
or `INTERCOM_BROKER_MATRIX_USER` (single service user).

## Compose wiring (implemented optional overlay)

`services/intercom-broker.yml` now implements the runtime. It is optional:
include it via `COMPOSE_FILE` and `--profile broker`. It:

- runs on `opensme-net`;
- has **no public Traefik router by default**;
- uses a pinned image, not `:latest`;
- receives `ISSUER_BASE_URL`, broker OIDC client id/secret, session secret,
  Redis URL, origin regex, and internal app target URLs;
- is reachable from `opensme-webui`/portal only on the internal network.

## Public edge and browser login

The overlay has **no Traefik router by default**. That is intentional: the
broker is internal infrastructure for portal/OpenWebUI-side calls. A browser
login needs an explicit edge router or a portal-side proxy whose public
`/callback` URI is registered in the Zitadel client. Without that, the
`/login` redirect points at `broker.<domain>/callback`, which is not served.
Register the chosen public callback with `scripts/zitadel-client.sh --app
intercom-broker` and add the router explicitly; do not expose the broker
unauthenticated. If the edge is HTTPS, set
`INTERCOM_BROKER_SESSION_COOKIE_SECURE=true`; the local/test default is false.

## OpenWebUI / MCP adapter

OpenWebUI native MCP requires `WEBUI_SECRET_KEY`, `ENABLE_TOOL_SERVERS`, an
admin-registered Streamable-HTTP endpoint, and a capable model. The broker
itself is not MCP. A practical sequence is:

1. broker routes (app API/auth layer);
2. OpenAPI tool-server spec for OpenWebUI (stable app APIs);
3. optional MCP wrapper for multi-step agent workflows;
4. per-user auth/scope and no public admin surface.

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
- CORS preflight and logout/session clearing work.
