#!/usr/bin/env bash
# ── openSME — register persistent OIDC clients in Zitadel ────────
# Idempotent, secret-driven bootstrap helper.
#
# Registers (or reuses) the OIDC application a service uses to log in
# through the central IdP, so the service's web login works instead of
# dead-ending at an unregistered client. Safe to run on every boot: if
# the app already exists it reports "already registered" and exits 0
# without touching anything.
#
# Apps (--app):
#   portal     home.<domain>/api/auth/callback → PORTAL_OIDC_CLIENT_ID/SECRET
#   opencloud  cloud.<domain>/oidc/callback(.html)      → OC_OIDC_CLIENT_ID/SECRET
#   notes      notes.<domain>/api/v1.0/callback/ (lasuite oidc_login)
#              → NOTES_OIDC_CLIENT_ID/SECRET
#   synapse    matrix.<domain>/_tuwunel/sso/callback/zitadel  (Tuwunel; alias tuwunel)
#              → SYNAPSE_OIDC_CLIENT_ID/SECRET
#   ticketing  help.<domain>/auth/oidc/callback (Nosdesk)
#              → NOSDESK_OIDC_CLIENT_ID/SECRET
#   sogo       webmail.<domain>/SOGo[/] + webmail.<domain>/api/user/v1/auth/
#              callback/{OPENSME_DOMAIN} AND {OPENSME_DOMAIN%%.*}.local
#              (sogo6 derives the callback from the user's login domain)
#              → SOGO_OIDC_CLIENT_ID/SECRET
#   operaton   bpm.<domain>/login/oauth2/code/operaton (Operaton webapps,
#              native spring-security OAuth2) → OPERATON_OIDC_CLIENT_ID/SECRET
#   calendar   calendar.<domain>/auth/oidc/callback (calrs booking; the
#              upstream OIDC routes are /auth/oidc/login + callback)
#              → CALRS_OIDC_CLIENT_ID/SECRET
#
# SECRET-DRIVEN: Zitadel's Management API takes no client_id / client_secret
# input — it mints both and returns them (verified against the v4.19 proto;
# AddOIDCApp only ever responds with clientId / clientSecret). This script
# therefore persists the Zitadel-issued pair into .env under the app's own
# keys (see the --app list above), so the service authenticates as the
# registered client. A well-known default is never written: if .env still
# carries a CHANGEME_ placeholder (or no secret at all), a fresh random
# secret is issued and a warning tells you to regenerate/re-source .env;
# Zitadel stays the single source of truth for the deployed secret.
#
# ACCESS TOKENS: every app is registered with JWT access tokens
# (OIDC_TOKEN_TYPE_JWT). Zitadel v4.19 defaults new apps to OPAQUE tokens,
# which the JWKS-validating backends reject (opencloud/ocis answers
# 'invalid number of segments'; notes reads OIDC_OP_JWKS_ENDPOINT; synapse
# and ticketing validate the JWKS too). Existing apps are re-enforced on
# every run via PUT .../apps/{id}/oidc_config, so a previously-OPAQUE app
# is flipped to JWT on the next run — the durable replacement for the
# manual/live-only flip of 2026-10-26. ZITADEL_APP_TOKEN_TYPE overrides.
#
# Redirect URIs registered for BOTH protocol faces of the demo stack (Traefik
# terminates TLS at :443 and redirects http :80 -> https):
#   https://<OPENCLOUD_DOMAIN>/oidc/callback   (+ http)   — real OpenCloud OIDC callback
#   https://<OPENCLOUD_DOMAIN>/oidc-callback.html (+ http) — tests/05-e2e run.py probe
# The protocol-relative "//host/oidc/callback" forms are intentionally NOT
# registered: nothing in this repo references them, and Zitadel rejects
# scheme-less URIs, which would fail the whole registration.
#
# Credentials: uses the machine PAT that `zitadel setup --steps /steps.yaml`
# writes to /machinekey/pat — located exactly like tests/05-e2e/run.py does
# (env override first, then docker compose cp from the running zitadel
# container).
#
# Requires: docker, curl, jq, openssl (same toolbox as scripts/demo.sh).
#
# Usage:
#   scripts/zitadel-client.sh --app opencloud   # register/verify (default)
#   scripts/zitadel-client.sh --app notes       # Impress/Notes client
#   scripts/zitadel-client.sh --app synapse     # Matrix/Synapse client
#   scripts/zitadel-client.sh --dry-run         # print the plan, change nothing
#   scripts/zitadel-client.sh --idp-url https://auth.example.test
#   scripts/zitadel-client.sh --help
# ═══════════════════════════════════════════════════════════════════════════
set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
info()  { echo -e "${BLUE}[INFO]${NC} $1"; }
ok()    { echo -e "${GREEN}[OK]${NC}   $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()   { echo -e "${RED}[ERR]${NC}  $1"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

DRY_RUN=false
MODE="register"
IDP_URL_OVERRIDE=""
APP_KIND="opencloud"
LOCAL_SUFFIX_RE='(\.local|\.localhost|\.test|\.invalid)$'

usage() {
  cat <<'EOF'
Usage: scripts/zitadel-client.sh [options]

Register (or reuse) a persistent OIDC client in the running Zitadel
instance. Idempotent — safe to run on every boot. Apps are registered
with JWT access tokens (needed by the JWKS-validating backends like
opencloud/ocis) and existing apps are re-enforced to JWT on every run.

Modes:
  (default)        register / verify the client (default)
  --list           enumerate every registered client
  --remove         delete the client selected by --app + scrub its .env keys

Options:
  --app NAME         which client to ensure/remove: opencloud (default),
                     portal, notes, synapse, ticketing, sogo, paperless, journeys,
                     operaton, invoiceninja, calendar, intercom-broker or openwebui-mcp —
                     selects the
                     redirect URIs and the .env keys the Zitadel-issued
                     credentials are persisted under
  --dry-run          print the plan and the resolved configuration, change nothing
  --idp-url URL      override the IdP base URL (default: $IDP_URL from .env,
                     else https://${ZITADEL_DOMAIN})
  --help             show this help

Environment:
  ZITADEL_PAT / E2E_ZITADEL_PAT   machine PAT (skips docker compose cp)
  ZITADEL_APP_TOKEN_TYPE          access-token type for the registered
                                 apps (default OIDC_TOKEN_TYPE_JWT — the
                                 JWKS-validating backends need JWTs)
  <APP>_OIDC_CLIENT_ID / SECRET   existing client credentials for the
                                 selected --app (looked up first)

Requires: docker, curl, jq, openssl. The machine PAT written by
`zitadel setup --steps /steps.yaml` to /machinekey/pat is located the same
way tests/05-e2e/run.py finds it. The IdP is reached through the edge
(Traefik); for *.local-style demo hosts the script resolves the IdP host to
loopback, mirroring tests/05-e2e and .github/workflows/ci.yml.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)  DRY_RUN=true; shift ;;
    --list)     MODE=list; shift ;;
    --remove)   MODE=remove; shift ;;
    --idp-url)  IDP_URL_OVERRIDE="${2:-}"; shift 2 ;;
    --app)
      [[ -n "${2:-}" ]] || { err "--app requires a value (opencloud|portal|notes|synapse|tuwunel|ticketing|sogo|paperless|operaton|invoiceninja|calendar|intercom-broker|openwebui-mcp)"; exit 1; }
      APP_KIND="$2"; shift 2 ;;
    --help|-h)  usage; exit 0 ;;
  *)          err "Unknown option: $1 (see --help)"; exit 1 ;;
  esac
