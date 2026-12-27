#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════
# openSME — Live Demo Deployer
# ═══════════════════════════════════════════════════════════════
# One-command deploy for home.opensme.graphwiz.ai.
# Starts: Portal, PostgreSQL, Redis, Memcached, Zitadel, OpenCloud.
# Skips:  PgBouncer, LDAP, Collabora, Stalwart, SOGo.
#
# Modes:
#   Runs its own Traefik on ports 80/443 (the only implemented mode).
#   The website tier (cms + storefront on www.*) boots by default;
#   --no-website skips it.
#   NOTE: for a host that already runs the FLEET edge (ansible-deployed
#   traefik with resolver `mytlschallenge`), do NOT use this script —
#   the fleet suite already serves the storefront there; two stacks
#   claiming the same edge collide.
#
# Prerequisites:
#   - Docker + Compose v2
#   - DNS: A records for home.opensme.graphwiz.ai, auth.home.opensme.graphwiz.ai,
#           cloud.home.opensme.graphwiz.ai, www.home.opensme.graphwiz.ai → your server IP
#   - Ports 80 + 443 open and pointing to this host
#
# Usage:
#   ./scripts/demo-live.sh                # first run (creates .env)
#   ./scripts/demo-live.sh                # subsequent runs (reuses .env)
#   ./scripts/demo-live.sh --force-env    # regenerate .env with new passwords
#   ./scripts/demo-live.sh --no-website   # skip cms + storefront
# ═══════════════════════════════════════════════════════════════

set -euo pipefail

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m'

info()  { echo -e "${BLUE}[INFO]${NC} $1"; }
ok()    { echo -e "${GREEN}[OK]${NC}   $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()   { echo -e "${RED}[ERR]${NC}  $1"; }
step()  { echo -e "${CYAN}── ${1} ──${NC}"; }

# ── Prerequisites ──────────────────────────────────
step "Checking prerequisites"

if ! command -v docker &>/dev/null; then
  err "Docker not found. Install: https://docs.docker.com/engine/install/"
  exit 1
fi

if ! docker compose version &>/dev/null 2>&1; then
  err "Docker Compose v2 not found. Install: https://docs.docker.com/compose/install/"
  exit 1
fi

DOCKER_VERSION=$(docker --version | grep -oP '\d+\.\d+' | head -1)
COMPOSE_VERSION=$(docker compose version --short 2>/dev/null || echo "unknown")
ok "Docker ${DOCKER_VERSION}, Compose ${COMPOSE_VERSION}"

# ── Project root ───────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_DIR"

# ── Generate .env ───────────────────────────────────
FORCE_ENV=false
WITH_WEBSITE=true
for arg in "$@"; do
  case "$arg" in
    --force-env)  FORCE_ENV=true;;
    --no-website) WITH_WEBSITE=false;;
  esac
done
if [[ "$FORCE_ENV" == true ]]; then
  warn "Regenerating .env (--force-env)"
fi

