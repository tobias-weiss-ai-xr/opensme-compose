#!/usr/bin/env bash
#
# scripts/suite-monitor.sh — cron-driven live monitor for the openSME suite.
#
# Born from the 2026-11-18 openCloud incident: the registrar's split
# oidc_config PUTs silently flipped the OAuth access-token type back to
# OPAQUE, every login died with 'failed to verify access token: token
# contains an invalid number of segments', and nothing noticed for days.
# The host watchdog only relaunches host-side portal ports; the external
# uptime prober only checks status codes — neither sees token types,
# auth-error signatures, or request durations.
#
# Checks (each alerts on failure, with a cooldown to avoid mail storms):
#   C1 container health   — core opensme-* containers must be Up (healthy)
#   C2 edge latency       — page loads / IdP discovery under MAX_EDGE_SEC
#   C3 OIDC token type    — accessTokenType must be JWT(1) in the Zitadel
#                           event store for every client in MONITOR_JWT_APPS
#   C4 auth-error scan    — opencloud logs: opaque-token signatures in window
#   C5 slow-request scan  — traefik edge-log request durations > MAX_API_SEC
#                           (opencloud's own access-log duration field is a
#                            connection-age artifact, NOT latency: it reports
#                            the age of the traefik keep-alive upstream
#                            connection. Proven 2026-11-18: client 0.03-0.35s
#                            vs opencloud-logged 7.4-53.6s, zero traefik
#                            entries >=10s in the same windows. Never alert
#                            on the opencloud access-log latency field.)
#   C6 broker probe      — intercom-broker health + IdP redirect (see below)
#   C7 homeserver probe  — chat homeserver client API + login flows (below)
#   C8 Loki coverage     — every source inventoried in
#                           docs/observability/log-sources.tsv with in_loki=1
#                           must have a stream in the central Loki within
#                           C8_WINDOW_MIN (selector {service="<loki_service>"});
#                           idle_ok rows are skipped individually, the check
#                           itself is never weakened (see below)
#
# Cron wiring (root):
#   */5 * * * * /opt/opensme-compose/compose/scripts/suite-monitor.sh >> /var/log/opensme-suite-monitor.log 2>&1
#
# Requires: exim configured as 'internet' site (dc_eximconfig_configtype) —
# the 2026-11-18 default 'local' config silently swallowed all alert mail
# ('Mailing to remote domains not supported' into /var/mail/mail).
#
# Env overrides:
#   ALERT_TO         recipient (default tobias@tobias-weiss.org)
#   WINDOW_MIN       log-scan window in minutes (default 10)
#   MAX_EDGE_SEC     edge page-load budget seconds (default 5)
#   MAX_API_SEC       traefik edge request budget seconds (default 10)
#   COOLDOWN_SEC     re-alert interval for the same failure (default 3600)
#   MONITOR_JWT_APPS space-separated Zitadel CLIENT ids that must mint JWT
#                    tokens (default: OC_OIDC_CLIENT_ID from .env)
#   STATE_DIR        cooldown state dir (default /var/lib/opensme-monitor)
#   MONITOR_LOG      log file (default /var/log/opensme-suite-monitor.log)
#   SUPPRESS_MAIL    set to 1 for dry-runs (log only, no mail)
#   DIGEST_MODE      set to 1 to spool alerts for scripts/notify-digest.sh
#                    (P3-5) instead of mailing each state change: the
#                    monitor writes ALERT/RECOVERED stanzas to the spool
#                    and ONE daily digest mail (suite-monitor events +
#                    fail2ban bans, grouped by source) goes out instead of
#                    a mail per failing check per run. Default 0 = the
#                    legacy per-alert mail below (see docs/monitoring.md,
#                    'The daily digest').
#   DIGEST_SPOOL_DIR digest spool dir (default $STATE_DIR/digest-spool;
#                    consumed — and truncated — by notify-digest.sh)
#   LOKI_URL         central Loki base URL for C8 (default: the front door
#                    http://contextual-intelligence.graphwiz.ai:3101 — the
#                    fleet host must point this at the VPN-internal twin,
#                    see docs/observability/README.md)
#   C8_WINDOW_MIN    C8 stream-freshness window in minutes (default 15)
#   LOG_SOURCES_TSV  C8 source inventory (default docs/observability/log-sources.tsv
#                    of this checkout)
#
set -uo pipefail

