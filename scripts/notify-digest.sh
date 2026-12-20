#!/usr/bin/env bash
#
# scripts/notify-digest.sh — ONE daily ops digest mail (P3-5).
#
# Before this script every alert source mailed (or stayed silent) on its
# own: suite-monitor.sh mailed per failing check on every state change and
# fail2ban only wrote its log — nobody read it. One mail per failing check
# per run is a mail storm exactly when the fleet is UNHEALTHY, and the ban
# events never surfaced anywhere. This script collects the day's alert
# sources and sends ONE mail, grouped by source:
#
#   1. suite-monitor — the digest spool suite-monitor.sh appends to in
#      DIGEST_MODE=1 (preferred), or, when that is empty, the ALERT/
#      RECOVERED lines of its log (legacy per-alert-mail mode, so the
#      digest works before the monitor is flipped to digest mode).
#   2. fail2ban — NOTICE '[jail] Ban <ip>' lines from the fail2ban log
#      (+ its .1 rotation neighbour), grouped per jail with the banned IPs.
#   3. mail spool — any stanza file other emitters drop into the incoming
#      dir (moved to processed/ after a successful send, never re-sent).
#
# It also reports the monitor's CURRENT state from the node_exporter
# textfile gauges (suite_monitor_*), so a still-failing check surfaces in
# every digest even when its alert line is older than the window.
#
# Idempotent by design — safe under a systemd timer (or cron) that fires
# more than once:
#   * a cursor file ($DIGEST_STATE_DIR/last-digest.epoch) records what was
#     already sent; a re-run with nothing new sends NOTHING (no duplicate
#     digest, no daily "all quiet" spam);
#   * the suite-monitor spool is consumed under the shared flock
#     (<spool>.lock — suite-monitor.sh's spool_alert takes the same lock):
#     appends that wait on the lock land in the fresh spool, never inside
#     the one already read, so nothing is lost and nothing is doubled;
#   * a FAILED send leaves cursor, spool and incoming dir untouched (the
#     staged content is put back), so the next run retries the same mail.
#
# Usage:
#   notify-digest.sh                # collect + send (no-op when quiet)
#   notify-digest.sh --dry-run      # render to stdout: no mail, no state
#   notify-digest.sh --force        # send even when everything is quiet
#
# Env overrides:
#   DIGEST_TO              recipient (default $ALERT_TO, else the operator)
#   DIGEST_FROM            envelope sender (default ops-digest@openedusuite.org)
#   DIGEST_STATE_DIR       cursor/lock/processed dir (/var/lib/opensme-notify)
#   SUITE_MONITOR_LOG      monitor log fallback (/var/log/opensme-suite-monitor.log)
#   SUITE_MONITOR_SPOOL    digest-mode spool of suite-monitor.sh
#                          (/var/lib/opensme-monitor/digest-spool/alerts.log)
#   SUITE_MONITOR_TEXTFILE node_exporter textfile with the last-run gauges
#                          (/var/lib/node_exporter/textfile/opensme-suite-monitor.prom)
#   FAIL2BAN_LOG           fail2ban log (/var/log/fail2ban.log; .1 read too)
#   DIGEST_INCOMING_DIR    free-form .msg spool ($DIGEST_STATE_DIR/incoming)
#   DIGEST_WINDOW_HOURS    look-back when no cursor exists yet (default 24)
#   DIGEST_MAX_ENTRIES     per-section cap before "+ N more" (default 40)
#
set -uo pipefail

DIGEST_TO="${DIGEST_TO:-${ALERT_TO:-tobias@tobias-weiss.org}}"
DIGEST_FROM="${DIGEST_FROM:-ops-digest@openedusuite.org}"
DIGEST_STATE_DIR="${DIGEST_STATE_DIR:-/var/lib/opensme-notify}"
DIGEST_WINDOW_HOURS="${DIGEST_WINDOW_HOURS:-24}"
DIGEST_MAX_ENTRIES="${DIGEST_MAX_ENTRIES:-40}"
SUITE_MONITOR_LOG="${SUITE_MONITOR_LOG:-/var/log/opensme-suite-monitor.log}"
SUITE_MONITOR_SPOOL="${SUITE_MONITOR_SPOOL:-/var/lib/opensme-monitor/digest-spool/alerts.log}"
SUITE_MONITOR_TEXTFILE="${SUITE_MONITOR_TEXTFILE:-/var/lib/node_exporter/textfile/opensme-suite-monitor.prom}"
FAIL2BAN_LOG="${FAIL2BAN_LOG:-/var/log/fail2ban.log}"
DIGEST_INCOMING_DIR="${DIGEST_INCOMING_DIR:-${DIGEST_STATE_DIR}/incoming}"
PROCESSED_DIR="${DIGEST_STATE_DIR}/processed"
CURSOR_FILE="${DIGEST_STATE_DIR}/last-digest.epoch"
LOCK_FILE="${DIGEST_STATE_DIR}/digest.lock"
SPOOL_LOCK="${SUITE_MONITOR_SPOOL}.lock"
MAIL_FROM="$DIGEST_FROM"

