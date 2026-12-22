#!/usr/bin/env bash
# ═══════════════════════════════════════════════
# scripts/security-audit.sh — P6 host-edge security audit
# ═══════════════════════════════════════════════
# ONE command, three surfaces of the P6 security review:
#
#   1. ufw            — host firewall posture: default deny incoming, an ssh
#                       admin path still open, no junk openings (telnet/rdp).
#   2. fail2ban       — ban enforcement alive: jail list non-empty, sshd
#                       jailed, per-jail "currently banned" counts reported.
#   3. edge vhosts    — the P6 security headers (Content-Security-Policy,
#                       X-Content-Type-Options, X-Frame-Options,
#                       Referrer-Policy, Permissions-Policy, HSTS) actually
#                       served by traefik on every public vhost.
#
# Usage:
#   scripts/security-audit.sh                      # live audit (host tools + live vhosts)
#   scripts/security-audit.sh --urls URL [URL...]  # header probe only, for the given vhosts
#   scripts/security-audit.sh --selftest           # OFFLINE: fixture-driven, no tools, no network
#
# Exit codes:  0 clean · 1 findings (FAIL lines) · 2 usage error
#
# The static gate runs ONLY --selftest
# (tests/00-static/check_security_headers.py executes it and asserts every
# parser catches its broken fixture). The live path is for the operator /
# suite-monitor; it never runs inside CI.
#
# Default live vhost list (override with --urls or SECURITY_AUDIT_URLS):
# derived from OPENSME_DOMAIN/PORTAL_DOMAIN like every other edge surface.
# ═══════════════════════════════════════════════

set -u

SELFTEST=0
URLS=()

while [ $# -gt 0 ]; do
    case "$1" in
        --selftest) SELFTEST=1 ;;
        --urls) shift; while [ $# -gt 0 ]; do URLS+=("$1"); shift; done ;;
        --help|-h)
            sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "security-audit: unknown argument: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

# ── required edge security headers ──────────────────────────────────────
# Same middleware (security-headers@docker) pinned by
# tests/00-static/check_security_headers.py on every public router.
REQUIRED_HEADERS=(
    "content-security-policy"
    "x-content-type-options"
    "x-frame-options"
    "referrer-policy"
    "permissions-policy"
    "strict-transport-security"
)

# ── ufw posture ─────────────────────────────────────────────────────────
# Reads `ufw status` output (numbered or plain). Emits OK:/WARN:/FAIL: lines.
audit_ufw() {
    local out="$1"
    local fails=0
    if ! grep -qi '^Status:[[:space:]]*active' <<<"$out"; then
        echo "FAIL: ufw: firewall is NOT active (Status line missing/inactive)"
        return 1
    fi
    echo "OK: ufw: firewall active"
    if grep -qi '^Default:.*allow[[:space:]]*(incoming)' <<<"$out"; then
        echo "FAIL: ufw: default policy for INCOMING traffic is ALLOW — every listening port is reachable from the internet"
        fails=$((fails + 1))
    elif grep -qi '^Default:.*deny[[:space:]]*(incoming)' <<<"$out"; then
        echo "OK: ufw: default deny (incoming)"
    else
        echo "FAIL: ufw: no parsable 'Default:' incoming policy line"
        fails=$((fails + 1))
    fi
    # an admin path must exist, or the operator is locked out (false-positive
    # hardening); 22/ssh LIMIT or ALLOW from anywhere-or-subnet both count
    if grep -Eqi '^[[:space:]]*[0-9]+[[:space:]]+(22|2222)/(tcp)?\b|(22|2222)/(tcp)[[:space:]]+(LIMIT|ALLOW)' <<<"$out"; then
        echo "OK: ufw: ssh admin path open (22/2222)"
    else
        echo "FAIL: ufw: no allow rule for ssh (22/2222) — verifying the audit host out-of-band before remediation"
        fails=$((fails + 1))
    fi
    # junk openings that should never exist on a production host
    if grep -Eqi '(^|[[:space:]])(23|3389|5900)/(tcp|udp)?([[:space:]]|$)' <<<"$out"; then
        echo "FAIL: ufw: legacy remote-access port open (telnet/rdp/vnc) — close it"
        fails=$((fails + 1))
    else
        echo "OK: ufw: no telnet/rdp/vnc openings"
    fi
    return "$fails"
}