done

if [[ "$DRY_RUN" == true ]]; then
  # a dry-run must work without docker or a running stack
  for tool in curl jq openssl; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      err "Required tool not found: ${tool}"
      exit 1
    fi
  done
else
  for tool in docker curl jq openssl; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      err "Required tool not found: ${tool}"
      exit 1
    fi
  done
fi

# ── env lookup: shell env > .env > fallback ─────────────────────────────────
env_get() {
  local key="$1" fallback="${2:-}"
  if [[ -n "${!key:-}" ]]; then
    printf '%s' "${!key}"
  elif [[ -f .env ]] && grep -q "^${key}=" .env; then
    grep -m1 "^${key}=" .env | cut -d= -f2- | tr -d '\r'
  else
    printf '%s' "$fallback"
  fi
}

# ── resolved configuration ──────────────────────────────────────────────────
IDP_URL="$(env_get IDP_URL "")"
if [[ -n "$IDP_URL_OVERRIDE" ]]; then
  IDP_URL="$IDP_URL_OVERRIDE"
fi
if [[ -z "$IDP_URL" ]]; then
  idp_domain="$(env_get ZITADEL_DOMAIN auth.opensme.local)"
  IDP_URL="https://${idp_domain}"
fi
IDP_HOST="$(printf '%s' "$IDP_URL" | sed -E 's#^[a-z]+://##; s#[:/].*$##')"

