#!/usr/bin/env bash
# Render gate (campaign T-208): base + IdP + OpenCloud + small tier must
# interpolate with the World-Office trio and WITHOUT any collabora/code.
# Offline proof of the Collabora -> World-Office swap in the RENDERED model
# (not just source text). Worktree-safe: resolves the repo root itself.
# Docker + compose plugin must exist (same requirement as tests/00-static
# compose renders).
set -euo pipefail
cd "$(dirname "$0")/../.."

# Shape-only dummies (mirrors tests/00-static/compose_config.py
# GLOBAL_MATRIX_ENV): docker compose interpolates ALL services including
# profile-gated ones; :? guards would kill the render otherwise.
export LIVEKIT_API_KEY=dummy-for-config-validation-only
export LIVEKIT_API_SECRET=dummy-for-config-validation-only
export VC_PUBLIC_IP=203.0.113.7
export PORTAL_OIDC_CLIENT_ID=dummy-for-config-validation-only
export PORTAL_OIDC_CLIENT_SECRET=dummy-for-config-validation-only
export OC_JWT_SECRET=dummy-for-config-validation-only

rendered=$(docker compose --env-file .env.example \
  -f docker-compose.yml -f idm/zitadel.yml \
  -f opencloud/opencloud.yml -f profiles/small.yml \
  --profile standalone config)

grep -q 'registry.openedusuite.org/world-office/docserver' <<<"$rendered" \
  || { echo "gate FAILED: world-office docserver not in render"; exit 2; }
grep -q 'registry.openedusuite.org/world-office/coauthoring-service' <<<"$rendered" \
  || { echo "gate FAILED: world-office coauthoring not in render"; exit 2; }
grep -q 'opencloud collaboration server' <<<"$rendered" \
  || { echo "gate FAILED: collaboration sidecar not in render"; exit 2; }
if grep -q 'collabora/code' <<<"$rendered"; then
  echo "gate FAILED: collabora/code still rendered"
  exit 2
fi

echo "render gate ok: World-Office trio renders, collabora/code gone"
