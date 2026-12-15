#!/bin/bash
# ── Stalwart 1.x declarative provisioning ────────────────────────────
# Stalwart >= 1.0 keeps its ENTIRE configuration as objects in its data
# store (config.json is only the store pointer) — the v0.x config.toml is
# gone. This script speaks the JMAP management API directly (the same one
# the WebUI and stalwart-cli use), so the stack needs no extra binary.
#
# Idempotent via natural keys: the API assigns opaque ids and offers no
# get-by-name, so objid() walks the get-all response. Re-running converges.
#   docker exec -e STALWART_ADMIN_PASSWORD=*** opensme-stalwart \
#     sh /provision.sh
#
# Env consumed: MAIL_DOMAIN, ZITADEL_DOMAIN, STALWART_BIND (resolved by
# the entrypoint: [::] dual-stack, 0.0.0.0 without IPv6),
# STALWART_ADMIN_PASSWORD (also the recovery-admin pin),
# STALWART_PROVISION_URL (default http://127.0.0.1:8080/jmap/).
#
# Semantics inherited from the v0.15 template (mail/stalwart/ history):
#   - listeners 25/587/465/143/993/8080 only (default pop3s/sieve/https/imaps
#     are destroyed: Traefik owns 443, the deployment ships no POP3)
#   - reject-non-fqdn off (zitadel's go notifier EHLOes "localhost")
#   - IMAP plain-text auth allowed (SOGo SOPE dials the compose network
#     unencrypted; see the long comment in the old [imap.auth] block)
#   - directory: OIDC against Zitadel, discovered from the canonical https
#     issuer (v1.x); tokens carry no mail scopes -> 'interoperable'
#     policy; edge cert is fleet-ACME/self-signed per deployment -> invalid
#     certs accepted on this internal hop only
#   - log tracer into /var/lib/stalwart/logs (dir created by the entrypoint)
set -eu

URL="${STALWART_PROVISION_URL:-http://127.0.0.1:8080/jmap/}"
BIND="${STALWART_BIND:-[::]}"
DOMAIN="${MAIL_DOMAIN:?MAIL_DOMAIN required}"
IDP="${ZITADEL_DOMAIN:?ZITADEL_DOMAIN required}"
ADMIN_PW="${STALWART_ADMIN_PASSWORD:?STALWART_ADMIN_PASSWORD required}"
AUTH="$(printf 'admin:%s' "$ADMIN_PW" | base64 | tr -d '\n')"

jmap() { # $1 = methodCalls array json
  curl -sf -H "Content-Type: application/json" -H "Authorization: Basic $AUTH" \
       -d "{\"using\":[\"urn:ietf:params:jmap:core\",\"urn:stalwart:jmap\"],\"methodCalls\":$1}" \
       "$URL" || { echo "[provision] JMAP request failed: $1" >&2; return 1; }
}