# ── per-app configuration ────────────────────────────────────────────────
# accessTokenAssertions for the app's JWT access token (Zitadel assertion
# expressions). Stalwart's oidc directory resolves XOAUTH2 logins through
# claimUsername=email — Zitadel puts email only in the ID token, so apps
# feeding a mail backend need the claim mapped into the access token:
#   ASSERTIONS_JSON='[{"claim":"email","expression":"user.email"}]'
ASSERTIONS_JSON='null' 
# Each app: Zitadel project + app name, the .env keys the issued pair is
# persisted under, the callback paths it expects, and its access-token
# type (all JWT — see ACCESS TOKENS above; ZITADEL_APP_TOKEN_TYPE
# overrides the default). Callbacks are
# registered for BOTH protocol faces (Traefik terminates TLS at :443 and
# redirects http :80 -> https).
case "$APP_KIND" in
  portal)
    APP_PROJECT="opensme"
    APP_NAME="opensme-portal"
    CLIENT_ID_KEY="PORTAL_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="PORTAL_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # The portal's Rust OIDC RP lives behind the Next.js proxy: authorize
    # redirects to /api/auth/callback and the SLO callback is /logged-out
    # (both under the portal's own domain, PORTAL_DOMAIN).
    app_domain="$(env_get PORTAL_DOMAIN "home.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get PORTAL_OIDC_CLIENT_ID opensme-portal)"
    base_paths=("/api/auth/callback")
    POST_LOGOUT_OVERRIDE=("https://${app_domain}/logged-out")
    ;;
  opencloud)
    APP_PROJECT="opencloud"
    APP_NAME="opencloud"
    # The OpenCloud SPA is a PUBLIC (PKCE) OIDC client — it must never be
    # created/enforced as confidential (BASIC): the browser's code+PKCE
    # token exchange is then answered with "invalid_client: empty client
    # secret". 2026-10-30: a re-registration as BASIC hard-broke the login.
    USE_PUBLIC_AUTH=1
    CLIENT_ID_KEY="OC_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="OC_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY="OC_OIDC_SECRET"   # legacy alias kept in sync
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    app_domain="$(env_get OPENCLOUD_DOMAIN "$(env_get OC_DOMAIN cloud.opensme.local)")"
    CLIENT_ID_LABEL="$(env_get OC_OIDC_CLIENT_ID opencloud)"
    base_paths=("/oidc/callback" "/oidc-callback.html")
    # SLO: the web SPA signs out via end_session with
    # post_logout_redirect_uri = the app ROOT. Zitadel validates that URI
    # against postLogoutRedirectUris — an unregistered root answers 400 and
    # the user lands on Zitadel's error page (2026-11-18 live). Register
    # the root next to the callback paths (same pattern as operaton).
    POST_LOGOUT_OVERRIDE=("https://${app_domain}/" \
                          "https://${app_domain}/oidc-callback.html" \
                          "https://${app_domain}/oidc/callback")
    ;;
  notes)
    APP_PROJECT="opensme"
    APP_NAME="opensme-notes"
    CLIENT_ID_KEY="NOTES_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="NOTES_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    app_domain="$(env_get NOTES_DOMAIN "notes.opensme.local")"
    CLIENT_ID_LABEL="$(env_get NOTES_OIDC_CLIENT_ID opensme-notes)"
    # lasuite.oidc_login callback: impress's OIDC lives under the API
    # prefix (/api/v1.0/...), NOT mozilla-django-oidc's /oidc/ — verified
    # on the lasuite/impress image (core/urls.py includes lasuite.oidc_login
    # under api/<version>/; reverse('oidc_authentication_init') =
    # /api/v1.0/authenticate/, callback = /api/v1.0/callback/). Registering
    # the wrong URI (e.g. /oidc/callback/) makes Zitadel answer
    # redirect_uri_mismatch on an otherwise working login.
    base_paths=("/api/v1.0/callback/")
    ;;
  synapse|tuwunel)
    APP_PROJECT="opensme"
    APP_NAME="opensme-tuwunel"
    CLIENT_ID_KEY="CHAT_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="CHAT_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    app_domain="$(env_get MATRIX_DOMAIN "matrix.home.opensme.local")"
    CLIENT_ID_LABEL="$(env_get CHAT_OIDC_CLIENT_ID tuwunel)"
    # Tuwunel's SSO callback embeds the provider's client_id — which is not
    # known before registration (chicken-and-egg against Zitadel's exact-
    # match redirect validation). The provider config pins callback_url to
    # this STATIC segment, breaking the cycle; the <client_id> segment is
    # only the default when callback_url is unset.
    base_paths=("/_tuwunel/sso/callback/zitadel")
    ;;
  ticketing)
    APP_PROJECT="opensme"
    APP_NAME="opensme-ticketing"
    CLIENT_ID_KEY="NOSDESK_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="NOSDESK_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # Nosdesk serves the helpdesk under help.<domain>; the OIDC block in
    # services/ticketing.yml wires its redirect to $FRONTEND_URL/auth/oidc/callback
    app_domain="$(env_get NOSDESK_DOMAIN "help.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get NOSDESK_OIDC_CLIENT_ID opensme-ticketing)"
    base_paths=("/auth/oidc/callback")
    ;;
  sogo)
    APP_PROJECT="opensme"
    APP_NAME="sogo-webmail"
    CLIENT_ID_KEY="SOGO_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="SOGO_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    # Opaque (encrypted-JWE) access tokens: Stalwart's community oidc
    # directory resolves claimUsername=email through the IdP's userinfo
    # endpoint, which is the ONLY place Zitadel puts the email claim —
    # accessTokenAssertions cannot be persisted via this API version. Plain
    # JWTs validate offline, carry no email claim, and every mail login
    # dies with reason=authenticate (CI mail-profile 2026-12-01).
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_OPAQUE}"
    ASSERTIONS_JSON='[{"claim":"email","expression":"user.email"}]'
    app_domain="$(env_get SOGO_DOMAIN "webmail.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get SOGO_OIDC_CLIENT_ID sogo-webmail)"
    # SOGo 5.12's OpenID flow sends the browser back to the SOGo app root
    # with the code as a query parameter (GET /SOGo/?code=...). SOGo builds
    # the redirect_uri from the request host, and Zitadel matches redirect
    # URIs as exact strings — so both the slash and no-slash form of the app
    # root are registered for both protocol faces.
    #
    # sogo6 (this stack) never uses those: its OIDC RP (ModuleOIDC,
    # InterfaceAuthSSO) builds the callback as
    #   {SOGO_P_PUBLIC_BASE_URL}/api/user/v1/auth/callback/{domain}
    # and get_login_mech hands that authorize URL to the frontend. The
    # {domain} in that callback is the TENANT domain taken from the USER's
    # login name — so testuser@<tenant> gets a .../callback/<tenant> redirect.
    #
    # LIVE REGRESSION (2026-11-10): on the home.<apex> deployment the login
    # tenant is the WEBMAIL HOST's parent (webmail.home.opensme.graphwiz.ai
    # -> home.opensme.graphwiz.ai), NOT OPENSME_DOMAIN (opensme.graphwiz.ai).
    # The script derived the callback from OPENSME_DOMAIN, so the deployed
    # sogo6 emitted .../callback/home.opensme.graphwiz.ai, which the client
    # allowlist had never seen, and Zitadel answered the authorize request
    # with
    #   HTTP 400 invalid_request "The requested redirect_uri is missing in
    #   the client configuration"
    # => every webmail SSO login dead-ended. Fix (durable): derive the
    # primary tenant callback domain from the webmail host itself (strip the
    # leading 'webmail.' label, overridable via SOGO_OIDC_DOMAIN) and
    # register the bare unsuffixed callback too (some sogo6 builds/locales
    # emit .../api/user/v1/auth/callback with NO tenant suffix). The .local
    # tenant variant is kept for *.local login-domain deployments.
    # enforce_redirect_uris() rewrites the allowlist to exactly this list on
    # every run so the allowlist and the running server stay in sync.
    oidc_domain="$(env_get SOGO_OIDC_DOMAIN "${app_domain#webmail.}")"
    local_cb_domain="$(env_get SOGO_OIDC_LOCAL_DOMAIN "${oidc_domain%%.*}.local")"
    # The {domain} in the sogo6 callback is the TENANT from the USER's login
    # name. On the live VPS the seeded IdP identities are
    # <user>@opensme.auth.home.opensme.graphwiz.ai (instance login domain =
    # <org>.<ZITADEL_DOMAIN>), so the emitted callback is
    # .../callback/opensme.auth.home.opensme.graphwiz.ai — NOT the webmail
    # host's parent. 2026-11-18 outage: that tenant was missing here, Zitadel
    # answered authorize with 400 invalid_request and every webmail SSO login
    # dead-ended. Register the IdP login-domain tenant (and its .local face)
    # alongside the webmail-derived one.
    idp_cb_domain="$(env_get ZITADEL_LOGIN_DOMAIN "opensme.$(env_get ZITADEL_DOMAIN "auth.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")")"
    idp_local_cb_domain="${idp_cb_domain%%.*}.local"
    base_paths=("/SOGo" "/SOGo/" "/api/user/v1/auth/callback" "/api/user/v1/auth/callback/${oidc_domain}" "/api/user/v1/auth/callback/${idp_cb_domain}")
    if [[ -n "${local_cb_domain}" && "${local_cb_domain}" != "${oidc_domain}" ]]; then
      base_paths+=("/api/user/v1/auth/callback/${local_cb_domain}")
    fi
    if [[ "$idp_local_cb_domain" != "$idp_cb_domain" && "$idp_local_cb_domain" != "$local_cb_domain" && "$idp_local_cb_domain" != "$oidc_domain" ]]; then
      base_paths+=("/api/user/v1/auth/callback/${idp_local_cb_domain}")
    fi
    ;;
  paperless)
    APP_PROJECT="opensme"
    APP_NAME="opensme-paperless"
    CLIENT_ID_KEY="PAPERLESS_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="PAPERLESS_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # Paperless-ngx logs in through django-allauth's GENERIC OIDC provider:
    # allauth >=65 mounts the generic OIDC flow under the 'oidc' URL prefix
    # with the per-app provider_id as slug, so the browser lands back at
    # /accounts/oidc/zitadel/login/callback/. The legacy pre-65 slug is kept
    # alongside so older allauth builds keep working.
    app_domain="$(env_get PAPERLESS_DOMAIN "paperless.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get PAPERLESS_OIDC_CLIENT_ID opensme-paperless)"
    base_paths=("/accounts/oidc/zitadel/login/callback/" "/accounts/openid_connect/login/callback/")
    ;;
  operaton)
    APP_PROJECT="opensme"
    APP_NAME="opensme-operaton"
    CLIENT_ID_KEY="OPERATON_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="OPERATON_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # Operaton's native spring-security OAuth2 auto-configuration: the
    # authorization-code callback is /login/oauth2/code/{registrationId}
    # with registrationId=operaton (SPRING_SECURITY_OAUTH2_CLIENT_
    # REGISTRATION_OPERATON_*). Zitadel matches the redirect URI exactly.
    app_domain="$(env_get CAMUNDA_DOMAIN "bpm.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get OPERATON_OIDC_CLIENT_ID opensme-operaton)"
    base_paths=("/login/oauth2/code/operaton")
    # SLO: spring-security lands back at {baseUrl} on logout; Zitadel
    # validates post_logout_redirect_uri, so the app root is registered
    # explicitly next to the callback path.
    POST_LOGOUT_OVERRIDE=("https://${app_domain}/" "https://${app_domain}/login/oauth2/code/operaton")
    ;;
  invoiceninja)
    APP_PROJECT="opensme"
    APP_NAME="opensme-invoiceninja"
    CLIENT_ID_KEY="INVOICENINJA_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="INVOICENINJA_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # Invoice Ninja v5.13 generic OIDC (config/services.php -> services.oidc,
    # Socialite 'oidc' driver). Callback is FIXED by the app: $APP_URL/auth/oidc.
    # Socialite (socialiteproviders/manager) authenticates at the token
    # endpoint with client_secret_post (credentials in body) + PKCE S256, so
    # this app must be POST (default BASIC would answer invalid_client).
    app_domain="$(env_get INVOICE_DOMAIN "invoices.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get INVOICENINJA_OIDC_CLIENT_ID opensme-invoiceninja)"
    base_paths=("/auth/oidc")
    USE_POST_AUTH=1
    ;;
  calendar)
    APP_PROJECT="opensme"
    APP_NAME="opensme-calendar"
    CLIENT_ID_KEY="CALRS_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="CALRS_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # calrs (public booking calendar) upstream OIDC routing, verified
    # against the pinned v1.6.0 source (src/auth.rs auth_router):
    # /auth/oidc/login starts the flow, /auth/oidc/callback receives
    # the code — the core compose (docker-compose.yml) sets
    # CALRS_OIDC_REDIRECT_URI to the same path. The issuer is CALRS_OIDC_ISSUER=https://auth.<domain>
    # (operator-set in .env); calrs stores the client via the dashboard
    # auth_config and its openidconnect-rs RP authenticates
    # confidential + PKCE, so the default BASIC auth method is right.
    app_domain="$(env_get CALENDAR_DOMAIN "calendar.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get CALRS_OIDC_CLIENT_ID opensme-calendar)"
    base_paths=("/auth/oidc/callback")
    ;;
  intercom-broker)
    APP_PROJECT="opensme"
    APP_NAME="opensme-intercom-broker"
    CLIENT_ID_KEY="INTERCOM_BROKER_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="INTERCOM_BROKER_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # The broker must be a CONFIDENTIAL web app: authorization-code + RFC 8693
    # token-exchange grants. It does NOT reuse the public PKCE portal client.
    # Keep the default BASIC (client_secret_basic) auth method: Zitadel's
    # token-exchange grant reads client credentials from the Basic header.
    # Do not set USE_POST_AUTH=1 or USE_PUBLIC_AUTH=1 for this app.
    GRANT_TYPES=("OIDC_GRANT_TYPE_AUTHORIZATION_CODE" "OIDC_GRANT_TYPE_TOKEN_EXCHANGE")
    app_domain="$(env_get INTERCOM_BROKER_DOMAIN "broker.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get INTERCOM_BROKER_OIDC_CLIENT_ID opensme-intercom-broker)"
    base_paths=("/callback")
    POST_LOGOUT_OVERRIDE=("https://${app_domain}/")
    ;;
  openwebui-mcp)
    APP_PROJECT="opensme"
    APP_NAME="opensme-openwebui-mcp"
    CLIENT_ID_KEY="OPENWEBUI_MCP_OIDC_CLIENT_ID"
    CLIENT_SECRET_KEY="OPENWEBUI_MCP_OIDC_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_JWT}"
    # OpenWebUI MCP OAuth 2.1 (Static) uses the redirect URI
    #   <WEBUI_URL>/oauth/clients/mcp:<connection-id>/callback
    # and sends client_secret_post for static auth. Register this app with
    # authorization-code only and POST auth; the broker's own client remains
    # BASIC for its RFC 8693 token exchange.
    GRANT_TYPES=("OIDC_GRANT_TYPE_AUTHORIZATION_CODE")
    app_domain="$(env_get AI_DOMAIN "ai.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    CLIENT_ID_LABEL="$(env_get OPENWEBUI_MCP_OIDC_CLIENT_ID opensme-openwebui-mcp)"
    base_paths=("/oauth/clients/mcp:intercom-broker/callback")
    POST_LOGOUT_OVERRIDE=("https://${app_domain}/")
    USE_POST_AUTH=1
    ;;
    journeys)
    APP_PROJECT="opensme"
    APP_NAME="journeys-tester"
    CLIENT_ID_KEY="JOURNEYS_CLIENT_ID"
    CLIENT_SECRET_KEY="JOURNEYS_CLIENT_SECRET"
    SECRET_ALIAS_KEY=""
    # Scripted E2E journeys (tests/06-live/fleet_journeys.py): the PASSWORD
    # grant mints an opaque access token for the eval user, which doubles as
    # the IMAP/SMTP XOAUTH2 credential (sogo precedent — see mail-profile
    # CI journey). REFRESH keeps long runs alive; no browser flow at all.
    TOKEN_TYPE="${ZITADEL_APP_TOKEN_TYPE:-OIDC_TOKEN_TYPE_OPAQUE}"
    # v4.20 LIVE FACT (2026-12-04): PASSWORD grants are silently FILTERED by
    # both v1 create and the oidc_config PUT — the stored config keeps only
    # AUTHORIZATION_CODE ('Application.OIDC.V1.NotCompliant' is flagged).
    # Keep the v1 literal so a future release that accepts it just works.
    GRANT_TYPES=("GRANT_TYPE_PASSWORD")
    APP_TYPE="OIDC_APP_TYPE_NATIVE"
    app_domain="$(env_get SOGO_DOMAIN "webmail.$(env_get OPENSME_DOMAIN opensme.graphwiz.ai)")"
    base_paths=("/api/auth/callback")
    POST_LOGOUT_OVERRIDE=("https://${app_domain}/")
    CLIENT_ID_LABEL="$(env_get JOURNEYS_CLIENT_ID journeys-tester)"
    ;;
  *)
    err "Unknown --app '$APP_KIND' (opencloud|notes|synapse|tuwunel|ticketing|sogo|paperless|operaton|invoiceninja|calendar|intercom-broker)"
    exit 1
    ;;
