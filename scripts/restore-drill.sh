#!/usr/bin/env bash
# ═════════════════════════════════════════════════════════════════
# openSME — Restore drill (automated monthly restore-to-scratch, P6)
# ═════════════════════════════════════════════════════════════════
# "A backup you have never restored is a hypothesis." The e2e drill
# (tests/05-e2e/restore_drill.py) proves the round trip interactively
# against the live stack; this script makes the same proof CHEAP and
# SAFE enough to run monthly from a timer:
#
#   1. Guard  — the drill restores into a THROWAWAY Compose project
#               (RESTORE_DRILL_PROJECT, default opensme-restore-drill)
#               and mechanically REFUSES the production project
#               (opensme-compose). `--check-target` exposes just the
#               guard so the static gate can prove the refusal offline,
#               without docker.
#   2. Scratch isolation — a generated compose overlay renames the
#               fixed `container_name` (two projects cannot both own
#               `opensme-postgres`) and `!override`-detaches postgres
#               from the fleet network `opensme-net`, where its
#               postgres/pgbouncer/redis/memcached DNS aliases would
#               otherwise hijack live traffic. The drill postgres
#               talks to nobody but this drill. Needs docker compose
#               ≥ 2.24 (the `!override` tag).
#   3. Restore — feeds 'yes' to scripts/restore.sh (the operator's own
#               tooling — no second restore implementation), which
#               runs with RESTORE_NO_START=1: data only, no second
#               full stack fighting production for the host.
#   4. Marker  — the marker row planted by `--plant` (database
#               restore_drill, table drill) must come back BYTE-FOR-BYTE
#               from inside the restored dump — the same proof the e2e
#               drill makes (restore.sh line comment: "the e2e restore
#               drill verifies a marker row").
#   5. RTO/RPO — the run emits JSON (rto_seconds = restore start →
#               marker verified; rpo_seconds = drill start − backup
#               timestamp = the data-loss window that would have been
#               real) shaped like the status-page feed (scripts/
#               status_page.py component/check vocabulary), written to
#               --json (default backups/restore-drill.json) so it can
#               be published next to status.json.
#
# One-time setup (the timer calls only the plain drill):
#   ./scripts/restore-drill.sh --plant      # plant the marker row once;
#                                           # it then rides EVERY backup set
#   systemctl enable --now opensme-restore-drill.timer   # operator-installed
#                                           # (units documented in
#                                           # docs/backup-restore.md)
#
# Usage:
#   ./scripts/restore-drill.sh                       # drill the newest set
#   ./scripts/restore-drill.sh --backup-prefix 20250815_143022
#   ./scripts/restore-drill.sh --pg-only             # databases only
#   ./scripts/restore-drill.sh --json /var/www/status/restore-drill.json
#   ./scripts/restore-drill.sh --plant               # once, idempotent
#   ./scripts/restore-drill.sh --keep                # debug: keep scratch up
#   ./scripts/restore-drill.sh --check-target        # guard only, no docker
#   ./scripts/restore-drill.sh --selftest            # JSON contract, offline
#
# Exit codes: 0 = drill operational (marker verified byte-for-byte);
#             1 = anything else (the JSON says which check went red).
# ═════════════════════════════════════════════════════════════════
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

BACKUP_DIR="${BACKUP_DIR:-./backups}"

# The production Compose project — the one name the drill must never take.
PRODUCTION_PROJECT="opensme-compose"
# Scratch target: a throwaway project whose volumes/networks/containers are
# all project-prefixed and deleted after the drill.
DRILL_PROJECT="${RESTORE_DRILL_PROJECT:-opensme-restore-drill}"

DRILL_DB="restore_drill"
MARKER_STATE="${BACKUP_DIR}/restore-drill-marker.txt"
JSON_OUT="${RESTORE_DRILL_JSON:-${BACKUP_DIR}/restore-drill.json}"

PLANT=false
CHECK_TARGET=false
SELFTEST=false
KEEP=false
PG_ONLY=false
PREFIX=""
JSON_EXPLICIT=false

