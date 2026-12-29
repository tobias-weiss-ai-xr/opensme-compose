#!/usr/bin/env bash
# check_dev_agent.sh — container-level checks for the dev-maintenance-bot
# (layer 3 / task "tests/02-container run.sh"). Requires a running stack with
# the dev-agent overlay enabled:
#   COMPOSE_FILE="docker-compose.yml:monitoring/dev-agent.yml"
#   COMPOSE_PROFILES="maintenance" (the bot service is profile-gated)
# Checks: image build, entrypoint, one-shot run, /healthz, evidence endpoint.
set -euo pipefail
cd "$(dirname "$0")/../.."

IMAGE="${DEV_MAINTENANCE_BOT_IMAGE:-opensme-dev-maintenance-bot:latest}"
CONTAINER="opensme-dev-maintenance-bot"
ok=1
fail() { echo "  ❌ $1"; ok=0; }
pass() { echo "  ✅ $1"; }

echo "── dev-maintenance-bot container checks ──"

# 0. Resolve the state volume (T-446, DA-1 follow-up 1)
#
# The bot's persisted state (history/evidence, the HITL audit trail) lives in
# a compose named volume, and compose prefixes named volumes with the project
# name (scripts/backup.sh resolves the same way). This script used to hardcode
# the unprefixed name, which never matched the real volume: `docker run -v`
# silently auto-creates a missing volume as EMPTY, so every check below
# passed while reading throwaway state.
#
# Resolution order:
#   1. DEV_AGENT_STATE_VOL     explicit override (custom project name)
#   2. docker compose config   the volume the dev-maintenance-bot service
#                              actually mounts at /var/lib/opensme
#   3. project-prefixed        ${COMPOSE_PROJECT_NAME:-opensme-compose}
#      default                 prefix + the volume name (informational line
#                              when compose config is unavailable)
#
# Print the volume name compose creates for the dev-maintenance-bot service:
# read the service volumes entry mounted at /var/lib/opensme, then map its
# logical (unprefixed) source to the real project-prefixed name from the
# top-level volumes map. Empty output + non-zero exit when compose config is
# unavailable or the entry is missing.
compose_state_vol() {
  docker compose -f docker-compose.yml -f monitoring/dev-agent.yml \
    --profile maintenance config --format json 2>/dev/null | python3 -c '
import json, sys

try:
    doc = json.load(sys.stdin)
except Exception:
    sys.exit(1)
svc = (doc.get("services") or {}).get("dev-maintenance-bot") or {}
volumes = doc.get("volumes") or {}
for v in svc.get("volumes") or []:
    if not isinstance(v, dict):
        continue
    if v.get("target") == "/var/lib/opensme" and v.get("source"):
        source = v["source"]
        print(volumes.get(source, {}).get("name") or source)
        sys.exit(0)
sys.exit(1)
'
}

STATE_VOL=""
if [ -n "${DEV_AGENT_STATE_VOL:-}" ]; then
  STATE_VOL="$DEV_AGENT_STATE_VOL"
  echo "  ℹ state volume: $STATE_VOL (DEV_AGENT_STATE_VOL override)"
elif STATE_VOL="$(compose_state_vol)" && [ -n "$STATE_VOL" ]; then
  echo "  ℹ state volume: $STATE_VOL (resolved via docker compose config)"
else
  STATE_VOL="${COMPOSE_PROJECT_NAME:-opensme-compose}_dev-maintenance-bot-state"
  echo "  ℹ docker compose config unavailable; falling back to the"
  echo "    project-prefixed default: $STATE_VOL"
  echo "    (set DEV_AGENT_STATE_VOL to pin the real volume name)"
fi

# The resolved volume must already EXIST: docker run -v would silently
# auto-create a missing volume as EMPTY and mask a renamed or missing state
# volume, making every check below pass against throwaway state. Fail loudly
# with an actionable message instead.
if ! docker volume inspect "$STATE_VOL" >/dev/null 2>&1; then
  echo "  ❌ state volume '$STATE_VOL' does not exist" >&2
  echo "     docker run -v would auto-create an EMPTY volume and mask the" >&2
  echo "     bot's real state: refusing to run the checks blind." >&2
  echo "     Fix: start the stack with the maintenance profile so compose" >&2
  echo "     creates the volume, e.g." >&2
  echo "       COMPOSE_FILE=docker-compose.yml:monitoring/dev-agent.yml \\" >&2
  echo "       COMPOSE_PROFILES=maintenance docker compose up -d dev-maintenance-bot" >&2
  echo "     or export DEV_AGENT_STATE_VOL with the real name" >&2
  echo "     (docker volume ls | grep dev-maintenance-bot-state)." >&2
  exit 1
fi
pass "state volume $STATE_VOL exists"

# 1. Image exists (build if missing)
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "  ℹ building image (missing locally)"
  docker build -f opensme-dev-agent/Dockerfile -t "$IMAGE" . >/dev/null
fi
pass "image $IMAGE present"

# 2. Entrypoint + one-shot run against the real docker socket
docker run --rm --name "$CONTAINER-check" \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v "$STATE_VOL:/var/lib/opensme" \
  "$IMAGE" -once >/dev/null 2>&1 || fail "one-shot run exited non-zero"
pass "one-shot reconcile ran cleanly"

# 3. Health endpoint in serve mode
cid=$(docker run -d --name "$CONTAINER-serve" \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v "$STATE_VOL:/var/lib/opensme" \
  "$IMAGE" -serve)
trap 'docker rm -f "$CONTAINER-serve" >/dev/null 2>&1 || true' EXIT
sleep 2
curl -fs "http://$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$cid"):8082/healthz" \
  | grep -q '"ok"' && pass "GET /healthz → ok" || fail "GET /healthz did not return ok"

# 4. Evidence endpoint lists strips/heals (may be empty, must be JSON array)
curl -fs "http://$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$cid"):8082/evidence" \
  | python3 -c 'import json,sys; json.load(sys.stdin)' \
  && pass "GET /evidence returns JSON" || fail "GET /evidence invalid"

docker rm -f "$CONTAINER-serve" >/dev/null 2>&1 || true

if [ "$ok" = 1 ]; then
  echo "✅ dev-maintenance-bot container checks: ALL PASS"
else
  echo "❌ dev-maintenance-bot container checks: FAILURES" >&2
  exit 1
fi
