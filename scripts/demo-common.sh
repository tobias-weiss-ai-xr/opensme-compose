# demo-common.sh — shared plumbing for scripts/demo.sh + scripts/demo-live.sh
# shellcheck shell=bash
#
# Sourced, never executed. Provides the logging helpers, the Zitadel-safe
# password generator and the compose-chain builder both demo entry points
# use (they differ ONLY in the final overlay: demo.dev.yml local dev vs
# demo.live.yml live host).
#
# Chain order: base → IdP → opencloud → website (when on) → demo profile
# LAST (its overrides — resources, labels, commands — must win). Defined as
# a function because the flat string would pass the whole flag list as ONE
# argument — arrays only.
# WEB_TLS_RESOLVER: both demo edges are the IN-REPO ones (compose-edge.yml,
# resolver `letsencrypt`) — the cms/web labels default to the fleet-edge
# name (mytlschallenge) and Traefik drops routers naming an unknown
# resolver (www.* would 404).
#
# Random password generator (needed by the generation block below AND the
# upgrade-append block — must be defined unconditionally)
# openssl rand -base64 is ~1/600 likely to produce a digit-less string, which
# Zitadel's setup REJECTS (password complexity policy: HasNumber) — CI hit
# `migration failed … HasNumber` once. Guarantee at least one digit so boot
# is deterministic.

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

pw() { local p; p=$(openssl rand -base64 24 | tr -d '\n'); case "$p" in *[0-9]*) ;; *) p="${p}9" ;; esac; printf '%s' "$p"; }

demo_build_chain() {
  # $1 = final overlay (profiles/demo.dev.yml | profiles/demo.live.yml)
  # $2 = with_website (true|false)
  # Sets globals CF + PROFILE_FLAGS (sourced-script contract, callers
  # expand "${CF[@]}").
  local overlay="$1" with_website="$2"
  CF=(-f docker-compose.yml -f idm/zitadel.yml -f opencloud/opencloud.yml)
  # `standalone` activates the in-stack Traefik edge (compose-edge.yml gates
  # it on that profile — the dormant-profile trap: without the flag compose
  # `config` succeeds but NO edge boots, ports 80/443 dead). cms + www
  # activate the website tier (cms/cms-rest carry [cms], web carries [www]).
  PROFILE_FLAGS=(--profile standalone)
  if [[ "$with_website" == true ]]; then
    CF+=(-f services/cms.yml -f services/web.yml)
    PROFILE_FLAGS+=(--profile cms --profile www)
  fi
  CF+=(-f "$overlay")
  export WEB_TLS_RESOLVER=letsencrypt
}
