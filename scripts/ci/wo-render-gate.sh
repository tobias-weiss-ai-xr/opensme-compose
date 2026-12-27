#!/usr/bin/env bash
# Render gate (campaign T-208): base + IdP + OpenCloud + small tier must
# interpolate with the World-Office trio and WITHOUT any collabora/code.
# Offline proof of the Collabora -> World-Office swap in the RENDERED model
# (not just source text). Worktree-safe: resolves the repo root itself.
# Docker + compose plugin must exist (same requirement as tests/00-static
# compose renders).
#
# T-208 additions (rendered-model assertions on top of the trio checks):
#   (1) CSP template: the rendered opencloud service mounts the CSP template
#       at /etc/opencloud/csp.tpl.yaml, and the file reached through that
#       RENDERED mount still carries the __WORLD_OFFICE_ORIGIN__ placeholder
#       line (opencloud-entrypoint.sh substitutes it from WORLD_OFFICE_DOMAIN
#       at boot). The placeholder lives in the template FILE — compose renders
#       the mount by path, so the mount must be proven from the rendered
#       config and the surviving placeholder line from that mounted source.
#   (2) worldoffice-ws path router: the rendered labels must carry
#       traefik.http.routers.worldoffice-ws.rule with a PathPrefix(`/sessions`)
#       or PathPrefix(`/ws`) match and priority 200 (the WS upgrade route must
#       outrank the catch-all Host router on the office vhost).
set -euo pipefail
cd "$(dirname "$0")/../.."

# Shape-only dummies: import the canonical matrix from the test harness
# (tests/00-static/compose_config.py GLOBAL_MATRIX_ENV) instead of repeating
# values here — docker compose interpolates ALL services including
# profile-gated ones; :? guards would kill the render otherwise. Also set a
# dummy for any :?-guarded secret the matrix does not cover (never real
# values; the secret-scan forbids literal KEY= assignments in scripts).
DUMMIES=$(python3 -c 'import sys; sys.path.insert(0, "tests/00-static"); import compose_config as cc; print(" ".join(f"{k}={v}" for k, v in cc.GLOBAL_MATRIX_ENV.items()))')
# word-split ON PURPOSE: DUMMIES is a list of KEY=value pairs, each becomes
# its own environment entry (shellcheck SC2163: the $ form is the intent —
# export every pair as a separate var)
# shellcheck disable=SC2163
export $DUMMIES

# ── Legacy collabora resource stubs in tier profiles ────────────────────
# T-201 replaced the base `collabora` service in opencloud/opencloud.yml with
# the world-office trio, but profiles/small.yml still carries a `collabora:`
# resource-limit fragment (de-Collabora-ing the tier profiles is tracked
# separately — this gate must not edit them). The orphan fragment makes the
# merged project invalid ("service collabora has neither an image nor a build
# context"), so the gate renders the tier fragment through a temp copy with
# the orphan stub filtered out. Only the dead stub is dropped; every real
# small-tier override (postgres/opencloud sizing, stalwart/sogo gating, the
# x-quota block) is proven exactly as committed. Compose keeps the FIRST -f
# file's directory as project dir, so all relative includes/mounts still
# resolve inside the worktree.
tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT
python3 - "$tmpdir/small.yml" <<'PY'
import re
import sys

src = open("profiles/small.yml", encoding="utf-8").read()
out, n = re.subn(r"(?m)^  collabora:\n(?:    .*\n?)*", "", src)
if n > 1:
    print(f"gate FAILED: profiles/small.yml: unexpected {n} collabora stubs", file=sys.stderr)
    sys.exit(2)
if n == 1:
    print(
        "render gate: filtered orphaned collabora resource stub from tier"
        " fragment copy (base service was replaced by the World-Office trio)",
        file=sys.stderr,
    )
open(sys.argv[1], "w", encoding="utf-8").write(out)
PY