esac

REDIRECTS=()
POST_LOGOUT=()
for p in "${base_paths[@]}"; do
  REDIRECTS+=("https://${app_domain}${p}" "http://${app_domain}${p}")
done
# Some apps need distinct SLO URIs (portal's /logged-out). Absolute-URI
# overrides replace the derived list entirely.
if [[ -n "${POST_LOGOUT_OVERRIDE:-}" ]]; then
  POST_LOGOUT=("${POST_LOGOUT_OVERRIDE[@]}")
else
  POST_LOGOUT=("${REDIRECTS[@]}")
fi

# ── secret placeholder handling (never write a fixed default) ───────────────
SECRET_CANDIDATE="$(env_get "$CLIENT_SECRET_KEY" "$( [[ -n "$SECRET_ALIAS_KEY" ]] && env_get "$SECRET_ALIAS_KEY" || printf '' )")"
if [[ -z "$SECRET_CANDIDATE" || "$SECRET_CANDIDATE" == CHANGEME_* ]]; then
  warn "${CLIENT_SECRET_KEY} in .env is '${SECRET_CANDIDATE:-<empty>}' (missing or a CHANGEME_ placeholder)."
  warn "The registered secret is minted by Zitadel and written back into .env — no fixed default"
  warn "is ever shipped. Regenerate .env (./scripts/init-env.sh --force-env) or re-source it"
  warn "so the deployed secret stays in sync with the registered client."