usage() {
  sed -n '2,60p' "${BASH_SOURCE[0]}" | grep -E '^#( |$)' | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --backup-prefix) PREFIX="$2"; shift 2 ;;
    --pg-only)       PG_ONLY=true; shift ;;
    --keep)          KEEP=true; shift ;;
    --plant)         PLANT=true; shift ;;
    --json)          JSON_OUT="$2"; JSON_EXPLICIT=true; shift 2 ;;
    --check-target)  CHECK_TARGET=true; shift ;;
    --selftest)      SELFTEST=true; shift ;;
    -h|--help)       usage; exit 0 ;;
    *) echo "restore-drill: unknown argument: $1 (try --help)" >&2; exit 1 ;;
  esac
done

# ── UTC helpers ────────────────────────────────
utc_now()     { date -u +'%Y-%m-%dT%H:%M:%SZ'; }
utc_now_epoch() { date -u +%s; }

# YYYYMMDD_HHMMSS (the restore.sh backup-prefix format) → UTC epoch.
backup_prefix_epoch() {
  local p="$1"
  case "$p" in
    [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9][0-9][0-9][0-9][0-9][0-9]) ;;
    *) return 1 ;;
  esac
  date -u -d "${p:0:4}-${p:4:2}-${p:6:2} ${p:9:2}:${p:11:2}:${p:13:2}" +%s
}

# ── RTO/RPO JSON (status-page vocabulary) ──────
# Components/checks + operational/degraded/down mirror scripts/status_page.py
# so the drill report can be published next to status.json and folded into
# the status feed without translation.
emit_result() {
  # $1 generated  $2 rto_seconds ("" → null)  $3 rpo_seconds ("" → null)
  # $4 marker_verified true|false  $5 backup_prefix  $6 mode
  # $7 restore_rc ("" if restore never ran)  $8 detail (failure note or "")
  local generated="$1" rto="$2" rpo="$3" verified="$4" prefix="$5" mode="$6" restore_rc="$7" detail="$8"

  local rto_json="null" rpo_json="null"
  [ -n "$rto" ] && rto_json="$rto"
  [ -n "$rpo" ] && rpo_json="$rpo"

  # worst-of-checks, exactly like scripts/status_page.py
  local status="operational"
  local restore_status="operational"
  if [ -n "$restore_rc" ] && [ "$restore_rc" -ne 0 ]; then
    restore_status="degraded"
    status="degraded"
  fi
  if [ "$verified" != "true" ]; then
    status="down"
  fi

  local marker_detail="byte-for-byte match with the planted marker"
  if [ "$verified" != "true" ]; then
    marker_detail="${detail:-marker row missing or diverged — the backup does not restore}"
  fi

  local json
  json=$(cat <<EOF
{
  "generated": "${generated}",
  "drill": "restore-to-scratch",
  "mode": "${mode}",
  "backup_prefix": "${prefix}",
  "scratch_project": "${DRILL_PROJECT}",
  "production_project_refused": "${PRODUCTION_PROJECT}",
  "rto_seconds": ${rto_json},
  "rpo_seconds": ${rpo_json},
  "marker_verified": ${verified},
  "status": "${status}",
  "components": [
    {
      "name": "restore-drill",
      "status": "${status}",
      "checks": [
        {
          "name": "scratch target",
          "status": "operational",
          "detail": "restored into Compose project '${DRILL_PROJECT}'; production project '${PRODUCTION_PROJECT}' refused by the guard"
        },
        {
          "name": "restore.sh exit",
          "status": "${restore_status}",
          "detail": "scripts/restore.sh (RESTORE_NO_START=1) exit code ${restore_rc:-not-run}"
        },
        {
          "name": "marker row",
          "status": "$([ "$verified" = "true" ] && echo operational || echo down)",
          "detail": "${marker_detail}"
        }
      ]
    }
  ]
}
EOF
)
  printf '%s\n' "$json"
  if [ "$SELFTEST" != "true" ] || [ "$JSON_EXPLICIT" = "true" ]; then
    mkdir -p "$(dirname "$JSON_OUT")"
    printf '%s\n' "$json" > "${JSON_OUT}.tmp"
    mv "${JSON_OUT}.tmp" "$JSON_OUT"
  fi
}