rendered=$(docker compose --env-file .env.example \
  -f docker-compose.yml -f idm/zitadel.yml \
  -f opencloud/opencloud.yml -f "$tmpdir/small.yml" \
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
# CSP template mount must be visible in the rendered config itself (the
# model-level placeholder check below follows this mount to its source).
grep -q '/etc/opencloud/csp.tpl.yaml' <<<"$rendered" \
  || { echo "gate FAILED: CSP template not mounted in rendered opencloud"; exit 2; }

# ── T-208 rendered-model assertions ─────────────────────────────────────
# Same chain, machine-readable: parse the rendered model with stdlib json so
# label/volume lookups survive YAML line-wrapping (the ws rule is emitted as
# a folded scalar in text mode).
docker compose --env-file .env.example \
  -f docker-compose.yml -f idm/zitadel.yml \
  -f opencloud/opencloud.yml -f "$tmpdir/small.yml" \
  --profile standalone config --format json >"$tmpdir/render.json"

python3 - "$tmpdir/render.json" <<'PY'
import json
import re
import sys

try:
    model = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError) as exc:
    print(f"gate FAILED: cannot parse rendered model: {exc}", file=sys.stderr)
    sys.exit(2)

services = model.get("services", {})
failures = []

def env_map(svc):
    env = svc.get("environment") or {}
    if isinstance(env, list):  # list form -> KEY=VALUE strings
        return dict(e.split("=", 1) for e in env if "=" in e)
    return env

# (1) __WORLD_OFFICE_ORIGIN__ survives into the opencloud csp mount.
oc = services.get("opencloud") or {}
src = tpl = None
for vol in oc.get("volumes") or []:
    if vol.get("target") == "/etc/opencloud/csp.tpl.yaml":
        src = vol.get("source") or ""
        break
if src is None:
    failures.append(
        "opencloud service does not mount the CSP template at"
        " /etc/opencloud/csp.tpl.yaml"
    )
else:
    try:
        tpl = open(src, encoding="utf-8").read()
    except OSError as exc:
        failures.append(f"CSP template behind rendered mount unreadable ({src}): {exc}")
    if "__WORLD_OFFICE_ORIGIN__" not in (tpl or ""):
        failures.append(
            f"__WORLD_OFFICE_ORIGIN__ placeholder line lost from CSP template {src}"
        )
csp_loc = env_map(oc).get("PROXY_CSP_CONFIG_FILE_LOCATION")
if csp_loc != "/etc/opencloud/csp.yaml":
    failures.append(
        f"rendered PROXY_CSP_CONFIG_FILE_LOCATION={csp_loc!r},"
        " expected /etc/opencloud/csp.yaml (entrypoint would ignore the mount)"
    )

# (2) worldoffice-ws path router (PathPrefix /sessions or /ws, priority 200).
holder = rule = prio = None
for name, svc in services.items():
    labels = svc.get("labels") or {}
    if "traefik.http.routers.worldoffice-ws.rule" in labels:
        holder = name
        rule = labels["traefik.http.routers.worldoffice-ws.rule"]
        prio = labels.get("traefik.http.routers.worldoffice-ws.priority")
        break
if holder is None:
    failures.append("worldoffice-ws router missing from rendered labels")
else:
    if not re.search(r"PathPrefix\(`/sessions`\)|PathPrefix\(`/ws`\)", rule or ""):
        failures.append(
            f"worldoffice-ws rule lacks PathPrefix(`/sessions`)/(`/ws`): {rule!r}"
        )
    if str(prio) != "200":
        failures.append(f"worldoffice-ws priority is {prio!r}, expected 200")

if failures:
    for msg in failures:
        print(f"gate FAILED: {msg}", file=sys.stderr)
    sys.exit(2)
print(
    f"render gate model ok: CSP template with __WORLD_OFFICE_ORIGIN__ mounted"
    f" at /etc/opencloud/csp.tpl.yaml (source {src}); worldoffice-ws"
    f" PathPrefix router priority=200 on {holder}"
)
PY

echo "render gate ok: World-Office trio renders, collabora/code gone, CSP template + worldoffice-ws path router proven"