DRY_RUN=0
FORCE=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --force)   FORCE=1 ;;
        -h|--help) sed -n '2,/^set -uo/p' "$0" | grep '^#' | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "notify-digest: unknown argument '$arg' (use --dry-run | --force | --help)" >&2; exit 2 ;;
    esac
done

log() { echo "$(date '+%F %T') notify-digest: $*"; }

# epoch of a "%F %T"-style timestamp; -1 when unparseable (the caller then
# INCLUDES the entry — a broken clock must never silently drop an alert)
to_epoch() {
    date -d "$1" +%s 2>/dev/null || echo -1
}

# run a command while holding flock on fd 8 of $1 (no-op without flock —
# the single-instance guarantee then rests on the systemd timer alone)
with_flock() {
    local lock="$1"; shift
    (
        if command -v flock >/dev/null 2>&1; then
            flock 8 || exit 1
        fi
        "$@"
    ) 8>>"$lock"
}

# ── collect: suite-monitor ─────────────────────────────────────────
# Spool stanzas are "<epoch>\t<iso>\t<key>\t<status>\t<msg>" (status
# ALERT|RECOVERED); the legacy log fallback parses "… ALERT: key — msg".
SM_FILE="$(mktemp)"
SM_COUNT=0
FALLBACK_USED=0
# what the collector reads: the live spool, or (in main) the staged copy of it
SPOOL_READ="$SUITE_MONITOR_SPOOL"

collect_suite_monitor() {
    local cursor="$1" raw n=0 ep iso key status msg payload
    raw="$(mktemp)"
    : > "$SM_FILE"
    if [[ -r "$SPOOL_READ" ]]; then
        with_flock "$SPOOL_LOCK" cat "$SPOOL_READ" > "$raw" 2>/dev/null \
            || cat "$SPOOL_READ" > "$raw" 2>/dev/null || true
        while IFS=$'\t' read -r ep iso key status msg; do
            [[ "${ep:-}" =~ ^[0-9]+$ ]] || continue
            (( ep >= 0 && ep < cursor )) && continue
            printf '%s\t%s\t%s\t%s\t%s\n' "$ep" "${iso:-?}" "${key:-?}" "${status:-ALERT}" "${msg:-}" >> "$SM_FILE"
            n=$((n + 1))
        done < "$raw"
    fi
    if (( n == 0 )) && [[ -r "$SUITE_MONITOR_LOG" ]]; then
        FALLBACK_USED=1
        while IFS= read -r line; do
            [[ -z "$line" ]] && continue
            ep=$(to_epoch "${line:0:19}")
            (( ep >= 0 && ep < cursor )) && continue
            if [[ "$line" == *"RECOVERED: "* ]]; then
                status="RECOVERED"; key="${line#*RECOVERED: }"; msg=""
            else
                status="ALERT"; payload="${line#*ALERT: }"
                key="${payload%% — *}"; msg="${payload#* — }"
                [[ "$msg" == "$payload" ]] && msg=""
            fi
            printf '%s\t%s\t%s\t%s\t%s\n' "$ep" "${line:0:19}" "$key" "$status" "$msg" >> "$SM_FILE"
            n=$((n + 1))
        done < <(grep -E ' (ALERT|RECOVERED): ' "$SUITE_MONITOR_LOG" 2>/dev/null \
                 | grep -v 'suppressed, cooldown' || true)
    fi
    rm -f "$raw"
    SM_COUNT=$n
}

# ── collect: fail2ban ──────────────────────────────────────────────
F2B_FILE="$(mktemp)"
F2B_COUNT=0

