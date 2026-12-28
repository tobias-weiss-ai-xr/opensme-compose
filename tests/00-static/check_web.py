#!/usr/bin/env python3
"""Static gate for the openSME storefront (basic website + shop).

Pins the web-tier contract:
  - services/web.yml: www-profile storefront, locally built image,
    explicit LOW priority under the cms router on the shared www.* vhost
  - cms router keeps explicit priority 100 (equal-length Host() rules
    MUST be disambiguated — rule-length defaults would misroute /admin)
  - cms-rest stays internal (no traefik labels, ever)
  - WEB_* / CMS_* env wiring in .env.example
  - spec + tile + docs contract (docs-as-contract)
"""
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402
from compose_base import load as load_base  # noqa: E402

RFC1918 = re.compile(r"\b(?:10|127)\.\d{1,3}\.\d{1,3}\.\d{1,3}\b|\b192\.168\.\d{1,3}\.\d{1,3}\b|\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b")

WEB = ROOT / "services" / "web.yml"
CMS = ROOT / "services" / "cms.yml"
ENV_EXAMPLE = ROOT / ".env.example"
TILES = ROOT / "contracts" / "tiles.yml"
SPEC = ROOT / "specs" / "services.yml"
DOC = ROOT / "docs" / "web.md"
DOC_INDEX = ROOT / "docs" / "README.md"
BUILD_DOC = ROOT / "images" / "web" / "BUILD.md"