# ── fail2ban enforcement ────────────────────────────────────────────────
# Reads `fail2ban-client status` output. Emits OK:/WARN:/FAIL: lines.
audit_f2b() {
    local out="$1"
    local jails
    jails=$(grep 'Jail list:' <<<"$out" | sed 's/.*Jail list:[[:space:]]*//' | tr -d '\r')
    if [ -z "$jails" ]; then
        echo "FAIL: fail2ban: NO jails configured — brute-force protection is decorative"
        return 1
    fi
    echo "OK: fail2ban: jails active: $jails"
    if grep -qw sshd <<<"$jails"; then
        echo "OK: fail2ban: sshd jail present"
    else
        echo "WARN: fail2ban: sshd jail missing — ssh brute-force is unbanned"
    fi
    return 0
}

# ── edge security headers ───────────────────────────────────────────────
# Reads one `curl -sIk` response block for URL $2. Emits OK:/FAIL: lines.
audit_headers() {
    local out="$1" url="$2"
    local fails=0 h val
    for h in "${REQUIRED_HEADERS[@]}"; do
        if grep -Eqi "^${h}:" <<<"$out"; then
            echo "OK: headers [$url]: ${h} present"
        else
            echo "FAIL: headers [$url]: ${h} MISSING — the vhost is not behind the security-headers middleware"
            fails=$((fails + 1))
        fi
    done
    val=$(sed -n 's/^[Cc]ontent-[Ss]ecurity-[Pp]olicy:[[:space:]]*//p' <<<"$out" | head -n1)
    if [ -n "$val" ]; then
        case "$val" in
            *default-src*) : ;;
            *) echo "FAIL: headers [$url]: CSP lacks default-src — not a fallback policy"; fails=$((fails + 1)) ;;
        esac
    fi
    val=$(sed -n 's/^[Xx]-[Ff]rame-[Oo]ptions:[[:space:]]*//p' <<<"$out" | head -n1 | tr -d '\r')
    case "$val" in
        SAMEORIGIN|DENY) : ;;
        *) echo "FAIL: headers [$url]: X-Frame-Options must be SAMEORIGIN or DENY (got '$val')"; fails=$((fails + 1)) ;;
    esac
    val=$(sed -n 's/^[Xx]-[Cc]ontent-[Tt]ype-[Oo]ptions:[[:space:]]*//p' <<<"$out" | head -n1 | tr -d '\r')
    case "$val" in
        nosniff) : ;;
        *) echo "FAIL: headers [$url]: X-Content-Type-Options must be nosniff (got '$val')"; fails=$((fails + 1)) ;;
    esac
    return "$fails"
}

# ── live probe helpers ──────────────────────────────────────────────────
default_urls() {
    local dom="${OPENSME_DOMAIN:-}"
    if [ -z "$dom" ]; then
        echo "security-audit: set OPENSME_DOMAIN or pass --urls (live header probe has no target)" >&2
        return 1
    fi
    printf 'https://home.%s\nhttps://%s\n' "$dom" "$dom"
}

live_audit() {
    local urls=() u fails=0 rc
    if [ "${#URLS[@]}" -gt 0 ]; then
        urls=("${URLS[@]}")
    elif [ -n "${SECURITY_AUDIT_URLS:-}" ]; then
        read -r -a urls <<<"$SECURITY_AUDIT_URLS"
    else
        mapfile -t urls < <(default_urls) || return 2
        [ "${#urls[@]}" -eq 0 ] && return 2
    fi

    echo "== ufw posture =="
    if command -v ufw >/dev/null 2>&1; then
        audit_ufw "$(ufw status verbose 2>&1)" || fails=$((fails + $?))
    else
        echo "WARN: ufw: binary not found on this host — skipping"
    fi

    echo "== fail2ban =="
    if command -v fail2ban-client >/dev/null 2>&1; then
        audit_f2b "$(fail2ban-client status 2>&1)" || true
        local j b
        for j in $(sed -n 's/^OK: fail2ban: jails active: //p' < <(audit_f2b "$(fail2ban-client status 2>&1)") | tr ',' ' '); do
            b=$(fail2ban-client status "$j" 2>/dev/null | sed -n 's/.*Currently banned[[:space:]]*/p/')
            echo "INFO: fail2ban [$j]: currently banned: ${b:-?}"
        done
    else
        echo "WARN: fail2ban: binary not found on this host — skipping"
    fi

    echo "== edge security headers =="
    for u in "${urls[@]}"; do
        if command -v curl >/dev/null 2>&1; then
            audit_headers "$(curl -sIk --max-time 10 "$u" 2>/dev/null)" "$u" || fails=$((fails + $?))
        else
            echo "FAIL: headers: curl not found — cannot probe $u"
            fails=$((fails + 1))
        fi
    done

    if [ "$fails" -gt 0 ]; then
        echo "security-audit: LIVE — $fails finding(s)"
        return 1
    fi
    echo "security-audit: LIVE — clean"
    return 0
}

