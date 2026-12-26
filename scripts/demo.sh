#!/usr/bin/env bash
# ── openSME — Demo Launcher ─────────────
# One-command setup for demo / local development.
# Requires: Docker + Docker Compose (v2).
# Starts: Portal, PostgreSQL, Redis, Memcached, Zitadel, OpenCloud.
# Skips: PgBouncer, World-Office, Stalwart, SOGo (too heavy for demo).
#
# Usage:
#   ./scripts/demo.sh                    # first run (creates .env)
#   ./scripts/demo.sh --force-env        # regenerate .env with new passwords
#   ./scripts/demo.sh --with-demo-users  # provision 13 demo users after stack boot
#   ./scripts/demo.sh --with-bpmn        # deploy sample BPMN workflows
#   ./scripts/demo.sh --with-seed-content # show seed content location
#   ./scripts/demo.sh --all-demo         # full demo: users + BPMN + seed content hint
#   ./scripts/demo.sh --help, -h         # show this help message
#   Combinable: ./scripts/demo.sh --with-demo-users --with-bpmn
#
# Services accessible at http://localhost:8080 (Portal only).
# Zitadel and OpenCloud are routed through Traefik on localhost.
# For a public demo with real HTTPS, see scripts/demo-live.sh.
# ═══════════════════════════════════════════════

set -euo pipefail

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

info()  { echo -e "${BLUE}[INFO]${NC} $1"; }
ok()    { echo -e "${GREEN}[OK]${NC}   $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()   { echo -e "${RED}[ERR]${NC}  $1"; }

# ── Parse flags FIRST so --help works ──────────
FORCE_ENV=false
WITH_DEMO_USERS=false
WITH_BPMN=false
WITH_SEED_CONTENT=false
WITH_APP_SEEDS=false

for arg in "$@"; do
  case "$arg" in
    --help|-h)
      echo "Usage: ./scripts/demo.sh [OPTIONS]"
      echo ""
      echo "Options:"
      echo "  --force-env         Regenerate .env with new passwords"
      echo "  --with-demo-users   Provision 13 demo users after stack is ready"
      echo "  --with-bpmn         Deploy sample BPMN workflows (if engine active)"
      echo "  --with-seed-content  Show seed content location hint"
      echo "  --with-app-seeds    Seed app content (opencloud files, invoice demo data, notes doc)"
      echo "  --all-demo          All of the above (users + BPMN + seed content + app seeds)"
      echo "  --help, -h          Show this help message"
      exit 0
      ;;
    --force-env)         FORCE_ENV=true;;
    --with-demo-users)   WITH_DEMO_USERS=true;;
    --with-bpmn)         WITH_BPMN=true;;
    --with-seed-content)  WITH_SEED_CONTENT=true;;
    --with-app-seeds)     WITH_APP_SEEDS=true;;
    --all-demo)           WITH_DEMO_USERS=true; WITH_BPMN=true; WITH_SEED_CONTENT=true; WITH_APP_SEEDS=true;;
  esac
done

# ── Prerequisites ─────────────────────────────
info "Checking prerequisites..."

if ! command -v docker &>/dev/null; then
  err "Docker not found. Install Docker first: https://docs.docker.com/engine/install/"
  exit 1
fi

if ! docker compose version &>/dev/null; then
  err "Docker Compose v2 not found. Install: https://docs.docker.com/compose/install/"
  exit 1
fi

DOCKER_VERSION=$(docker --version | grep -oP '\d+\.\d+' | head -1)
COMPOSE_VERSION=$(docker compose version --short 2>/dev/null || echo "unknown")
info "Docker ${DOCKER_VERSION}, Compose ${COMPOSE_VERSION}"

# ── Check RAM ─────────────────────────────────
TOTAL_RAM_KB=$(grep MemTotal /proc/meminfo 2>/dev/null | awk '{print $2}' || echo "0")
TOTAL_RAM_GB=$((TOTAL_RAM_KB / 1024 / 1024))
if [ "$TOTAL_RAM_GB" -gt 0 ] && [ "$TOTAL_RAM_GB" -lt 4 ]; then
  warn "Only ${TOTAL_RAM_GB} GB RAM detected. 4 GB minimum recommended."
  warn "The demo may run slowly or fail."