fi

# ── machine PAT — mirror tests/05-e2e/run.py fetch_seeded() ────────────────
locate_pat() {
  local pat
  pat="${ZITADEL_PAT:-${E2E_ZITADEL_PAT:-}}"
  if [[ -n "$pat" ]]; then
    printf '%s' "$pat"
    return 0
  fi
  local -a sets args
  local files f fetched
  sets=()
  if [[ -n "${COMPOSE_FILE:-}" ]]; then
    sets+=("$COMPOSE_FILE")
  fi
  sets+=("docker-compose.yml idm/zitadel.yml opencloud/opencloud.yml profiles/demo.dev.yml")
  sets+=("docker-compose.yml idm/zitadel.yml")
  for files in "${sets[@]}"; do
    args=()
    for f in ${files}; do
      [[ -n "$f" ]] && args+=(-f "$f")
    done
    if [[ -f .env ]]; then
      args+=(--env-file .env)
    fi
    if fetched="$(docker compose "${args[@]}" cp zitadel:/machinekey/pat - 2>/dev/null \
        | tar -xOf - 2>/dev/null | tr -d '\r\n')"; then
      if [[ -n "$fetched" ]]; then
        printf '%s' "$fetched"
        return 0
      fi
    fi
  done
  return 1
}

PAT=""
if [[ "$DRY_RUN" == true ]]; then
  # best-effort only: a dry-run must not depend on the stack being up
  PAT="$(locate_pat 2>/dev/null || true)"
else
  if ! PAT="$(locate_pat)"; then
    err "No Zitadel machine PAT found (looked in ZITADEL_PAT / E2E_ZITADEL_PAT, then via"
    err "'docker compose cp zitadel:/machinekey/pat'). The PAT is written by"
    err "'zitadel setup --steps /steps.yaml' on a fresh IdP DB. Start the stack first."
    exit 1
  fi
fi

# ── Management API helper (grpc-gateway JSON, exactly the endpoints run.py uses) ──
# The helper runs inside a $(...) substitution (a subshell), so the HTTP status
# is persisted to a temp file instead of a shell global; api_http() reads it back.
API_TMP="$(mktemp "${TMPDIR:-/tmp}/zc-oidc-http.XXXXXX")"
trap 'rm -f "$API_TMP"' EXIT

api() {
  # api METHOD PATH [BODY]  -> prints response body on stdout; code in $API_TMP
  local method="$1" path="$2" body="${3:-}"
  local -a curl_args=(-sS --max-time 20 -k -L
    -H "Authorization: Bearer ${PAT}"
    -H 'Content-Type: application/json'
    -w '\n%{http_code}'
    -X "$method")
  if [[ -n "$body" ]]; then
    curl_args+=(-d "$body")
  fi
  if [[ "$IDP_HOST" =~ $LOCAL_SUFFIX_RE || "$IDP_HOST" == "localhost" || "$IDP_HOST" == "127.0.0.1" ]]; then
    curl_args+=(--resolve "${IDP_HOST}:443:127.0.0.1" --resolve "${IDP_HOST}:80:127.0.0.1")
  fi
  local out
  if ! out="$(curl "${curl_args[@]}" "${IDP_URL}${path}")"; then
    printf '%s' '' > "$API_TMP"
    return 1
  fi
  printf '%s' "$out" | tail -n1 > "$API_TMP"
  printf '%s' "$out" | sed '$d'
}

api_http() { tr -d '\r\n' < "$API_TMP"; }

# ── access-token type enforcement (durable JWT flip) ───────────────────────
# Zitadel v4.19: flipping an existing app's token type via the GENERIC
# PUT /management/v1/projects/{pid}/apps/{app_id} fails ('No changes'); the
# dedicated PUT .../apps/{app_id}/oidc_config takes a FLAT body and does
# the flip. It answers 200 or 204 (both fine); the only tolerated 4xx is
# Zitadel's 'No changes' reply — an idempotent no-op meaning the app
# already carries the requested type.
app_token_type() {
  # app_token_type PID APP_ID → prints the app's current accessTokenType
  local out t
  out="$(api GET "/management/v1/projects/${1}/apps/${2}" 2>/dev/null || true)"
  t="$(printf '%s' "$out" | jq -r '.app.oidcConfig.accessTokenType // .oidcConfig.accessTokenType // "unknown"' 2>/dev/null || true)"
  printf '%s' "${t:-unknown}"
}

