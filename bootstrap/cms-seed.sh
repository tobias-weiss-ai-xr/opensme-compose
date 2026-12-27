#!/usr/bin/env bash
# ── openSME — CMS basic-pack seeder ────────────────────────────────
# Installs bootstrap/cms-basic-pack (collections, globals, hooks,
# access helpers, inquiry job + [email] toml section) into the running
# crap-cms config volume, then restarts the container IF anything
# changed (Lua schemas load at boot).
#
# IDEMPOTENT: identical files are not re-copied, the [email] section is
# only appended when missing, and a no-op run never restarts the CMS.
# GRACEFUL: without a running opensme-cms container this is a supported
# shape (cms profile off) — prints a WARN and returns 0.
#
# The pack never clobbers user content: it only ever writes the
# pack-owned filenames (collections/pages.lua etc.); anything else in
# /config (uploads, SQLite db, users.lua, media.lua) is untouched.
#
# Usage:
#   ./bootstrap/cms-seed.sh              # install + restart-if-changed
#   ./bootstrap/cms-seed.sh --dry-run    # report only, change nothing
# ──────────────────────────────────────────────────────────────────
set -euo pipefail

BLUE='\033[0;34m'; GREEN='\033[0;32m'; YELLOW='\033[0;33m'; NC='\033[0m'
info() { echo -e "${BLUE}[INFO]${NC} $1"; }
ok()   { echo -e "${GREEN}[OK]${NC}   $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PACK="$ROOT/bootstrap/cms-basic-pack"
CONTAINER="${CMS_CONTAINER:-opensme-cms}"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

if ! docker inspect "$CONTAINER" >/dev/null 2>&1; then
  warn "container $CONTAINER not present — cms profile off, skipping pack seed"
  exit 0
fi
if ! docker inspect "$CONTAINER" --format '{{.State.Running}}' | grep -q true; then
  warn "container $CONTAINER not running — start the stack first"
  exit 0
fi

changed=0

# ── 1. Lua pack files ─────────────────────────────────────────────
# docker cp - preserves the relative dir structure into /config.
for dir in collections globals hooks access jobs; do
  src="$PACK/$dir"
  [[ -d "$src" ]] || continue
  # what would change? compare per-file sha256 inside the container.
  for f in "$src"/*; do
    name="$(basename "$f")"
    remote_sum="$(docker exec "$CONTAINER" sha256sum "/config/$dir/$name" 2>/dev/null | cut -d' ' -f1 || true)"
    local_sum="$(sha256sum "$f" | cut -d' ' -f1)"
    if [[ "$remote_sum" != "$local_sum" ]]; then
      info "pack file differs/missing: $dir/$name"
      changed=$((changed + 1))
      if [[ "$DRY_RUN" -eq 0 ]]; then
        docker exec "$CONTAINER" mkdir -p "/config/$dir"
        docker cp "$f" "$CONTAINER:/config/$dir/$name"
      fi
    fi
  done
done

# ── 2. [email] toml section ───────────────────────────────────────
if ! docker exec "$CONTAINER" grep -q '^\[email\]' /config/crap.toml 2>/dev/null; then
  info "appending [email] section to crap.toml"
  changed=$((changed + 1))
  if [[ "$DRY_RUN" -eq 0 ]]; then
    docker cp "$PACK/crap-email.snippet.toml" "$CONTAINER:/tmp/crap-email.snippet.toml"
    docker exec "$CONTAINER" sh -c 'cat /tmp/crap-email.snippet.toml >> /config/crap.toml && rm /tmp/crap-email.snippet.toml'
  fi
fi

# ── 3. CMS logins (admin + read-only storefront user) ───────────
# Values come from the environment file (.env, rendered by the ansible
# role / instance factory). Users are created via the crap-cms CLI
# (writes the DB directly — no restart needed) and are IDEMPOTENT:
# existing emails are skipped. This replaces the admin123 scaffold of
# `init --no-input` with real operator secrets.
ENV_FILE="${CMS_SEED_ENV_FILE:-$ROOT/.env}"
env_val() {
  [[ -f "$ENV_FILE" ]] || return 0
  grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | sed 's/^"//;s/"$//'
}
ensure_user() {
  local email="$1" password="$2" label="$3"
  [[ -n "$email" && -n "$password" ]] || { info "$label: skipped (no credentials in $ENV_FILE)"; return 0; }
  if docker exec -w /config "$CONTAINER" crap-cms user list 2>/dev/null | grep -qF "$email"; then
    ok "$label: $email already exists"
    return 0
  fi
  info "$label: creating $email"
  changed=$((changed + 1))
  if [[ "$DRY_RUN" -eq 0 ]]; then
    if ! docker exec -w /config "$CONTAINER" crap-cms user create -e "$email" -p "$password" >/dev/null 2>&1; then
      warn "$label: user create failed for $email"
      return 1
    fi
  fi
  return 0
}
ensure_user "$(env_val CMS_ADMIN_EMAIL)" "$(env_val CMS_ADMIN_PASSWORD)" "cms admin"
ensure_user "$(env_val WEB_CMS_EMAIL)" "$(env_val WEB_CMS_PASSWORD)" "storefront reader"

if [[ "$DRY_RUN" -eq 1 ]]; then
  if [[ "$changed" -eq 0 ]]; then
    ok "dry-run: pack already installed, nothing to do"
  else
    info "dry-run: $changed change(s) pending"
  fi
  exit 0
fi

if [[ "$changed" -eq 0 ]]; then
  ok "cms basic-pack + logins already installed (no changes)"
  exit 0
fi

# ── 4. restart so the new schemas load ────────────────────────────────────────
info "restarting $CONTAINER to load new schemas"
if ! docker restart "$CONTAINER" >/dev/null 2>&1; then
  # docker restart can fail on degraded runtimes (runc "can't get final
  # child's PID from pipe: EOF" — seen on the 1blu Virtuozzo guest). The
  # supported fallback: stop the storefront (it gates on cms health),
  # start the cms alone, then bring the storefront back.
  warn "docker restart failed — using the stop-web/start-cms/start-web juggle"
  WEB_C="${WEB_CONTAINER:-opensme-web}"
  docker stop "$WEB_C" >/dev/null 2>&1 || true
  docker start "$CONTAINER" >/dev/null
  sleep 8
  docker start "$WEB_C" >/dev/null 2>&1 || true
fi
for _ in $(seq 1 30); do
  state="$(docker inspect "$CONTAINER" --format '{{.State.Health.Status}}' 2>/dev/null || echo starting)"
  [[ "$state" == "healthy" ]] && { ok "cms healthy with basic-pack installed"; exit 0; }
  sleep 2
done
warn "cms did not report healthy within 60s — check docker logs $CONTAINER"
exit 1