fi

# ── Determine project root ────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

# ── Generate .env if not exists ───────────────
# Random password generator (needed by the generation block below AND the
# upgrade-append block — must be defined unconditionally)
# openssl rand -base64 is ~1/600 likely to produce a digit-less string, which
# Zitadel's setup REJECTS (password complexity policy: HasNumber) — CI hit
# `migration failed … HasNumber` once. Guarantee at least one digit so boot
# is deterministic.
pw() { local p; p=$(openssl rand -base64 24 | tr -d '\n'); case "$p" in *[0-9]*) ;; *) p="${p}9" ;; esac; printf '%s' "$p"; }

if [[ "$FORCE_ENV" == true ]] || [[ ! -f .env ]]; then
  info "Generating .env with random passwords..."

  # Generate Traefik dashboard password and hash — Traefik basicauth
  # requires 'user:hash'; openssl emits the bare hash.
  TRAEFIK_PASS=$(pw)
  TRAEFIK_HASH="admin:$(printf '%s' "$TRAEFIK_PASS" | openssl passwd -apr1 -stdin 2>/dev/null || true)"
  # Compose interpolates $ inside .env values — escape $ → $$ so the
  # apr1 hash ($apr1$salt$hash) survives; compose unescapes it again
  # when injecting the variable into containers.
  TRAEFIK_HASH_ESC=${TRAEFIK_HASH//\$/\$\$}

  # Write to a temp file first, then move into place — a failed generation
  # must not leave a truncated .env that poisons subsequent runs
  # ("using existing .env" would then boot with compose defaults).
  env_tmp=$(mktemp)
  cat > "$env_tmp" <<ENVEOF
# openSME — Local Demo Configuration
OPENSME_DOMAIN=opensme.local
OPENCLOUD_DOMAIN=cloud.opensme.local
ZITADEL_DOMAIN=auth.opensme.local
# The portal operator (info/warn intercom banners, admin surfaces) is the
# seeded IdP admin human user — 273d8c2 gated banner posting behind
# PORTAL_ADMIN_EMAILS, and the demo must ship WITH its operator configured,
# not with an empty admin set (the realtime e2e journey posts kind=info).
PORTAL_ADMIN_EMAILS=admin@auth.opensme.local
# SSE event stream (portal + events-gateway). Compose shell-env wins over
# .env, so an explicit value here only guards recreates from processes
# WITHOUT the var (journey scripts with scrubbed environments) — the
# realtime e2e journey must never depend on ambient shell state.
EVENTS_ENABLED=${EVENTS_ENABLED:-1}
IDP_URL=https://auth.opensme.local
PORTAL_DOMAIN=portal.opensme.local
MAIL_DOMAIN=mail.opensme.local
SOGO_DOMAIN=webmail.opensme.local
WORLD_OFFICE_DOMAIN=office.opensme.local

# Random passwords
POSTGRES_PASSWORD=$(pw)
# redis:// URL-safe BY CONSTRUCTION: pw() base64 can contain '/' and break
# the REDIS_URL authority split (redis://:pw@redis:6379) — a URL-hostile
# password made redis::Client::open fail and silently disabled the event bus
# (SSE 204) on ~39% of CI boots. Hex has no URL-hostile characters.
REDIS_PASSWORD=$(openssl rand -hex 24)
ZITADEL_DB_PASSWORD=$(pw)
SOGO_DB_PASSWORD=$(pw)
ZITADEL_ADMIN_PASSWORD=$(pw)
OC_ADMIN_PASSWORD=$(pw)
OC_OIDC_CLIENT_SECRET=$(pw)
OC_S3_SECRET_KEY=$(pw)
# Shared JWT signer across opencloud + the worldoffice-collaboration
# sidecar and docserver (>= 32 chars — pw() base64s 24 bytes).
OC_JWT_SECRET=$(pw)
NOSDESK_DB_PASSWORD=$(pw)
NOSDESK_JWT_SECRET=$(pw)
NOSDESK_MFA_KEK=$(openssl rand -hex 32)
# Secondary per-service DB passwords (hex: embedded in postgres:// URLs).
# Populating them here keeps the postgres container free of the
# ${VAR:-CHANGEME_*} compose fallbacks that the hygiene journey flags.
CASDOOR_DB_PASSWORD=$(openssl rand -hex 24)
SYNAPSE_DB_PASSWORD=$(openssl rand -hex 24)
PAPERLESS_DB_PASSWORD=$(openssl rand -hex 24)
INVOICENINJA_DB_PASSWORD=$(openssl rand -hex 24)
NOTES_DB_PASSWORD=$(openssl rand -hex 24)
CAMUNDA_DB_PASSWORD=$(openssl rand -hex 24)

# Zitadel login v2 UI session-cookie signer (>= 32 chars enforced upstream)
LOGIN_SESSION_COOKIE_SECRET=$(openssl rand -base64 32)

# Portal OIDC RP — non-empty placeholders: compose guards these with a
# fail-closed required-var interpolation, so the FIRST `docker compose up`
# (before the IdP is up) would fail on an empty value. zitadel-client.sh
# --app portal below overwrites them with the Zitadel-minted client
# id/secret once the IdP is healthy.
PORTAL_OIDC_CLIENT_ID=$(pw)
PORTAL_OIDC_CLIENT_SECRET=$(pw)

# Video consultation (vc-livekit, profile "vc" — not started by the demo,
# but compose interpolates every service regardless of profile). Both are
# fail-closed required-variable guards, so a missing value aborts the FIRST
# `docker compose up` before any container starts.
LIVEKIT_API_SECRET=$(pw)
# Loopback: the demo edge and browser are on the same host. A public
# deployment sets the host's public IP here (see docs/vc.md).
VC_PUBLIC_IP=127.0.0.1

# Traefik dashboard
TRAEFIK_USERS=${TRAEFIK_HASH_ESC}

LOG_LEVEL=debug
LOG_PRETTY=true
ENVEOF
  mv "$env_tmp" .env
  ok ".env created with random passwords"
else
  info "Using existing .env"
fi

# ── Keep .env complete across upgrades ────────
# New required variables introduced after an .env was generated are
# appended with a fresh random value instead of failing the boot.
if ! grep -q '^REDIS_PASSWORD=' .env; then
  printf '\nREDIS_PASSWORD=%s\n' "$(pw)" >> .env
  ok "Appended REDIS_PASSWORD to existing .env (new required var)"
fi
# hex, not base64: NOSDESK_DB_PASSWORD is embedded in a postgres:// URL —
# base64 '/' and '+' would break URL parsing
if ! grep -q '^NOSDESK_DB_PASSWORD=' .env; then
  printf 'NOSDESK_DB_PASSWORD=%s\n' "$(openssl rand -hex 24)" >> .env
  ok "Appended NOSDESK_DB_PASSWORD to existing .env (new required var)"
fi
# Secondary per-service DB passwords (hex, embedded in postgres:// URLs).
# Filling them on upgrade keeps the postgres container free of the
# ${VAR:-CHANGEME_*} compose fallbacks the hygiene journey flags.
for _dbvar in CASDOOR_DB_PASSWORD SYNAPSE_DB_PASSWORD PAPERLESS_DB_PASSWORD \
              INVOICENINJA_DB_PASSWORD NOTES_DB_PASSWORD CAMUNDA_DB_PASSWORD; do
  if ! grep -q "^${_dbvar}=" .env; then
    printf '%s=%s\n' "$_dbvar" "$(openssl rand -hex 24)" >> .env
    ok "Appended ${_dbvar} to existing .env (new required var)"
  fi
done
if ! grep -q '^NOSDESK_JWT_SECRET=' .env; then
  printf 'NOSDESK_JWT_SECRET=%s\n' "$(pw)" >> .env
  ok "Appended NOSDESK_JWT_SECRET to existing .env (new required var)"
fi
if ! grep -q '^NOSDESK_MFA_KEK=' .env; then
  printf 'NOSDESK_MFA_KEK=%s\n' "$(openssl rand -hex 32)" >> .env
  ok "Appended NOSDESK_MFA_KEK to existing .env (new required var)"
fi
# Older .env files stored a bare apr1 hash; Traefik basicauth needs
# 'user:hash' — regenerate so the dashboard is actually usable.
# OpenCloud <-> Zitadel OIDC client secret. scripts/zitadel-client.sh replaces
# this with the Zitadel-issued secret on the first boot that registers the
# persistent OIDC client; keeping it present prevents the CHANGEME fallback.
if ! grep -q '^OC_OIDC_CLIENT_SECRET=' .env; then
  printf '\nOC_OIDC_CLIENT_SECRET=%s\n' "$(pw)" >> .env
  ok "Appended OC_OIDC_CLIENT_SECRET to existing .env (new required var)"
fi

TU_VAL=$(grep -m1 '^TRAEFIK_USERS=' .env | cut -d= -f2-)
if [[ "$TU_VAL" != *:* ]]; then
  TRAEFIK_PASS=$(pw)
  HASH=$(printf '%s' "$TRAEFIK_PASS" | openssl passwd -apr1 -stdin | sed 's/\$/\$\$/g')
  awk -v line="TRAEFIK_USERS=admin:${HASH}" '/^TRAEFIK_USERS=/{print line; next} {print}' .env > .env.tmp \
    && mv .env.tmp .env
  ok "Regenerated TRAEFIK_USERS with user:hash prefix (dashboard auth fixed)"
fi

# The stalwart-webadmin router label requires TRAEFIK_BASICAUTH_USERS (the
# basic-auth guard on the public admin surface). It is the SAME htpasswd value
# as TRAEFIK_USERS — mirror it so the mail profile boots without a manual env
# edit (the CI mail job went red when the webadmin label landed).
if ! grep -q '^TRAEFIK_BASICAUTH_USERS=' .env; then
  TB_VAL=$(grep -m1 '^TRAEFIK_USERS=' .env | cut -d= -f2-)
  printf '\nTRAEFIK_BASICAUTH_USERS=%s\n' "$TB_VAL" >> .env
  ok "Appended TRAEFIK_BASICAUTH_USERS to .env (webadmin auth)"
fi

# Zitadel login v2 UI: older .env files predate the cookie signer — append
# one so upgrading a demo does not fall back to the PAT-derived key.
if ! grep -q '^LOGIN_SESSION_COOKIE_SECRET=' .env; then
  printf '\nLOGIN_SESSION_COOKIE_SECRET=%s\n' "$(openssl rand -base64 32)" >> .env
  ok "Appended LOGIN_SESSION_COOKIE_SECRET to existing .env (login v2 UI)"
fi

# Portal OIDC RP placeholders: compose uses ${VAR:?} on PORTAL_OIDC_CLIENT_ID/
# SECRET, so an older .env that predates them breaks the first `compose up`.
# zitadel-client.sh --app portal replaces them with the minted credentials
# once the IdP is healthy.
if ! grep -q '^PORTAL_OIDC_CLIENT_ID=' .env; then
  printf '\nPORTAL_OIDC_CLIENT_ID=%s\nPORTAL_OIDC_CLIENT_SECRET=%s\n' "$(pw)" "$(pw)" >> .env
  ok "Appended PORTAL_OIDC_CLIENT_ID/SECRET to existing .env (required placeholders)"
fi

# Video consultation guards (vc-livekit). Older demo .env files predate the
# VC service; without these the next `docker compose up` aborts on the
# ${VAR:?} interpolation before starting anything.
if ! grep -q '^LIVEKIT_API_SECRET=' .env; then
  printf 'LIVEKIT_API_SECRET=%s\n' "$(pw)" >> .env
  ok "Appended LIVEKIT_API_SECRET to existing .env (required by vc-livekit)"
fi
if ! grep -q '^VC_PUBLIC_IP=' .env; then
  printf 'VC_PUBLIC_IP=127.0.0.1\n' >> .env
  ok "Appended VC_PUBLIC_IP=127.0.0.1 to existing .env (local demo default)"
fi

# Provision deploy-time Zitadel artifacts via apt (no Docker Hub pulls).
# Both are gitignored and normally created by the ansible deploy role.
# The masterkey must be exactly 32 bytes with no trailing newline.
if [[ ! -s idm/secrets/masterkey ]]; then
  mkdir -p idm/secrets
  printf '%s' "$(openssl rand -base64 24)" > idm/secrets/masterkey
  ok "Generated idm/secrets/masterkey"
fi
if [[ ! -x idm/zitadel/busybox ]]; then
  mkdir -p idm/zitadel
  if ! command -v busybox >/dev/null 2>&1; then
    sudo apt-get update -qq && sudo apt-get install -y -qq busybox-static
  fi
  cp "$(which busybox)" idm/zitadel/busybox
  chmod +x idm/zitadel/busybox
  ok "Extracted busybox for the Zitadel healthcheck"
fi
# The healthcheck runs inside the distroless (static) Zitadel image which has
# NO dynamic loader — a dynamically linked busybox fails exec with ENOENT and
# the container is marked unhealthy (Traefik then skips it). Re-extract if we
# ever picked up a non-static binary.
if ! file idm/zitadel/busybox 2>/dev/null | grep -q 'static'; then
  sudo apt-get update -qq && sudo apt-get install -y -qq busybox-static
  cp "$(which busybox)" idm/zitadel/busybox
  chmod +x idm/zitadel/busybox
  ok "Re-extracted static busybox for the Zitadel healthcheck"
fi

# ── Initialize Zitadel (fresh installs) ─────
# The service command is plain `start`; on a fresh database it needs the
# one-time `init` + `setup` (idempotent — safe on every run) which also
# seeds the automation machine user and writes its PATs into the
# zitadel-machinekey volume (used by tests/05-e2e).
# Array (not string): each -f must stay its own argv element — quoting a
# flat string would pass the whole flag list as ONE argument.
CF=(-f docker-compose.yml -f idm/zitadel.yml -f opencloud/opencloud.yml -f profiles/demo.dev.yml --profile standalone)
info "Waiting for PostgreSQL..."
docker compose "${CF[@]}" up -d postgres
for _ in $(seq 1 60); do
  docker compose "${CF[@]}" ps --format json postgres 2>/dev/null | grep -qi '"health":"healthy"' && break
  sleep 5
done
info "Running Zitadel init + setup (idempotent)..."
docker compose "${CF[@]}" run --rm zitadel init
# --user 0:0: a freshly created named volume is root-owned and the
# distroless image runs as uid 1000 — without this the PAT files cannot
# be created on a first-ever run. Files land 0644 (world-readable).
if ! docker compose "${CF[@]}" run --rm --user 0:0 zitadel setup --masterkeyFile /secrets/masterkey --steps /steps.yaml; then
  err "Zitadel setup failed — check the logs above"
  exit 1
fi

# ── Register the persistent OpenCloud OIDC client (idempotent) ──
# OpenCloud logs in through Zitadel; without a registered OIDC client the web
# login is a dead end. The IdP (and the Traefik edge it sits behind) is started
# BEFORE the rest of the stack so the registration finishes before OpenCloud's
# first boot: the script writes the Zitadel-issued client id + secret into .env,
# which the full `up` below then passes to the opencloud container. Idempotent
# and cheap: on revisits the script reports "already registered" and exits 0.
info "Starting the IdP (Zitadel) ahead of the rest of the stack..."
docker compose "${CF[@]}" up -d traefik zitadel
# The login v2 UI (the page authorize redirects humans to) rides the
# login-client PAT that `zitadel setup` seeded into the machinekey volume
# above; started explicitly because its `donotstart` profile keeps it out
# of every generic `up -d` (see idm/zitadel.yml).
docker compose "${CF[@]}" up -d zitadel-login
IDP_READY="no"
for _ in $(seq 1 60); do
  # container-health == the /debug/ready healthcheck passing inside the image
  st=$(docker compose "${CF[@]}" ps --format json zitadel 2>/dev/null || true)
  if printf '%s' "$st" | grep -qi '"health":"healthy"'; then
    IDP_READY="yes"; break
  fi
  # bail early if the container died (don't spin the full 5 minutes)
  if printf '%s' "$st" | grep -qEi '"state":"(exited|dead|removed)"'; then
    break
  fi
  sleep 5
done
if [[ "$IDP_READY" == "yes" ]]; then
  info "Registering the persistent OpenCloud OIDC client in Zitadel (idempotent)..."
  if ! "${SCRIPT_DIR}/zitadel-client.sh"; then
    warn "OIDC client registration failed — see the message above (the e2e suite degrades to a warning)"
  fi
  info "Registering the portal OIDC client in Zitadel (idempotent)..."
  # Signs in users on the portal so intercom/polls only work for them: the
  # callback URI must exist before humans click Anmelden, and the minted
  # client secret is written into .env (PORTAL_OIDC_CLIENT_ID/SECRET), which
  # the portal container reads via the compose env.
  if ! "${SCRIPT_DIR}/zitadel-client.sh" --app portal; then
    warn "Portal OIDC client registration failed — intercom/polls stay login-gated"
  fi
else
  warn "Zitadel did not become healthy — skipping OIDC client registration"
  warn "(web login against the IdP would fail; the e2e suite degrades to a warning)"
fi

# ── Build and start ──────────────────────────
# File order matters: overlays first, then demo profile (must be last to win).
info "Building and starting openSME (demo mode)..."

# Build and start — locals always rebuild so source edits land in the image.
docker compose \
  -f docker-compose.yml \
  -f idm/zitadel.yml \
  -f opencloud/opencloud.yml \
  -f profiles/demo.dev.yml \
  --profile standalone \
  up -d --build

# Traefik was started early (above) so the IdP edge exists for the OIDC
# client registration, but the Docker provider does not reliably pick up
# containers that join the network AFTER traefik itself (portal/opencloud
# -> 404 on their https routes until traefik re-evaluates). Reload once
# with the app set settled — the edge wait below escalates if the provider
# still missed a service.
docker compose \
  -f docker-compose.yml \
  -f idm/zitadel.yml \
  -f opencloud/opencloud.yml \
  -f profiles/demo.dev.yml \
  --profile standalone \
  restart traefik

echo ""
ok "openSME Demo is running!"

# ── Verify the stack actually came up ────────
# A one-command bootstrap should not print "running" while the Portal is
# still unreachable — and "reachable" means THROUGH THE EDGE: the e2e
# suite talks to portal.<domain> via Traefik, not to 127.0.0.1:8080. The
# wait is bounded, self-healing (a Traefik reload is triggered when the
# https route stays silent) and never fails the boot.
PORTAL_HOST="${PORTAL_DOMAIN:-portal.opensme.local}"
info "Waiting for the Portal through the edge (https://${PORTAL_HOST})..."
EDGE_READY="no"
for i in $(seq 1 15); do
  health=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 5 \
    --resolve "${PORTAL_HOST}:443:127.0.0.1" \
    "https://${PORTAL_HOST}/health" 2>/dev/null || echo 000)
  if [[ "$health" == "200" ]]; then
    EDGE_READY="yes"
    break
  fi
  # escalating self-heal: the docker provider can miss a late-joining
  # container, so a fresh Traefik reload eventually wires every route up
  if (( i % 3 == 0 )); then
    docker compose \
      -f docker-compose.yml \
      -f idm/zitadel.yml \
      -f opencloud/opencloud.yml \
      -f profiles/demo.dev.yml \
      --profile standalone \
      restart traefik >/dev/null 2>&1 || true
  fi
  sleep 5
