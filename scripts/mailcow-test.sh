#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
# scripts/mailcow-test.sh — isolated test overlay for the official mailcow
# integration (`scripts/mailcow.sh`).
# ═══════════════════════════════════════════════════════════════════════════
# This is NOT a separate standalone mailcow project: it invokes the
# openSME-compose integration script (`scripts/mailcow.sh`) with the
# official mailcow compose project and the openSME Traefik network.  It
# only changes the deployment mode to an isolated test:
#
#   - every published host port is bound to 127.0.0.1
#   - no public Traefik router is injected
#   - the stack coexists with the live Stalwart/SOGo backend by using
#     non-conflicting loopback ports (MAILCOW_TEST_ISOLATED=1)
#
# The mailcow stack is still a member of the openSME edge network
# (Traefik is attached to the mailcow network), so it is "integrated",
# but it is not reachable from the LAN/WAN.
#
# Localhost-only endpoints:
#   Web UI:     http://127.0.0.1:28080
#   SMTP:       127.0.0.1:1025
#   SMTPS:      127.0.0.1:1465
#   Submission: 127.0.0.1:1587
#   IMAP:       127.0.0.1:1143
#   IMAPS:      127.0.0.1:1993
#   POP3:       127.0.0.1:1110
#   POPS:       127.0.0.1:1995
#   Sieve:      127.0.0.1:14190
#   MariaDB:    127.0.0.1:23306
#   Redis:      127.0.0.1:17654
# ═══════════════════════════════════════════════════════════════════════════
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

export MAILCOW_TEST_ISOLATED=1
export MAILCOW_NO_ROUTER=1
export MAILCOW_HOSTNAME="${MAILCOW_HOSTNAME:-mail-test.localhost}"
export MAILCOW_IPV4_NETWORK="${MAILCOW_IPV4_NETWORK:-172.30.5}"
export MAILCOW_SQL_PORT="${MAILCOW_SQL_PORT:-127.0.0.1:23306}"
export MAILCOW_REDIS_PORT="${MAILCOW_REDIS_PORT:-127.0.0.1:17654}"
export MAILCOW_SIEVE_PORT="${MAILCOW_SIEVE_PORT:-127.0.0.1:14190}"
export MAILCOW_SMTP_PORT="${MAILCOW_SMTP_PORT:-127.0.0.1:1025}"
export MAILCOW_SMTPS_PORT="${MAILCOW_SMTPS_PORT:-127.0.0.1:1465}"
export MAILCOW_SUBMISSION_PORT="${MAILCOW_SUBMISSION_PORT:-127.0.0.1:1587}"
export MAILCOW_IMAP_PORT="${MAILCOW_IMAP_PORT:-127.0.0.1:1143}"
export MAILCOW_IMAPS_PORT="${MAILCOW_IMAPS_PORT:-127.0.0.1:1993}"
export MAILCOW_POP_PORT="${MAILCOW_POP_PORT:-127.0.0.1:1110}"
export MAILCOW_POPS_PORT="${MAILCOW_POPS_PORT:-127.0.0.1:1995}"
export MAILCOW_HTTP_PORT="${MAILCOW_HTTP_PORT:-28080}"
export MAILCOW_HTTPS_PORT="${MAILCOW_HTTPS_PORT:-28443}"
export MAILCOW_SKIP_CLAMD="${MAILCOW_SKIP_CLAMD:-y}"
export MAILCOW_SKIP_FTS="${MAILCOW_SKIP_FTS:-y}"
export TZ="${TZ:-Europe/Berlin}"

exec bash "${REPO_DIR}/scripts/mailcow.sh" "$@"
