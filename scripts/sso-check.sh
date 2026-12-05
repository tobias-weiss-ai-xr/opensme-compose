#!/usr/bin/env bash
#
# scripts/sso-check.sh — Per-service SSO health checks (single services)
# Mirrors openEduSuite sso-check patterns for monitoring SSO redirect flows.
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
info()  { echo -e "${BLUE}[SSO-CHECK]${NC} $1"; }
ok()    { echo -e "${GREEN}[OK]${NC}   $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()   { echo -e "${RED}[ERR]${NC}  $1"; }

# Load env
# Load .env without choking on values with spaces (e.g.
# OAUTH_SCOPES=openid email profile) that `source .env` would try to
# execute as commands — under `set -e` that aborts the whole check.
if [[ -f .env ]]; then
    while IFS= read -r line; do
        [[ "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*=[^\"[:space:]]*$ ]] && declare -x "$line"
    done < .env
fi

DOMAIN="${OPENSME_DOMAIN:-opensme.local}"
IDP_DOMAIN="${ZITADEL_DOMAIN:-auth.${DOMAIN}}"
PORTAL_DOMAIN="${PORTAL_DOMAIN:-home.${DOMAIN}}"
OPENCLOUD_DOMAIN="${OPENCLOUD_DOMAIN:-cloud.${DOMAIN}}"
MATRIX_DOMAIN="${MATRIX_DOMAIN:-matrix.${DOMAIN}}"
NOTES_DOMAIN="${NOTES_DOMAIN:-notes.${DOMAIN}}"
NOSDESK_DOMAIN="${NOSDESK_DOMAIN:-help.${DOMAIN}}"
SOGO_DOMAIN="${SOGO_DOMAIN:-webmail.${DOMAIN}}"
PAPERLESS_DOMAIN="${PAPERLESS_DOMAIN:-paperless.${DOMAIN}}"
# All suite endpoints are TLS-fronted by the edge; local demo hosts use
# self-signed certs (verified with curl -k below).
FAILED=0

check_sso_redirect() {
    local name="$1"
    local url="$2"
    local expected_idp="$3"
    local expected_client="${4:-}"

    info "Checking $name SSO redirect..."

    local final_url
    final_url=$(curl -skL -o /dev/null -w '%{url_effective}' \
        --max-redirs 10 \
        --max-time 30 \
        "$url" 2>&1 || echo "ERROR")

    if [[ "$final_url" == "ERROR" ]]; then
        err "  $name: request failed"
        FAILED=$((FAILED+1))
        return 1
    fi

    # Check if redirected to IdP
    if ! echo "$final_url" | grep -q "$expected_idp"; then
        err "  $name: SSO redirect broken — final URL: ${final_url:0:100}"
        FAILED=$((FAILED+1))
        return 1
    fi

    # client_id lives on the FIRST authorize hop — the follow chain ends in the
    # IdP login UI (requestId), so inspect the first Location header.
    if [[ -n "$expected_client" ]]; then
        local first_loc
        first_loc=$(curl -sk -o /dev/null -D- --max-redirs 0 --max-time 30 "$url" 2>/dev/null \
            | grep -im1 '^location:' | tr -d '\r' | cut -d' ' -f2-)
        if echo "$first_loc" | grep -q "client_id=${expected_client}"; then
            ok "  $name: SSO redirect verified (→ $expected_idp, client=$expected_client)"
            return 0
        else
            warn "  $name: reached IdP but client_id mismatch or missing (first hop: ${first_loc:0:80}...)"
            FAILED=$((FAILED+1))
            return 1
        fi
    else
        ok "  $name: SSO redirect verified (→ $expected_idp)"
        return 0
    fi
}

# SOGo6 OIDC mode probe: GET /api/user/v1/auth/mode?username=… returns the
# auth mode for a user. With the IdP realm active it answers kind:"sso" plus
# a Zitadel authorize location (client_id on that hop). A missing/broken SSO
# wiring instead answers kind:"credentials" (DB lookup) — fail then.
# Username the webmail SSO-mode probe should use: an explicitly set
# SSO_TEST_USER wins; otherwise the first enabled row of the sogo6 SQL user
# source — the identity the IdP actually issues email claims for (its domain
# suffix becomes the {tenant} in sogo6's OIDC callback
# /api/user/v1/auth/callback/{tenant}); fallback testuer@${DOMAIN}.
default_sogo_user() {
    if [[ -n "${SSO_TEST_USER:-}" ]]; then
        echo "$SSO_TEST_USER"; return
    fi
    # The tenant sogo6 derives the OIDC callback from is the USER's login
    # domain — on the live VPS the IdP issues <user>@<login-domain> with
    # login-domain = <org>.<ZITADEL_DOMAIN> (opensme.auth.home.opensme.graphwiz.ai),
    # so prefer a seeded user from exactly that domain (2026-11-18: users from
    # the webmail host's parent domain passed the check while the real IdP
    # identities got 400 invalid_request from the authorize endpoint).
    local idp_login_domain="${ZITADEL_LOGIN_DOMAIN:-opensme.${ZITADEL_DOMAIN:-auth.${DOMAIN}}}"
    if command -v docker >/dev/null 2>&1 \
       && sudo -n docker ps --format '{{.Names}}' 2>/dev/null | grep -qx opensme-sogo6-postgres; then
        local u
        # SQL-literal safety: idp_login_domain is operator-controlled (env).
        # Double the single quote so a value that ever contains one cannot
        # break or alter the probe query (psql -c has no parameter binding).
        local idp_login_domain_sql="${idp_login_domain//\'/\'\'}"
        u=$(sudo -n docker exec opensme-sogo6-postgres psql -U sogo -d sogo -At -c \
            "SELECT mail FROM users WHERE enabled AND domain='${idp_login_domain_sql}' ORDER BY uid LIMIT 1;" 2>/dev/null || true)
        if [[ -n "$u" ]]; then
            echo "$u"; return
        fi
        u=$(sudo -n docker exec opensme-sogo6-postgres psql -U sogo -d sogo -At -c \
            "SELECT mail FROM users WHERE enabled ORDER BY uid LIMIT 1;" 2>/dev/null || true)
        if [[ -n "$u" ]]; then
            echo "$u"; return
        fi
    fi
    echo "testuer@${idp_login_domain}"
}

check_sso_mode() {
    local name="$1" url="$2" expected_idp="$3" expected_client="${4:-}"
    info "Checking $name SSO mode…"
    local user
    user=$(default_sogo_user)
    local body
    # URL-encode the probe value: an email/user string is normally safe, but
    # a malformed ZITADEL_LOGIN_DOMAIN/SSO_TEST_USER must not inject extra
    # query parameters or break the request.
    local user_enc
    user_enc=$(python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$user" 2>/dev/null || echo "$user")
    body=$(curl -sk --max-time 30 "${url}?username=${user_enc}" 2>&1 || echo "ERROR")
    if [[ "$body" == "ERROR" ]]; then
        err "  $name: request failed"
        FAILED=$((FAILED+1)); return 1
    fi
    if ! echo "$body" | grep -q '"kind":"sso"'; then
        err "  $name: no SSO kind in auth-mode answer (${body:0:100})"
        FAILED=$((FAILED+1)); return 1
    fi
    local loc
    loc=$(echo "$body" | grep -o '"location":"[^"]*"' | head -1 | sed 's/"location":"//;s/"$//' | sed 's/\\u0026/\&/g')
    if ! echo "$loc" | grep -q "$expected_idp"; then
        err "  $name: SSO mode points away from IdP (location: ${loc:0:90})"
        FAILED=$((FAILED+1)); return 1
    fi
    if [[ -n "$expected_client" ]] && ! echo "$loc" | grep -q "client_id=${expected_client}"; then
        err "  $name: SSO mode client_id mismatch (expected ${expected_client} in ${loc:0:100})"
        FAILED=$((FAILED+1)); return 1
    fi
    # Follow the authorize hop: the IdP must ACCEPT the redirect_uri the app
    # emitted (302 → its login UI, or 200 if it serves the form inline).
    # HTTP 400 invalid_request means the callback {tenant} is not registered
    # in the Zitadel client — the mode probe above cannot see this (it answers
    # 200 kind:sso regardless of redirect_uri), which is exactly how the
    # 2026-11-18 sogo6 SSO outage (tenant opensme.auth.home.opensme.graphwiz.ai
    # missing from the client allowlist) slipped through.
    local hop_code hop_detail
    hop_code=$(curl -sk --max-time 30 -o /dev/null -w '%{http_code}' "$loc" 2>/dev/null || echo 000)
    if [[ "$hop_code" == "400" ]]; then
        hop_detail=$(curl -sk --max-time 30 "$loc" 2>/dev/null | head -c 200)
        err "  $name: IdP REJECTED the emitted redirect_uri (HTTP 400: ${hop_detail})"
        FAILED=$((FAILED+1)); return 1
    fi
    if [[ "$hop_code" != "302" && "$hop_code" != "200" ]]; then
        err "  $name: IdP authorize hop answered HTTP ${hop_code} (expected 302/200; redirect_uri=${loc})"
        FAILED=$((FAILED+1)); return 1
    fi
    ok "  $name: SSO mode verified (→ $expected_idp, client=$expected_client, authorize hop HTTP $hop_code)"
    return 0
}

# Own-login apps serve their own login page with an SSO entry instead of a
# blind IdP redirect on / — assert the SSO signal is actually present there
# (per-app markers, cf. docs/SSO.md verification notes).
check_sso_entry() {
    local name="$1"
    local url="$2"
    shift 2
    local expected_idp="$IDP_DOMAIN"
    local body

    info "Checking $name SSO entry..."
    body=$(curl -skL --max-time 30 "$url" 2>&1 || echo "ERROR")
    if [[ "$body" == "ERROR" ]]; then
        err "  $name: request failed"
        FAILED=$((FAILED+1))
        return 1
    fi
    local hit=0
    for marker in "$@"; do
        if printf '%s' "$body" | grep -qi "$marker"; then
            hit=1
            break
        fi
    done
    if [[ $hit -eq 1 ]]; then
        ok "  $name: SSO entry present"
        return 0
    else
        err "  $name: no SSO entry detected on $(basename "$url")"
        FAILED=$((FAILED+1))
        return 1
    fi
}

echo "=========================================="
echo "SSO Health Checks (Single Services)"
echo "=========================================="
echo "Domain: $DOMAIN"
echo "IdP: $IDP_DOMAIN"
echo "=========================================="
echo ""

# Check IdP itself
info "Checking IdP health..."
if curl -sk --max-time 10 "https://$IDP_DOMAIN/healthz" >/dev/null 2>&1; then
    ok "  IdP: healthy"
else
    err "  IdP: unreachable"
    FAILED=$((FAILED+1))
fi
echo ""

# Check each service's SSO entry. Apps that serve their own login page are
# asserted via the actual SSO signal (button/link/marker) present on that
# page — docs/SSO.md documents which marker each serves.

# OpenCloud (own login page, SSO button)
if [[ -n "${OPENCLOUD_DOMAIN:-}" ]]; then
    check_sso_entry "OpenCloud (Files)" "https://$OPENCLOUD_DOMAIN/" \
        "$IDP_DOMAIN" "oidc" "openSME" || true
fi

# Optional-profile apps: when the service is not deployed the edge answers
# 404 on every route (or refuses the connection) — report a clean skip
# instead of a false failure. A present-but-down backend shows up as 5xx
# and still fails the check (correct).
service_deployed() {
    local code
    code=$(curl -sk --max-time 12 -o /dev/null -w '%{http_code}' "$1" 2>/dev/null || true)
    [[ "$code" != "404" && "$code" != "000" ]]
}

# Notes/Impress — mozilla-django-oidc exposes the SSO trigger as a real
# 302 to the IdP authorize endpoint (proven live)
# 302 → auth…/oauth/v2/authorize?response_type=code&…client_id=…
if [[ -n "${NOTES_DOMAIN:-}" ]]; then
    if service_deployed "https://$NOTES_DOMAIN/"; then
        check_sso_redirect "Notes/Impress" "https://$NOTES_DOMAIN/api/v1.0/authenticate/" \
            "$IDP_DOMAIN" "$NOTES_OIDC_CLIENT_ID" || true
    else
        warn "  Notes/Impress: not deployed (optional profile) — Zitadel client provisioned, skipped"
    fi
fi

# Synapse/Matrix — needs the mandatory ?redirectUrl= query (else it 400s).
# After the authorize hop the chain lands on the IdP login UI (requestId),
# so only the IdP domain is asserted (no client_id there).
if [[ -n "${MATRIX_DOMAIN:-}" ]]; then
    if service_deployed "https://$MATRIX_DOMAIN/"; then
        check_sso_redirect "Synapse/Matrix" \
            "https://$MATRIX_DOMAIN/_matrix/client/v3/login/sso/redirect?redirectUrl=https://$MATRIX_DOMAIN/_matrix/client/" \
            "$IDP_DOMAIN" || true
    else
        warn "  Synapse/Matrix: not deployed (optional profile) — Zitadel client provisioned, skipped"
    fi
fi

# Ticketing (Nosdesk) — optional profile; the Zitadel client is provisioned
# ahead. When the app is not deployed the host answers 404 on every route —
# report as a skip, not a failure. When listening, its own login page must
# expose an SSO entry.
if [[ -n "${NOSDESK_DOMAIN:-}" ]]; then
    if ! service_deployed "https://$NOSDESK_DOMAIN/"; then
        warn "  Ticketing (Nosdesk): not deployed (optional profile) — Zitadel client provisioned, skipped"
    elif check_sso_entry "Ticketing (Nosdesk)" "https://$NOSDESK_DOMAIN/" \
        "$IDP_DOMAIN" "oidc" "SSO" "zitadel"; then
        :
    else
        true
    fi
fi

# Webmail — SOGo6 (real OIDC RP since 0.1.x): the UI triggers SSO by
# asking the backend which auth mode applies for a username:
#   GET /api/user/v1/auth/mode?username=<email>  →  {"kind":"sso","location":<authorize-URL>}
# The authorize-URL carries client_id on the first hop. Legacy SOGo5
# stacks instead IdP-gate the whole /SOGo/ entry (302 to authorize).
# Probe both; either proving SSO → IdP counts as health.
if [[ -n "${SOGO_DOMAIN:-}" ]]; then
    _sogo_ok=""
    if check_sso_mode "Webmail/SOGo6" "https://$SOGO_DOMAIN/api/user/v1/auth/mode" \
        "$IDP_DOMAIN" "$SOGO_OIDC_CLIENT_ID"; then
        _sogo_ok=1
    elif check_sso_redirect "Webmail/SOGo (legacy)" "https://$SOGO_DOMAIN/SOGo/" \
        "$IDP_DOMAIN" "$SOGO_OIDC_CLIENT_ID"; then
        _sogo_ok=1
    else
        warn "  Webmail: neither SOGo6 auth-mode nor legacy /SOGo/ redirect proved SSO"
        FAILED=$((FAILED+1))
    fi
fi

# Paperless (django-allauth generic OIDC; shows the openSME/zitadel button)
if [[ -n "${PAPERLESS_DOMAIN:-}" ]]; then
    check_sso_entry "Paperless" "https://$PAPERLESS_DOMAIN/accounts/login/" \
        "$IDP_DOMAIN" "zitadel" "openSME" || true
fi

# Portal (home) — the sign-in endpoint /api/auth/login 303s to the IdP
# authorize (client_id on the first hop, HMAC state cookie) and the chain
# ends on the IdP login UI. A landing-page HTML marker is not served.
if [[ -n "${PORTAL_DOMAIN:-}" ]]; then
    check_sso_redirect "Portal (home)" "https://$PORTAL_DOMAIN/api/auth/login" \
        "$IDP_DOMAIN" "$PORTAL_OIDC_CLIENT_ID" || true
fi

echo ""
echo "=========================================="
if [[ $FAILED -eq 0 ]]; then
    ok "All SSO checks passed"
    exit 0
else
    err "$FAILED SSO check(s) failed"
    exit 1
fi