done
if [[ "$EDGE_READY" == "yes" ]]; then
  ok "Portal reachable through the edge (https://${PORTAL_HOST}/health)"
else
  warn "Portal not reachable through the edge (https://${PORTAL_HOST}/health) yet."
  warn "Direct backend: docker compose ${CF[*]} logs portal"
fi

echo ""
info "Service health overview:"
for c in opensme-portal opensme-zitadel opensme-opencloud \
         opensme-postgres opensme-redis opensme-memcached opensme-traefik; do
  st=$(docker inspect --format '{{.State.Health.Status}}' "$c" 2>/dev/null || echo "absent")
  case "$st" in
    healthy)  echo -e "  ${GREEN}✓${NC} $c (healthy)";;
    *)        echo -e "  ${YELLOW}…${NC} $c ($st)";;
  esac
done

# ── Demo bootstrap
if [[ "$WITH_DEMO_USERS" == true ]]; then
  info "Provisioning 13 demo users for OpenSME Muster GmbH..."
  ./scripts/provision-demo-users.sh --wait --verbose
  ok "Demo users provisioned"
fi

if [[ "$WITH_BPMN" == true ]]; then
  if docker ps --format '{{.Names}}' | grep -qi 'opensme-camunda\|opensme-operaton'; then
    info "Deploying sample BPMN processes..."
    ./bootstrap/bpmn-deploy.sh
    ok "BPMN processes deployed"
  else
    warn "No workflow engine running — skipping BPMN deployment"
  fi
