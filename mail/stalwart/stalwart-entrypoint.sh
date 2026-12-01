#!/bin/bash
# ── Stalwart entrypoint (Stalwart >= 1.0) ─────────────────────────────
# 1.x keeps ALL configuration as objects inside the data store; the local
# /etc/stalwart/config.json only points at the store. First boot therefore:
#   1. write the store pointer,
#   2. start the server in RECOVERY mode (management API only, no mail),
#   3. apply the declarative plan with provision.sh (JMAP, idempotent),
#   4. restart normally via the exec'd command below.
# A store that already exists (RocksDB CURRENT file) skips straight to
# normal start — re-run provisioning by hand any time:
#   docker exec opensme-stalwart sh /provision.sh
set -euo pipefail

CONFIG=/etc/stalwart/config.json
STORE=/var/lib/stalwart

# Listener bind address. "[::]" is the right default on a dual-stack host
# (one socket for IPv4 and IPv6), but when the container has no IPv6 stack —
# host booted with ipv6.disable=1, or a daemon without IPv6 in the kernel —
# every [::] bind fails SILENTLY: stalwart stays up, writes no log line and
# serves no port at all, so the container is merely "unhealthy" with no
# explanation. Detect it and fall back to IPv4; STALWART_BIND overrides.
if [ -n "${STALWART_BIND:-}" ]; then
  bind_addr=$STALWART_BIND
  bind_why="from STALWART_BIND"
elif [ -e /proc/net/if_inet6 ]; then
  bind_addr="[::]"
  bind_why="dual-stack"
else
  bind_addr="0.0.0.0"
  bind_why="no IPv6 in this container"
fi
export STALWART_BIND="$bind_addr"
echo "[stalwart-entrypoint] Listeners will bind $bind_addr:25/143/465/587/993/8080 ($bind_why)"

# The tracer writes to /var/lib/stalwart/logs, but the image never creates
# that directory. A missing path means "no log sink" — not "no errors" — so
# keep the server silent-safe instead of undiagnosable.
mkdir -p "$STORE/logs" /etc/stalwart

printf '{"@type":"RocksDb","path":"%s"}' "$STORE" > "$CONFIG"

# On a COMPLETE store the recovery-admin pin becomes the permanent 'admin'
# account credential (verified on v1.2.1: basic auth admin:<pw> passes
# /api/account and /jmap in normal mode), so we carry it on every start —
# it doubles as the break-glass login and lets provision.sh re-run against
# a running server.
export STALWART_RECOVERY_ADMIN="admin:${STALWART_ADMIN_PASSWORD:?STALWART_ADMIN_PASSWORD must be set}"

if [ ! -f "$STORE/CURRENT" ]; then
  echo "[stalwart-entrypoint] empty store — first-boot provisioning in recovery mode"
  STALWART_RECOVERY_MODE=1 stalwart --config "$CONFIG" &
  pid=$!
  for _ in $(seq 60); do
    # Any HTTP answer from the management API (even 401) means it is up;
    # the root path responds during webui download while JMAP 404s.
    code=$(curl -s -o /dev/null -w '%{http_code}' -u "admin:${STALWART_ADMIN_PASSWORD}" http://127.0.0.1:8080/api/account || true)
    [ "$code" != "000" ] && [ -n "$code" ] && break
    kill -0 "$pid" 2>/dev/null || { echo "[stalwart-entrypoint] recovery server died" >&2; wait "$pid"; exit 1; }
    sleep 1
  done
  sh /provision.sh
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  echo "[stalwart-entrypoint] provisioning complete — starting normally"
fi

exec stalwart --config "$CONFIG"
