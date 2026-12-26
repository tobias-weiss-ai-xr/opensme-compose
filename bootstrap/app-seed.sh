#!/usr/bin/env bash
# ── openSME — App-level sandbox seeds ─────────────────────────────
# Seeds meaningful demo content into the data-bearing app surfaces that
# the identity/content bootstraps (bootstrap.sh, provision-demo-users.sh,
# seed-deploy.sh, survey-deploy.sh, calendar-setup.sh) do NOT cover:
#
#   opencloud      welcome + team docs into the admin's file space
#   invoice-ninja  vendor DemoSeeder (demo customer, quote, invoice)
#   notes          one demo doc via the impress-backend ORM shell
#
# Every seeder is IDEMPOTENT and degrades gracefully: if the target
# service is not running (demo profile does not include all apps), the
# seeder prints a WARN and returns 0 — a partial stack is a supported
# sandbox shape, not an error.
#
# Usage:
#   ./bootstrap/app-seed.sh                 # all surfaces, graceful
#   ./bootstrap/app-seed.sh --only opencloud
#   ./bootstrap/app-seed.sh --only opencloud,invoice-ninja,notes
#
# Compose invocation: the same label-chain contract as scripts/demo.sh —
# base file + explicit --profile per gated service, --env-file .env.
# ──────────────────────────────────────────────────────────────────
set -euo pipefail

BLUE='\033[0;34m'; GREEN='\033[0;32m'; YELLOW='\033[0;33m'; RED='\033[0;31m'; NC='\033[0m'
info() { echo -e "${BLUE}[INFO]${NC} $1"; }
ok()   { echo -e "${GREEN}[OK]${NC}   $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()  { echo -e "${RED}[ERR]${NC}  $1"; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

COMPOSE=(docker compose --env-file .env -f docker-compose.yml)
ONLY=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --only) ONLY="${2:-}"; shift 2;;
    --help|-h)
      sed -n '2,25p' "${BASH_SOURCE[0]}"; exit 0;;
    *) err "unknown flag: $1 (try --help)"; exit 2;;
  esac
done

want() { [[ -z "$ONLY" ]] || [[ ",$ONLY," == *",$1,"* ]]; }
running() { docker ps --format '{{.Names}}' | grep -qx "$1"; }

# ── 1. openCloud: seed files ──────────────────────────────────────
seed_opencloud() {
  local ctr="opensme-opencloud"
  if ! running "$ctr"; then
    warn "opencloud not running — skipping file seed"
    return 0
  fi
  # OC_BASE_DATA_PATH=/var/lib/opencloud (opencloud/opencloud.yml); the
  # demo file drop lands in the admin's home so the Files tile shows
  # content on first login. Idempotent: seed marker dir checked first.
  if docker exec "$ctr" sh -c 'test -f /var/lib/opencloud/data/.opensme-seeded' 2>/dev/null; then
    ok "opencloud: already seeded (marker present)"
    return 0
  fi
  local dest="opensme-opencloud:/var/lib/opencloud/data/opensme-seed"
  docker exec "$ctr" mkdir -p /var/lib/opencloud/data/opensme-seed
  for f in bootstrap/seed-content/*.md; do
    docker cp "$f" "$dest/$(basename "$f")"
  done
  docker exec "$ctr" sh -c 'touch /var/lib/opencloud/data/.opensme-seeded'
  ok "opencloud: $(ls bootstrap/seed-content/*.md | wc -l) seed docs in opensme-seed/"
}

# ── 2. Invoice Ninja: vendor demo data ───────────────────────────
seed_invoice_ninja() {
  local ctr="opensme-invoiceninja"
  if ! running "$ctr"; then
    warn "invoice-ninja not running — skipping demo-data seed"
    return 0
  fi
  # Invoice Ninja v5 ships database/seeders/DemoSeeder.php (customers,
  # quotes, invoices, vendors, tasks). Guard on class existence so a
  # future image without it degrades instead of breaking.
  if ! docker exec "$ctr" sh -c 'test -f database/seeders/DemoSeeder.php' 2>/dev/null; then
    warn "invoice-ninja image has no DemoSeeder — skipping"
    return 0
  fi
  docker exec -u www-data "$ctr" php artisan db:seed --class=DemoSeeder --force >/dev/null 2>&1 \
    && ok "invoice-ninja: vendor DemoSeeder applied (demo customer + invoice)" \
    || warn "invoice-ninja DemoSeeder failed (already seeded or DB locked?) — check: docker exec -u www-data $ctr php artisan db:seed --class=DemoSeeder --force"
}

# ── 3. Notes: one demo doc ───────────────────────────────────────
seed_notes() {
  local ctr="opensme-notes-backend"
  if ! running "$ctr"; then
    warn "notes not running — skipping doc seed"
    return 0
  fi
  # laSuite impress-backend: Django ORM shell. Idempotency via a
  # marker-free title lookup; a missing model just warns (upstream may
  # have moved the schema — the surface stays demo-usable via the UI).
  docker exec "$ctr" python manage.py shell -c "
from impress.documents.models import Document
if not Document.objects.filter(title='Willkommen bei openSME').exists():
    Document.objects.create(title='Willkommen bei openSME')
print('notes seed ok')
" >/dev/null 2>&1 \
    && ok "notes: demo doc 'Willkommen bei openSME' present" \
    || warn "notes ORM seed skipped (schema drift?) — create the doc via the Notes tile UI"
}

# ── Run ──────────────────────────────────────────────────────────
failed=0
declare -A SEEDERS=(
  [opencloud]=seed_opencloud
  [invoice-ninja]=seed_invoice_ninja
  [notes]=seed_notes
)
for name in opencloud invoice-ninja notes; do
  if want "$name"; then
    "${SEEDERS[$name]}" || failed=1
  fi
done

if [[ $failed -ne 0 ]]; then
  err "one or more seeders errored unexpectedly (warnings above)"
  exit 1
fi
ok "app seeds complete"
