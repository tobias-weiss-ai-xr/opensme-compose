#!/bin/bash
# Mint a fleet mail-journey access token through the IdP's CODE flow.
#
# Zitadel community v4.20 silently filters PASSWORD/REFRESH grants on OIDC
# apps (the grant enums are gone; numeric probes prove it), so the scripted
# mail epic authenticates with a short-lived access token instead. This
# helper emits the PKCE authorize URL for a browser tap (the fleet console
# session makes it a silent redirect) and exchanges the pasted code.
#
#   eval "$(scripts/journeys-login.sh url)"      # opens in $BROWSER or copy
#   <visit URL, copy ?code=... from the callback>
#   eval "$(scripts/journeys-login.sh token <CODE>)"
#
# Prints: EVAL_ACCESS_TOKEN=... (export it for tests/06-live/fleet_journeys.py)
# Client: journeys-tester app (JOURNEYS_CLIENT_ID/_SECRET in .env); use the
# sogo-webmail client until its callback list includes the journeys redirect.
set -euo pipefail
API="${ZITADEL_API:-https://auth.$(grep -oP '(?<=OPENSME_DOMAIN=).*' .env 2>/dev/null || echo home.opensme.graphwiz.ai)}"
CID="${JOURNEYS_SOPO_ID:-$(grep -oP '(?<=SOGO_OIDC_CLIENT_ID=).*' .env 2>/dev/null || true)}"
CSEC="${JOURNEYS_SOGO_SECRET:-$(grep -oP '(?<=SOGO_OIDC_CLIENT_SECRET=).*' .env 2>/dev/null || true)}"
REDIR="${JOURNEYS_REDIRECT:-https://webmail.home.opensme.graphwiz.ai/api/user/v1/auth/callback}"
STATE_FILE="${TMPDIR:-/tmp}/journeys-pkce"
case "${1:-url}" in
  url)
    ver=$(openssl rand -base64 32 | tr -d '=\n' | tr '/+' '_-')
    chal=$(printf '%s' "$ver" | openssl dgst -sha256 -binary | openssl base64 -A | tr -d '=\n' | tr '/+' '_-')
    printf '%s\n' "$ver" > "$STATE_FILE"
    echo "JOURNEYS_URL=$API/oauth/v2/authorize?response_type=code&client_id=$CID&redirect_uri=$(printf '%s' "$REDIR" | jq -sRr @uri --args 2>/dev/null || python3 -c 'import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1],safe=""))' "$REDIR")&scope=openid%20profile%20email&state=journeys&code_challenge=$chal&code_challenge_method=S256"
    ;;
  token)
    [ -n "${2:-}" ] || { echo "usage: $0 token <code>" >&2; exit 2; }
    ver=$(cat "$STATE_FILE")
    tok=$(curl -sf -u "$CID:$CSEC" -d "grant_type=authorization_code&code=$2&redirect_uri=$REDIR&code_verifier=$ver" "$API/oauth/v2/token")
    AT=$(printf '%s' "$tok" | python3 -c 'import json,sys;print(json.load(sys.stdin)["access_token"])')
    echo "export EVAL_ACCESS_TOKEN=$AT"
    ;;
  *) echo "usage: $0 url | $0 token <code>" >&2; exit 2 ;;
esac