def main() -> int:
    room = Result("web")
    room.header("Layer 0: storefront gate (www profile + shared www.* "
                "vhost priority split + internal rest gateway)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    def load(path: Path):
        if not path.exists():
            return {}
        try:
            return yaml.safe_load(path.read_text()) or {}
        except yaml.YAMLError as exc:
            room.fail(f"{path.name} does not parse: {exc}")
            return {}

    web_file = load(WEB)
    services = (web_file.get("services") or {})
    web = services.get("web") or {}
    cms_file = load(CMS)
    cms = (cms_file.get("services") or {}).get("cms") or {}
    rest = (cms_file.get("services") or {}).get("cms-rest") or {}

    # ── 1. service shape ────────────────────────────────────────────
    room.info("Check 1: opensme-web storefront service (services/web.yml)")
    check(bool(web), "services/web.yml declares web")
    if web:
        check("www" in (web.get("profiles") or []),
              "web renders under the www profile (the plain `web` profile "
              "is taken by the Next.js portal-web — no collision)")
        check(web.get("image") == "${WEB_IMAGE:-opensme/web:0.1.0}",
              "the image default stays opensme/web:0.1.0 (LOCAL build, "
              "override via WEB_IMAGE, never a registry pull)")
        build_cfg = web.get("build")
        build_ctx = build_cfg.get("context") if isinstance(build_cfg, dict) else build_cfg
        check(build_ctx == "./images/web",
              "web.yml carries build: ./images/web (no registry carries the "
              "image — compose auto-builds it when absent, which is what "
              "makes fresh demo/CI hosts boot the website tier at all; "
              "fleet hosts import first and skip the build)")
        dockerfile = (ROOT / "images" / "web" / "Dockerfile").read_text()
        check("FROM rust:1.97-alpine AS build" in dockerfile
              and "COPY --from=build" in dockerfile,
              "the Dockerfile compiles the musl binary IN-docker (multi-stage "
              "— no prebuilt binary ships in git, so an in-repo build MUST "
              "self-compile)")
        dockerignore = (ROOT / "images" / "web" / ".dockerignore").read_text()
        check("target/" in dockerignore,
              ".dockerignore excludes target/ (host cargo artifacts never "
              "bloat the build context)")
        check("opensme-net" in (web.get("networks") or []),
              "web joins opensme-net (no new docker networks)")
        deps = web.get("depends_on") or {}
        if isinstance(deps, dict):
            check(deps.get("cms", {}).get("condition") == "service_healthy"
                  and deps.get("cms-rest", {}).get("condition") == "service_healthy",
                  "web waits for healthy cms + cms-rest (content exists "
                  "before the first render)")
        else:
            check("cms" in deps and "cms-rest" in deps,
                  "web depends_on cms + cms-rest")
        labels = web.get("labels") or []
        check(any("watchtower.enable=false" in str(l) for l in labels),
              "web opts out of watchtower (local build — watchtower must "
              "never replace it)")
        check("web" not in str(web.get("profiles")),
              "www (not web) profile pins the storefront")
        limits = ((web.get("deploy") or {}).get("resources") or {}).get("limits") or {}
        check(bool(limits.get("cpus")) and bool(limits.get("memory")),
              "web keeps deploy.resources.limits (cpu + memory)")
        health = (web.get("healthcheck") or {})
        check("/healthz" in " ".join(health.get("test") or []),
              "the healthcheck probes the storefront's own /healthz")
        check(not (web.get("volumes")),
              "web is stateless (no volumes — content lives in cms-data)")

    # ── 2. router priority split on the shared www.* vhost ──────────
    room.info("Check 2: www.* priority split (cms 100 > web 50)")
    def prio(svc, name):
        for l in (svc.get("labels") or []):
            m = re.search(rf"routers\.{name}\.priority=(\d+)", str(l))
            if m:
                return int(m.group(1))
        return None
    check(prio(cms, "cms") == 100,
          "cms router pins priority=100 (above the storefront catch-all)")
    check(prio(web, "web") == 50,
          "web router pins priority=50 (catch-all below the cms admin)")
    cms_rule = next((str(l) for l in (cms.get("labels") or [])
                     if "routers.cms.rule=" in str(l)), "")
    check("PathPrefix(`/admin`)" in cms_rule and "PathPrefix(`/api`)" in cms_rule,
          "cms router is PATH-SCOPED to /admin + /api — Host()-only rules on "
          "both routers would let priority swallow the whole www vhost")
    web_rule = next((str(l) for l in (web.get("labels") or [])
                     if "routers.web.rule=" in str(l)), "")
    check("www." in web_rule,
          "web serves the www.* vhost (storefront + admin share it)")
    resolver_label = next((str(l) for l in (web.get("labels") or [])
                           if "tls.certresolver=" in str(l)), "")
    check(resolver_label
          == 'traefik.http.routers.web.tls.certresolver=${WEB_TLS_RESOLVER:-mytlschallenge}',
          "web router names the LE certresolver via WEB_TLS_RESOLVER "
          f"(fleet default mytlschallenge, repo edge letsencrypt) — got: {resolver_label!r}")
    check("${WEB_TLS_RESOLVER:-mytlschallenge}" in (ROOT / "services/cms.yml").read_text(),
          "cms router uses the same WEB_TLS_RESOLVER default (both www "
          "routers must name the SAME edge's resolver)")
    rest_labels = rest.get("labels") or []
    check(not any("traefik" in str(l) for l in rest_labels),
          "cms-rest still has NO traefik labels (internal JSON gateway)")

    # ── 3. env wiring ───────────────────────────────────────────────
    room.info("Check 3: WEB_* env declared (default-off)")
    env_example = ENV_EXAMPLE.read_text() if ENV_EXAMPLE.exists() else ""
    for var, why in (
        ("WEB_IMAGE", ".env.example declares WEB_IMAGE (local-build pin override)"),
        ("WEB_COMPANY_NAME", ".env.example declares WEB_COMPANY_NAME (fallback brand)"),
        ("WEB_CMS_EMAIL", ".env.example declares WEB_CMS_EMAIL (optional read-only login)"),
        ("WEB_CMS_PASSWORD", ".env.example declares WEB_CMS_PASSWORD"),
        ("WEB_CACHE_TTL_SECS", ".env.example declares WEB_CACHE_TTL_SECS"),
    ):
        check(re.search(rf"^{var}=", env_example, re.M) is not None, why)
    wenv = web.get("environment") or {}
    check(wenv.get("CMS_LOGIN_EMAIL") == "${WEB_CMS_EMAIL:-}",
          "web receives CMS_LOGIN_EMAIL from WEB_CMS_EMAIL default-off")
    check(wenv.get("REST_URL") == "http://cms-rest:8080",
          "web dials the INTERNAL gateway (cms-rest:8080 on opensme-net)")

    # ── 4. spec contract ────────────────────────────────────────────
    room.info("Check 4: specs/services.yml web entry")
    spec = load(SPEC).get("services") or {}
    entry = spec.get("web") or {}
    check(bool(entry), "specs/services.yml declares the web service")
    if entry:
        check(entry.get("image") == "opensme/web:0.1.0",
              "spec pins the local build tag opensme/web:0.1.0")
        check(entry.get("profiles") == ["www"], "spec records the www profile")
        check("cms" in (entry.get("depends_on") or []),
              "spec records the cms dependency")
        check(entry.get("traefik_labels") is True,
              "spec records the traefik edge labels")

    # ── 5. build + docs contract ────────────────────────────────────
    room.info("Check 5: images/web build docs + docs/web.md (docs-as-contract)")
    build_doc = BUILD_DOC.read_text() if BUILD_DOC.exists() else ""
    check(bool(build_doc), "images/web/BUILD.md exists (build-host flow)")
    check("x86_64-unknown-linux-musl" in build_doc,
          "BUILD.md pins the static musl target")
    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/web.md exists")
    for token, why in (
        ("services/web.yml", "the doc names the compose fragment"),
        ("opensme-web", "the doc names the storefront binary"),
        ("cms-rest", "the doc names the internal JSON gateway"),
        ("www.", "the doc names the www.* vhost"),
        ("priority", "the doc explains the router priority split"),
        ("cms-data", "the doc names the content volume"),
        ("payment_link_url", "the doc documents the Stripe Payment Link field"),
        ("stale", "the doc documents stale-while-error behavior"),
        ("/kontakt", "the doc documents the contact form"),
        ("check_web.py", "the doc names the gate that enforces it"),
        ("www", "the doc names the enabling profile"),
    ):
        check(token in doc, f"docs/web.md: {why}")

    # ── 6. generic bootstrap wiring ─────────────────────────
    room.info("Check 6: generic bootstrap (greenfield + tenant factory)")
    makefile = (ROOT / "Makefile").read_text()
    check("WWW_FILES := -f services/cms.yml -f services/web.yml" in makefile,
          "Makefile pins WWW_FILES = cms.yml + web.yml (the storefront "
          "fragments join the compose chain)")
    check("WWW_ENTRY := -f compose-www.yml" in makefile,
          "Makefile pins WWW_ENTRY = compose-www.yml (the lean website-only "
          "entry — no portal fragment, no OIDC guards)")
    www_case = makefile.split("else ifeq ($(PROFILE),www)")[1].split("else ifeq")[0]
    check("--profile standalone" in www_case and "--profile cms" in www_case
          and "--profile www" in www_case,
          "the www PROFILE case activates ALL THREE profiles (standalone "
          "traefik + cms/cms-rest + web — missing flags leave the tier "
          "dormant: config succeeds, the site 404s)")
    check("$(CORE_FILES)" not in www_case,
          "the www PROFILE case does NOT pull the full-suite entry "
          "(docker-compose.yml includes the portal — its OIDC :? guards "
          "would hard-fail a website-only .env)")
    www_entry = load(ROOT / "compose-www.yml")
    inc = [str(p) for p in (www_entry.get("include") or [])]
    check("compose-core.yml" in inc and "compose-edge.yml" in inc
          and not any("portal" in p or "collab" in p for p in inc),
          "compose-www.yml includes edge + core ONLY (no portal/collab)")
    upall = makefile.split("\nup-all:")[1].split("up -d")[0]
    check("--profile www" in upall and "--profile store" in upall,
          "up-all enables the www profile (the storefront tier boots with "
          "the full suite)")
    check("up-www:" in makefile and "PROFILE=www" in makefile,
          "up-www target exists (website-only instance: traefik + cms + "
          "cms-rest + web)")
    check('$(error Unknown PROFILE "$(PROFILE)". Use: soho, www, small, medium, or custom)' in makefile,
          "the Makefile PROFILE switch accepts www (website-only tier)")
    check("build-web:" in makefile,
          "build-web target exists (the storefront image is locally built, "
          "never pulled)")
    check("\ndemo:" in makefile and "\ndemo-dry:" in makefile
          and "\ndemo-live:" in makefile,
          "make demo / demo-dry / demo-live wrap the demo scripts (the "
          "eval entry is discoverable from make help, not just the README)")
    check("export WEB_TLS_RESOLVER := letsencrypt" in makefile
          and "$(filter up-all up-www bootstrap-all" in makefile.replace(" ", " "),
          "Makefile exports WEB_TLS_RESOLVER=letsencrypt for repo-edge "
          "targets (www PROFILE, up-all, up-www, bootstrap-all — a router "
          "naming an unknown resolver is dropped, www.* 404s)")
    cms_env = cms.get("environment") or {}
    check(cms_env.get("WEB_COMPANY_NAME") == "${WEB_COMPANY_NAME:-}"
          and cms_env.get("CMS_CONTACT_EMAIL") == "${CMS_CONTACT_EMAIL:-}",
          "cms.yml passes WEB_COMPANY_NAME + CMS_CONTACT_EMAIL through (the "
          "pack identity seed reads them at boot)")
    factory = (ROOT / "scripts" / "instance-factory.py").read_text()
    for token, why in (
        ("WEBSITE_FILES = (\"services/cms.yml\", \"services/web.yml\")",
         "factory merges the storefront fragments when website: true"),
        ("WEBSITE_SECRETS", "factory lists the CMS logins as operator secrets"),
        ("svc.pop(\"profiles\", None)",
         "factory strips suite profile gates (tenant composition is the "
         "factory's decision — leaked profiles silently skip services)"),
        ("WEBSITE_VHOST_PREFIX = \"www\"",
         "factory serves the tenant website on www.<sub>.<tenant_parent>"),
    ):
        check(token in factory, f"instance-factory.py: {why}")
    example_manifest = (ROOT / "scripts" / "company.example.yml").read_text()
    check("website: true" in example_manifest,
          "company.example.yml opts the website tier in (generic SME "
          "instance ships with its own website + shop)")
    bc = (ROOT / "scripts" / "bootstrap-company.py").read_text()
    check('"website",' in bc,
          "bootstrap-company.py accepts the website manifest key")
    fdns = (ROOT / "scripts" / "factory-dns.py").read_text()
    check("def website_record" in fdns and "*website_record(m)" in fdns,
          "factory-dns.py renders the www routing row (CNAME/A, same "
          "fleet-edge shape as the portal)")
    boot = (ROOT / "scripts" / "bootstrap.sh").read_text()
    check("bootstrap/cms-seed.sh" in boot and "--company" in boot,
          "bootstrap.sh runs the cms seed + takes --company (one command "
          "sets up the suite WITH its website)")
    check("--tier)" in boot and 'TIER="all"' in boot
          and "make up PROFILE=\"$TIER\"" in boot,
          "bootstrap.sh takes --tier (www = website-only bootstrap: the "
          "lean tier instead of the full suite)")
    check("--tier www: no portal/IdP" in boot,
          "bootstrap.sh --tier www auto-skips OIDC provisioning + surveys "
          "(no portal/IdP in the website tier)")
    check(not RFC1918.search(doc),
          "no RFC1918 literals in docs/web.md (not even in comments)")
    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("web.md" in index, "docs/README.md indexes docs/web.md")

    # ── 6. tiles: the Website tile stays on www.* via CMS_URL ───────
    room.info("Check 6: Website tile contract (contracts/tiles.yml)")
    tiles = yaml.safe_load(TILES.read_text()) if TILES.exists() else {}
    entry = next((e for e in (tiles.get("catalog") or [])
                  if e.get("id") == "website"), None)
    check(entry is not None, "contracts/tiles.yml keeps the website entry")
    if entry:
        check(entry.get("url_env") == "CMS_URL",
              "the Website tile resolves CMS_URL (now the storefront home)")
        check(entry.get("host_prefix") == "www",
              "host_prefix stays www")

    # ── 7. demo: the storefront is the demo's front door ─────────
    room.info("Check 7: demo.sh boots the website tier (default ON)")
    demo = (ROOT / "scripts" / "demo.sh").read_text()
    common = (ROOT / "scripts" / "demo-common.sh").read_text()
    check("WITH_WEBSITE=true" in demo,
          "demo.sh defaults WITH_WEBSITE=true (the storefront is what an "
          "SME evaluator clicks first)")
    check("--no-website" in demo,
          "demo.sh takes --no-website (the website tier is opt-out, "
          "not opt-in)")
    check("demo-common.sh" in demo,
          "demo.sh sources the shared demo plumbing (scripts/"
          "demo-common.sh — chain builder + pw() + log helpers)")
    check("services/cms.yml" in common and "services/web.yml" in common
          and "--profile cms --profile www" in common
          and "PROFILE_FLAGS=(--profile standalone)" in common,
          "demo-common.sh builds the chain with cms + web fragments and "
          "all three profiles (standalone cms www — missing cms/www leaves "
          "the tier silently dormant)")
    check("export WEB_TLS_RESOLVER=letsencrypt" in common,
          "demo-common.sh exports WEB_TLS_RESOLVER=letsencrypt (both demo "
          "edges are the in-repo one — the fleet-default resolver name "
          "would make Traefik drop the www routers)")
    for var in ("CMS_ADMIN_EMAIL", "CMS_ADMIN_PASSWORD", "WEB_CMS_EMAIL",
                "WEB_CMS_PASSWORD", "WEB_COMPANY_NAME", "CMS_CONTACT_EMAIL"):
        check(re.search(rf"^{var}=", demo, re.M) is not None,
              f"demo.sh generates {var} (cms-seed.sh needs the CMS logins "
              "on first boot)")
    check("CMS_SEED_ENV_FILE" in demo and "bootstrap/cms-seed.sh" in demo,
          "demo.sh runs cms-seed.sh (idempotent content pack + CMS "
          "logins) after the stack is up")
    check("/healthz" in demo and "www." in demo,
          "demo.sh waits for the storefront /healthz through the edge")
    check("CMS_ADMIN" in demo and "/admin" in demo,
          "demo.sh prints the website + CMS admin URLs and login in the "
          "credentials block")
    check("--dry-run" in demo and "DRY_RUN" in demo,
          "demo.sh takes --dry-run (plan print — chain, profiles, tier — "
          "zero side effects, mirrors bootstrap.sh)")
    live = (ROOT / "scripts" / "demo-live.sh").read_text()
    check("WITH_WEBSITE=true" in live and "--no-website" in live,
          "demo-live.sh boots the website tier by default (--no-website "
          "skips) — the public demo shows the storefront")
    check("demo-common.sh" in live,
          "demo-live.sh sources the shared demo plumbing (scripts/"
          "demo-common.sh — the live chain differs only in the overlay: "
          "demo.live.yml)")
    check('demo_build_chain "profiles/demo.live.yml"' in live,
          "demo-live.sh builds its chain through demo-common.sh with the "
          "demo.live.yml overlay")
    for var in ("CMS_ADMIN_EMAIL", "CMS_ADMIN_PASSWORD", "WEB_CMS_EMAIL",
                "WEB_CMS_PASSWORD", "WEB_COMPANY_NAME", "CMS_CONTACT_EMAIL"):
        check(re.search(rf"^{var}=", live, re.M) is not None,
              f"demo-live.sh generates {var} in the .env heredoc (cms-seed "
              "needs the CMS logins on first boot)")
    # WEB_TLS_RESOLVER for demo-live is covered by the demo-common.sh
    # check above (same export serves both demo edges).
    check("www.${OPENSME_DOMAIN}" in live,
          "demo-live.sh checks + prints the www.<domain> DNS row and URL")
    check("CMS_SEED_ENV_FILE" in live and "bootstrap/cms-seed.sh" in live,
          "demo-live.sh runs cms-seed.sh (content pack + CMS logins)")
    rt = (ROOT / "tests" / "05-e2e" / "runtime_truth.py").read_text()
    check("services/cms.yml" in rt and "services/web.yml" in rt
          and '("standalone", "cms", "www")' in rt and "--profile" in rt
          and "COMPOSE_PROFILES=" not in rt,
          "runtime_truth.py declares the website tier (fragments in the "
          "chain + CLI --profile flags — compose IGNORES the COMPOSE_PROFILES "
          "env var once a services/*.yml fragment joins the chain, "
          "reproduced 2026-12-27)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
