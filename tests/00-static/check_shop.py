#!/usr/bin/env python3
"""
tests/00-static/check_shop.py — P4-2 shop gate (spec-level; live deploy
deferred to the operator).

Campaign P4-2 ("Shop / e-commerce"): RaisFast (Rust store + blog CMS,
embedded SQLite) under the opt-in `store` profile, surfaced as the portal
**Shop** tile on the shop.* vhost. The wiring contract (services/store.yml
+ services/store/Dockerfile + the tiles.yml shop entry) must stay intact
offline — no stack, no build, no payments:

  1. compose   — services/store.yml renders `store` under the `store`
                 profile on opensme-net with the docker-provider router
                 labels (BACKTICK-QUOTED Host rule — an unquoted Host() is
                 parsed by traefik v2 as 'not defined', the router is
                 created permanently disabled and the vhost 404s; same
                 failure class as sogo6/vc/status/ticketing), websecure +
                 TLS, the `traefik.docker.network=opensme-net` pin, the
                 watchtower opt-out (local build — the fleet must not
                 clobber it), a healthcheck on the app's own /health via
                 wget, resource limits, and the named `store-data` volume
                 mounted at /data (products/orders/uploads persist).
  2. build     — services/store/Dockerfile builds the PINNED release
                 artifact (RAISFAST_VERSION matching the compose image
                 pin), sha256-VERIFIES it before install, and ships a
                 runtime with wget (the healthcheck binary) +
                 ca-certificates (HTTPS for payments/OAuth), VOLUME /data
                 and EXPOSE matching the loadbalancer port.
  3. env       — .env.example declares the STORE_* knobs (bootstrap admin
                 password, build arch) and the SHOP_URL tile pass-through;
                 store.yml consumes the STORE_* vars (a renamed knob
                 would silently boot with a default).
  4. tile      — contracts/tiles.yml keeps the Shop catalog entry resolving
                 SHOP_URL via service `store` / router `store`
                 (host_prefix shop) — the signed-in portal grid and the
                 routed vhost stay one contract.
  5. docs      — docs/shop.md documents the feature (profile, tile, data
                 volume, admin bootstrap, license/build note) and
                 docs/README.md indexes it (docs-as-contract);
                 docs/VALIDATION.md inventories this check; the check is
                 wired into tests/run.py and has a mutation tooth
                 (check_mutations.py flips the Host quoting red).

Pure file inspection — no docker, no network, runs on any fresh checkout
(and inside the mutation-test shadow copy).

Usage:  python3 tests/00-static/check_shop.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

STORE = ROOT / "services" / "store.yml"
DOCKERFILE = ROOT / "services" / "store" / "Dockerfile"
TILES = ROOT / "contracts" / "tiles.yml"
ENV_EXAMPLE = ROOT / ".env.example"
DOC = ROOT / "docs" / "shop.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"

SHOP_HOST = "${SHOP_DOMAIN:-shop.${OPENSME_DOMAIN:-opensme.graphwiz.ai}}"
# BACKTICK-QUOTED on purpose — the unquoted form is parsed by traefik v2 as
# 'not defined' → router created but permanently DISABLED (vhost 404s).
# SHOP_DOMAIN override: .home.-style deployments whose OPENSME_DOMAIN still
# carries the top-level prod domain bind shop.<OPENSME_DOMAIN> — a host
# nothing resolves (live-verified 2026-12-23); the override pins the real
# vhost, same pattern as SURVEYS_DOMAIN.
SHOP_HOST_RULE = f"traefik.http.routers.store.rule=Host(`{SHOP_HOST}`)"
UNQUOTED_HOST = "rule=Host(${"
IMAGE_PIN = "raisfast:0.4.2"
BACKEND_PORT = "9898"
DATA_VOLUME = "store-data:/data"


def main() -> int:
    room = Result("shop")
    room.header("Layer 0: P4-2 shop gate (store profile + Shop tile + "
                "shop.* vhost)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    text = STORE.read_text() if STORE.exists() else ""
    store = {}
    if text:
        try:
            store = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            room.fail(f"services/store.yml does not parse: {exc}")

    # ── 1. compose: raisfast under the store profile ─────────────────────
    room.info("Check 1: store service under the store profile "
              "(services/store.yml)")
    svc = (store.get("services") or {}).get("store") or {}
    check(bool(svc), "services/store.yml declares the store service")
    check("store" in (svc.get("profiles") or []),
          "store renders under the store profile "
          "(docker compose --profile store up -d)")
    image = svc.get("image") or ""
    check(image == IMAGE_PIN,
          f"the store image stays version-pinned ({IMAGE_PIN} — early-alpha "
          "upstream, never :latest)")
    check((svc.get("container_name")) == "opensme-store",
          "container name pinned to opensme-store (suite naming contract)")
    check("opensme-net" in (svc.get("networks") or []),
          "store joins opensme-net (no new docker networks)")

    room.info("Check 1b: docker-provider router labels (edge contract)")
    labels = svc.get("labels") or []
    for why, label in (
        ("router enabled", "traefik.enable=true"),
        ("docker-provider network pinned to opensme-net",
         "traefik.docker.network=opensme-net"),
        ("backtick-quoted Host rule", SHOP_HOST_RULE),
        ("websecure entrypoint",
         "traefik.http.routers.store.entrypoints=websecure"),
        ("TLS on", "traefik.http.routers.store.tls=true"),
        ("LE certresolver on the shop vhost",
         "traefik.http.routers.store.tls.certresolver=mytlschallenge"),
        (f"loadbalancer port {BACKEND_PORT}",
         f"traefik.http.services.store.loadbalancer.server.port="
         f"{BACKEND_PORT}"),
        ("watchtower opt-out (local build)",
         "com.centurylinklabs.watchtower.enable=false"),
    ):
        check(label in labels, f"store label: {why}")
    check(UNQUOTED_HOST not in text,
          "no unquoted Host(${OPENSME_DOMAIN…}) rule in store.yml "
          "(unquoted Host() leaves the router permanently disabled)")

    room.info("Check 1c: healthcheck + data volume + resource limits")
    health = (svc.get("healthcheck") or {}).get("test") or []
    check("/health" in " ".join(str(t) for t in health)
          and any("wget" in str(t) for t in health),
          "the healthcheck probes the store's own /health endpoint via wget "
          "(the runtime image ships exactly that binary)")
    volumes = svc.get("volumes") or []
    check(DATA_VOLUME in [str(v) for v in volumes],
          f"the store persists into the named volume ({DATA_VOLUME} — "
          "products/orders/uploads must survive recreate)")
    named = (store.get("volumes") or {})
    check("store-data" in named,
          "top-level volumes declares the store-data named volume")
    limits = ((svc.get("deploy") or {}).get("resources") or {}).get(
        "limits") or {}
    check(bool(limits.get("cpus")) and bool(limits.get("memory")),
          "store carries deploy.resources.limits (cpus + memory)")

    # ── 2. build: pinned artifact, sha256-verified ───────────────────────
    room.info("Check 2: Dockerfile pins + sha256-verifies the release "
              "artifact (services/store/Dockerfile)")
    dockerfile = DOCKERFILE.read_text() if DOCKERFILE.exists() else ""
    check(bool(dockerfile), "services/store/Dockerfile exists (local build "
          "— no upstream registry image)")
    build = svc.get("build") or {}
    check(str(build.get("context") or "") == "./services/store",
          "the image builds from ./services/store (the pinned artifact "
          "recipe travels with the compose fragment)")
    version = IMAGE_PIN.split(":", 1)[1]
    check(f"ARG RAISFAST_VERSION={version}" in dockerfile,
          f"Dockerfile pins RAISFAST_VERSION={version} (must match the "
          "compose image pin)")
    check("sha256sum -c" in dockerfile,
          "the artifact is sha256-VERIFIED before install (early-alpha "
          "upstream — the checksum is the only supply-chain anchor)")
    check(re.search(r"^FROM alpine:\d", dockerfile, re.M) is not None,
          "the runtime stage is a pinned alpine (small, musl-static binary)")
    check("apk add --no-cache ca-certificates wget" in dockerfile,
          "runtime ships ca-certificates (HTTPS payments/OAuth callbacks) "
          "and wget (the healthcheck binary)")
    check("VOLUME /data" in dockerfile,
          "Dockerfile declares VOLUME /data (single-dir data contract)")
    check(f"EXPOSE {BACKEND_PORT}" in dockerfile,
          f"Dockerfile EXPOSEs {BACKEND_PORT} (matches the loadbalancer "
          "port label)")

    # ── 3. env: STORE_* knobs + SHOP_URL pass-through ────────────────────
    room.info("Check 3: STORE_* env knobs (.env.example + store.yml)")
    env = svc.get("environment") or {}
    check(env.get("ADMIN_INITIAL_PASSWORD") == "${STORE_ADMIN_PASSWORD:-}",
          "the bootstrap admin password rides STORE_ADMIN_PASSWORD (empty "
          "= the one-time password is printed to the logs on first boot)")
    args = build.get("args") or {}
    check(args.get("RAISFAST_ARCH") == "${STORE_ARCH:-x86_64}",
          "the build arch rides STORE_ARCH (x86_64/aarch64 pin for the "
          "artifact download)")
    env_example = ENV_EXAMPLE.read_text() if ENV_EXAMPLE.exists() else ""
    for var in ("STORE_ADMIN_PASSWORD", "STORE_ARCH", "SHOP_URL"):
        check(re.search(rf"^{var}=", env_example, re.M) is not None,
              f".env.example declares {var}")

    # ── 4. tile: the Shop tile resolves SHOP_URL ─────────────────────────
    room.info("Check 4: Shop tile contract (contracts/tiles.yml)")
    tiles = {}
    if TILES.exists():
        try:
            tiles = yaml.safe_load(TILES.read_text()) or {}
        except yaml.YAMLError as exc:
            room.fail(f"contracts/tiles.yml does not parse: {exc}")
    entry = next((e for e in (tiles.get("catalog") or [])
                  if e.get("id") == "shop"), None)
    check(entry is not None, "contracts/tiles.yml keeps the shop entry")
    if entry:
        check(entry.get("tile") == "Shop", "the tile is named 'Shop'")
        check(entry.get("url_env") == "SHOP_URL",
              "the tile resolves SHOP_URL (empty = tile hidden)")
        check(entry.get("host_prefix") == "shop",
              "host_prefix is shop (the routed vhost)")
        check(entry.get("service") == "store",
              "the tile maps to compose service store")
        check(entry.get("router") == "store",
              "the tile maps to the traefik router named in the labels "
              "(traefik.http.routers.store)")

    # ── 5. docs + wiring: shop.md, index, inventory, teeth ───────────────
    room.info("Check 5: docs/shop.md indexed + gate wired + mutation tooth")
    check(DOC.exists(), "docs/shop.md exists")
    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("[Shop](shop.md)" in index,
          "docs/README.md indexes docs/shop.md ([Shop](shop.md))")
    runner = RUNNER.read_text() if RUNNER.exists() else ""
    check("tests/00-static/check_shop.py" in runner,
          "check_shop.py wired into tests/run.py Layer 0 — a dead check "
          "guards nothing")
    validation = VALIDATION.read_text() if VALIDATION.exists() else ""
    check("check_shop.py" in validation,
          "docs/VALIDATION.md inventories check_shop.py")
    mutations = MUTATIONS.read_text() if MUTATIONS.exists() else ""
    check("check_shop.py" in mutations,
          "a mutation tooth targets check_shop.py — the Host-quoting "
          "invariant would rot silently")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