# ── oidc_config enforcement (atomic JWT + allowlist + auth method) ──────────
# Zitadel v4.19: flipping an existing app's token type via the GENERIC
# PUT /management/v1/projects/{pid}/apps/{app_id} fails ('No changes'); the
# dedicated PUT .../apps/{app_id}/oidc_config takes a FLAT body and does
# the flip. It answers 200 or 204 (both fine); the only tolerated 4xx is
# Zitadel's 'No changes' reply — an idempotent no-op.
#
# CRITICAL (R15, live 2026-11-18): this PUT treats ABSENT fields as
# reset-to-default. Sequential single-field PUTs destroy each other — the
# redirect-URIs PUT reset accessTokenType back to 0/OPAQUE right after the
# token-type PUT had set JWT (event store: accessTokenType 1 at 16:47:35.141,
# 0 at .242), and openCloud answered every /graph call with 'failed to
# verify access token: invalid number of segments' -> 'Access denied'.
# The enforcement MUST be ONE atomic PUT carrying accessTokenType +
# redirectUris + postLogoutRedirectUris + authMethodType together.
app_token_type() {
  # app_token_type PID APP_ID → prints the app's current accessTokenType
  local out t
  out="$(api GET "/management/v1/projects/${1}/apps/${2}" 2>/dev/null || true)"
  t="$(printf '%s' "$out" | jq -r '.app.oidcConfig.accessTokenType // .oidcConfig.accessTokenType // "unknown"' 2>/dev/null || true)"
  printf '%s' "${t:-unknown}"
}

enforce_oidc_config() {
  # enforce_oidc_config PID APP_ID — ONE atomic PUT with every field the
  # running stack depends on (see the R15 comment above).
  local pid="$1" app_id="$2"
  local before body resp code auth_desc
  before="$(app_token_type "$pid" "$app_id")"
  body="$(jq -nc \
    --arg tokentype "$TOKEN_TYPE" \
    --argjson r "$(printf '%s\n' "${REDIRECTS[@]}" | jq -R . | jq -s -c .)" \
    --argjson l "$(printf '%s\n' "${POST_LOGOUT[@]}" | jq -R . | jq -s -c .)" \
    --argjson grants "$(printf '%s\n' "${GRANT_TYPES[@]}" | jq -R . | jq -s -c .)" \
    --argjson pub "$( [[ "${USE_PUBLIC_AUTH:-0}" == 1 ]] && echo true || echo false )" \
    --argjson post "$( [[ "${USE_POST_AUTH:-0}" == 1 ]] && echo true || echo false )" \
    --argjson asserts "$ASSERTIONS_JSON" \
    '{ accessTokenType: $tokentype,
       redirectUris: $r,
       postLogoutRedirectUris: $l,
       grantTypes: $grants,
       responseTypes: ["OIDC_RESPONSE_TYPE_CODE"],
       accessTokenAssertions: $asserts,
       authMethodType: (if $pub then "OIDC_AUTH_METHOD_TYPE_NONE"
                      elif $post then "OIDC_AUTH_METHOD_TYPE_POST"
                      else "OIDC_AUTH_METHOD_TYPE_BASIC" end) }')"
  auth_desc="BASIC"
  [[ "${USE_PUBLIC_AUTH:-0}" == 1 ]] && auth_desc="NONE (public/PKCE)"
  [[ "${USE_POST_AUTH:-0}" == 1 ]] && auth_desc="POST (client_secret_post)"
  resp="$(api PUT "/management/v1/projects/${pid}/apps/${app_id}/oidc_config" "$body" 2>/dev/null || true)"
  code="$(api_http)"
  case "$code" in
    2??)
      ok "oidc_config enforced atomically for '${APP_NAME}': tokens ${before} -> ${TOKEN_TYPE}, ${#REDIRECTS[@]} redirect URI(s), auth method ${auth_desc} (HTTP ${code})"
      ;;
    *)
      if [[ "$resp" == *"No changes"* ]]; then
        ok "oidc_config already enforced for '${APP_NAME}' (${TOKEN_TYPE} tokens, ${#REDIRECTS[@]} redirect URI(s), ${auth_desc}) — Zitadel: 'no changes'"
      else
        err "Could not enforce oidc_config (HTTP ${code}): $(printf '%s' "$resp" | head -c 200)"
        err "JWKS-validating backends reject OPAQUE tokens — flip it manually via"
        err "PUT ${IDP_URL}/management/v1/projects/${pid}/apps/${app_id}/oidc_config"
        return 1
      fi
      ;;
  esac
}

# ── persist a KEY=value into .env (upsert) ──────────────────────────────────
# NOTE: /opt/opensme-compose/.env is a symlink onto compose/.env — a rename
# (mv) would replace the symlink with a regular file. Write through instead.
set_env() {
  local key="$1" val="$2"
  local tmp="$PROJECT_DIR/.env.tmp.$$"
  if [[ ! -e .env ]]; then
    err ".env missing — cannot persist ${key}"
    return 1
  fi
  if grep -q "^${key}=" .env; then
    awk -v k="$key" -v v="$val" 'BEGIN{OFS="="} $0 ~ ("^" k "=") { print k, v; next } { print }' .env > "$tmp"
  else
    { cat .env; printf '\n%s=%s\n' "$key" "$val"; } > "$tmp"
  fi
  # write through the (possibly symlinked) .env: cat > follows the link,
  # so /opt/opensme-compose/.env stays a symlink onto compose/.env.
  cat "$tmp" > .env && rm -f "$tmp"
}

# ── --dry-run: print the plan, touch nothing ────────────────────────────────
if [[ "$DRY_RUN" == true ]]; then
  echo ""
  info "Dry run — no API calls, no file writes."
  info "IdP base:      ${IDP_URL}"
  info "App to ensure: '${APP_NAME}' (project '${APP_PROJECT}')"
  info "Client id:     '${CLIENT_ID_LABEL}' (looked up first; persisted to .env as ${CLIENT_ID_KEY})"
  info "Access tokens: ${TOKEN_TYPE} (JWT default — enforced on existing apps too)"
  info "Machine PAT:   $([[ -n "$PAT" ]] && echo "found" || echo "NOT FOUND")"
  info "Redirect URIs:"
  for u in "${REDIRECTS[@]}"; do
    info "  - ${u}"
  done
  info "Plan:"
  info "  1. POST ${IDP_URL}/management/v1/projects/_search  (readiness + auth probe)"
  info "  2. scan projects' apps for '$APP_NAME' / client id '$CLIENT_ID_LABEL'"
  info "     -> if found: enforce access token type ${TOKEN_TYPE} AND rewrite"
  info "        redirectUris to the list above via PUT .../apps/{id}/oidc_config,"
  info "        then report 'already registered', exit 0"
  info "  3. otherwise: create project '$APP_PROJECT' (if needed) and the OIDC app"
  au="client_secret_basic"
  [[ "${USE_PUBLIC_AUTH:-0}" == 1 ]] && au="public/PKCE (NONE)"
  [[ "${USE_POST_AUTH:-0}" == 1 ]] && au="client_secret_post (POST)"
  info "     (web, authorization-code, ${au}, ${TOKEN_TYPE} access"
  info "     tokens, devMode, both http+https URIs), then enforce ${TOKEN_TYPE}"
  info "     on the new app as well"
  info "  4. write ${CLIENT_ID_KEY} + ${CLIENT_SECRET_KEY} into .env"
  exit 0