COMPOSE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$COMPOSE_DIR" || exit 1

ALERT_TO="${ALERT_TO:-tobias@tobias-weiss.org}"
WINDOW_MIN="${WINDOW_MIN:-10}"
MAX_EDGE_SEC="${MAX_EDGE_SEC:-5}"
MAX_API_SEC="${MAX_API_SEC:-10}"
COOLDOWN_SEC="${COOLDOWN_SEC:-3600}"
STATE_DIR="${STATE_DIR:-/var/lib/opensme-monitor}"
MONITOR_LOG="${MONITOR_LOG:-/var/log/opensme-suite-monitor.log}"
MAIL_FROM="suite-monitor@openedusuite.org"

# load .env without choking on values with spaces (OAUTH_SCOPES quirk)
if [[ -f .env ]]; then
    while IFS= read -r line; do
        [[ "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*=[^\"[:space:]]*$ ]] && declare -x "$line"
    done < .env
fi

DOMAIN="${OPENSME_DOMAIN:-opensme.local}"
PORTAL_DOMAIN="${PORTAL_DOMAIN:-home.${DOMAIN}}"
OPENCLOUD_DOMAIN="${OPENCLOUD_DOMAIN:-cloud.${DOMAIN}}"
SOGO_DOMAIN="${SOGO_DOMAIN:-webmail.${DOMAIN}}"
# broker edge (C2 latency + C6 functional probe) and the node_exporter
# textfile dir our own results land in (suite_monitor_* series → central Prometheus)
C6_URL="${C6_URL:-https://${INTERCOM_BROKER_DOMAIN:-broker.home.${DOMAIN}}}"
MONITOR_TEXTFILE_DIR="${MONITOR_TEXTFILE_DIR:-/var/lib/node_exporter/textfile}"
IDP="https://${ZITADEL_DOMAIN:-auth.home.${DOMAIN}}"
ZITADEL_PAT="${ZITADEL_PAT:-}"

# stdout only — the cron entry owns the `>> $MONITOR_LOG` redirect. A
# tee-append here wrote every line twice into the same file (openedusuite.org
# 2026-11-20: log() appended AND cron redirected stdout to the same path).
log()  { echo "$(date '+%F %T') $*"; }

# ── alert plumbing: mail with per-failure cooldown ──────────────────
mkdir -p "$STATE_DIR" 2>/dev/null || true

# ── digest spool (P3-5): ONE daily digest instead of a mail per state change ──
# In DIGEST_MODE=1 every alert/recovery lands as a tab-separated stanza in
# $DIGEST_SPOOL_DIR/alerts.log and scripts/notify-digest.sh folds them (plus
# fail2ban bans and any spool file) into a single daily digest mail. The
# append holds the same flock the digest consumer takes on
# <spool>.lock, so a stanza written while the digest reads waits and lands
# in the fresh spool — never lost, never doubled.
DIGEST_MODE="${DIGEST_MODE:-0}"
DIGEST_SPOOL_DIR="${DIGEST_SPOOL_DIR:-${STATE_DIR}/digest-spool}"

spool_alert() {
    local key="$1" status="$2" msg="$3"
    mkdir -p "$DIGEST_SPOOL_DIR" 2>/dev/null || return 0
    (
        flock 8 2>/dev/null || true
        printf '%s\t%s\t%s\t%s\t%s\n' "$(date +%s)" "$(date -Is)" "$key" "$status" "$msg"
    ) 8>> "$DIGEST_SPOOL_DIR/alerts.log.lock" >> "$DIGEST_SPOOL_DIR/alerts.log"
}

maybe_alert() {
    local key="$1" msg="$2"
    local fp="$STATE_DIR/${key}.alert"
    local now; now=$(date +%s)
    if [[ -f "$fp" ]]; then
        local last; last=$(cat "$fp" 2>/dev/null || echo 0)
        if (( now - last < COOLDOWN_SEC )); then
            log "ALERT (suppressed, cooldown): $key — $msg"
            return
        fi
    fi
    echo "$now" > "$fp"
    log "ALERT: $key — $msg"
    if [[ "${SUPPRESS_MAIL:-0}" == "1" ]]; then
        return
    fi
    if [[ "$DIGEST_MODE" == "1" ]]; then
        spool_alert "$key" "ALERT" "$msg"
        log "ALERT spooled for the daily digest (per-alert mail suppressed): $key"
        return
    fi
    echo -e "openSME suite-monitor failure on $(hostname -f 2>/dev/null || hostname)\n\n$key\n$msg\n\nCheck: $MONITOR_LOG\nTime: $(date -Is)" \
        | mail -r "$MAIL_FROM" -s "[openSME] suite-monitor FAIL: $key" "$ALERT_TO" \
        && log "alert mail queued to $ALERT_TO for $key" \
        || log "ERROR: alert mail to $ALERT_TO failed for $key (is exim an internet site?)"
}

clear_alert() {
    rm -f "$STATE_DIR/$1.alert" 2>/dev/null || true
}

# ── collect failures ────────────────────────────────────────────────
declare -a FAIL_KEYS=()
declare -a FAIL_MSGS=()
fail() { FAIL_KEYS+=("$1"); FAIL_MSGS+=("$2"); }

# ── prometheus textfile export ─────────────────────────────────────────────
# Makes the monitor itself observable (not only its mail): per-check gauges +
# a freshness timestamp land in node_exporter's textfile collector and are
# scraped by the central Prometheus — dashboards/alerts without mail parsing.
emit_textfile_metrics() {
    local out="${MONITOR_TEXTFILE_DIR}/opensme-suite-monitor.prom"
    local tmp="$out.tmp.$$"
    mkdir -p "${MONITOR_TEXTFILE_DIR}" 2>/dev/null || return 0
    {
        echo "# HELP suite_monitor_check_status 1 = check green on the last run"
        echo "# TYPE suite_monitor_check_status gauge"
        for id in C1 C2 C3 C4 C5 C6 C7 C8 C9; do
            v=1
            for k in "${FAIL_KEYS[@]:-}"; do
                [[ "$k" == "$id-"* ]] && v=0
            done
            echo "suite_monitor_check_status{check=\"$id\"} $v"
        done
        echo "# HELP suite_monitor_failures_total failing checks in the last run"
        echo "# TYPE suite_monitor_failures_total gauge"
        echo "suite_monitor_failures_total ${#FAIL_KEYS[@]}"
        echo "suite_monitor_last_run_timestamp_seconds $(date +%s)"
    } > "$tmp" 2>/dev/null && mv -f "$tmp" "$out" || rm -f "$tmp"
}

# C1 — container health
C1_CONTAINERS="${C1_CONTAINERS:-opensme-opencloud opensme-zitadel opensme-sogo6-server opensme-sogo6-ui opensme-sogo6-postgres opensme-stalwart opensme-portal}"
bad_containers=()
for c in $C1_CONTAINERS; do
    state=$(docker ps --filter "name=^${c}$" --format '{{.Status}}' 2>/dev/null)
    if [[ -z "$state" ]]; then
        bad_containers+=("$c: missing")
    elif [[ "$state" != Up\ * ]]; then
        bad_containers+=("$c: $state")
    elif [[ "$state" == *unhealthy* ]]; then
        bad_containers+=("$c: $state")
    fi
done
if (( ${#bad_containers[@]} )); then
    fail "C1-container-health" "core containers not healthy: ${bad_containers[*]}"
else
    log "C1 ok: ${C1_CONTAINERS//opensme-/} healthy"
fi

# C2 — edge latency
while read -r label url expect; do
    readarray -t res < <(curl -sk -o /dev/null -w "%{http_code}\n%{time_total}" --max-time $((MAX_EDGE_SEC * 2)) "$url" 2>/dev/null)
    code="${res[0]:-000}"; dur="${res[1]:-999}"
    ok_code=0
    for e in $expect; do [[ "$code" == "$e" ]] && ok_code=1; done
    if (( ! ok_code )); then
        fail "C2-edge-$label" "GET $url -> HTTP $code (expected $expect)"
    elif python3 -c "import sys; sys.exit(0 if float('${dur:-999}') <= float('$MAX_EDGE_SEC') else 1)" 2>/dev/null; then
        log "C2 ok: $label ${dur}s HTTP $code"
    else
        fail "C2-edge-$label" "GET $url took ${dur}s (budget ${MAX_EDGE_SEC}s), HTTP $code"
    fi
done <<EOF
opencloud https://${OPENCLOUD_DOMAIN}/ 200 302 401
webmail https://${SOGO_DOMAIN}/sogo6 200 302 307 400 401
portal https://${PORTAL_DOMAIN}/ 200 302
idp-discovery ${IDP}/.well-known/openid-configuration 200
broker ${C6_URL}/health 200
EOF

# C3 — OIDC token type read from the LIVE app config (the R15 regression
# guard). The former admin event-store query is retired: this Zitadel
# version silently ignores the aggregate filters of the admin event-store
# search endpoint, so the query returned every event type and login churn (~2 auth_request
# events/min) scrolled the oidc_config event out of the newest-1000 window
# — C3 false-failed a HEALTHY fleet from 2026-11-19 to 2026-11-20 on
# openedusuite.org. The management API app object is the source of truth
# NOW; the R15 failure mode (JWT flipped to OPAQUE by a follow-up
# oidc_config PUT) is still caught, because the live config shows it.
JWT_APPS="${MONITOR_JWT_APPS:-${OC_OIDC_CLIENT_ID:-}}"
if [[ -n "$ZITADEL_PAT" && -n "$JWT_APPS" ]]; then
    for client in $JWT_APPS; do
        # resolve client id -> "accessTokenType|app id" from the live config
        hit=$(curl -sk -X POST "$IDP/management/v1/projects/_search" \
            -H "Authorization: Bearer $ZITADEL_PAT" -H 'Content-Type: application/json' \
            --max-time 20 -d '{}' 2>/dev/null \
            | jq -r '.result[]?.id' 2>/dev/null \
            | while read -r pid; do
                curl -sk -X POST "$IDP/management/v1/projects/$pid/apps/_search" \
                    -H "Authorization: Bearer $ZITADEL_PAT" -H 'Content-Type: application/json' \
                    --max-time 20 -d '{}' 2>/dev/null \
                    | jq -r --arg c "$client" '.result[]? | select(.oidcConfig.clientId == $c) | "\(.oidcConfig.accessTokenType)|\(.id)"' 2>/dev/null
              done | head -1)
        tok="${hit%%|*}"; app_id="${hit#*|}"
        if [[ -z "$app_id" || "$app_id" == "$hit" ]]; then
            fail "C3-token-type-$client" "client $client not found in Zitadel — OIDC app missing/deregistered"
            continue
        fi
        if [[ "$tok" == "OIDC_TOKEN_TYPE_JWT" ]]; then
            log "C3 ok: client $client mints JWT access tokens (live app config)"
        else
            fail "C3-token-type-$client" "app $app_id accessTokenType=$tok (OIDC_TOKEN_TYPE_JWT required) — an oidc_config PUT reset the token type; backends minting/expecting OPAQUE tokens fail JWKS validation ('invalid number of segments'). Re-run scripts/zitadel-client.sh"
        fi
    done
else
    log "C3 skip: ZITADEL_PAT or OC_OIDC_CLIENT_ID not set"
fi

# C4 — opencloud opaque-token error signature within window
since=$(date -u -d "-${WINDOW_MIN} min" '+%Y-%m-%dT%H:%M:%SZ')
auth_errs=$(docker logs opensme-opencloud --since "$since" 2>&1 \
    | grep -c "failed to verify access token" || true)
if (( auth_errs > 0 )); then
    fail "C4-auth-errors" "$auth_errs 'failed to verify access token' errors in the last ${WINDOW_MIN}min — tokens failing JWKS validation (opaque-token regression or stale browser tokens)"
else
    log "C4 ok: no auth errors in ${WINDOW_MIN}min"
fi

# C6 — intercom API broker (deployed via profile broker): edge health must
# return 200 and /login must redirect to the IdP authorize endpoint — the
# redirect proves the vaulted client pair and the Zitadel registration are
# coherent (a drifted secret surfaces here as 302-to-error or a dead boot
# under STRICT validation, not as a silent crash loop).
C6_URL="${C6_URL:-https://broker.home.opensme.graphwiz.ai}"
c6_health=$(curl -sk -o /dev/null -m 15 -w '%{http_code}' "$C6_URL/health" || echo 000)
if [[ "$c6_health" != "200" ]]; then
    fail "C6-broker-health" "intercom-broker $C6_URL/health returned $c6_health"
else
    c6_loc=$(curl -sk -o /dev/null -m 15 -w '%{redirect_url}' "$C6_URL/login" || true)
    if [[ "$c6_loc" == *"/oauth/v2/authorize"* ]]; then
        log "C6 ok: broker healthy, login redirects to the IdP"
    else
        fail "C6-broker-login" "/login did not redirect to authorize (got: ${c6_loc:-none})"
    fi
fi

# C7 — chat homeserver (Tuwunel) must answer the client API AND advertise
# the password flow. Deeper OIDC assertions live in the chat journey; this
# check only proves the service is reachable through the edge and honest.
MATRIX_HOST="${MATRIX_DOMAIN:-matrix.home.${DOMAIN}}"
c7_ver=$(curl -sk -o /dev/null -m 15 -w '%{http_code}' "https://${MATRIX_HOST}/_matrix/client/versions" || echo 000)
if [ "$c7_ver" != "200" ]; then
    fail "C7-versions" "homeserver ${MATRIX_HOST} /_matrix/client/versions returned $c7_ver"
else
    c7_flows=$(curl -sk -m 15 "https://${MATRIX_HOST}/_matrix/client/v3/login" || true)
    if echo "$c7_flows" | grep -q '"m\.login\.password"'; then
        log "C7 ok: homeserver healthy, password flow advertised"
    else
        fail "C7-loginflows" "${MATRIX_HOST} /login does not advertise m.login.password"
    fi
fi

# C5 — traefik edge slow-request scan within window. The traefik access
# log duration is the truthful client-perceived latency (bytes fully
# delivered to the browser). The opencloud proxy access-log CANNOT be
# used here: its latency field reports the age of the upstream TCP
# connection (traefik keep-alive pool), not request latency.
slow=$(docker logs traefik --since "$since" 2>&1 \
    | grep -E '"cloud-.*@file"' \
    | grep -v 'notifications/sse' \
    | awk -v max_ms="$((MAX_API_SEC * 1000))" '
        {
            # The traefik access log ends with the duration field (e.g.
            # "..."cloud-csp@file" "http://172.19.0.245:9200" 58ms"). Identify it
            # by the last whitespace field that ends in ms rather than assuming it
            # is strictly $NF: if a future Traefik release / format change ever
            # appends a field after the duration, a bare $NF silently stops
            # matching and C5 reports "ok" forever — the class of silent dead
            # check this suite is built to avoid. A query string like ?x=500ms
            # sits earlier in the line (inside the quoted request field), so
            # scanning from the tail still finds the true duration first.
            d = ""
            for (i = NF; i >= 1; i--) {
                if ($i ~ /ms$/) { d = $i; break }
            }
            if (d == "") next
            sub(/ms$/, "", d)
            if (d+0 > max_ms) { print $(NF-2), $6, $7, d "ms" }
        }' | head -5)
if [[ -n "$slow" ]]; then
    fail "C5-slow-requests" "traefik edge requests exceeded ${MAX_API_SEC}s in the last ${WINDOW_MIN}min: $(echo "$slow" | tr '\n' '; ')"
else
    log "C5 ok: no edge requests over ${MAX_API_SEC}s in ${WINDOW_MIN}min"
fi

# C8 — central Loki coverage (loki-central-logging T3). Every source the
# inventory (docs/observability/log-sources.tsv) measures as in_loki=yes
# must have a stream in the central Loki: GET /loki/api/v1/query_range over
# the last C8_WINDOW_MIN minutes with {service="<loki_service>"} (T2's
# host/service label contract) and at least one stream hit.
#   * in_loki is a MEASUREMENT, never an intention (README): rows at no are
#     T2's open gaps and stay out of C8 until a re-measurement flips them.
#   * idle_ok=yes rows are skipped individually — a low-traffic source has
#     no line in 15 minutes without any shipping failure. They never widen
#     the window or downgrade the check; the marker is per row and measured.
#   * One Loki that does not answer is ONE failure (C8-loki-unreachable),
#     not one alert per source; a Loki without any {service} stream in the
#     window means T2's label contract is not live (one failure too).
LOKI_URL="${LOKI_URL:-http://contextual-intelligence.graphwiz.ai:3101}"
C8_WINDOW_MIN="${C8_WINDOW_MIN:-15}"
LOG_SOURCES_TSV="${LOG_SOURCES_TSV:-$COMPOSE_DIR/docs/observability/log-sources.tsv}"
c8_key() { printf '%s' "$1" | tr -c 'A-Za-z0-9._\n-' '-' | sed -E 's/-+/-/g; s/^-//; s/-$//'; }
c8_ok=0; c8_bad=0; c8_idle=0
c8_end=$(( $(date +%s) * 1000000000 ))
c8_start=$(( c8_end - C8_WINDOW_MIN * 60 * 1000000000 ))
if [[ ! -r "$LOG_SOURCES_TSV" ]]; then
    fail "C8-lokistream-inventory" "log source inventory $LOG_SOURCES_TSV is missing — C8 cannot enumerate the sources it must prove in the central Loki (deploy the checkout that carries docs/observability/)"
else
    c8_labels=$(curl -sG -m 20 "$LOKI_URL/loki/api/v1/label/service/values" \
        --data-urlencode "start=$c8_start" --data-urlencode "end=$c8_end" 2>/dev/null \
        | jq -r 'if .status == "success" then (.data | length) else empty end' 2>/dev/null)
    if [[ -z "$c8_labels" ]]; then
        fail "C8-loki-unreachable" "central Loki $LOKI_URL did not answer /loki/api/v1/label/service/values — no stream could be proven this run (is the VPN-internal twin reachable, promtail up?)"
    elif [[ "$c8_labels" == "0" ]]; then
        fail "C8-lokistream-service-label" "central Loki $LOKI_URL carries no {service=...} stream in the last ${C8_WINDOW_MIN}min — the host/service label contract (T2-LOKI-SHIP-GAPS, promtail role) is not live on this host"
    else
        # 8th field = the header's trailing gate-shim cell (empty on data rows);
        # kind/current_destination/gap are positional ballast C8 does not read.
        # shellcheck disable=SC2034
        while IFS=$'\t' read -r c8_src c8_kind c8_dest c8_in_loki c8_gap c8_idle_ok c8_svc _; do
            [[ -z "$c8_src" || "$c8_src" == "source" ]] && continue
            [[ "$c8_in_loki" == "yes" ]] || continue
            if [[ "$c8_idle_ok" == "yes" ]]; then
                (( c8_idle++ ))
                continue
            fi
            c8_svc="${c8_svc:--}"
            [[ "$c8_svc" == "-" ]] && c8_svc="$c8_src"
            if [[ "$c8_svc" == *"|"* ]]; then
                c8_sel="{service=~\"$c8_svc\"}"
            else
                c8_sel="{service=\"$c8_svc\"}"
            fi
            c8_hits=$(curl -sG -m 20 "$LOKI_URL/loki/api/v1/query_range" \
                --data-urlencode "query=$c8_sel" --data-urlencode "start=$c8_start" \
                --data-urlencode "end=$c8_end" --data-urlencode "limit=1" 2>/dev/null \
                | jq -r 'if .status == "success" then (.data.result | length) else empty end' 2>/dev/null)
            if [[ -z "$c8_hits" ]]; then
                fail "C8-loki-unreachable" "central Loki $LOKI_URL failed on $c8_sel (/loki/api/v1/query_range) — the remaining sources were not probed this run"
                break
            elif (( c8_hits > 0 )); then
                (( c8_ok++ ))
            else
                (( c8_bad++ ))
                fail "C8-lokistream-$(c8_key "$c8_src")" "selector $c8_sel returned 0 streams in the central Loki within ${C8_WINDOW_MIN}min ($LOKI_URL/loki/api/v1/query_range start=$c8_start end=$c8_end) — '$c8_src' is inventoried in_loki=yes but nothing reached Loki: promtail target or label drifted (docs/observability/log-sources.tsv)"
            fi
        done < "$LOG_SOURCES_TSV"
        if (( c8_bad )); then
            log "C8: $c8_bad source(s) without a ${C8_WINDOW_MIN}min stream, $c8_ok ok, $c8_idle idle_ok skipped"
        else
            log "C8 ok: $c8_ok source(s) with a ${C8_WINDOW_MIN}min stream in Loki ($c8_idle idle_ok skipped)"
        fi
    fi
fi

# ── resolve ─────────────────────────────────────────────────────────

# C9 — mail-journey refresh chain: consume & persist the rotated token.
# Zitadel has no password grant in ANY edition (docs/LICENSING.md), so the
# unattended mail stories ride this single-use refresh chain; a stale or
# double-consumed token means "re-tap" via scripts/journeys-login.sh.
if [[ -f .env ]] && grep -q '^EVAL_REFRESH_TOKEN=.' .env; then
    c9_rt=$(grep -m1 '^EVAL_REFRESH_TOKEN=' .env | cut -d= -f2-)
    c9_cid=$(grep -m1 '^JOURNEYS_CLIENT_ID=' .env | cut -d= -f2-)
    c9_sec=$(grep -m1 '^JOURNEYS_CLIENT_SECRET=' .env | cut -d= -f2-)
    c9_tok=$(curl -sf -m 20 -u "$c9_cid:$c9_sec" \
        --data-urlencode "grant_type=refresh_token" \
        --data-urlencode "refresh_token=$c9_rt" \
        "$IDP/oauth/v2/token" 2>/dev/null)
    c9_new=$(printf '%s' "${c9_tok:-}" | jq -r '.refresh_token // empty' 2>/dev/null)
    if [[ -z "$c9_new" ]]; then
        fail "C9-refresh-chain" "refresh grant rejected — replay scripts/journeys-login.sh to re-tap"
    else
        awk -v rt="$c9_new" '/^EVAL_REFRESH_TOKEN=/ {sub(/=.*/, "=" rt); print; next} {print}' .env > .env.c9tmp \
            && mv -f .env.c9tmp .env && chmod 600 .env
        log "C9 ok: refresh chain rotated and persisted to .env"
    fi
else
    log "C9 skipped: no EVAL_REFRESH_TOKEN in .env (no journey identity on this deployment)"
fi

if (( ${#FAIL_KEYS[@]} )); then
    for i in "${!FAIL_KEYS[@]}"; do
        maybe_alert "${FAIL_KEYS[$i]}" "${FAIL_MSGS[$i]}"
    done
    emit_textfile_metrics
    log "FAIL: ${#FAIL_KEYS[@]} check(s) failing: ${FAIL_KEYS[*]}"
    exit 1
fi

# recovery notices for previously-failing checks
for fp in "$STATE_DIR"/*.alert; do
    [[ -e "$fp" ]] || break
    key=$(basename "$fp" .alert)
    rm -f "$fp"
    log "RECOVERED: $key"
    if [[ "${SUPPRESS_MAIL:-0}" == "1" ]]; then
        :
    elif [[ "$DIGEST_MODE" == "1" ]]; then
        spool_alert "$key" "RECOVERED" "check recovered (daily digest)"
    else
        echo -e "openSME suite-monitor check '$key' recovered on $(hostname)\n\nTime: $(date -Is)" \
            | mail -r "$MAIL_FROM" -s "[openSME] suite-monitor RECOVERED: $key" "$ALERT_TO" || true
    fi
done
emit_textfile_metrics
log "PASS: all checks green"
exit 0