fi

if [[ "$WITH_SEED_CONTENT" == true ]]; then
  info "Seed content available in bootstrap/seed-content/"
  info "  Auto-import into Paperless: ./bootstrap/seed-deploy.sh (or make seed)"
  info "  Load manually via your preferred service (OpenCloud, Team Notes, etc.)"
fi

if [[ "$WITH_APP_SEEDS" == true ]]; then
  info "Seeding app content (opencloud files, invoice-ninja demo data, notes doc)..."
  ./bootstrap/app-seed.sh
  ok "App seeds applied (services not running were skipped gracefully)"
fi

# ── Get admin password ────────────────────────
ADMIN_PW=$(grep ZITADEL_ADMIN_PASSWORD .env | cut -d= -f2)
OC_ADMIN=$(grep OC_ADMIN_PASSWORD .env | cut -d= -f2)
TRAEFIK_HASH=$(grep TRAEFIK_USERS .env | cut -d= -f2-)
TRAEFIK_PASS_DISPLAY="(see .env — TRAEFIK_USERS hash)"
if [[ -n "${TRAEFIK_PASS:-}" ]]; then
  TRAEFIK_PASS_DISPLAY="${TRAEFIK_PASS}"
fi

echo ""
echo -e "${GREEN}═══════════════════════════════════════════${NC}"
echo -e "${GREEN}  openSME Demo — Credentials${NC}"
echo -e "${GREEN}═══════════════════════════════════════════${NC}"
echo ""
echo -e "  Portal:       ${BLUE}http://localhost:8080${NC}"
echo ""
echo -e "  ${YELLOW}Zitadel Admin:${NC}"
echo -e "    User:     admin"
echo -e "    Password: ${ADMIN_PW}"
echo ""
echo -e "  ${YELLOW}OpenCloud Admin:${NC}"
echo -e "    User:     admin"
echo -e "    Password: ${OC_ADMIN}"
echo ""
echo -e "  ${YELLOW}Traefik Dashboard (if enabled):${NC}"
echo -e "    User:     admin"
echo -e "    Password: ${TRAEFIK_PASS_DISPLAY}"
echo ""
echo -e "${GREEN}───────────────────────────────────────────${NC}"
echo ""
info "To stop:   docker compose -f docker-compose.yml -f idm/zitadel.yml -f opencloud/opencloud.yml -f profiles/demo.dev.yml --profile standalone down"
info "To follow: docker compose logs -f"
info "For public HTTPS demo, see scripts/demo-live.sh"
echo ""
# ── Seed next steps (zero-friction hints) ────
# Bootstrap is two more deliberate steps away from a fully packed demo:
#  1. Workflow processes (BPMN) — only when the engine is enabled.
#  2. Sample documents — human-readable content, never run in CI.
if docker ps --format '{{.Names}}' | grep -qi 'opensme-camunda\|opensme-operaton'; then
  info "Workflow engine detected — deploy the sample processes:"
  info "    make bpm-deploy   # or: ./bootstrap/bpmn-deploy.sh"
fi
info "Sample documents (loading guide + files): bootstrap/seed-content/"
info "    see bootstrap/seed-content/README.md — load into Cloud / Paperless / Team Notes"