if [[ "$FORCE_ENV" == true ]] || [[ ! -f .env ]]; then
  step "Generating .env"

  # Prompt for ACME email
  echo ""
  echo -e "${CYAN}Enter your email for Let's Encrypt certificates:${NC}"
  echo -e "  (used for ACME registration and cert expiry alerts)"
  read -rp "  Email: " ACME_EMAIL
  if [[ -z "$ACME_EMAIL" ]]; then
    err "Email is required for Let's Encrypt."
    exit 1
  fi

  # Generate random secrets
  pw() { openssl rand -base64 24 | tr -d '/+=' | head -c 32; }

  # Generate Traefik dashboard password and hash
  TRAEFIK_PASS=$(openssl rand -base64 16)
  TRAEFIK_HASH=$(printf '%s' "$TRAEFIK_PASS" | openssl passwd -apr1 -stdin 2>/dev/null || printf 'admin:')
  # Compose interpolates $ inside .env values — escape $ → $$ so the
  # apr1 hash ($apr1$salt$hash) survives; compose unescapes it again
  # when injecting the variable into containers.
  TRAEFIK_HASH_ESC=${TRAEFIK_HASH//\$/\$\$}

  # Write to a temp file first, then move into place — a failed generation
  # must not leave a truncated .env that poisons subsequent runs
  # ("using existing .env" would then boot with compose defaults).
  env_tmp=$(mktemp)
  cat > "$env_tmp" <<ENVEOF
# openSME — Live Demo
# Generated: $(date -Iseconds)

# ── Domains ──
OPENSME_DOMAIN=home.opensme.graphwiz.ai
PORTAL_DOMAIN=home.opensme.graphwiz.ai
ZITADEL_DOMAIN=auth.home.opensme.graphwiz.ai
# Literal on purpose: this heredoc is expanded before .env exists, so a
# reference to $ZITADEL_DOMAIN would abort under `set -u` (and must not be
# written into the file as an unexpanded literal either).
IDP_URL=https://auth.home.opensme.graphwiz.ai
OPENCLOUD_DOMAIN=cloud.home.opensme.graphwiz.ai

# ── Database ──
POSTGRES_PASSWORD=$(pw)
ZITADEL_DB_PASSWORD=$(pw)
SOGO_DB_PASSWORD=$(pw)
STALWART_ADMIN_PASSWORD=$(pw)   # Stalwart webadmin login (mail.* router)
CASDOOR_ADMIN_PASSWORD=$(pw)   # Casdoor webadmin login (auth UI)

# ── Zitadel ──
ZITADEL_ADMIN=admin
ZITADEL_ADMIN_PASSWORD=$(pw)

# ── OpenCloud ──
OC_ADMIN_USERNAME=admin
OC_ADMIN_PASSWORD=$(pw)
OC_OIDC_CLIENT_SECRET=$(pw)   # canonical key; opencloud.yml keeps OC_OIDC_SECRET as legacy alias

# ── Portal (empty = hidden from landing page) ──
MAIL_URL=
BPM_URL=
# INVOICE_URL=https://invoice.${OPENSME_DOMAIN}   # --profile invoice
# PAPERLESS_URL=https://docs.${OPENSME_DOMAIN}    # --profile paperless
# CHAT_URL=https://chat.${OPENSME_DOMAIN}         # --profile synapse
# NOTES_URL=https://notes.${OPENSME_DOMAIN}

# ── Traefik ──
TRAEFIK_ACME_EMAIL=${ACME_EMAIL}
# Let's Encrypt production CA (compose default is STAGING); keep this to get valid certs on the live demo
TRAEFIK_ACME_CA_SERVER=https://acme-v02.api.letsencrypt.org/directory
TRAEFIK_USERS=${TRAEFIK_HASH_ESC}

# ── Portal sessions (intercom/polls auth) ──
LOGIN_SESSION_COOKIE_SECRET=$(openssl rand -base64 32)
PORTAL_OIDC_CLIENT_ID=opensme-portal   # replaced by zitadel-client.sh --app portal
PORTAL_OIDC_CLIENT_SECRET=CHANGEME_portal_client

# ── Logging ──
LOG_LEVEL=info
LOG_PRETTY=true

# ── Website tier (storefront on www.*, cms-seed installs content) ──
# Literals on purpose (see the domains block above): heredocs expand
# against the SHELL environment, not earlier heredoc lines — a
# ${OPENSME_DOMAIN} reference here would abort under set -u.
CMS_ADMIN_EMAIL=admin@home.opensme.graphwiz.ai
CMS_ADMIN_PASSWORD=$(pw)
WEB_CMS_EMAIL=web@home.opensme.graphwiz.ai
WEB_CMS_PASSWORD=$(pw)
WEB_COMPANY_NAME=Muster GmbH
CMS_CONTACT_EMAIL=kontakt@home.opensme.graphwiz.ai
ENVEOF

  mv "$env_tmp" .env

  ok ".env created (secrets auto-generated)"
else
  ok "Using existing .env"
fi

# Website-tier upgrades: older live-demo .env files predate the CMS
# logins + identity — append so cms-seed.sh works on revisit.
if [[ "$WITH_WEBSITE" == true ]]; then
  if ! grep -q '^CMS_ADMIN_EMAIL=' .env; then
    OPENSME_DOMAIN_VAL=$(grep -E '^OPENSME_DOMAIN=' .env | head -1 | cut -d= -f2)
    printf '\nCMS_ADMIN_EMAIL=admin@%s\nCMS_ADMIN_PASSWORD=%s\n' \
      "${OPENSME_DOMAIN_VAL:-home.opensme.graphwiz.ai}" "$(pw)" >> .env
    ok "Appended CMS_ADMIN_EMAIL/PASSWORD to existing .env (website tier)"
  fi
  if ! grep -q '^WEB_CMS_EMAIL=' .env; then
    OPENSME_DOMAIN_VAL=$(grep -E '^OPENSME_DOMAIN=' .env | head -1 | cut -d= -f2)
    printf 'WEB_CMS_EMAIL=web@%s\nWEB_CMS_PASSWORD=%s\n' \
      "${OPENSME_DOMAIN_VAL:-home.opensme.graphwiz.ai}" "$(pw)" >> .env
    ok "Appended WEB_CMS_EMAIL/PASSWORD to existing .env (website tier)"
  fi
  if ! grep -q '^WEB_COMPANY_NAME=' .env; then
    OPENSME_DOMAIN_VAL=$(grep -E '^OPENSME_DOMAIN=' .env | head -1 | cut -d= -f2)
    printf 'WEB_COMPANY_NAME=Muster GmbH\nCMS_CONTACT_EMAIL=kontakt@%s\n' \
      "${OPENSME_DOMAIN_VAL:-home.opensme.graphwiz.ai}" >> .env
    ok "Appended WEB_COMPANY_NAME/CMS_CONTACT_EMAIL to existing .env"
  fi
fi

# ── Validate .env ─────────────────────────────────
step "Validating configuration"

# .env is generated at deploy time (not tracked)
# shellcheck source=/dev/null
source .env

DOMAINS=(
  "$PORTAL_DOMAIN"
  "$ZITADEL_DOMAIN"
  "$OPENCLOUD_DOMAIN"
)
if [[ "$WITH_WEBSITE" == true ]]; then
  DOMAINS+=("www.${OPENSME_DOMAIN}")
fi

MISSING=false
for d in "${DOMAINS[@]}"; do
  ip=$(dig +short "$d" 2>/dev/null | tail -1)
  if [[ -z "$ip" ]]; then
    warn "DNS: ${d} does not resolve yet"
    MISSING=true
  else
    ok "DNS: ${d} → ${ip}"
  fi
done

if [[ "$MISSING" == true ]]; then
  echo ""
  warn "Some DNS records are missing. The stack will start but HTTPS certs"
  warn "won't be issued until DNS is configured. Make sure these A records exist:"
  for d in "${DOMAINS[@]}"; do
    warn "  ${d} → <your-server-IP>"
  done
  echo ""
  read -rp "Continue anyway? [y/N] " CONT
  if [[ "$CONT" != [yY] ]]; then
    info "Aborted. Configure DNS and re-run."
    exit 0
  fi
fi

# ── Check ports ────────────────────────────────────
step "Checking ports"

for port in 80 443; do
  if ss -tlnp 2>/dev/null | grep -q ":${port} "; then
    pid=$(ss -tlnp 2>/dev/null | grep ":${port} " | grep -oP 'pid=\K\d+' | head -1)
    warn "Port ${port} is in use (PID ${pid}). Traefik may fail to bind."
  else
    ok "Port ${port} available"
  fi
done

# ── Build and start ─────────────────────────────────
step "Building and starting openSME (live demo)"

# The live-demo edge is the IN-REPO one (compose-edge.yml, ACME resolver
# `letsencrypt` — production CA via TRAEFIK_ACME_CA_SERVER above). The
# cms/web www vhost labels default to the fleet-edge resolver name
# (`mytlschallenge`); a router naming an unknown resolver is dropped and
# the storefront 404s.
export WEB_TLS_RESOLVER=letsencrypt

CF=(-f docker-compose.yml -f idm/zitadel.yml -f opencloud/opencloud.yml)
# `standalone` activates the in-stack Traefik edge (compose-edge.yml gates
# it on that profile — the dormant-profile trap: without the flag compose
# `config` succeeds but NO edge boots, ports 80/443 dead). cms + www
# activate the website tier (cms/cms-rest carry [cms], web carries [www]).
PROFILE_FLAGS=(--profile standalone)
if [[ "$WITH_WEBSITE" == true ]]; then
  CF+=(-f services/cms.yml -f services/web.yml)
  PROFILE_FLAGS+=(--profile cms --profile www)
fi
CF+=(-f profiles/demo.live.yml)

info "Compose files:"
for f in "${CF[@]}"; do
  info "  ${f}"
done
echo ""

docker compose "${CF[@]}" "${PROFILE_FLAGS[@]}" up -d --build --remove-orphans

echo ""

# ── Wait for health ────────────────────────────────
step "Waiting for services to become healthy"

wait_for_healthy() {
  local name="$1" timeout="${2:-120}"
  local elapsed=0
  while [ "$elapsed" -lt "$timeout" ]; do
    status=$(docker inspect --format='{{.State.Health.Status}}' "$name" 2>/dev/null || echo "missing")
    if [[ "$status" == "healthy" ]]; then
      ok "$name is healthy"
      return 0
    fi
    sleep 5
    elapsed=$((elapsed + 5))
  done
  warn "$name not healthy after ${timeout}s (status: ${status})"
  return 1
}

wait_for_healthy "opensme-postgres" 60
wait_for_healthy "opensme-redis"    30
wait_for_healthy "opensme-zitadel"  120 || true
wait_for_healthy "opensme-opencloud"  120 || true
if [[ "$WITH_WEBSITE" == true ]]; then
  wait_for_healthy "opensme-cms"      60 || true
  wait_for_healthy "opensme-cms-rest" 60 || true
  wait_for_healthy "opensme-web"      60 || true
  # Idempotent: content pack + CMS logins; storefront renders the
  # Graphwiz-neutral Muster GmbH identity until edited in /admin.
  step "Installing the website content pack"
  if CMS_SEED_ENV_FILE="$PROJECT_DIR/.env" bash bootstrap/cms-seed.sh; then
    ok "CMS content pack installed"
  else
    warn "cms-seed.sh failed — the storefront may render without content"
  fi
fi

# ── Summary ────────────────────────────────────────
ADMIN_PW=$(grep ZITADEL_ADMIN_PASSWORD .env | cut -d= -f2)
OC_ADMIN=$(grep OC_ADMIN_PASSWORD .env | cut -d= -f2)
TRAEFIK_PASS_DISPLAY="(see .env — TRAEFIK_USERS hash)"
if [[ -n "${TRAEFIK_PASS:-}" ]]; then
  TRAEFIK_PASS_DISPLAY="${TRAEFIK_PASS}"
fi

echo ""
echo -e "${GREEN}═════════════════════════════════════════════════════${NC}"
echo -e "${GREEN}  openSME — Live Demo is running!${NC}"
echo -e "${GREEN}═════════════════════════════════════════════════════${NC}"
echo ""
echo -e "  ${CYAN}Services:${NC}"
echo -e "    Portal:     ${BLUE}https://${PORTAL_DOMAIN}${NC}"
echo -e "    Zitadel:   ${BLUE}https://${ZITADEL_DOMAIN}${NC}"
echo -e "    OpenCloud:  ${BLUE}https://${OPENCLOUD_DOMAIN}${NC}"
echo -e "    Traefik:    ${BLUE}https://traefik.${OPENSME_DOMAIN}${NC}"
if [[ "$WITH_WEBSITE" == true ]]; then
  echo -e "    Website:    ${BLUE}https://www.${OPENSME_DOMAIN}${NC}"
  echo -e "    CMS Admin:  ${BLUE}https://www.${OPENSME_DOMAIN}/admin${NC}"
fi
echo ""
echo -e "  ${CYAN}Credentials:${NC}"
echo -e "    Zitadel admin:   ${YELLOW}admin / ${ADMIN_PW}${NC}"
echo -e "    OpenCloud admin: ${YELLOW}admin / ${OC_ADMIN}${NC}"
echo -e "    Traefik dashboard: ${YELLOW}admin / ${TRAEFIK_PASS_DISPLAY}${NC}"
if [[ "$WITH_WEBSITE" == true ]]; then
  CMS_ADMIN_EMAIL_VAL=$(grep -E '^CMS_ADMIN_EMAIL=' .env | head -1 | cut -d= -f2)
  CMS_ADMIN_PW_VAL=$(grep -E '^CMS_ADMIN_PASSWORD=' .env | head -1 | cut -d= -f2)
  echo -e "    CMS admin:       ${YELLOW}${CMS_ADMIN_EMAIL_VAL} / ${CMS_ADMIN_PW_VAL}${NC}"
fi
echo ""
echo -e "  ${CYAN}Useful commands:${NC}"
echo -e "    Logs:   docker compose ${CF[*]} ${PROFILE_FLAGS[*]} logs -f"
echo -e "    Stop:   docker compose ${CF[*]} ${PROFILE_FLAGS[*]} down"
echo -e "    Status: docker compose ${CF[*]} ${PROFILE_FLAGS[*]} ps"
echo ""
echo -e "${GREEN}───────────────────────────────────────────────────${NC}"
echo ""