# objid TYPE NEEDLE -> object id (empty when absent). Splits the get-all
# "list" array into balanced {...} objects and returns the id of the one
# containing NEEDLE (raw JSON fragment, e.g. '"name":"smtp"' — note that
# Directory/Tracer objects have no name field and are matched on other
# keys). Braced text inside string values (e.g. the DKIM selector
# template) is balanced and thus depth-neutral.
objid() {
  jmap "[[\"x:$1/get\",{\"ids\":null},\"g\"]]" \
  | awk -v want="$2" '
      { s = s $0 }
      END {
        p = index(s, "\"list\":["); if (!p) exit
        s = substr(s, p + 8)
        depth = 0; buf = ""; n = length(s); instr = 0; esc = 0
        for (i = 1; i <= n; i++) {
          c = substr(s, i, 1)
          if (esc) { esc = 0; if (depth>=1) buf = buf c; continue }
          if (c == "\\") { esc = 1; if (depth>=1) buf = buf c; continue }
          if (c == "\"") instr = !instr
          if (!instr) {
            if (c == "{") { depth++; if (depth == 1) buf = "" }
            if (c == "}") { depth--
              if (depth == 0) {
                if (index(buf, want) > 0 && match(buf, /"id":"[^"]*"/))
                  { print substr(buf, RSTART + 6, RLENGTH - 7); exit }
                buf = ""
              } }
          }
          if (depth >= 1) buf = buf c
        }
      }'
}

# upsert TYPE NEEDLE LABEL VALUE-JSON  (NEEDLE as in objid; LABEL for logs)
upsert() {
  local id; id=$(objid "$1" "$2")
  if [ -n "$id" ]; then
    jmap "[[\"x:$1/set\",{\"update\":{\"$id\":$4}},\"u\"]]" >/dev/null
    echo "[provision] updated x:$1/$3"
  else
    jmap "[[\"x:$1/set\",{\"create\":{\"#o\":$4}},\"c\"]]" >/dev/null
    echo "[provision] created x:$1/$3"
  fi
}

listener() { # name proto port [implicit]
  local impl=false
  [ "${4:-}" = "implicit" ] && impl=true
  upsert NetworkListener "\"name\":\"$1\"" "$1" "{\"@type\":\"NetworkListener\",\"name\":\"$1\",\"protocol\":\"$2\",\"bind\":{\"$BIND:$3\":true},\"implicitTls\":$impl}"
}

# x:Certificate has no name field and ids are server-assigned; the store
# starts empty, so the FIRST create lands on the deterministic short id
# 'a' (observed v1.2.1) and every later run goes through update. A second
# certificate (fleet rotation with a different id) must be destroyed
# first — keep the helper single-object.
cert_put() { # $1=certificate-publictext-json $2=privatekey-secrettext-json
  # Find by the SAN list (server-set; always carries the mail domain).
  cid=$(objid Certificate "\"${DOMAIN}\"")
  if [ -n "$cid" ]; then
    jmap "[[\"x:Certificate/set\",{\"update\":{\"$cid\":{\"certificate\":$1,\"privateKey\":$2}}},\"u\"]]" >/dev/null
    echo "[provision] updated x:Certificate/mail"
  else
    jmap "[[\"x:Certificate/set\",{\"create\":{\"#o\":{\"@type\":\"Certificate\",\"certificate\":$1,\"privateKey\":$2}}},\"c\"]]" >/dev/null
    echo "[provision] created x:Certificate/mail"
  fi
}

# 1. OIDC directory (Zitadel)
# v1.x discovers endpoints from issuerUrl (GET /.well-known/openid-configuration).
# The discovery document's `issuer` field is https://${IDP} (Zitadel's ExternalDomain),
# so issuerUrl MUST be https://${IDP} — not http://${IDP}:8081 (that was the v0.x
# direct-userinfo hop; in v1.x it causes an issuer mismatch and the directory
# fails to initialise). allowInvalidCerts accepts the per-boot self-signed edge cert.
upsert Directory "\"description\":\"Zitadel\"" oidc "{\"@type\":\"Oidc\",\"description\":\"Zitadel\",\"issuerUrl\":\"https://${IDP}\",\"claimUsername\":\"email\",\"opaqueTokenValidation\":\"userInfo\",\"unscopedTokens\":\"interoperable\",\"allowInvalidCerts\":true}"
OIDC_ID=$(objid Directory "\"description\":\"Zitadel\"")
[ -n "$OIDC_ID" ] || { echo "[provision] FATAL: directory 'oidc' missing after upsert" >&2; exit 1; }

# 1b. Activate the directory server-wide. The per-domain Directory.directoryId
# is an Enterprise feature; on community builds the ACTIVE auth directory is
# the x:Authentication singleton (id 'singleton'). Without this, XOAUTH2/
# OAUTHBEARER logins are routed to the internal directory and every SSO
# submission 401s (CI mail-profile E2E 2026-12-01).
# NB: the Authentication singleton exists after bootstrap WITH default
# role bindings (defaultUserRoleIds etc). A create-style SET replaces the
# whole object and silently unbinds those defaults — then every OIDC/JIT
# account has no roles and all token logins fail with reason=authenticate
# (fleet outage 2026-12-01). Always go through the singleton's fixed id
# 'singleton' with a partial update; only create (with defaults inline) if
# the store truly has none.
if jmap "[[\"x:Authentication/set\",{\"update\":{\"singleton\":{\"directoryId\":\"${OIDC_ID}\"}}},\"u\"]]" | grep -q '"updated"'; then
  echo "[provision] updated x:Authentication/authentication"
else
  jmap "[[\"x:Authentication/set\",{\"create\":{\"#o\":{\"directoryId\":\"${OIDC_ID}\",\"defaultUserRoleIds\":{\"b\":true},\"defaultGroupRoleIds\":{\"c\":true},\"defaultTenantRoleIds\":{\"b\":true,\"d\":true},\"defaultAdminRoleIds\":{\"b\":true,\"e\":true}}}},\"c\"]]" >/dev/null
  echo "[provision] created x:Authentication/authentication (with bootstrap role defaults)"
fi

# 2. Primary domain (the API has no fixed-id create; resolve by natural key)
upsert Domain "\"name\":\"${DOMAIN}\"" "$DOMAIN" "{\"@type\":\"Domain\",\"name\":\"${DOMAIN}\",\"certificateManagement\":{\"@type\":\"Manual\"},\"dkimManagement\":{\"@type\":\"Automatic\"},\"dnsManagement\":{\"@type\":\"Manual\"},\"subAddressing\":{\"@type\":\"Enabled\"},\"directoryId\":\"${OIDC_ID}\"}"
DOM_ID=$(objid Domain "\"name\":\"${DOMAIN}\"")
jmap "[[\"x:Domain/set\",{\"update\":{\"$DOM_ID\":{\"directoryId\":\"${OIDC_ID}\"}}},\"f\"]]" >/dev/null

# 2b. Additional routing domains (comma-separated). The demo suite receives
# mail at the portal domain and a legacy .local domain, not only MAIL_DOMAIN:
#   MAIL_EXTRA_DOMAINS="home.opensme.graphwiz.ai,opensme.local"
for xd in $(printf '%s' "${MAIL_EXTRA_DOMAINS:-}" | tr ',' ' '); do
  upsert Domain "\"name\":\"${xd}\"" "$xd" "{\"@type\":\"Domain\",\"name\":\"${xd}\",\"certificateManagement\":{\"@type\":\"Manual\"},\"dkimManagement\":{\"@type\":\"Automatic\"},\"dnsManagement\":{\"@type\":\"Manual\"},\"subAddressing\":{\"@type\":\"Enabled\"},\"directoryId\":\"${OIDC_ID}\"}"
done

# 3. Listeners (exact set) + destroy the default extras
listener smtp        smtp  25
listener submission  smtp  587
listener submissions smtp  465 implicit
listener imap        imap  143
listener imaptls     imap  993 implicit
listener http        http  8080
for extra in imaps pop3s https sieve; do
  extra_id=$(objid NetworkListener "\"name\":\"$extra\"")
  if [ -n "$extra_id" ]; then
    jmap "[[\"x:NetworkListener/set\",{\"destroy\":[\"$extra_id\"]},\"d\"]]" >/dev/null
    echo "[provision] destroyed default listener $extra"
  fi
done

# 4. Identity + behaviour singletons
jmap "[[\"x:SystemSettings/set\",{\"update\":{\"singleton\":{\"defaultHostname\":\"${DOMAIN}\",\"defaultDomainId\":\"${DOM_ID}\"}}},\"s\"]]" >/dev/null
echo "[provision] updated x:SystemSettings"
# Full replacement (match:{} + @type): sending only "else" lets the server
# merge its default policy (reject non-FQDN EHLO on port 25) back in at
# next start — verified live. The expression wire form carries "@type".
jmap "[[\"x:MtaStageEhlo/set\",{\"update\":{\"singleton\":{\"rejectNonFqdn\":{\"@type\":\"Expression\",\"match\":{},\"else\":\"false\"}}}},\"e\"]]" >/dev/null
echo "[provision] updated x:MtaStageEhlo (reject-non-fqdn off)"
jmap "[[\"x:Imap/set\",{\"update\":{\"singleton\":{\"allowPlainTextAuth\":true}}},\"i\"]]" >/dev/null
echo "[provision] updated x:Imap (plain-text auth on)"

# 5. File tracer (log sink; the entrypoint creates the directory)
upsert Tracer "\"path\":\"/var/lib/stalwart/logs\"" log "{\"@type\":\"Log\",\"level\":\"info\",\"path\":\"/var/lib/stalwart/logs\",\"prefix\":\"stalwart.log\",\"rotate\":\"daily\",\"ansi\":false,\"enable\":true}"

# 6. Synced fleet certificate (scripts/sync-mail-cert.py -> ./certs). Manual
# management: update the 'mail' Certificate object in place when the files
# change; until the first sync Stalwart keeps its self-signed fallback.
TLS_DIR=/etc/stalwart/tls
if [ -f "$TLS_DIR/fullchain.pem" ] && [ -f "$TLS_DIR/privkey.pem" ]; then
  CERT="$(awk '{printf "%s\\n", $0}' "$TLS_DIR/fullchain.pem" | sed 's/"/\\"/g')"
  KEY="$(awk '{printf "%s\\n", $0}' "$TLS_DIR/privkey.pem" | sed 's/"/\\"/g')"
  cert_put "{\"@type\":\"Text\",\"value\":\"${CERT}\"}" "{\"@type\":\"Text\",\"secret\":\"${KEY}\"}" \
    || echo "[provision] WARN certificate import failed — staying self-signed"
else
  # No synced fleet cert (demo/CI): mint a year-long self-signed one.
  # Without ANY certificate stalwart still accepts SMTP STARTTLS (it
  # self-signs on the fly) but REFUSES XOAUTH2 on IMAP with
  # PRIVACYREQUIRED, breaking the SOGo INBOX view — and community v1,
  # unlike the old fork, requires TLS for XOAUTH2 on plain-text ports.
  openssl req -x509 -newkey rsa:2048 -nodes \
    -keyout /tmp/stalwart-selfsigned.key -out /tmp/stalwart-selfsigned.crt \
    -days 365 -subj "/CN=${DOMAIN}" \
    -addext "subjectAltName=DNS:${DOMAIN},DNS:localhost,DNS:stalwart,IP:127.0.0.1" 2>/dev/null
  CERT="$(awk '{printf "%s\\n", $0}' /tmp/stalwart-selfsigned.crt | sed 's/"/\\"/g')"
  KEY="$(awk '{printf "%s\\n", $0}' /tmp/stalwart-selfsigned.key | sed 's/"/\\"/g')"
  cert_put "{\"@type\":\"Text\",\"value\":\"${CERT}\"}" "{\"@type\":\"Text\",\"secret\":\"${KEY}\"}" \
    && echo "[provision] self-signed fallback certificate installed"
fi

# 7. Auto-ban hardening (2026-12-15 openedusuite.org mail.home 502 outage).
# Stalwart auto-bans source IPs that trip its scan/auth/abuse thresholds, and
# bans are PERMANENT by default (no expiry). Under Docker every proxied
# connection arrives from the bridge GATEWAY address, so a single external
# port-scan ban of the gateway takes out ALL routing at once — traefik's
# health probes, SOGo's DAV calls, everything — and mail.home 502s while
# stalwart itself is perfectly healthy. Two defences:
#   a) allowlist the Docker bridge gateways (never auto-banned), and
#   b) give every ban category an expiry so a false positive self-heals.
# The gateway IPs are the bridge gateways of the compose networks; they are
# discovered at provision time (ip addr + docker network inspect), never
# hardcoded, so the script works on any host and trips no secret scanner.
# AllowedIp takes effect after the reload below.
GW_IPS=$(ip -4 -o addr show 2>/dev/null | awk '$4 ~ /docker|br-/ {split($4,a,"/"); print a[1]}' | sort -u)
# Fallback: ask docker for every bridge network's gateway (no literal IPs).
if [ -z "$GW_IPS" ] && command -v docker >/dev/null 2>&1; then
  GW_IPS=$(docker network ls -q 2>/dev/null | while read -r nid; do
    docker network inspect "$nid" --format '{{range .IPAM.Config}}{{.Gateway}} {{end}}' 2>/dev/null
  done | tr ' ' '\n' | grep -E '^172\.(1[6-9]|2[0-9]|3[01])\.|^10\.|^192\.168\.' | sort -u)
fi
ALLOWED_JSON=""
for gw in $GW_IPS; do
  ALLOWED_JSON="$ALLOWED_JSON\"$gw\":{\"address\":\"$gw\"},"
done
ALLOWED_JSON="${ALLOWED_JSON%,}"
if [ -n "$ALLOWED_JSON" ]; then
  jmap "[[\"x:AllowedIp/set\",{\"create\":{$ALLOWED_JSON}},\"a\"]]" >/dev/null \
    && echo "[provision] allowlisted docker bridge gateways: $(echo $GW_IPS | tr '\n' ' ')"
fi
# Ban periods: 1h for scan/loiter (noisy, self-healing), 24h for auth/abuse
# (slower signal, but still expires). Stalwart Duration is MILLISECONDS
# (the Rate.period default 86400000 = 1 day), not ISO-8601.
jmap "[[\"x:Security/set\",{\"update\":{\"singleton\":{\"scanBanPeriod\":3600000,\"loiterBanPeriod\":3600000,\"authBanPeriod\":86400000,\"abuseBanPeriod\":86400000}}},\"s\"]]" >/dev/null \
  && echo "[provision] ban periods set (scan/loiter 1h, auth/abuse 24h)"
# Reload the blocked-IP list so any cleared/allowed entries take effect now.
jmap "[[\"x:Security/set\",{\"update\":{\"singleton\":{}}},\"r\"]]" >/dev/null 2>&1

echo "[provision] done."