fail() {
  echo "✗ restore-drill: $*" >&2
  exit 1
}

# ── Scratch-target guard ───────────────────────
# Runs BEFORE any docker contact. `--check-target` makes the static gate
# (tests/00-static/check_restore_drill.py) prove the refusal offline: a
# drill that CAN take the production project name is a monthly safety
# exercise that can become the disaster itself.
check_target() {
  if [ -z "$DRILL_PROJECT" ]; then
    echo "✗ REFUSING: scratch target is empty — keep the default" \
         "RESTORE_DRILL_PROJECT=${PRODUCTION_PROJECT/-compose/-restore-drill}" \
         "or name another throwaway project" >&2
    return 1
  fi
  case "$DRILL_PROJECT" in
    *[!A-Za-z0-9._-]*)
      echo "✗ REFUSING: scratch target '${DRILL_PROJECT}' contains characters" \
           "outside [A-Za-z0-9._-] — it becomes Compose project / volume names" >&2
      return 1
      ;;
  esac
  if [ "$DRILL_PROJECT" = "$PRODUCTION_PROJECT" ]; then
    echo "✗ REFUSING: '${DRILL_PROJECT}' is the PRODUCTION Compose project." \
         "The restore drill must never target production — it drops into the" \
         "same volumes/container names the live stack owns." \
         "Keep RESTORE_DRILL_PROJECT=${PRODUCTION_PROJECT/-compose/-restore-drill}" \
         "(the default) or pick another throwaway name." >&2
    return 1
  fi
  return 0
}

if [ "$CHECK_TARGET" = true ]; then
  if check_target; then
    echo "✓ scratch target '${DRILL_PROJECT}' is safe" \
         "(production project '${PRODUCTION_PROJECT}' is refused by the guard)"
    exit 0
  fi
  exit 1
fi

if [ "$SELFTEST" = true ]; then
  # Exercise the real emitter, offline: the exact JSON a drill run emits,
  # with canned RTO/RPO. tests/00-static/check_restore_drill.py parses this.
  emit_result "$(utc_now)" 214 9000 true "19700101_000000" "selftest" 0 ""
  exit 0
fi

# ── Scratch isolation overlay ──────────────────
# docker compose ≥ 2.24 understands !override. Two things MUST be replaced
# for a second project on the same host, both impossible from env vars:
#   * container_name — the base file pins `opensme-postgres`; two projects
#     cannot both own that container name.
#   * networks — postgres joins the fixed-name fleet network `opensme-net`
#     with the postgres/pgbouncer/redis/memcached DNS aliases; a second
#     container with the same aliases would hijack live traffic. The drill
#     postgres gets its own project-scoped bridge and no fleet contact.
scratch_overlay() {
  cat <<EOF
# Generated by scripts/restore-drill.sh — scratch isolation for the
# '${DRILL_PROJECT}' drill project (never committed, throwaway).
services:
  postgres:
    container_name: ${DRILL_PROJECT}-postgres
    restart: "no"
    networks: !override
      drill-scratch-net:
        aliases:
          - postgres
networks:
  drill-scratch-net:
    driver: bridge
EOF
}

# ── Marker: plant once, verify forever ─────────
# The marker is a dedicated one-row database that rides INSIDE every backup
# set after planting; verifying it byte-for-byte after the restore proves
# the whole backup → (possibly encrypted) → restore round trip, exactly the
# proof the e2e drill makes interactively.
plant_marker() {
  local cid ts value
  cid=$(docker ps -q \
          --filter "label=com.docker.compose.project=${PRODUCTION_PROJECT}" \
          --filter "name=postgres" | head -n 1)
  [ -n "$cid" ] || fail "production postgres container not running — start the stack before --plant"

  ts=$(utc_now)
  value="restore-drill marker ${ts}"

  if ! docker exec -i "$cid" psql -U "${POSTGRES_USER:-opensme}" -d postgres \
        -Atc "SELECT 1 FROM pg_database WHERE datname='${DRILL_DB}'" | grep -q 1; then
    docker exec -i "$cid" psql -U "${POSTGRES_USER:-opensme}" -d postgres \
      -c "CREATE DATABASE ${DRILL_DB}" >/dev/null
    echo "   → created database ${DRILL_DB}"
  fi
  docker exec -i "$cid" psql -U "${POSTGRES_USER:-opensme}" -d "$DRILL_DB" \
    -v ON_ERROR_STOP=1 \
    -c "CREATE TABLE IF NOT EXISTS drill (note text NOT NULL)" \
    -c "TRUNCATE drill" \
    -c "INSERT INTO drill (note) VALUES ('${value}')" >/dev/null

  mkdir -p "$BACKUP_DIR"
  local old_umask
  old_umask=$(umask)
  umask 077
  printf '%s\n' "$value" > "$MARKER_STATE"
  umask "$old_umask"

  echo "✓ marker planted — it now rides every backup set:"
  echo "    ${value}"
  echo "  (state: ${MARKER_STATE}; the drill compares the restored row to it byte-for-byte)"
}

