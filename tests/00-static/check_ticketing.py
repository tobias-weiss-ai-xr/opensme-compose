#!/usr/bin/env python3
"""
tests/00-static/check_ticketing.py — P4-1 ticketing gate.

Campaign P4-1 ("Support ticketing"): the ticketing profile turns the stack
into a self-hosted helpdesk — Nosdesk (Rust, Actix-web) under the
`ticketing` profile, surfaced as the portal **Support** tile on the
help.* vhost with optional Zitadel OIDC SSO. The wiring contract
(enablement landed in T-401a as services/ticketing.yml + the tiles.yml
support flip) must stay intact offline — no stack, no Postgres, no
Zitadel:

  1. compose   — services/ticketing.yml renders `nosdesk` under the
                 `ticketing` profile on opensme-net with the
                 docker-provider router labels (BACKTICK-QUOTED Host rule
                 — an unquoted Host() is parsed by traefik v2 as 'not
                 defined', the router is created permanently disabled and
                 the vhost 404s; same failure class as sogo6/vc/status),
                 healthchecked on /health, and pinned image (no :latest).
  2. db        — DATABASE_URL connects as nosdesk_user to
                 postgres:5432/nosdesk_db with the NOSDESK_DB_PASSWORD
                 fail-closed ${VAR:?} guard (a placeholder password boots
                 upstream-refused or silently-open instances); the SAME
                 guarded var feeds the postgres side so postgres-init and
                 the app can never disagree; .env.example declares every
                 NOSDESK_* var and init-env.sh regenerates the CHANGEME_
                 placeholders.
  3. postgres-init — 00-create-databases.sql creates nosdesk_db and
                 01-create-users.sh provisions nosdesk_user (owner of the
                 db, password from NOSDESK_DB_PASSWORD) plus the RLS
                 roles nosdesk_app/nosdesk_admin with the membership
                 grants Nosdesk's migrations SET ROLE into.
  4. oidc      — the OIDC block is wired end to end: nosdesk receives
                 OIDC_ISSUER_URL/OIDC_CLIENT_ID/OIDC_CLIENT_SECRET from
                 the NOSDESK_OIDC_* env vars, OIDC_REDIRECT_URI pins the
                 help.* host callback, and scripts/zitadel-client.sh
                 registers the `ticketing` app with the matching redirect
                 path (--app ticketing → NOSDESK_OIDC_CLIENT_ID/SECRET).
  5. tile      — contracts/tiles.yml keeps the Support catalog entry
                 resolving TICKETING_URL via service `nosdesk` /
                 router `ticketing` (host_prefix help), and portal +
                 portal-web receive TICKETING_URL so the tile actually
                 renders.
  6. docs      — docs/ticketing.md documents the feature (profile, tile,
                 DB provisioning, OIDC, edge recap, BSL license note) and
                 docs/README.md indexes it (docs-as-contract).

Usage:  python3 tests/00-static/check_ticketing.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

TICKETING = ROOT / "services" / "ticketing.yml"
COMPOSE = ROOT / "docker-compose.yml"
TILES = ROOT / "contracts" / "tiles.yml"
ENV_EXAMPLE = ROOT / ".env.example"
SQL_DB = ROOT / "postgres-init" / "00-create-databases.sql"
SQL_USERS = ROOT / "postgres-init" / "01-create-users.sh"
INIT_ENV = ROOT / "scripts" / "init-env.sh"
ZITADEL = ROOT / "scripts" / "zitadel-client.sh"
DOC = ROOT / "docs" / "ticketing.md"
DOC_INDEX = ROOT / "docs" / "README.md"

RFC1918 = re.compile(
    r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b")

HELP_HOST = "help.${OPENSME_DOMAIN:-opensme.graphwiz.ai}"

# The docker-provider router labels nosdesk must carry. The Host rule is
# BACKTICK-QUOTED on purpose: `Host(`${OPENSME_DOMAIN:-…}`)` — unquoted
# Host() crashes/disables traefik v2 routing (same failure class as
# sogo6 / vc-room / status).
TICKETING_HOST_RULE = (
    "traefik.http.routers.ticketing.rule="
    f"Host(`{HELP_HOST}`)"
)
TICKETING_LABELS = {
    "router enabled": "traefik.enable=true",
    "docker-provider network pinned to opensme-net":
        "traefik.docker.network=opensme-net",
    "backtick-quoted Host rule": TICKETING_HOST_RULE,
    "websecure entrypoint":
        "traefik.http.routers.ticketing.entrypoints=websecure",
    "TLS on": "traefik.http.routers.ticketing.tls=true",
    "loadbalancer port 8080":
        "traefik.http.services.ticketing.loadbalancer.server.port=8080",
}

DATABASE_URL = (
    "postgres://nosdesk_user:"
    "${NOSDESK_DB_PASSWORD:?NOSDESK_DB_PASSWORD must be set in .env}"
    "@postgres:5432/nosdesk_db"
)


def main() -> int:
    room = Result("ticketing")
    room.header("Layer 0: P4-1 ticketing gate (ticketing profile + Support "
                "tile + nosdesk DB/OIDC wiring)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    text = TICKETING.read_text() if TICKETING.exists() else ""
    ticketing = {}
    if text:
        try:
            ticketing = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            room.fail(f"services/ticketing.yml does not parse: {exc}")

    compose_text = COMPOSE.read_text() if COMPOSE.exists() else ""
    compose = {}
    if compose_text:
        try:
            compose = yaml.safe_load(compose_text) or {}
        except yaml.YAMLError as exc:
            room.fail(f"docker-compose.yml does not parse: {exc}")

    services = compose.get("services") or {}

    # ── 1. compose: the ticketing profile renders nosdesk ────────────────
    room.info("Check 1: nosdesk under the ticketing profile "
              "(services/ticketing.yml)")
    nosdesk = (ticketing.get("services") or {}).get("nosdesk") or {}
    check(bool(nosdesk), "services/ticketing.yml declares nosdesk")
    check("ticketing" in (nosdesk.get("profiles") or []),
          "nosdesk renders under the ticketing profile")
    image = nosdesk.get("image") or ""
    check("ghcr.io/nosdesk/nosdesk:1.0.12" in image and ":latest" not in image,
          "the nosdesk image stays version-pinned "
          "(NOSDESK_IMAGE default ghcr.io/nosdesk/nosdesk:1.0.12, never "
          ":latest)")
    check("opensme-net" in (nosdesk.get("networks") or []),
          "nosdesk joins opensme-net (no new docker networks)")
    labels = nosdesk.get("labels") or []
    for why, label in TICKETING_LABELS.items():
        check(label in labels, f"nosdesk label: {why}")
    check("rule=Host(${OPENSME_DOMAIN" not in text,
          "no unquoted Host(${OPENSME_DOMAIN…}) rule in ticketing.yml "
          "(unquoted Host() leaves the router permanently disabled)")
    depends = nosdesk.get("depends_on") or {}
    check((depends.get("postgres") or {}).get("condition") == "service_healthy",
          "nosdesk waits for postgres to be healthy (first boot migrates "
          "into nosdesk_db)")
    check((depends.get("redis") or {}).get("condition") == "service_healthy",
          "nosdesk waits for redis to be healthy")
    health = (nosdesk.get("healthcheck") or {}).get("test") or []
    check("/health" in " ".join(health),
          "the healthcheck probes nosdesk's own /health endpoint")

    # ── 2. db: DATABASE_URL + fail-closed password guard ─────────────────
    room.info("Check 2: DATABASE_URL + NOSDESK_DB_PASSWORD :? guard "
              "(fail-closed secret shape)")
    env = nosdesk.get("environment") or {}
    check(env.get("DATABASE_URL") == DATABASE_URL,
          "DATABASE_URL connects as nosdesk_user@postgres:5432/nosdesk_db "
          "with the ${NOSDESK_DB_PASSWORD:?…} fail-closed guard (a "
          "placeholder password must abort compose, not boot a ticketing "
          "instance on a guessed default)")
    check("MIGRATION_DATABASE_URL" in env
          and "postgres://opensme:${POSTGRES_PASSWORD:?" in env.get(
              "MIGRATION_DATABASE_URL", "")
          and "@postgres:5432/nosdesk_db" in env.get(
              "MIGRATION_DATABASE_URL", ""),
          "MIGRATION_DATABASE_URL runs migrations as the instance admin "
          "(opensme + ${POSTGRES_PASSWORD:?…}) into the SAME nosdesk_db")
    check("JWT_SECRET" in env and "NOSDESK_JWT_SECRET:?" in env.get(
        "JWT_SECRET", ""),
        "JWT_SECRET carries the ${NOSDESK_JWT_SECRET:?…} guard (upstream "
        "refuses example values — compose must fail before the boot)")
    check("MFA_KEK_V1" in env and "NOSDESK_MFA_KEK:?" in env.get(
        "MFA_KEK_V1", ""),
        "MFA_KEK_V1 carries the ${NOSDESK_MFA_KEK:?…} guard (MFA secrets "
        "are encrypted with it — losing it locks every agent out)")
    check(env.get("FRONTEND_URL") == f"https://{HELP_HOST}",
          "FRONTEND_URL pins the help.* origin (OIDC redirect + mail "
          "links derive from it)")

    # ── 3. postgres-init: nosdesk_db + nosdesk_user (+ RLS roles) ────────
    room.info("Check 3: postgres-init provisions nosdesk_db/nosdesk_user")
    sql_db = SQL_DB.read_text() if SQL_DB.exists() else ""
    check("CREATE DATABASE nosdesk_db;" in sql_db,
          "postgres-init/00-create-databases.sql creates nosdesk_db")
    sql_users = SQL_USERS.read_text() if SQL_USERS.exists() else ""
    check("CREATE USER nosdesk_user WITH PASSWORD '${NOSDESK_DB_PASSWORD:"
          in sql_users,
          "01-create-users.sh provisions nosdesk_user from "
          "NOSDESK_DB_PASSWORD (same var the app connects with)")
    check("GRANT ALL PRIVILEGES ON DATABASE nosdesk_db TO nosdesk_user;"
          in sql_users
          and "ALTER DATABASE nosdesk_db OWNER TO nosdesk_user;" in sql_users,
          "nosdesk_user owns nosdesk_db (PG15 public-schema ownership — "
          "Nosdesk runs its own migrations)")
    check("CREATE ROLE nosdesk_app NOLOGIN;" in sql_users
          and "CREATE ROLE nosdesk_admin NOLOGIN;" in sql_users
          and "GRANT nosdesk_app TO nosdesk_user;" in sql_users
          and "GRANT nosdesk_admin TO nosdesk_user;" in sql_users,
          "the RLS roles nosdesk_app/nosdesk_admin are pre-created and "
          "granted to nosdesk_user (migrations SET ROLE into them)")
    pg_env = (services.get("postgres") or {}).get("environment") or {}
    check(pg_env.get("NOSDESK_DB_PASSWORD")
          == "${NOSDESK_DB_PASSWORD:?NOSDESK_DB_PASSWORD must be set in .env}",
          "the postgres container receives the SAME guarded "
          "NOSDESK_DB_PASSWORD (init script and app can never disagree)")
    env_example = ENV_EXAMPLE.read_text() if ENV_EXAMPLE.exists() else ""
    for var in ("NOSDESK_DB_PASSWORD", "NOSDESK_JWT_SECRET",
                "NOSDESK_MFA_KEK", "NOSDESK_OIDC_ISSUER",
                "NOSDESK_OIDC_CLIENT_ID", "NOSDESK_OIDC_CLIENT_SECRET"):
        check(re.search(rf"^{var}=", env_example, re.M) is not None,
              f".env.example declares {var}")
    init_env = INIT_ENV.read_text() if INIT_ENV.exists() else ""
    check("CHANGEME_nosdesk_db" in init_env
          and "CHANGEME_nosdesk_jwt" in init_env
          and "CHANGEME_nosdesk_mfa" in init_env,
          "scripts/init-env.sh regenerates the nosdesk CHANGEME_ "
          "placeholders (a demo .env never ships a known secret)")

    # ── 4. oidc: Zitadel SSO wired end to end ────────────────────────────
    room.info("Check 4: OIDC env wired (--app ticketing in "
              "scripts/zitadel-client.sh)")
    check(env.get("OIDC_ISSUER_URL") == "${NOSDESK_OIDC_ISSUER:-}"
          and env.get("OIDC_CLIENT_ID") == "${NOSDESK_OIDC_CLIENT_ID:-}"
          and env.get("OIDC_CLIENT_SECRET") == "${NOSDESK_OIDC_CLIENT_SECRET:-}",
          "nosdesk receives OIDC_ISSUER_URL/OIDC_CLIENT_ID/"
          "OIDC_CLIENT_SECRET from the NOSDESK_OIDC_* env vars")
    check(env.get("OIDC_REDIRECT_URI")
          == f"https://{HELP_HOST}/auth/oidc/callback",
          "OIDC_REDIRECT_URI pins the help.* host callback "
          "(/auth/oidc/callback) matching the registered app")
    zitadel = ZITADEL.read_text() if ZITADEL.exists() else ""
    check("ticketing)" in zitadel
          and 'CLIENT_ID_KEY="NOSDESK_OIDC_CLIENT_ID"' in zitadel
          and 'CLIENT_SECRET_KEY="NOSDESK_OIDC_CLIENT_SECRET"' in zitadel,
          "scripts/zitadel-client.sh registers the ticketing app into the "
          "NOSDESK_OIDC_* keys (--app ticketing)")
    check('base_paths=("/auth/oidc/callback")' in zitadel,
          "the registered redirect path matches nosdesk's OIDC_REDIRECT_URI "
          "(/auth/oidc/callback on the help.* host)")

    # ── 5. tile: the Support tile resolves TICKETING_URL ─────────────────
    room.info("Check 5: Support tile contract (contracts/tiles.yml)")
    tiles = yaml.safe_load(TILES.read_text()) if TILES.exists() else {}
    entry = next((e for e in (tiles.get("catalog") or [])
                  if e.get("id") == "support"), None)
    check(entry is not None, "contracts/tiles.yml keeps the support entry")
    if entry:
        check(entry.get("tile") == "Support", "the tile is named 'Support'")
        check(entry.get("url_env") == "TICKETING_URL",
              "the tile resolves TICKETING_URL")
        check(entry.get("host_prefix") == "help",
              "host_prefix stays help (help.${OPENSME_DOMAIN} vhost)")
        check(entry.get("service") == "nosdesk"
              and entry.get("router") == "ticketing",
              "the tile routes through nosdesk / router ticketing (the "
              "T-401a flip: ticketing the profile name, nosdesk the "
              "backend)")
    for svc in ("portal", "portal-web"):
        cenv = (services.get(svc) or {}).get("environment") or {}
        check("TICKETING_URL" in cenv,
              f"{svc} receives TICKETING_URL (the Support tile resolves)")

    # ── 6. docs: docs/ticketing.md documents the contract ────────────────
    room.info("Check 6: docs/ticketing.md (docs-as-contract)")
    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/ticketing.md exists")
    for token, why in (
        ("services/ticketing.yml", "the doc names the compose fragment"),
        ("nosdesk", "the doc names the helpdesk service"),
        ("nosdesk_db", "the doc names the database"),
        ("nosdesk_user", "the doc names the runtime role"),
        ("NOSDESK_DB_PASSWORD", "the doc documents the DB password var"),
        ("NOSDESK_JWT_SECRET", "the doc documents the JWT secret var"),
        ("NOSDESK_MFA_KEK", "the doc documents the MFA KEK var"),
        ("OIDC", "the doc documents the SSO wiring"),
        ("zitadel-client.sh", "the doc names the OIDC registration "
                              "provisioner"),
        ("--app ticketing", "the doc gives the exact registration command"),
        ("help.", "the doc names the help.* vhost"),
        ("backtick", "the doc warns about unquoted Host() rules"),
        ("opensme-net", "the doc pins the router network"),
        ("TICKETING_URL", "the doc documents the tile URL env"),
        ("Support", "the doc names the portal tile"),
        ("ticketing", "the doc names the enabling profile"),
        ("BSL", "the doc keeps the BSL 1.1 license note"),
        ("check_ticketing.py", "the doc names the gate that enforces it"),
        ("ticketing-host-rule-unquoted", "the doc names the mutation tooth"),
    ):
        check(token in doc, f"docs/ticketing.md: {why}")
    check(not RFC1918.search(doc),
          "no RFC1918 literals in docs/ticketing.md (not even in comments)")

    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("ticketing.md" in index,
          "docs/README.md indexes docs/ticketing.md (docs-as-contract)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