collect_fail2ban() {
    local cursor="$1" src line ep jail ip
    : > "$F2B_FILE"
    for src in "$FAIL2BAN_LOG" "$FAIL2BAN_LOG.1"; do
        [[ -r "$src" ]] || continue
        while IFS= read -r line; do
            [[ -z "$line" ]] && continue
            # '] Ban ' matches the plain ban action only — Restore Ban /
            # Unban lines carry their verb before the address and stay out
            jail=$(printf '%s' "$line" | sed -nE 's/.*NOTICE[[:space:]]+\[([^]]+)\] Ban .*/\1/p')
            [[ -n "$jail" ]] || continue
            ep=$(to_epoch "${line:0:19}")
            (( ep >= 0 && ep < cursor )) && continue
            ip="${line##* }"
            printf '%s\t%s\n' "$jail" "$ip" >> "$F2B_FILE"
            F2B_COUNT=$((F2B_COUNT + 1))
        done < <(grep -E 'NOTICE[[:space:]]+\[[^]]+\] Ban ' "$src" 2>/dev/null || true)
    done
}

# ── collect: free-form incoming spool ──────────────────────────────
IN_COUNT=0
declare -a IN_FILES=()

collect_incoming() {
    local f
    IN_COUNT=0
    IN_FILES=()
    [[ -d "$DIGEST_INCOMING_DIR" ]] || return 0
    for f in "$DIGEST_INCOMING_DIR"/*; do
        [[ -f "$f" ]] || continue
        IN_FILES+=("$f")
        IN_COUNT=$((IN_COUNT + 1))
    done
}

# ── current monitor state from the exported gauges ─────────────────
MONITOR_STATE=""
collect_monitor_state() {
    local line
    [[ -r "$SUITE_MONITOR_TEXTFILE" ]] || return 0
    while IFS= read -r line; do
        [[ "$line" == suite_monitor_check_status* ]] || continue
        [[ "$line" == *" 0" ]] || continue
        MONITOR_STATE+="${line#*check=\"}"
        MONITOR_STATE+=" "
    done < "$SUITE_MONITOR_TEXTFILE"
}

# ── render ─────────────────────────────────────────────────────────
render() {
    local cursor="$1" out="$2"
    {
        echo "openSME daily ops digest — $(date '+%F %H:%M %Z')"
        echo "window: events since $(date -d "@$cursor" '+%F %T %z') (cursor/look-back)"
        [[ -n "$MONITOR_STATE" ]] && echo "monitor NOW failing: $MONITOR_STATE"
        echo
        local fb=""
        (( FALLBACK_USED )) && fb=", from $SUITE_MONITOR_LOG fallback"
        echo "== suite-monitor ($SM_COUNT event(s)$fb) =="
        if (( SM_COUNT == 0 )); then
            echo "  no suite-monitor events in the window"
        else
            local shown=0 ep iso key status msg
            while IFS=$'\t' read -r ep iso key status msg; do
                if (( shown >= DIGEST_MAX_ENTRIES )); then
                    echo "  … +$((SM_COUNT - shown)) more (see $SUITE_MONITOR_LOG)"
                    break
                fi
                printf '  %s  %-9s %s\n' "$iso" "$status" "$key"
                [[ -n "${msg:-}" ]] && printf '        %s\n' "$msg"
                shown=$((shown + 1))
            done < "$SM_FILE"
        fi
        echo
        echo "== fail2ban ($F2B_COUNT ban(s)) =="
        if (( F2B_COUNT == 0 )); then
            echo "  no bans in the window ($FAIL2BAN_LOG)"
        else
            local jail count ips
            awk -F'\t' '{ n[$1]++; if (index(ips[$1], $2) == 0) ips[$1] = (ips[$1] ? ips[$1] ", " : "") $2 }
                         END { for (j in n) printf "%s\t%d\t%s\n", j, n[j], ips[j] }' "$F2B_FILE" \
            | sort | while IFS=$'\t' read -r jail count ips; do
                    printf '  %-24s %4d ban(s): %s\n' "$jail" "$count" "$ips"
                done
        fi
        echo
        echo "== mail spool ($IN_COUNT item(s)) =="
        if (( IN_COUNT == 0 )); then
            echo "  nothing queued ($DIGEST_INCOMING_DIR)"
        else
            local f
            for f in "${IN_FILES[@]}"; do
                echo "  --- $(basename "$f")"
                sed 's/^/    /' "$f"
                echo
            done
        fi
        echo
        echo "-- generated by scripts/notify-digest.sh (P3-5: one digest instead of per-alert mail)"
    } > "$out"
}

# ── state helpers ──────────────────────────────────────────────────
read_cursor() {
    if [[ -s "$CURSOR_FILE" ]]; then
        local v
        v=$(head -1 "$CURSOR_FILE" 2>/dev/null || echo 0)
        [[ "$v" =~ ^[0-9]+$ ]] && { echo "$v"; return 0; }
    fi
    echo $(( $(date +%s) - DIGEST_WINDOW_HOURS * 3600 ))
}

write_cursor() {
    local tmp="$CURSOR_FILE.tmp.$$"
    date +%s > "$tmp" 2>/dev/null && mv -f "$tmp" "$CURSOR_FILE" || rm -f "$tmp"
}

# put a consumed spool back after a failed send — the next run must retry
restore_spool() {
    [[ -s "$SM_STAGE" ]] || return 0
    with_flock "$SPOOL_LOCK" sh -c "cat '$SM_STAGE' >> '$SUITE_MONITOR_SPOOL' 2>/dev/null" || true
}

SM_STAGE="$(mktemp)"

main() {
    local cursor total subject body monitor_failures=0
    cursor=$(read_cursor)

    # peek/consume the suite-monitor spool under the shared lock; the
    # staged copy only becomes authoritative after the mail is out
    if [[ -r "$SUITE_MONITOR_SPOOL" ]]; then
        with_flock "$SPOOL_LOCK" cat "$SUITE_MONITOR_SPOOL" > "$SM_STAGE" 2>/dev/null || true
        if (( DRY_RUN )); then
            SPOOL_READ="$SM_STAGE"           # peek: spool stays untouched
        else
            with_flock "$SPOOL_LOCK" sh -c ": > '$SUITE_MONITOR_SPOOL'" || true
            SPOOL_READ="$SM_STAGE"
        fi
    fi

    collect_suite_monitor "$cursor"
    collect_fail2ban "$cursor"
    collect_incoming
    collect_monitor_state
    if [[ -r "$SUITE_MONITOR_TEXTFILE" ]]; then
        monitor_failures=$(awk '/^suite_monitor_failures_total / { print $2; exit }' "$SUITE_MONITOR_TEXTFILE" 2>/dev/null)
        [[ "${monitor_failures:-0}" =~ ^[0-9]+$ ]] || monitor_failures=0
    fi

    total=$(( SM_COUNT + F2B_COUNT + IN_COUNT ))
    subject="[openSME] ops digest $(date '+%F'): $SM_COUNT suite-monitor, $F2B_COUNT fail2ban ban(s), $IN_COUNT spool item(s)"
    if (( total == 0 && monitor_failures == 0 )); then
        subject="[openSME] ops digest $(date '+%F'): all quiet"
    fi

    if (( DRY_RUN )); then
        body="$(mktemp)"
        render "$cursor" "$body" >/dev/null
        printf 'Subject: %s\n\n' "$subject"
        cat "$body"
        rm -f "$body" "$SM_FILE" "$F2B_FILE" "$SM_STAGE"
        exit 0
    fi

    if (( total == 0 && monitor_failures == 0 && FORCE == 0 )); then
        log "nothing new since $(date -d "@$cursor" '+%F %T') — no digest sent (idempotent re-run)"
        rm -f "$SM_FILE" "$F2B_FILE" "$SM_STAGE"
        exit 0
    fi

    mkdir -p "$DIGEST_STATE_DIR" "$PROCESSED_DIR" "$DIGEST_INCOMING_DIR" 2>/dev/null || true

    # single instance: a second timer fire while this one mails would send
    # the same content twice — with the lock it becomes a no-op instead
    exec 9>>"$LOCK_FILE"
    if command -v flock >/dev/null 2>&1; then
        if ! flock -n 9; then
            log "another digest run holds the lock — skipping (no duplicate mail)"
            rm -f "$SM_FILE" "$F2B_FILE" "$SM_STAGE"
            exit 0
        fi
    fi

    body="$(mktemp)"
    render "$cursor" "$body" >/dev/null

    if mail -r "$DIGEST_FROM" -s "$subject" "$DIGEST_TO" < "$body"; then
        write_cursor
        local f dest
        for f in "${IN_FILES[@]:-}"; do
            [[ -n "$f" && -f "$f" ]] || continue
            dest="$PROCESSED_DIR/$(date '+%Y%m%d%H%M%S')-$(basename "$f")"
            mv -f "$f" "$dest" 2>/dev/null || rm -f "$f"
        done
        rm -f "$SM_STAGE" "$SM_FILE" "$F2B_FILE" "$body"
        log "digest mailed to $DIGEST_TO: $SM_COUNT suite-monitor, $F2B_COUNT fail2ban ban(s), $IN_COUNT spool item(s)"
    else
        restore_spool
        rm -f "$SM_FILE" "$F2B_FILE" "$body"
        log "ERROR: digest mail to $DIGEST_TO failed — cursor and spool left intact, the next run retries"
        exit 1
    fi
}

main "$@"