if [ "$PLANT" = true ]; then
  check_target || exit 1
  plant_marker
  exit 0
fi

# ── Preflight ──────────────────────────────────
check_target || exit 1
command -v docker >/dev/null 2>&1 || fail "docker not available — the drill drives the real restore path"
[ -d "$BACKUP_DIR" ] || fail "no backup directory: ${BACKUP_DIR} (run scripts/backup.sh first)"
[ -f "$MARKER_STATE" ] || fail "no marker state at ${MARKER_STATE} — run 'scripts/restore-drill.sh --plant' once; the marker row must be INSIDE the backup set to prove the round trip"
EXPECTED_MARKER=$(head -n 1 "$MARKER_STATE")
[ -n "$EXPECTED_MARKER" ] || fail "marker state file is empty: ${MARKER_STATE}"

if [ -z "$PREFIX" ]; then
  PREFIX=$(find "$BACKUP_DIR" -maxdepth 1 -type f \
             \( -name 'postgres_*_*.sql.gz' -o -name 'postgres_*_*.sql.gz.enc' \) \
             2>/dev/null \
           | grep -o '[0-9]\{8\}_[0-9]\{6\}' | sort -u | tail -n 1) || true
fi
[ -n "$PREFIX" ] || fail "no backup set in ${BACKUP_DIR} — run scripts/backup.sh first (or pass --backup-prefix <ts>)"

set +e
PG_BASE="${BACKUP_DIR}/postgres_${PREFIX}"
ls "${PG_BASE}.sql.gz" "${PG_BASE}.sql.gz.enc" >/dev/null 2>&1
PG_ART_RC=$?
set -e
[ "$PG_ART_RC" -eq 0 ] || fail "no PostgreSQL artifact for prefix ${PREFIX} (looked for ${PG_BASE}.sql.gz[.enc])"

echo "📦 openSME restore drill (P6)"
echo "   scratch project : ${DRILL_PROJECT}  (production '${PRODUCTION_PROJECT}' refused)"
echo "   backup prefix   : ${PREFIX}"
echo "   scope           : $([ "$PG_ONLY" = true ] && echo 'PostgreSQL only' || echo 'PostgreSQL + volumes + traefik ACME')"
echo "   marker          : ${EXPECTED_MARKER}"
echo ""

# ── Restore into the scratch project ───────────
OVERLAY_DIR=$(mktemp -d "${TMPDIR:-/tmp}/opensme-restore-drill.XXXXXX")
OVERLAY="${OVERLAY_DIR}/restore-drill-scratch.yml"
scratch_overlay > "$OVERLAY"

# The overlay travels with the drill's own compose context; the project name
# namespaces every container/volume/network the restore creates. restore.sh
# itself exports the same COMPOSE_FILE default when the env leaves it unset.
export COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml}:${OVERLAY}"
export COMPOSE_PROJECT_NAME="$DRILL_PROJECT"

DRILL_START=$(utc_now_epoch)

echo "▶ restoring (RTO clock started)..."
RESTORE_ARGS=("$PREFIX")
if [ "$PG_ONLY" = true ]; then RESTORE_ARGS+=("--pg-only"); fi

