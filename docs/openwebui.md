# OpenWebUI / MCP adapter

Status: **optional AI overlay** — `services/openwebui.yml` is not in the default
`COMPOSE_FILE`. It uses LiteLLM as the single OpenAI-compatible model gateway
and Zitadel OIDC for sign-in.

## Pinned images

The overlay is pinned to stable releases:

- `ghcr.io/open-webui/open-webui:v0.13.5`
- `ghcr.io/berriai/litellm:v1.108.21` (LTS line)

`:main` / `main-stable` are rolling tags and should not be used for a shared or
production deployment.

## Required environment

`.env.example` carries:

```dotenv
WEBUI_SECRET_KEY=CHANGEME_webui_secret
OPENWEBUI_ENABLE_SIGNUP=false
OPENWEBUI_ENABLE_TOOL_SERVERS=false
OPENWEBUI_FORWARD_USER_INFO_HEADERS=false
ENABLE_OAUTH_SIGNUP=false
OAUTH_MERGE_ACCOUNTS_BY_EMAIL=false
OPENWEBUI_OAUTH_CLIENT_ID=
OPENWEBUI_OAUTH_CLIENT_SECRET=CHANGEME_openwebui_oauth_client
OPENID_PROVIDER_URL=https://auth.<domain>
OPENWEBUI_MCP_OIDC_CLIENT_ID=
OPENWEBUI_MCP_OIDC_CLIENT_SECRET=CHANGEME_openwebui_mcp_oidc
```

`WEBUI_SECRET_KEY` is required because OpenWebUI stores OAuth-connected tool
tokens encrypted with it. Rotating it invalidates those stored tokens.
`ENABLE_TOOL_SERVERS=true` is required only when tool servers/MCP are used.
OpenWebUI treats these as persistent `ConfigVar`s after first launch; set them
before the first start, or set `ENABLE_PERSISTENT_CONFIG=false` and manage them
from the environment.

Secure defaults: signup, OAuth signup, and email account-merging are disabled.
Forwarding user-info headers is disabled. The operator should boot with
`OPENWEBUI_ENABLE_SIGNUP=true` once, create the known admin account, then set it
back to `false` and recreate the container. Do not leave signup or email
merging enabled on a shared/public deployment; otherwise the first visitor can
become admin or merge into an existing account by email. `OPENWEBUI_OAUTH_*`
and `OPENID_PROVIDER_URL` are required for Zitadel SSO and must be set, not left
as `CHANGEME` placeholders.

## Broker MCP adapter

The intercom broker implements a minimal MCP endpoint at `/mcp`:

- protocol `2025-03-26`;
- `Authorization: Bearer <Zitadel access token>`;
- tool `broker_request` with `app`, `method`, `path`, `body`;
- default methods `GET`, `HEAD`, `PROPFIND`; expand only deliberately.
- app keys `opencloud`, `sogo6`, `paperless`, `notes`, `matrix`, `calendar`;
- protected-resource discovery at
  `/.well-known/oauth-protected-resource`.

The broker still performs Zitadel token exchange. Therefore the MCP access
token must carry the target project-audience scope:

```text
urn:zitadel:iam:org:project:id:<project-id>:aud
```

## OpenWebUI connection recipe

1. Register a dedicated Zitadel client with the OpenWebUI MCP callback:
   ```sh
   scripts/zitadel-client.sh --app openwebui-mcp
   ```
   This client uses authorization-code and `client_secret_post`; its redirect is
   `https://ai.<domain>/oauth/clients/mcp:intercom-broker/callback` (connection
   ID `intercom-broker`).
2. In OpenWebUI: **Settings → Integrations → External Tool Servers**.
3. Add a connection:
   - type: **MCP (Streamable HTTP)**
   - URL: `http://intercom-broker:8080/mcp`
   - auth: **OAuth 2.1 (Static)**
   - OAuth Server URL: `https://auth.<domain>`
   - client credentials from `OPENWEBUI_MCP_OIDC_CLIENT_ID` and
     `OPENWEBUI_MCP_OIDC_CLIENT_SECRET`
   - connection ID: `intercom-broker`
   - custom OAuth scopes: `openid profile email` plus the project-audience scopes
     for the apps you want to expose.
4. Enable the tool per chat; OAuth 2.1 tools cannot be transparently
   pre-enabled/defaulted because they need the browser consent flow.

## Boundaries

- The broker is internal-only by default; do not expose `/mcp` unauthenticated.
- OpenWebUI MCP is a tool protocol, not the app-auth layer. The broker supplies
  the app-specific bearer tokens.
- There is no OpenAPI tool-server connection in `services/openwebui.yml`; the
  broker's MCP adapter is the implemented path.
- Matrix MCP calls also require a configured Synapse appservice and a user
  mapping.
