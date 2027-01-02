#!/usr/bin/env python3
"""
tests/00-static/check_cms.py — P4-2 CMS (website) gate.

Campaign P4-2 ("Website CMS"): the cms profile turns the stack into a
self-hosted website — crap-cms (Rust single binary, schema-in-Lua content
collections, HTMX admin UI, embedded SQLite) under the `cms` profile,
surfaced as the portal **Website** tile on the www.* vhost. The wiring
contract (enablement landed in T-402a as services/cms.yml + the tiles.yml
website entry) must stay intact offline — no stack, no edge:

  1. compose   — services/cms.yml renders `cms` under the `cms` profile on
                 opensme-net with the docker-provider router labels
                 (BACKTICK-QUOTED Host rule — an unquoted Host() is parsed
                 by traefik v2 as 'not defined', the router is created
                 permanently disabled and the vhost 404s; same failure
                 class as sogo6/vc/status/ticketing), healthchecked on its
                 own :3000 port, resource-limited, and deliberately
                 :latest-mutable (upstream publishes no semver tags yet —
                 the allowlist entries that keep the pin gates honest must
                 stay, and watchtower auto-updates stay OFF).
  2. volume    — the content lives in the NAMED volume `cms-data` mounted
                 at /config (config + SQLite db + uploads in one place);
                 the top-level `volumes:` block declares it and
                 scripts/backup.sh carries it (a website that evaporates
                 on the next `down` is not a website).
  3. init-on-boot — the entrypoint scaffolds /config on first boot
                 (`crap-cms init --no-input /config` when crap.toml is
                 absent) and then serves from the same directory
                 (`exec crap-cms -C /config serve`) — init MUST run before
                 serve, or the first boot dies on a missing config.
  4. env       — every CMS_* knob is declared in .env.example (CMS_URL for
                 the tile, CMS_IMAGE for the future pin override); the tile
                 URL is default-OFF (`${CMS_URL:-}`) so the tile only
                 renders once the operator points it at the www.* host —
                 portal and portal-web receive it in docker-compose.yml.
  5. tile      — contracts/tiles.yml keeps the Website catalog entry
                 resolving CMS_URL via service `cms` / router `cms`
                 (host_prefix www).
  6. docs      — docs/cms.md documents the feature (profile, tile, volume,
                 init-on-boot, edge recap, :latest note) and docs/README.md
                 indexes it (docs-as-contract).

Usage:  python3 tests/00-static/check_cms.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

CMS = ROOT / "services" / "cms.yml"
from compose_base import load as load_base
COMPOSE = load_base()  # merged include model (services live in compose-*.yml fragments)
TILES = ROOT / "contracts" / "tiles.yml"
ENV_EXAMPLE = ROOT / ".env.example"
BACKUP = ROOT / "scripts" / "backup.sh"
ALLOWLIST = ROOT / "scripts" / "no-latest-allowlist.txt"
SECURITY = ROOT / "contracts" / "security.yml"
DOC = ROOT / "docs" / "cms.md"
DOC_INDEX = ROOT / "docs" / "README.md"

RFC1918 = re.compile(
    r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b")

WWW_HOST = "www.${OPENSME_DOMAIN:-opensme.graphwiz.ai}"

# The docker-provider router labels the cms service must carry. The Host
# rule is BACKTICK-QUOTED on purpose: `Host(`www.…`)` — an unquoted
# Host() crashes/disables traefik v2 routing (same failure class as
# sogo6 / vc-room / status / ticketing). The rule is PATH-SCOPED to
# /admin + /api: the storefront router (web, priority 50) owns the
# plain content pages of the shared www.* vhost — Host()-only rules on
# BOTH routers would let priority decide every path and cms (100) would
# swallow the whole vhost (caught live 2026-12-26 before e2e).
CMS_HOST_RULE = (
    "traefik.http.routers.cms.rule="
    f"Host(`{WWW_HOST}`) && (PathPrefix(`/admin`) || PathPrefix(`/api`))"
)
CMS_LABELS = {
    "router enabled": "traefik.enable=true",
    "backtick-quoted Host rule": CMS_HOST_RULE,
    "websecure entrypoint":
        "traefik.http.routers.cms.entrypoints=websecure",
    "TLS on": "traefik.http.routers.cms.tls=true",
    "LE certresolver on www vhost (WEB_TLS_RESOLVER: fleet default, "
    "repo edge overrides)":
        "traefik.http.routers.cms.tls.certresolver=${WEB_TLS_RESOLVER:-mytlschallenge}",
    "loadbalancer port 3000":
        "traefik.http.services.cms.loadbalancer.server.port=3000",
    "watchtower auto-updates OFF (image is :latest-mutable)":
        "com.centurylinklabs.watchtower.enable=false",
}


def main() -> int:
    room = Result("cms")
    room.header("Layer 0: P4-2 CMS gate (cms profile + Website tile + "
                "www.* vhost + cms-data volume + init-on-boot)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    text = CMS.read_text() if CMS.exists() else ""
    cms_file = {}
    if text:
        try:
            cms_file = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            room.fail(f"services/cms.yml does not parse: {exc}")

    compose = COMPOSE  # already the merged model (compose_base.load)
    services = compose.get("services") or {}

    # ── 1. compose: the cms profile renders crap-cms ────────────────────
    room.info("Check 1: crap-cms under the cms profile (services/cms.yml)")
    cms = (cms_file.get("services") or {}).get("cms") or {}
    check(bool(cms), "services/cms.yml declares cms")
    check("cms" in (cms.get("profiles") or []),
          "cms renders under the cms profile")
    image = cms.get("image") or ""
    check(image == "${CMS_IMAGE:-ghcr.io/dkluhzeb/crap-cms:0.1.0-alpha.9}",
          "the image default stays ${CMS_IMAGE:-ghcr.io/dkluhzeb/"
          "crap-cms:0.1.0-alpha.9} (override via CMS_IMAGE, never a "
          "second repo; bump the pin deliberately, with a release note)")
    check("opensme-net" in (cms.get("networks") or []),
          "cms joins opensme-net (no new docker networks)")
    labels = cms.get("labels") or []
    for why, label in CMS_LABELS.items():
        check(label in labels, f"cms label: {why}")
    check("rule=Host(${OPENSME_DOMAIN" not in text
          and "rule=Host(www." not in text,
          "no unquoted Host(${OPENSME_DOMAIN…}) rule in cms.yml (unquoted "
          "Host() leaves the router permanently disabled)")
    health = (cms.get("healthcheck") or {})
    check("http://127.0.0.1:3000/" in " ".join(health.get("test") or []),
          "the healthcheck probes cms's own :3000 port")
    limits = ((cms.get("deploy") or {}).get("resources") or {}).get("limits") or {}
    check(bool(limits.get("cpus")) and bool(limits.get("memory")),
          "cms keeps deploy.resources.limits (cpu + memory)")
    # the image is version-pinned since 2026-12 (upstream publishes semver
    # tags now); a mutable allowlist entry would be a silent mutation vector
    allowlist = ALLOWLIST.read_text() if ALLOWLIST.exists() else ""
    check("crap-cms:latest" not in allowlist,
          "scripts/no-latest-allowlist.txt no longer lists crap-cms (the "
          "image is pinned, not mutable)")
    security = SECURITY.read_text() if SECURITY.exists() else ""
    check("crap-cms:latest" not in security,
          "contracts/security.yml no longer keeps the crap-cms mutable "
          "image entry (pinned now)")
    check("crap-cms:0.1.0-alpha.9" in security,
          "contracts/security.yml keeps the pinned crap-cms version")

    # ── 2. volume: named cms-data content volume ─────────────────────────
    room.info("Check 2: named content volume cms-data (config + SQLite)")
    vols = cms.get("volumes") or []
    check("cms-data:/config" in vols,
          "cms mounts the NAMED volume cms-data at /config (config + "
          "SQLite db + uploads survive re-creates)")
    check("cms-data" in (cms_file.get("volumes") or {}),
          "the top-level volumes block declares cms-data")
    backup = BACKUP.read_text() if BACKUP.exists() else ""
    check(re.search(r"\bcms-data\b", backup) is not None,
          "scripts/backup.sh carries cms-data (content is backed up, not "
          "only cached)")

    # ── 3. init-on-boot: scaffold /config, then serve from it ───────────
    room.info("Check 3: init-on-boot (first boot scaffolds /config)")
    cmd = " ".join(cms.get("command") or [])
    check("crap-cms init --no-input /config" in cmd,
          "the command scaffolds /config with `crap-cms init --no-input "
          "/config` when crap.toml is absent")
    check("test -f /config/crap.toml" in cmd,
          "the init step is guarded on /config/crap.toml (idempotent — a "
          "reboot must never re-scaffold over existing content)")
    check("exec crap-cms -C /config serve" in cmd,
          "the command then serves from the same directory (`crap-cms -C "
          "/config serve`)")
    check(cmd.find("crap-cms init") != -1
          and cmd.find("crap-cms init") < cmd.find("exec crap-cms"),
          "init runs BEFORE serve (a first boot without config would "
          "otherwise die on startup)")

    # ── 4. env: CMS_* declared + default-off tile wiring ─────────────────
    room.info("Check 4: CMS_* env declared and the tile default-off")
    env_example = ENV_EXAMPLE.read_text() if ENV_EXAMPLE.exists() else ""
    for var, why in (
        ("CMS_URL", ".env.example declares CMS_URL (the Website tile URL)"),
        ("CMS_IMAGE", ".env.example declares CMS_IMAGE (the pin override "
                      "for when upstream tags a semver release)"),
    ):
        check(re.search(rf"^{var}=", env_example, re.M) is not None, why)
    check("CMS_IMAGE=ghcr.io/dkluhzeb/crap-cms:" in env_example,
          "the CMS_IMAGE comment pins the SAME repo (ghcr.io/dkluhzeb/"
          "crap-cms:<tag>) as the override example")
    for svc in ("portal", "portal-web"):
        cenv = (services.get(svc) or {}).get("environment") or {}
        check(cenv.get("CMS_URL") == "${CMS_URL:-}",
              f"{svc} receives CMS_URL default-off (${{CMS_URL:-}} — the "
              "tile renders only once the operator sets it)")

    # ── 5. tile: the Website tile resolves CMS_URL ───────────────────────
    room.info("Check 5: Website tile contract (contracts/tiles.yml)")
    tiles = yaml.safe_load(TILES.read_text()) if TILES.exists() else {}
    entry = next((e for e in (tiles.get("catalog") or [])
                  if e.get("id") == "website"), None)
    check(entry is not None, "contracts/tiles.yml keeps the website entry")
    if entry:
        check(entry.get("tile") == "Website", "the tile is named 'Website'")
        check(entry.get("url_env") == "CMS_URL",
              "the tile resolves CMS_URL")
        check(entry.get("host_prefix") == "www",
              "host_prefix stays www (www.${OPENSME_DOMAIN} vhost)")
        check(entry.get("service") == "cms" and entry.get("router") == "cms",
              "the tile routes through service cms / router cms")

    # ── 6. docs: docs/cms.md documents the contract ──────────────────────
    room.info("Check 6: docs/cms.md (docs-as-contract)")
    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/cms.md exists")
    for token, why in (
        ("services/cms.yml", "the doc names the compose fragment"),
        ("crap-cms", "the doc names the CMS service/image"),
        ("cms-data", "the doc names the content volume"),
        ("init --no-input", "the doc documents the init-on-boot scaffold"),
        ("SQLite", "the doc names the embedded database"),
        ("/admin", "the doc names the admin UI path"),
        ("www.", "the doc names the www.* vhost"),
        ("backtick", "the doc warns about unquoted Host() rules"),
        ("opensme-net", "the doc pins the router network"),
        ("CMS_URL", "the doc documents the tile URL env"),
        ("CMS_IMAGE", "the doc documents the image override var"),
        ("Website", "the doc names the portal tile"),
        ("cms", "the doc names the enabling profile"),
        (":latest", "the doc keeps the upstream-tags-nothing note"),
        ("check_cms.py", "the doc names the gate that enforces it"),
        ("cms-host-rule-unquoted", "the doc names the mutation tooth"),
    ):
        check(token in doc, f"docs/cms.md: {why}")
    check(not RFC1918.search(doc),
          "no RFC1918 literals in docs/cms.md (not even in comments)")

    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("cms.md" in index,
          "docs/README.md indexes docs/cms.md (docs-as-contract)")

    # ── 7. basic pack + JSON gateway sidecar (web+shop redesign) ────────
    room.info("Check 7: cms-basic-pack + crap-rest sidecar (www.* "
              "storefront substrate)")
    pack = ROOT / "bootstrap" / "cms-basic-pack"
    for rel, why in (
        ("collections/pages.lua", "pages collection (Home + legal pages)"),
        ("collections/services.lua", "services collection"),
        ("collections/products.lua", "products collection (payment_link_url)"),
        ("collections/testimonials.lua", "testimonials collection"),
        ("collections/inquiries.lua", "inquiries collection (create=anyone)"),
        ("globals/site_settings.lua", "site_settings global (company + Impressum)"),
        ("globals/navigation.lua", "navigation global"),
        ("globals/footer.lua", "footer global"),
        ("hooks/auto_slug.lua", "auto_slug field hook"),
        ("hooks/notify_inquiry.lua", "inquiry notify hook"),
        ("jobs/process_inquiry.lua", "inquiry email job (CRAP_INQUIRY_TO)"),
        ("access/anyone.lua", "public read access helper"),
        ("access/authenticated.lua", "authenticated access helper"),
        ("access/admin_only.lua", "admin access helper"),
        ("crap-email.snippet.toml", "[email] toml snippet for the seed"),
        ("README.md", "pack README (what each file does)"),
    ):
        check((pack / rel).exists(), f"cms-basic-pack ships {rel} ({why})")
    seed = ROOT / "bootstrap" / "cms-seed.sh"
    check(seed.exists() and (seed.stat().st_mode & 0o111) != 0,
          "bootstrap/cms-seed.sh exists and is executable")
    seed_text = seed.read_text() if seed.exists() else ""
    check("--dry-run" in seed_text,
          "cms-seed.sh supports --dry-run (offline gate can verify "
          "idempotence without touching a stack)")
    check("restart" in seed_text.lower(),
          "cms-seed.sh restarts the cms so new schemas load")
    settings_text = ((pack / "globals" / "site_settings.lua").read_text()
                     if (pack / "globals" / "site_settings.lua").exists() else "")
    check("WEB_COMPANY_NAME" in settings_text and "CMS_CONTACT_EMAIL" in settings_text,
          "pack site_settings.lua adopts WEB_COMPANY_NAME + CMS_CONTACT_EMAIL "
          "at boot (generic bootstrap: a fresh instance never shows the "
          "'Meine Firma' scaffold)")
    check("crap.globals.update" in settings_text,
          "identity adoption writes the real site_settings record (not just "
          "a default_value no admin can edit)")
    rest = (cms_file.get("services") or {}).get("cms-rest") or {}
    check(bool(rest), "services/cms.yml declares the cms-rest sidecar")
    if rest:
        check(rest.get("image") == "${CMS_REST_IMAGE:-ghcr.io/dkluhzeb/"
              "crap-rest:0.1.0-alpha.9}",
              "cms-rest image version-locked to the cms train "
              "(0.1.0-alpha.9, same upstream alpha line)")
        check("cms" in (rest.get("profiles") or []),
              "cms-rest renders under the cms profile")
        check("cms" in (rest.get("depends_on") or []),
              "cms-rest depends on cms")
        rest_labels = rest.get("labels") or []
        check(not any("traefik" in str(l) for l in rest_labels),
              "cms-rest has NO traefik labels (internal-only: the JSON "
              "gateway is never exposed at the edge)")
        check(any("watchtower.enable=false" in str(l) for l in rest_labels),
              "cms-rest opts out of watchtower (alpha images move "
              "deliberately, never silently)")
        rest_limits = ((rest.get("deploy") or {}).get("resources") or {}
                       ).get("limits") or {}
        check(bool(rest_limits.get("cpus")) and bool(rest_limits.get("memory")),
              "cms-rest keeps deploy.resources.limits")
        # netns bundle (BND-03): cms-rest is a PASSENGER of the cms netns
        # (network_mode: "service:cms"), no longer a network member of
        # its own. Docker registers NO DNS name for a passenger, so the
        # cms OWNER's opensme-net endpoint must carry the 'cms-rest'
        # alias — that is what keeps the storefront (services/web.yml
        # REST_URL) and the e2e sidecar dialing http://cms-rest:8080.
        check(rest.get("network_mode") == "service:cms",
              "cms-rest is a netns passenger of cms (network_mode: "
              "'service:cms' — one namespace for the whole cms profile)")
        check(not rest.get("networks") and not rest.get("ports"),
              "cms-rest declares NO networks/ports of its own (illegal "
              "alongside network_mode; cms owns the network attachment)")
        owner_endpoint = ((cms.get("networks") or {}).get("opensme-net")
                          or {})
        check("cms-rest" in (owner_endpoint.get("aliases") or []),
              "the cms opensme-net endpoint carries the 'cms-rest' alias "
              "(passengers get no DNS name of their own — that alias is "
              "what keeps storefront + e2e sidecar dialing "
              "http://cms-rest:8080)")
    cms_env = cms.get("environment") or {}
    check(cms_env.get("CRAP_INQUIRY_TO") == "${CMS_INQUIRY_TO:-}",
          "cms receives CRAP_INQUIRY_TO default-off (inquiry mail needs "
          "an explicit operational mailbox)")
    check(cms_env.get("CRAP_SMTP_HOST") == "${CMS_SMTP_HOST:-}",
          "cms receives CRAP_SMTP_HOST from CMS_SMTP_HOST (relay comes "
          "from the operator, not hardcoded)")
    check("CMS_INQUIRY_TO=" in env_example and "CMS_REST_IMAGE=" in env_example,
          ".env.example declares CMS_INQUIRY_TO + CMS_REST_IMAGE")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