# restore.sh answers its own confirm prompt from stdin ('yes'); whether the
# restore WORKED is data (the marker row below), not exit codes — but the
# exit code still feeds the JSON ('restore.sh exit' check, worst-of).
set +e
printf 'yes\n' | RESTORE_NO_START=1 bash scripts/restore.sh "${RESTORE_ARGS[@]}"
pipe_status=( "${PIPESTATUS[@]}" )
set -e
RESTORE_RC="${pipe_status[1]}"

# ── Verify the marker row ──────────────────────
# restore.sh started the SCRATCH postgres for the dump and, with
# RESTORE_NO_START=1, left it running. Whether the restore WORKED is data,
# not exit codes — the marker row is the verdict (same philosophy as
# restore.sh's own psql error tolerance).
echo "▶ verifying marker row in database ${DRILL_DB}..."
GOT_MARKER=""
for i in $(seq 1 30); do
  docker compose exec -T postgres pg_isready -U "${POSTGRES_USER:-opensme}" >/dev/null 2>&1 && break
  [ "$i" = 30 ] && echo "   ✗ drill postgres never became ready" >&2
  [ "$i" = 30 ] && break
  sleep 2
done
if docker compose exec -T postgres pg_isready -U "${POSTGRES_USER:-opensme}" >/dev/null 2>&1; then
  GOT_MARKER=$(docker compose exec -T postgres \
                 psql -U "${POSTGRES_USER:-opensme}" -d "$DRILL_DB" \
                 -Atc "SELECT note FROM drill LIMIT 1" 2>/dev/null || true)
fi

VERIFIED="false"
if [ -n "$GOT_MARKER" ] && [ "$GOT_MARKER" = "$EXPECTED_MARKER" ]; then
  VERIFIED="true"
fi

DRILL_END=$(utc_now_epoch)
RTO=$(( DRILL_END - DRILL_START ))
RPO=""
if BACKUP_EPOCH=$(backup_prefix_epoch "$PREFIX"); then
  RPO=$(( DRILL_START - BACKUP_EPOCH ))
  if [ "$RPO" -lt 0 ]; then
    RPO=0   # future-dated prefix = clock skew, not negative data loss
  fi
fi

# ── Teardown (scratch volumes are throwaway) ───
if [ "$KEEP" = true ]; then
  echo "⏸ --keep — scratch project '${DRILL_PROJECT}' left running for inspection"
else
  docker compose down -v --remove-orphans >/dev/null 2>&1 || true
  # restore.sh creates volumes OUTSIDE compose too (docker volume create +
  # docker run tar); down -v never sees those, so remove every drill-volume
  # by its project prefix.
  for vol in $(docker volume ls -q --filter "name=${DRILL_PROJECT}_" 2>/dev/null); do
    docker volume rm "$vol" >/dev/null 2>&1 || true
  done
  rm -rf "$OVERLAY_DIR"
  echo "🧹 scratch project '${DRILL_PROJECT}' removed (containers, volumes, overlay)"
fi

# ── Verdict ────────────────────────────────────
DETAIL=""
if [ "$VERIFIED" != "true" ]; then
  DETAIL="restored marker row: '${GOT_MARKER:-<empty>}' ≠ planted '${EXPECTED_MARKER}'"
  echo "✗ MARKER NOT RESTORED — ${DETAIL}" >&2
fi
emit_result "$(utc_now)" "$RTO" "$RPO" "$VERIFIED" "$PREFIX" "drill" "$RESTORE_RC" "$DETAIL"

if [ "$VERIFIED" = "true" ] && [ "$RESTORE_RC" -eq 0 ]; then
  echo "✅ drill OPERATIONAL — RTO ${RTO}s, RPO ${RPO}s (backup was $(( RPO / 3600 ))h $(( (RPO % 3600) / 60 ))m old)"
  echo "   JSON → ${JSON_OUT} (status-page vocabulary, scripts/status_page.py)"
  exit 0
elif [ "$VERIFIED" = "true" ]; then
  echo "⚠ drill DEGRADED — marker verified but restore.sh exited ${RESTORE_RC}"
  echo "   JSON → ${JSON_OUT}"
  exit 1
else
  echo "✗ drill DOWN — ${DETAIL}"
  echo "   JSON → ${JSON_OUT}"
  exit 1
fi