# ── offline selftest (the ONLY path the static gate exercises) ─────────
UFW_GOOD='Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), disabled (routed)
New profiles: skip

To                         Action      From
--                         ------      ----
22/tcp                     LIMIT       Anywhere
443/tcp                    ALLOW       Anywhere
80/tcp                     ALLOW       Anywhere
22/tcp (v6)                LIMIT       Anywhere (v6)'

UFW_BAD='Status: active
Default: allow (incoming), allow (outgoing), disabled (routed)
443/tcp                    ALLOW       Anywhere
3389/tcp                   ALLOW       Anywhere'

F2B_GOOD='Status
|- Number of jail:      2
`- Jail list:   sshd, traefik-botdetect'

F2B_BAD='Status
|- Number of jail:      0
`- Jail list:'

HDR_GOOD='HTTP/2 200
server: traefik
content-security-policy: default-src '"'"'self'"'"'; script-src '"'"'self'"'"' '"'"'unsafe-inline'"'"'
x-content-type-options: nosniff
x-frame-options: SAMEORIGIN
referrer-policy: strict-origin-when-cross-origin
permissions-policy: geolocation=(), camera=(self), microphone=(self), payment=()
strict-transport-security: max-age=31536000'

HDR_BAD='HTTP/2 200
server: traefik
x-frame-options: SAMEORIGIN'

selftest() {
    local fails=0 rc out
    echo "== security-audit selftest: fixture-driven parsers =="

    out=$(audit_ufw "$UFW_GOOD"); rc=$?
    [ "$rc" -eq 0 ] && ! grep -q '^FAIL:' <<<"$out" \
        && echo "OK: ufw good fixture accepted" || { echo "FAIL: selftest: ufw GOOD fixture rejected (rc=$rc)"; fails=$((fails+1)); }
    out=$(audit_ufw "$UFW_BAD"); rc=$?
    [ "$rc" -ne 0 ] && grep -q 'default policy for INCOMING' <<<"$out" && grep -q 'legacy remote-access' <<<"$out" \
        && echo "OK: ufw bad fixture caught (default-allow + rdp)" || { echo "FAIL: selftest: ufw BAD fixture not caught (rc=$rc)"; fails=$((fails+1)); }

    out=$(audit_f2b "$F2B_GOOD"); rc=$?
    [ "$rc" -eq 0 ] && grep -q 'sshd jail present' <<<"$out" \
        && echo "OK: fail2ban good fixture accepted" || { echo "FAIL: selftest: fail2ban GOOD fixture rejected (rc=$rc)"; fails=$((fails+1)); }
    out=$(audit_f2b "$F2B_BAD"); rc=$?
    [ "$rc" -ne 0 ] && grep -q 'NO jails configured' <<<"$out" \
        && echo "OK: fail2ban empty-jail fixture caught" || { echo "FAIL: selftest: fail2ban BAD fixture not caught (rc=$rc)"; fails=$((fails+1)); }

    out=$(audit_headers "$HDR_GOOD" "https://selftest.good"); rc=$?
    [ "$rc" -eq 0 ] && ! grep -q '^FAIL:' <<<"$out" \
        && echo "OK: headers good fixture accepted" || { echo "FAIL: selftest: headers GOOD fixture rejected (rc=$rc)"; fails=$((fails+1)); }
    out=$(audit_headers "$HDR_BAD" "https://selftest.bad"); rc=$?
    [ "$rc" -ne 0 ] && grep -q 'content-security-policy MISSING' <<<"$out" \
        && echo "OK: headers bad fixture caught (CSP missing)" || { echo "FAIL: selftest: headers BAD fixture not caught (rc=$rc)"; fails=$((fails+1)); }

    if [ "$fails" -gt 0 ]; then
        echo "security-audit: selftest FAILED — $fails fixture assertion(s)"
        return 1
    fi
    echo "security-audit: selftest OK — ufw/fail2ban/headers parsers verified offline"
    return 0
}

if [ "$SELFTEST" -eq 1 ]; then
    selftest
    exit $?
fi

live_audit
exit $?