fi

# ── 1) readiness + auth probe via the proven project-search endpoint ────────
# Docker's health state goes green slightly before the management API answers:
# right after `zitadel setup` the _search route can still return 404 for a
# short window, so transient failures (connect / 404 / 5xx) are retried and
# only credential errors (401/403) abort immediately.
projects_json=""
code=""
# IDP_PROBE_RETRIES lets callers trade patience for speed (deprovision probes
# with 1 — every removal would otherwise burn the full budget on hosts where
# the Traefik edge doesn't route the IdP vhost).
for _ in $(seq 1 "${IDP_PROBE_RETRIES:-24}"); do
  if projects_json="$(api POST /management/v1/projects/_search '{}' 2>/dev/null)"; then
    code="$(api_http)"
    [[ "$code" == "200" ]] && break
    [[ "$code" == "401" || "$code" == "403" ]] && break
  fi
  sleep 5
done
if [[ "$code" == "200" ]]; then
  :  # ready
elif [[ "$code" == "401" || "$code" == "403" ]]; then
  err "Zitadel rejected the machine PAT (HTTP ${code}). Check /machinekey/pat."
  exit 1
else
  warn "IdP management API not ready at ${IDP_URL} after retries" \
       "(last HTTP ${code:-no-response})."
  warn "Start the stack first (./scripts/demo.sh or make up), then rerun this script."
  exit 0
fi

# ── 2a) LIST / REMOVE modes ──────────────────────────────────────────────
if [[ "$MODE" == "list" ]]; then
  printf '%-46s %-22s %-14s %s\n' "CLIENT_ID" "APP_NAME" "PROJECT_ID" "APP_ID"
  while IFS= read -r pid; do
    [[ -n "$pid" ]] || continue
    apps_json="$(api POST "/management/v1/projects/${pid}/apps/_search" '{}' 2>/dev/null || true)"
    [[ -n "$apps_json" ]] || continue
    printf '%s\n' "$apps_json" | jq -r --arg p "$pid" \
      '.result[]? | [.oidcConfig.clientId // "-", .name, $p, .id] | @tsv'
  done <<< "$(printf '%s' "$projects_json" | jq -r '.result[]?.id' 2>/dev/null || true)"
  exit 0
fi

if [[ "$MODE" == "remove" ]]; then
  FOUND_PROJECT=""
  FOUND_APP=""
  FOUND_CLIENT_ID=""
  while IFS= read -r pid; do
    [[ -n "$pid" ]] || continue
    apps_json="$(api POST "/management/v1/projects/${pid}/apps/_search" '{}' 2>/dev/null || true)"
    [[ -n "$apps_json" ]] || continue
    hit="$(printf '%s' "$apps_json" | jq -r --arg cid "$CLIENT_ID_LABEL" --arg name "$APP_NAME" \
      '.result[]? | select((($cid != "") and ((.oidcConfig.clientId // "") == $cid)) or .name == $name) | .id' 2>/dev/null | head -1)"
    if [[ -n "$hit" ]]; then
      FOUND_PROJECT="$pid"
      FOUND_APP="$hit"
      FOUND_CLIENT_ID="$(printf '%s' "$apps_json" | jq -r --arg id "$hit" '.result[]? | select(.id == $id) | .oidcConfig.clientId // empty' 2>/dev/null | head -1)"
      break
    fi
  done <<< "$(printf '%s' "$projects_json" | jq -r '.result[]?.id' 2>/dev/null || true)"

  if [[ -z "$FOUND_APP" ]]; then
    ok "OIDC app '${APP_NAME}' is not registered — nothing to remove"
    exit 0
  fi
  info "Removing OIDC app '${APP_NAME}' (client id '${FOUND_CLIENT_ID:-?}', project '${FOUND_PROJECT}')…"
  if [[ "$DRY_RUN" == true ]]; then
    ok "dry-run — would have deleted the app above"
    exit 0
  fi
  api DELETE "/management/v1/projects/${FOUND_PROJECT}/apps/${FOUND_APP}" >/dev/null
  if [[ "$(api_http)" != 2?? ]]; then
    err "Removal failed (HTTP $(api_http))"
    exit 1
  fi
  ok "OIDC app '${APP_NAME}' removed"
  # scrub the persisted .env keys so a later provision re-registers cleanly
  if [[ -f .env ]]; then
    tmp_env="$(mktemp)"
    grep -vE "^(${CLIENT_ID_KEY}|${CLIENT_SECRET_KEY})=" .env > "$tmp_env" || true
    mv "$tmp_env" .env
    if [[ -n "$SECRET_ALIAS_KEY" ]]; then
      tmp_env2="$(mktemp)"
      grep -vE "^${SECRET_ALIAS_KEY}=" .env > "$tmp_env2" || true
      mv "$tmp_env2" .env
    fi
    ok "Removed ${CLIENT_ID_KEY}/${CLIENT_SECRET_KEY} from .env"
  fi
  exit 0
fi

# ── 2b) idempotent lookup by persisted client id, then by app name ────────
FOUND_PROJECT=""
FOUND_APP=""
FOUND_CLIENT_ID=""
while IFS= read -r pid; do
  [[ -n "$pid" ]] || continue
  apps_json="$(api POST "/management/v1/projects/${pid}/apps/_search" '{}' 2>/dev/null || true)"
  [[ -n "$apps_json" ]] || continue
  hit="$(printf '%s' "$apps_json" | jq -r --arg cid "$CLIENT_ID_LABEL" --arg name "$APP_NAME" \
    '.result[]?
     | select(
         (($cid != "") and ((.oidcConfig.clientId // "") == $cid))
         or (.name == $name)
       )
     | .id' 2>/dev/null | head -1)"
  if [[ -n "$hit" ]]; then
    FOUND_PROJECT="$pid"
    FOUND_APP="$hit"
    FOUND_CLIENT_ID="$(printf '%s' "$apps_json" | jq -r --arg id "$hit" '.result[]? | select(.id == $id) | .oidcConfig.clientId // empty' 2>/dev/null | head -1)"
    break
  fi
done <<< "$(printf '%s' "$projects_json" | jq -r '.result[]?.id' 2>/dev/null || true)"

if [[ -n "$FOUND_APP" ]]; then
  ok "OIDC app '${APP_NAME}' already registered (client id '${FOUND_CLIENT_ID:-?}', project '${FOUND_PROJECT}')"
  # Durable enforcement (atomic, R15): the app registered before the JWT
  # default — or any drift since — is brought back to JWT tokens + the exact
  # redirect allowlist + the right auth method in ONE PUT. Sequential
  # single-field PUTs reset each other (absent field = reset-to-default),
  # which left OPAQUE tokens live after the JWT flip on 2026-11-18.
  enforce_oidc_config "$FOUND_PROJECT" "$FOUND_APP" || exit 1
  info "Client credentials in .env are the working ones — idempotent beyond the token type."
  exit 0
fi

# ── 3) ensure the project, then register the app ─────────────────────────────
pid="$(printf '%s' "$projects_json" | jq -r --arg p "$APP_PROJECT" '.result[]? | select(.name == $p) | .id' 2>/dev/null | head -1)"
if [[ -z "$pid" ]]; then
  info "Creating project '${APP_PROJECT}' in Zitadel..."
  proj_resp="$(api POST /management/v1/projects "{\"name\":\"${APP_PROJECT}\"}")"
  case "$(api_http)" in
    200) pid="$(printf '%s' "$proj_resp" | jq -r '.id // empty' 2>/dev/null)" ;;
    *)
      err "Create project failed (HTTP $(api_http)): $(printf '%s' "$proj_resp" | head -c 200)"
      exit 1 ;;
  esac
  if [[ -z "$pid" ]]; then
    err "Create project returned no project id."
    exit 1
  fi
fi

app_body="$(jq -nc --arg name "$APP_NAME" \
  --arg tokentype "$TOKEN_TYPE" \
  --argjson pub "$( [[ "${USE_PUBLIC_AUTH:-0}" == 1 ]] && echo true || echo false )" \
  --argjson post "$( [[ "${USE_POST_AUTH:-0}" == 1 ]] && echo true || echo false )" \
  --argjson redirects "$(printf '%s\n' "${REDIRECTS[@]}" | jq -R . | jq -s -c .)" \
  --argjson logout "$(printf '%s\n' "${POST_LOGOUT[@]}" | jq -R . | jq -s -c .)" \
  --argjson grants "$(printf '%s\n' "${GRANT_TYPES[@]}" | jq -R . | jq -s -c .)" \
  --arg apptype "${APP_TYPE:-OIDC_APP_TYPE_WEB}" \
  '{ name: $name,
     redirectUris: $redirects,
     postLogoutRedirectUris: $logout,
     accessTokenType: $tokentype,
     responseTypes: ["OIDC_RESPONSE_TYPE_CODE"],
     grantTypes: $grants,
     appType: "$apptype",
     authMethodType: (if $pub then "OIDC_AUTH_METHOD_TYPE_NONE"
                    elif $post then "OIDC_AUTH_METHOD_TYPE_POST"
                    else "OIDC_AUTH_METHOD_TYPE_BASIC" end),
     devMode: true }')"

info "Registering OIDC app '${APP_NAME}' in project '${APP_PROJECT}'..."
app_resp="$(api POST "/management/v1/projects/${pid}/apps/oidc" "$app_body")"
case "$(api_http)" in
  200) ;;
  *)
    err "Add OIDC app failed (HTTP $(api_http)): $(printf '%s' "$app_resp" | head -c 300)"
    exit 1 ;;
esac

new_client_id="$(printf '%s' "$app_resp" | jq -r '.clientId // empty' 2>/dev/null)"
new_secret="$(printf '%s' "$app_resp" | jq -r '.clientSecret // empty' 2>/dev/null)"
if [[ -z "$new_client_id" ]]; then
  err "Zitadel did not return a clientId for the new app."
  exit 1
fi
if [[ "${USE_PUBLIC_AUTH:-0}" != 1 && -z "$new_secret" ]]; then
  err "Confidential app returned no clientSecret (authMethod BASIC should return one)."
  exit 1
fi

# ── 4) persist the Zitadel-issued credentials into .env ──────────────────
# Public (PKCE) clients carry NO secret — persist an empty value so the
# OC_OIDC_CLIENT_SECRET env key still exists for overlays that reference it.
set_env "$CLIENT_ID_KEY" "$new_client_id"
if [[ "${USE_PUBLIC_AUTH:-0}" == 1 ]]; then
  set_env "$CLIENT_SECRET_KEY" ""
  info "Public app (${APP_NAME}): no client secret persisted (PKCE flow)."
else
  set_env "$CLIENT_SECRET_KEY" "$new_secret"
  if [[ -n "$SECRET_ALIAS_KEY" ]] && grep -q "^${SECRET_ALIAS_KEY}=" .env; then
    # legacy alias kept in sync for older .env files / overlay consumers
    set_env "$SECRET_ALIAS_KEY" "$new_secret"
  fi
fi

# ── 5) enforce the access-token type on the freshly registered app ────────
# The app was just created with ${TOKEN_TYPE}; this belt-and-braces PUT
# covers any Zitadel-side default drift right after creation (and proves
# the oidc_config endpoint accepts the type). AddOIDCApp's response only
# carries clientId/clientSecret — the app id is re-resolved via search.
new_app_id="$(api POST "/management/v1/projects/${pid}/apps/_search" '{}' 2>/dev/null \
  | jq -r --arg cid "$new_client_id" '.result[]? | select((.oidcConfig.clientId // "") == $cid) | .id' 2>/dev/null | head -1 || true)"
if [[ -n "${new_app_id:-}" ]]; then
  enforce_oidc_config "$pid" "$new_app_id" || exit 1
else
  warn "Could not re-resolve the new app id — skipping token-type enforcement (app was created with ${TOKEN_TYPE})."
fi

echo ""
ok "Registered persistent OIDC client (${APP_KIND})."
info "  Project:          ${APP_PROJECT}  (id ${pid})"
info "  App:              ${APP_NAME}  (id ${FOUND_APP:-new})"
info "  Client id:        ${new_client_id}"
info "  Client secret:    <set> (written to .env, never printed)"
info "  Access tokens:    ${TOKEN_TYPE} (JWKS-validating backends need JWTs)"
info "  Redirect URIs:    $(IFS=', '; echo "${REDIRECTS[*]}")"
info "  Post-logout URIs: $(IFS=', '; echo "${POST_LOGOUT[*]}")"
info "Persisted into .env: ${CLIENT_ID_KEY} and ${CLIENT_SECRET_KEY}"
warn "Re-source .env (or restart the stack) so the service picks up the new credentials."
