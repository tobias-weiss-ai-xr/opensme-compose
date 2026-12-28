#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""instance-factory.py — P5-1 factory core: one compose project per customer.

MODEL (product decision, do NOT change): one DOCKER-COMPOSE DEPLOYMENT per
customer, NOT one LXC CT per customer. Isolation lives at the compose-project
level; customers may share a host CT:

  * COMPOSE_PROJECT_NAME = <subdomain>            (project-level isolation)
  * tenant-owned docker networks named <sub>-*    (tenants on one host cannot
    address each other's containers)
  * tenant-owned named volumes named <sub>-*      (no storage crosstalk)
  * container_name prefix <sub>-                  (unique on a shared host)

The suite (repo docker-compose.yml) stays the single source: the factory
loads it, drops the services the FLEET edge/host owns (the built-in traefik
pair — the fleet traefik fronts every tenant with its mytlschallenge ACME
HTTP-01 — and the host-netns SFU vc-livekit, whose host ports two tenants
could never share), prefixes everything
per tenant and renders a self-contained tenant directory:

    <out>/<sub>/
      docker-compose.tenant.yml   derived from the suite compose
      .env.<sub>                  tenant env (domains, tiles) — secrets are
                                  NEVER embedded, only referenced
      host_vars/<sub>.yaml        ansible stub for the opensme_suite role
      postgres-init/              copied so the tenant dir boots standalone

CERT GLUE: every tenant service the fleet edge fronts (EDGE_SERVICES) gets
the fleet-edge router labels — backtick-quoted Host rule for the tenant
vhost, web → websecure redirect, `tls.certresolver=mytlschallenge` (THE
fleet ACME HTTP-01 resolver, roles/traefik). The DNS half of the glue —
the per-customer record set that makes the edge answer for the tenant
vhost at all — is scripts/factory-dns.py (see docs/instance-factory.md).

Usage:
    scripts/instance-factory.py --render company.yml --out tenants/
    scripts/instance-factory.py --dns-dry-run company.yml   # tenant DNS +
                                                            # cert glue (JSON)
    scripts/instance-factory.py --selftest

The manifest schema (scripts/company.example.yml) is loaded through
bootstrap-company.load() and the tile hosts through its tile_overlay() —
the factory never re-implements them (the same seam config_profiles.py
uses). Deterministic: rendering one manifest twice yields byte-identical
files, so re-runs are diffable and CI can pin artifacts.

The `website: true` manifest key merges the storefront fragments
(cms/cms-rest/web) into the bundle, serves www.<sub>.<tenant_parent> on
the fleet edge and adds the www DNS row — the website tier stays OFF for
manifests without the key (negative-pinned in the selftest).

`--selftest` renders a fixture tenant fully offline and validates every
isolation invariant above (plus a second tenant to prove name disjointness).
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import yaml

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
def load_suite_compose(extra_files: tuple = ()) -> dict:
    """Base compose model, include-aware.

    docker-compose.yml is an include: wrapper around the compose-*.yml
    fragments (edge/core/portal/collab); the factory renders tenant
    bundles from the merged model. `extra_files` merges further
    standalone fragments (the website tier fragments) into the SAME
    model — each fragment is self-contained (own YAML anchors), so the
    per-file safe_load keeps anchor resolution correct.
    """
    entry = ROOT / "docker-compose.yml"
    model: dict = {}
    files = [entry, *(ROOT / p for p in extra_files)]
    doc = yaml.safe_load(entry.read_text()) or {}
    for inc in doc.get("include") or []:
        p = inc.get("path") if isinstance(inc, dict) else inc
        files.append(ROOT / p)
    for f in files:
        part = yaml.safe_load(f.read_text()) or {}
        for k, v in part.items():
            if k in model and isinstance(model[k], dict) and isinstance(v, dict):
                model[k].update(v)
            else:
                model[k] = v
    model.pop("include", None)
    return model


SUITE_COMPOSE = ROOT / "docker-compose.yml"
TEMPLATE_DIR = ROOT / "templates" / "instance"
FLEET_ZONE = "opensme.graphwiz.ai"   # leak detector: fleet-default zone
EDGE_KEY = "traefik-web"             # fleet traefik network (fleet-owned, shared)
EDGE_SERVICES = {"portal"}           # tenant services the fleet edge reaches
# Tenant edge upstream ports (the fleet edge routes these; mirror of the
# system-traefik profile's loadbalancer.server.port pins).
EDGE_SERVICE_PORTS = {"portal": "8080", "cms": "3000", "web": "8080"}
INTERNAL_NET_KEY = "opensme-net"

# ── Website tier (generic bootstrap) ───────────────────────────────
# The storefront services live in STANDALONE fragments (services/cms.yml
# + services/web.yml), not in the compose include chain — merged into
# the tenant model only when the manifest opts in (website: true).
# Both public routers answer the shared www.<sub>.<tenant_parent> vhost
# on the fleet edge; the CMS keeps the /admin + /api slice (priority
# 100), the storefront is the catch-all (priority 50). CMS logins are
# operator secrets (WEBSITE_SECRETS); the content pack + users are
# installed by bootstrap/cms-seed.sh against the tenant env file.
WEBSITE_FILES = ("services/cms.yml", "services/web.yml")
WEBSITE_SERVICES = ("cms", "cms-rest", "web")
WEBSITE_PUBLIC = ("cms", "web")           # fleet-edge vhosts
WEBSITE_VHOST_PREFIX = "www"
# Operator-provided (never rendered into the bundle): the CMS admin and
# the read-only storefront login; bootstrap/cms-seed.sh creates both
# users from these values.
WEBSITE_SECRETS = ("CMS_ADMIN_EMAIL", "CMS_ADMIN_PASSWORD",
                   "WEB_CMS_EMAIL", "WEB_CMS_PASSWORD")
SOURCE_DIR_VAR = "OPENSME_SOURCE_DIR"
# Services the FLEET edge/host owns; a tenant project never runs them.
# The fleet traefik owns ports 80/443 on the shared host CT; the fleet SFU
# (vc-livekit) binds the HOST netns directly (7880–7882) — two tenants on
# one host CT could never share it, so it is fleet-owned like the edge.
EXCLUDED_SERVICES = {"traefik", "traefik-docker-proxy", "vc-livekit",
                     "vc-room",  # vc-room depends_on vc-livekit (host SFU
                     # whose ports two tenants can never share) — keeping
                     # the dependent would render an invalid project
                     # (depends_on undefined service).
                     "events-gateway"}  # opt-in fleet feature (profiles:
    # [events-gateway]); a tenant slice has no use for it and it only
    # carries a build context — see TENANT_PULL_IMAGES below.
# whose ports two tenants can never share) — keeping the dependent would
# render an invalid project (depends_on undefined service).
# Tenant service domains mirror the fleet .env.example convention
# (<role>.<OPENSME_DOMAIN>), i.e. here <role>.<sub>.<tenant_parent>.
# MAIL_DOMAIN comes from the manifest itself (the customer's mail domain).
SERVICE_DOMAIN_PREFIX = {
    "PORTAL_DOMAIN": "home",
    "OPENCLOUD_DOMAIN": "cloud",
    "SOGO_DOMAIN": "webmail",
    "WORLD_OFFICE_DOMAIN": "office",
    "ZITADEL_DOMAIN": "auth",
    "CALENDAR_DOMAIN": "calendar",
    "VC_DOMAIN": "vc",
}
DOMAIN_ORDER = ["OPENSME_DOMAIN", "PORTAL_DOMAIN", "OPENCLOUD_DOMAIN",
                "MAIL_DOMAIN", "SOGO_DOMAIN", "WORLD_OFFICE_DOMAIN",
                "ZITADEL_DOMAIN", "CALENDAR_DOMAIN", "VC_DOMAIN"]

# ── P5-1 e2e glue: tenant DNS + fleet-edge certificate ────────────────
# The tenant compose has NO edge of its own (the built-in traefik pair is
# dropped): the FLEET traefik fronts every tenant vhost — DNS points each
# name at the shared edge host, the edge terminates TLS with its ACME
# certresolver (mytlschallenge, HTTP-01 — the same resolver the fleet
# mail stacks pin, mail/sogo6.yml + mail/stalwart.yml) and forwards into
# the tenant project over the external edge network. The resolver NAME
# itself is imported from scripts/factory-dns.py below (_load_factory_dns)
# — one source of truth, so the DNS half and the compose half of the glue
# can never disagree.
EDGE_ENTRYPOINT = "websecure"
EDGE_IP_ENV = "FACTORY_EDGE_IPV4"      # operator override, never a secret
EDGE_IP_DEFAULT = "192.0.2.10"         # RFC 5737 doc-range placeholder —
                                       # keeps the offline dry-run deterministic
INTERP_DEFAULT_RE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*):-([^}]*)\}")
REQUIRED_SECRET_RE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*):\?")


def die(msg, code=2):
    print(f"[factory] x {msg}", file=sys.stderr)
    sys.exit(code)


def _load_factory_dns():
    """Import scripts/factory-dns.py (dash-named, ergo importlib) — the
    ACME resolver name stays in ONE place: the DNS half and the compose
    half of the cert glue must never disagree (a second name here would
    let them drift)."""
    spec = importlib.util.spec_from_file_location(
        "factory_dns_instance_factory", str(SCRIPTS / "factory-dns.py"))
    if spec is None or spec.loader is None:  # pragma: no cover - layout change
        raise RuntimeError("factory-dns.py not found next to instance-factory.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# THE fleet ACME resolver (roles/traefik:
# --certificatesresolvers.mytlschallenge...). Reused from factory-dns.py —
# never invent a second name. The module handle is kept: P5-3 reuses its
# own_domain() helper so the DNS half and the compose half of the glue
# cannot disagree on what an own-domain tenant is.
_FACTORY_DNS = _load_factory_dns()
CERT_RESOLVER = _FACTORY_DNS.CERT_RESOLVER


def _load_bootstrap():
    """Import scripts/bootstrap-company.py (dash-named, hence importlib)."""
    spec = importlib.util.spec_from_file_location(
        "bootstrap_company", str(SCRIPTS / "bootstrap-company.py"))
    if spec is None or spec.loader is None:  # pragma: no cover - layout change
        raise RuntimeError("bootstrap-company.py not found next to instance-factory.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_factory_quota():
    """Import scripts/factory-quota.py (dash-named, ergo importlib) — the
    P5-2 tier sizing (seat caps, per-service-class resource limits, disk
    quotas in the profiles' x-quota blocks) stays in ONE place: the factory
    render and the factory-quota sheet must never disagree on a limit."""
    spec = importlib.util.spec_from_file_location(
        "factory_quota_instance_factory", str(SCRIPTS / "factory-quota.py"))
    if spec is None or spec.loader is None:  # pragma: no cover - layout change
        raise RuntimeError("factory-quota.py not found next to instance-factory.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def effective_manifest(m: dict, tenant_parent: str | None) -> dict:
    """Same defaults bootstrap-company/config_profiles apply to a manifest."""
    if tenant_parent:
        m["tenant_parent"] = tenant_parent
    m.setdefault("tenant_parent", "opensme.graphwiz.ai")
    # P5-3: an own_domain manifest serves the customer's OWN domain — it
    # defaults company_domain AND mail_domain (explicit keys still win);
    # the <sub>.<tenant_parent> base keeps working alongside it (the
    # per-service vhosts stay on the fleet-managed parent zone).
    default_dom = _FACTORY_DNS.own_domain(m) \
        or (m["subdomain"] + "." + m["tenant_parent"])
    m.setdefault("mail_domain", default_dom)
    m.setdefault("company_domain", default_dom)
    return m


def tenant_domains(m: dict) -> dict:
    """{VAR: host} — the per-tenant service domain set (see prefix table)."""
    base = m["subdomain"] + "." + m["tenant_parent"]
    doms = {"OPENSME_DOMAIN": base, "MAIL_DOMAIN": m["mail_domain"]}
    for var, role in SERVICE_DOMAIN_PREFIX.items():
        doms[var] = f"{role}.{base}"
    return doms


def tile_hosts(m: dict) -> dict:
    """{PORTAL: host, MAIL: host, ...} — bootstrap-company.tile_overlay parsed
    back out: exactly the seam config_profiles.py uses (one tile table only)."""
    hosts = {}
    for kv in _load_bootstrap().tile_overlay(m):
        key, url = kv.split("=", 1)
        hosts[key.removesuffix("_URL")] = urlparse(url).hostname
    return hosts


# ── tenant DNS record set + fleet-edge cert glue (offline dry-run) ────


def dns_plan(m: dict, edge_ip: str | None = None) -> dict:
    """The P5-1 e2e glue rendered OFFLINE: the tenant DNS record set plus
    the fleet-edge certificate model, as one reviewable JSON document.

    Render-always/publish-never: the factory NEVER writes the live zone —
    publishing stays an operator action, the same gated discipline as the
    bootstrap-company P3-1 DNS push. Every tenant vhost (the tile hosts,
    single source bootstrap-company.tile_overlay / tenant_domains) gets an
    explicit A record on the shared fleet edge host, plus a `*.<base>`
    catch-all for overlays added later; TLS terminates on the EDGE with
    certresolver CERT_RESOLVER (ACME HTTP-01 — the challenge answers on the
    very name the record creates), never inside the tenant project.

    The mail TXT set (SPF/DMARC/DKIM) is deliberately NOT re-rendered here:
    bootstrap-company's plan owns it — one DNS table per discipline, the
    same single-seam rule as the tiles."""
    edge_ip = (edge_ip or os.environ.get(EDGE_IP_ENV, "").strip()
               or EDGE_IP_DEFAULT)
    sub, base = m["subdomain"], m["subdomain"] + "." + m["tenant_parent"]
    hosts = {"base (zone apex)": base, "wildcard catch-all": f"*.{base}"}
    # P5-3: a customer own-domain rides the edge too — the A row the
    # customer points their zone at (the TXT rows incl. the per-org DKIM
    # selector are owned by scripts/factory-dns.py, one DNS table per
    # discipline).
    own = _FACTORY_DNS.own_domain(m)
    if own:
        hosts["customer own-domain (P5-3)"] = own
    hosts.update({var: host for var, host in tenant_domains(m).items()
                  if host != base})
    tile = tile_hosts(m)
    for tile_key, host in tile.items():
        hosts[f"{tile_key} tile vhost"] = host
    records = []
    seen = set()
    for purpose, host in hosts.items():
        if host in seen:
            continue
        seen.add(host)
        records.append({
            "type": "A",
            "name": host,
            "value": edge_ip,
            "ttl": 3600,
            "purpose": purpose,
            "tls": {"terminated_on": "fleet edge (shared host CT)",
                    "entrypoint": EDGE_ENTRYPOINT,
                    "certresolver": CERT_RESOLVER,
                    "acme": "HTTP-01 — the fleet traefik answers the "
                            "challenge on this very hostname"},
        })
    return {
        "zone": m["tenant_parent"],
        "tenant_base": base,
        "edge_ip": edge_ip,
        "edge_network": EDGE_KEY,
        "publish": "review-only — instance-factory never writes the live zone",
        "records": records,
        "cert_glue": {
            "model": f"DNS points every tenant vhost at the shared fleet edge "
                     f"host ({edge_ip}); the FLEET traefik terminates TLS "
                     f"(entrypoint {EDGE_ENTRYPOINT}, certresolver "
                     f"{CERT_RESOLVER}, ACME HTTP-01) and forwards into the "
                     f"tenant project over the external '{EDGE_KEY}' network",
            "tenant_side": [
                "tenant compose joins the external fleet edge network "
                f"'{EDGE_KEY}' (it runs no edge of its own)",
                f".env.{sub} sets OPENSME_EDGE_NETWORK={EDGE_KEY}",
                "no manual certificate step — the ACME HTTP-01 challenge is "
                "answered by the fleet edge once the A record resolves",
            ],
            "mail_txt_set": "owned by bootstrap-company.py --dry-run "
                            "(SPF/DMARC/DKIM, P3-1) — not duplicated here",
        },
    }


def dns_plan_text(m: dict, edge_ip: str | None = None) -> str:
    """The deterministic stdout form of the DNS dry-run (JSON document)."""
    return json.dumps(dns_plan(m, edge_ip), indent=2, ensure_ascii=False)


# ── fleet-edge tenant routers (the compose half of the cert glue) ─────
def tenant_vhost(m: dict, name: str) -> str:
    """The tenant vhost a fleet-edge-fronted service answers on — same
    <role>.<sub>.<tenant_parent> scheme tenant_domains() renders into
    .env.<sub> (one domain table, one source)."""
    base = m["subdomain"] + "." + m["tenant_parent"]
    role = SERVICE_DOMAIN_PREFIX.get(name.upper() + "_DOMAIN", name)
    return f"{role}.{base}"


def tenant_base(m: dict) -> str:
    """The customer domain <sub>.<tenant_parent> (the name the
    factory-dns edge record routes)."""
    return m["subdomain"] + "." + m["tenant_parent"]


_SECURITY_HEADERS_CACHE: list | None = None


def _security_header_labels() -> list:
    """The suite's security-headers middleware definition labels — read
    from services/cms.yml at render time (single source: the byte-for-byte
    pin lives in tests/00-static/check_security_headers.py). The tenant
    bundle replaces the storefront services' own labels with fleet-edge
    glue, so the DOCKER-provider middleware definition must ride along or
    the routers' `security-headers@docker` reference dangles."""
    global _SECURITY_HEADERS_CACHE
    if _SECURITY_HEADERS_CACHE is None:
        suite = load_suite_compose(WEBSITE_FILES)
        lbls = ((suite.get("services") or {}).get("cms") or {}).get("labels") or []
        _SECURITY_HEADERS_CACHE = [lb for lb in lbls
                                   if str(lb).startswith(
                                       "traefik.http.middlewares.security-headers.")]
    return _SECURITY_HEADERS_CACHE


def edge_labels(m: dict, name: str, edge_network: str = EDGE_KEY) -> list:
    """The per-tenant fleet-edge router labels (the CERT GLUE, P5-1).

    The fleet traefik runs ACME HTTP-01 via
    `--certificatesresolvers.mytlschallenge` (roles/traefik), so a tenant
    router pinning `tls.certresolver=mytlschallenge` gets its certificate
    for <vhost> issued automatically once the DNS record
    (scripts/factory-dns.py) resolves. Shape mirrors the in-repo
    counterpart profiles/system-traefik.yml:

      * BACKTICK-QUOTED Host rule — an unquoted Host(...) is parsed by
        traefik v2 as 'not defined' → router created but permanently
        DISABLED → 404 vhost (the sogo6/vc/surveys failure class),
      * web router (https-redirect) + websecure router (TLS via THE fleet
        resolver) — never `letsencrypt`, which does not exist on the
        fleet edge (nonexistent-resolver → permanent 404),
      * the tenant PORTAL rule also serves the customer domain (the name
        the factory-dns CNAME/A record routes — DNS and router rule
        cover each other) and, when the manifest carries `own_domain`
        (P5-3), the customer's own domain on the same backtick-quoted
        rule,
      * `<sub>-`-prefixed router/service names — two tenants on one edge
        must never define the same router name,
      * explicit docker network pin so the edge resolves the container.
    """
    router = f"{m['subdomain']}-{name}"
    host = tenant_vhost(m, name)
    port = EDGE_SERVICE_PORTS.get(name, "8080")
    if m.get("website") and name in WEBSITE_PUBLIC:
        # WEBSITE TIER: both storefront routers answer the shared
        # www.<sub>.<tenant_parent> vhost. The CMS keeps the /admin +
        # /api slice (priority 100), the storefront is the catch-all
        # (priority 50) — explicit priorities are REQUIRED (equal-length
        # Host() rules; rule-length defaults would misroute /admin — the
        # misroute class caught live on the graphwiz host, 2026-12-26).
        # Backtick-quoted Host() + PathPrefix() (unquoted = 'not
        # defined' → router permanently disabled).
        vhost = f"{WEBSITE_VHOST_PREFIX}.{m['subdomain']}.{m['tenant_parent']}"
        if name == "cms":
            rule = (f"Host(`{vhost}`) && (PathPrefix(`/admin`)"
                    f" || PathPrefix(`/api`))")
            priority = "100"
        else:
            rule = f"Host(`{vhost}`)"
            priority = "50"
        return [
            "traefik.enable=true",
            f"traefik.docker.network={edge_network}",
            *_security_header_labels(),
            f"traefik.http.routers.{router}-http.rule={rule}",
            f"traefik.http.routers.{router}-http.entrypoints=web",
            f"traefik.http.routers.{router}-http.priority={priority}",
            f"traefik.http.routers.{router}-http.middlewares=https-redirect@file",
            f"traefik.http.routers.{router}-http.service={router}",
            f"traefik.http.routers.{router}.rule={rule}",
            f"traefik.http.routers.{router}.entrypoints=websecure",
            f"traefik.http.routers.{router}.priority={priority}",
            f"traefik.http.routers.{router}.tls.certresolver={CERT_RESOLVER}",
            f"traefik.http.routers.{router}.middlewares=security-headers@docker",
            f"traefik.http.routers.{router}.service={router}",
            f"traefik.http.services.{router}.loadbalancer.server.port={port}",
        ]
    # The tenant PORTAL also serves the customer's own domain
    # (<sub>.<tenant_parent>, or the manifest company_domain at P5-3) —
    # the exact name the factory-dns CNAME/A row routes, so the DNS half
    # and the compose half of the glue cover each other.
    rule = f"Host(`{host}`)"
    if name == "portal":
        base = str(m.get("company_domain") or "").strip().rstrip(".") \
            or tenant_base(m)
        rule += f" || Host(`{base}`)"
        # P5-3: the customer's own domain rides the SAME portal router —
        # BACKTICK-QUOTED like every Host() (an unquoted Host(...) is
        # parsed as 'not defined' → router permanently disabled → 404).
        own = _FACTORY_DNS.own_domain(m)
        if own and own != base:
            rule += f" || Host(`{own}`)"
    return [
        "traefik.enable=true",
        f"traefik.docker.network={edge_network}",
        f"traefik.http.routers.{router}-http.rule={rule}",
        f"traefik.http.routers.{router}-http.entrypoints=web",
        f"traefik.http.routers.{router}-http.middlewares=https-redirect@file",
        f"traefik.http.routers.{router}-http.service={router}",
        f"traefik.http.routers.{router}.rule={rule}",
        f"traefik.http.routers.{router}.entrypoints=websecure",
        f"traefik.http.routers.{router}.tls.certresolver={CERT_RESOLVER}",
        f"traefik.http.routers.{router}.service={router}",
        f"traefik.http.services.{router}.loadbalancer.server.port={port}",
    ]


# ── compose derivation ────────────────────────────────────────────────


def _source_rel(host: str) -> str:
    """Repo-relative host path → suite-checkout-relative (${VAR:-.}/...)."""
    if host == ".":
        return f"${{{SOURCE_DIR_VAR}:-.}}"
    if host.startswith("./"):
        return f"${{{SOURCE_DIR_VAR}:-.}}{host[1:]}"
    return host


def _source_rel_mount(spec):
    """Rewrite repo-relative bind mounts in a volume spec (short or long)."""
    if isinstance(spec, str):
        parts = spec.split(":")
        parts[0] = _source_rel(parts[0])
        return ":".join(parts)
    if isinstance(spec, dict) and isinstance(spec.get("source"), str):
        spec = dict(spec)
        spec["source"] = _source_rel(spec["source"])
    return spec


def _named_volumes(mounts) -> set:
    """Top-level volume keys a service references (short syntax strings)."""
    refs = set()
    for spec in mounts:
        host = spec.split(":")[0] if isinstance(spec, str) else str(spec.get("source", ""))
        if host and not host.startswith(("/", ".", "$")):
            refs.add(host)
    return refs


# ── tenant pull-only image policy (roadmap #1) ──────────────────
# Tenant bundles NEVER carry build contexts. The SUITE compose keeps
# `build:` for the fleet/demo path (compose auto-builds locally when
# the image is absent), but a tenant host has no openSME checkout and
# often no builder at all (vhrz2392: no container egress). The factory
# strips every `build:` and pins pullable ghcr.io refs — the same
# artifacts CI publishes via nix-images.yml (portal: nix build;
# portal-web/web: repo Dockerfile builds). Version coherence is
# gate-enforced: check_factory_core.py Check 4b asserts these refs
# against nix/portal.nix and the workflow publish literals.
TENANT_PULL_IMAGES = {
    "portal": "ghcr.io/tobias-weiss-ai-xr/opensme-compose/portal:0.1.0",
    "portal-web": "ghcr.io/tobias-weiss-ai-xr/opensme-compose/portal-web:0.1.0",
    "web": "ghcr.io/tobias-weiss-ai-xr/opensme-compose/web:0.1.0",
}


def render_compose(m: dict, edge_network: str = EDGE_KEY,
                   tier: str | None = None) -> dict:
    """Suite docker-compose.yml → per-tenant compose project (dict).

    P5-2 quota wiring: the tenant's tier (from the manifest seats via the
    factory-quota ladder, or an explicit override) selects the per-service-
    class deploy.resources.limits from profiles/<tier>.yml and they are
    rendered INTO the tenant compose — the factory-quota sheet asserts the
    rendered result carries exactly these caps."""
    fq = _load_factory_quota()
    tier = tier or fq.tier_for_seats(m.get("seats"))
    tier_limits = fq.service_limits(tier)
    sub = m["subdomain"]
    website = bool(m.get("website"))
    edge_here = set(EDGE_SERVICES) | (set(WEBSITE_PUBLIC) if website else set())
    suite = load_suite_compose(WEBSITE_FILES if website else ())
    services, used_nets, used_vols = {}, set(), set()
    for name, svc in (suite.get("services") or {}).items():
        if name in EXCLUDED_SERVICES:
            continue
        svc = dict(svc or {})
        svc["container_name"] = f"{sub}-{name}"
        if name in tier_limits:
            # P5-2: the tier caps override the suite defaults (which model
            # the ONE big shared deployment, not a per-tenant slice).
            # Reservations survive the override — they are floor guarantees,
            # the LIMIT is the quota.
            deploy = dict(svc.get("deploy") or {})
            res = dict(deploy.get("resources") or {})
            res["limits"] = dict(tier_limits[name])
            deploy["resources"] = res
            svc["deploy"] = deploy
        svc.pop("ports", None)  # the fleet edge owns 80/443 on a shared host
        # The tenant bundle's composition is the factory's decision — the
        # suite's opt-in profile gates (www/cms/store/...) MUST NOT leak
        # into it, or `docker compose up` silently skips the services
        # (profiles: [www] on cms/web would keep the whole website tier
        # dormant unless the operator re-passes the flag forever).
        svc.pop("profiles", None)
        if name in edge_here:
            # CERT GLUE (P5-1): the tenant router on the fleet edge —
            # mytlschallenge ACME + backtick-quoted Host rule. The suite
            # ships no docker-provider labels on these services (routing
            # is the built-in traefik's file provider, dropped for
            # tenants), so the edge labels are the tenant's ONLY labels.
            svc["labels"] = edge_labels(m, name, edge_network)
        # PULL-ONLY (roadmap #1): strip build contexts entirely and pin
        # pullable image refs — a tenant host has no suite checkout, so
        # ${OPENSME_SOURCE_DIR}-relative build contexts could never work.
        svc.pop("build", None)
        if name in TENANT_PULL_IMAGES:
            svc["image"] = TENANT_PULL_IMAGES[name]
        if not svc.get("image"):
            raise RuntimeError(
                f"render_compose: service {name!r} has neither image: nor "
                "a TENANT_PULL_IMAGES pin — a tenant bundle must be "
                "pullable, add the service to TENANT_PULL_IMAGES (after "
                "publishing the artifact) or exclude it")
        if svc.get("volumes"):
            svc["volumes"] = [_source_rel_mount(v) for v in svc["volumes"]]
            used_vols |= _named_volumes(svc["volumes"])
        nets = svc.get("networks")
        # Per-tenant static IPs are dropped: tenant subnets are docker-
        # allocated (a pinned fleet subnet cannot repeat across tenants).
        if isinstance(nets, dict):
            nets = dict(nets)
            for key, cfg in list(nets.items()):
                if isinstance(cfg, dict):
                    cfg = dict(cfg)
                    cfg.pop("ipv4_address", None)
                    nets[key] = cfg
            if name in edge_here and EDGE_KEY not in nets:
                nets[EDGE_KEY] = None
            svc["networks"] = nets
            used_nets |= set(nets)
        elif isinstance(nets, list):
            nets = list(nets)
            if name in edge_here and EDGE_KEY not in nets:
                nets.append(EDGE_KEY)
            svc["networks"] = nets
            used_nets |= set(nets)
        services[name] = svc
    networks = {}
    if INTERNAL_NET_KEY in used_nets:
        # No pinned ipam: subnets must not overlap between tenants on one
        # host — docker allocates a free range per tenant network.
        base_net = (suite.get("networks") or {}).get(INTERNAL_NET_KEY) or {}
        networks[INTERNAL_NET_KEY] = {"name": f"{sub}-net",
                                      "driver": base_net.get("driver", "bridge")}
    if EDGE_KEY in used_nets:
        networks[EDGE_KEY] = {"external": True, "name": edge_network}
    # P5-2 quota provenance rides along as a compose-spec x- extension: the
    # factory-quota sheet asserts the rendered compose matches the tier.
    doc = {"name": sub, "services": services, "networks": networks,
           "volumes": {ref: {"name": f"{sub}-{ref}"} for ref in sorted(used_vols)}}
    doc["x-quota"] = {"tenant": sub, "tier": tier,
                      "seats": int(m.get("seats") or 0),
                      "seat_cap": fq.seat_max(tier)}
    return doc


def compose_text(doc: dict) -> str:
    q = doc.get("x-quota") or {}
    head = (
        f"# docker-compose.tenant.yml — rendered by scripts/instance-factory.py\n"
        f"# (P5-1 factory core) from the suite docker-compose.yml. Compose\n"
        f"# project '{doc['name']}': isolation at the project level — networks,\n"
        f"# volumes and container names are all '{doc['name']}-' prefixed; the\n"
        f"# fleet edge network '{EDGE_KEY}' is joined external (fleet traefik).\n"
        f"# Quota (P5-2): tier {q.get('tier')} — seats {q.get('seats')}, cap "
        f"{q.get('seat_cap')}; per-service deploy.resources.limits from\n"
        f"# profiles/{q.get('tier')}.yml (sheet: scripts/factory-quota.py).\n"
        f"# Run: docker compose --project-directory <this dir> \\\n"
        f"#        --env-file .env.{doc['name']} -f docker-compose.tenant.yml up -d\n"
        f"# (secrets come from the operator environment — see .env.{doc['name']})\n")
    return head + yaml.safe_dump(doc, sort_keys=False, default_flow_style=False,
                                 width=100, allow_unicode=True)


# ── env + host_vars rendering (templates/instance/) ──────────────────


def env_quote(value) -> str:
    """env-quote discipline (T1 incident): values with whitespace/'#' are
    double-quoted, embedded double quotes folded to single — a dotenv value
    must never split into a command at `source` time."""
    value = str(value).replace('"', "'")
    return f'"{value}"' if re.search(r"[\s#]", value) else value


def _fill(template: str, values: dict) -> str:
    out = template
    for key, val in values.items():
        out = out.replace(f"@@{key}@@", val)
    return out


def _website(m: dict) -> bool:
    """Website-tier opt-in: the manifest key `website: true` merges the
    storefront fragments (cms/cms-rest/web) into the tenant bundle."""
    return bool(m.get("website"))


def _secrets_for(m: dict, compose: str) -> list:
    """Required operator secrets: the compose `:?` guards PLUS the
    website tier's CMS logins (cms.yml/web.yml intentionally use `:-`
    optional interpolation — public reads work tokenless — so the regex
    alone would miss them)."""
    found = set(REQUIRED_SECRET_RE.findall(compose))
    if _website(m):
        found |= set(WEBSITE_SECRETS)
    return sorted(found)


def render_env(m: dict, compose: str, edge_network: str = EDGE_KEY) -> str:
    sub, base = m["subdomain"], m["subdomain"] + "." + m["tenant_parent"]
    doms = tenant_domains(m)
    secrets = _secrets_for(m, compose)
    vals = {
        "SUB": sub,
        "COMPANY": env_quote(m["company"]),
        "TENANT_BASE": base,
        "TENANT_PARENT": m["tenant_parent"],
        "MAIL_DOMAIN": m["mail_domain"],
        "EDGE_NETWORK": edge_network,
        "DOMAINS": "\n".join(f"{k}={doms[k]}" for k in DOMAIN_ORDER),
        "TILE_URLS": "\n".join(_load_bootstrap().tile_overlay(m)),
        "SECRET_HINTS": "\n".join(f"#   {s}" for s in secrets) or "#   (none)",
        "WEBSITE_ENV": _website_env_block(m),
    }
    return _fill((TEMPLATE_DIR / "env.tenant.tmpl").read_text(), vals)


def _website_env_block(m: dict) -> str:
    """The tenant env lines for the website tier (brand is NOT a secret;
    inquiry mail + SMTP stay optional, commented)."""
    if not _website(m):
        return ""
    return "\n".join([
        "# ── Website tier (www) — brand + optional inquiry mail ──",
        f"WEB_COMPANY_NAME={env_quote(m['company'])}",
        "CMS_CONTACT_EMAIL=",
        "# CMS_INQUIRY_TO=   # operational mailbox for contact-form inquiries",
        "# CMS_SMTP_HOST=    # defaults to the suite relay; empty = no mail",
        "",
    ])


def _y(value) -> str:
    """yaml-embed a scalar/collection. PyYAML appends a `...` document-end
    marker to scalar documents — strip it or every following host_vars key
    would land past the end of the document (unparseable)."""
    out = yaml.safe_dump(value, default_flow_style=False, sort_keys=False,
                         allow_unicode=True, width=100).rstrip("\n")
    if out == "...":
        return ""
    return out[:-4] if out.endswith("\n...") else out


def _y_block(key: str, value) -> str:
    body = _y(value)
    return f"{key}:\n" + "\n".join("  " + ln for ln in body.splitlines())


def render_host_vars(m: dict, compose: str, edge_network: str = EDGE_KEY,
                     tier: str | None = None) -> str:
    fq = _load_factory_quota()
    tier = tier or fq.tier_for_seats(m.get("seats"))
    sub = m["subdomain"]
    hosts = tile_hosts(m)
    secrets = _secrets_for(m, compose)
    footer = (m.get("invoice") or {}).get("footer")
    branding = {k: m[k] for k in ("logo_url", "company_color") if k in m}
    vals = {
        "SUB": sub,
        "COMPANY": _y(m["company"]),
        "TENANT_PARENT": m["tenant_parent"],
        "TENANT_BASE": sub + "." + m["tenant_parent"],
        "MAIL_DOMAIN": m["mail_domain"],
        "EDGE_NETWORK": edge_network,
        "TILE_HOSTS": _y_block("opensme_tile_hosts", hosts),
        "SEATS": str(m.get("seats", "")) or "0",
        # P5-2: seats → quota — tier, seat cap and the disk-quota sizes per
        # TENANT volume name (opensme_suite role provisions loop/LVM).
        "QUOTA": _y_block("opensme_quota", fq.host_quota(m, tier)),
        "ADMINS": _y_block("opensme_admin_emails",
                           [a["email"] for a in m.get("admins", [])]),
        "INVOICE_FOOTER": ("opensme_invoice_footer: " + _y(footer)) if footer
                          else "# opensme_invoice_footer: (not set in manifest)",
        "BRANDING": _y_block("opensme_branding", branding) if branding
                    else "# opensme_branding: (not set in manifest)",
        "SECRETS": _y_block("opensme_secrets_required", secrets),
    }
    return _fill((TEMPLATE_DIR / "host_vars.tenant.tmpl").read_text(), vals)


def render(out: Path, manifest: str, tenant_parent: str | None = None,
           edge_network: str = EDGE_KEY) -> Path:
    """Render the tenant bundle for `manifest` into <out>/<sub>/ (offline)."""
    # The manifest is loaded through the factory-dns loader — the SAME
    # fail-fast validation AND the P5-3 own_domain key it allows (the
    # raw bootstrap-company load instance does not know the key).
    m = effective_manifest(_FACTORY_DNS.load_manifest(manifest), tenant_parent)
    sub = m["subdomain"]
    tdir = out / sub
    (tdir / "host_vars").mkdir(parents=True, exist_ok=True)
    # P5-2: the seats pick the tier ONCE — compose + host_vars must render
    # the SAME quota (factory-quota.py owns the ladder).
    tier = _load_factory_quota().tier_for_seats(m.get("seats"))
    compose = compose_text(render_compose(m, edge_network, tier))
    (tdir / "docker-compose.tenant.yml").write_text(compose)
    (tdir / f".env.{sub}").write_text(render_env(m, compose, edge_network))
    (tdir / "host_vars" / f"{sub}.yaml").write_text(
        render_host_vars(m, compose, edge_network, tier))
    src = ROOT / "postgres-init"
    if src.is_dir():  # self-contained tenant dir (bind-mounted by postgres)
        shutil.copytree(src, tdir / "postgres-init", dirs_exist_ok=True)
    # portal-web mounts scripts/broadcast-fanout.sh from the repo — ship
    # it inside the bundle so the default OPENSME_SOURCE_DIR=. resolves
    # in-bundle (same self-containment contract as postgres-init/).
    bfs = ROOT / "scripts" / "broadcast-fanout.sh"
    if bfs.is_file():
        (tdir / "scripts").mkdir(exist_ok=True)
        shutil.copy2(bfs, tdir / "scripts" / "broadcast-fanout.sh")
    print(f"[factory] ~ rendered tenant {sub!r} -> {tdir}")
    print(f"[factory] = run: docker compose --project-directory {tdir} "
          f"--env-file .env.{sub} -f {tdir / 'docker-compose.tenant.yml'} up -d")
    print("[factory] ! secrets are NOT rendered — provide them in the "
          "environment of that command")
    if m.get("website"):
        print("[factory] = website tier: after the stack is healthy, install "
              "the content pack + CMS logins once:")
        print(f"[factory]   CMS_SEED_ENV_FILE={tdir / ('.env.' + sub)} "
              f"{ROOT / 'bootstrap' / 'cms-seed.sh'}")
    return tdir


# ── selftest: offline render + isolation invariants ──────────────────


def selftest() -> int:
    failures = []

    def check(name, cond, detail=""):
        tag = "PASS" if cond else "FAIL"
        print(f"[factory-selftest] {tag}  {name}" +
              (f" — {detail}" if detail and not cond else ""))
        if not cond:
            failures.append(name)

    fixture = ROOT / "scripts" / "company.example.yml"
    bc = _load_bootstrap()
    m1 = effective_manifest(_FACTORY_DNS.load_manifest(str(fixture)), None)
    sub1 = m1["subdomain"]
    with tempfile.TemporaryDirectory(prefix="factory-selftest-") as td:
        root = Path(td)
        t1 = render(root, str(fixture))
        c1 = yaml.safe_load((t1 / "docker-compose.tenant.yml").read_text())
        env1 = (t1 / f".env.{sub1}").read_text()
        hv1 = yaml.safe_load((t1 / "host_vars" / f"{sub1}.yaml").read_text())

        # files + determinism ------------------------------------------------
        check("bundle files exist",
              (t1 / f".env.{sub1}").is_file() and
              (t1 / "host_vars" / f"{sub1}.yaml").is_file() and
              (t1 / "postgres-init" / "00-create-databases.sql").is_file() and
              (t1 / "scripts" / "broadcast-fanout.sh").is_file())
        # pull-only contract (roadmap #1): no build contexts, pullable pins
        check("tenant bundle is pull-only",
              all("build" not in s for s in (c1.get("services") or {}).values())
              and c1["services"]["portal"]["image"].startswith(
                  "ghcr.io/tobias-weiss-ai-xr/opensme-compose/"))
        t1b = render(root / "rerun", str(fixture))
        same = all((t1 / f).read_bytes() == (t1b / f).read_bytes()
                   for f in ("docker-compose.tenant.yml", f".env.{sub1}",
                             f"host_vars/{sub1}.yaml"))
        check("re-render is byte-identical (deterministic)", same)

        # project identity ---------------------------------------------------
        check("compose project name == subdomain", c1.get("name") == sub1)
        check("env COMPOSE_PROJECT_NAME == subdomain",
              f"COMPOSE_PROJECT_NAME={sub1}\n" in env1)

        # container prefix ---------------------------------------------------
        bad = {n: s.get("container_name") for n, s in c1["services"].items()
               if not str(s.get("container_name", "")).startswith(f"{sub1}-")}
        check("every container_name is <sub>-prefixed", not bad, str(bad))
        check("fleet container names absent",
              "opensme-postgres" not in (t1 / "docker-compose.tenant.yml").read_text())
        check("suite always-on core present",
              {"postgres", "pgbouncer", "redis", "memcached", "portal"} <=
              set(c1["services"]))
        check("fleet edge services dropped",
              not ({"traefik", "traefik-docker-proxy"} & set(c1["services"])))
        check("numiptent discipline kept (passengers share postgres netns)",
              all(c1["services"][p].get("network_mode") == "service:postgres"
                  for p in ("pgbouncer", "redis", "memcached")))

        # networks / volumes / ports ----------------------------------------
        nets = c1["networks"]
        check("internal net renamed <sub>-net",
              nets.get(INTERNAL_NET_KEY, {}).get("name") == f"{sub1}-net")
        check("no pinned subnet on the tenant net",
              "ipam" not in nets.get(INTERNAL_NET_KEY, {}))
        check("edge net joined external",
              nets.get(EDGE_KEY, {}).get("external") is True and
              nets.get(EDGE_KEY, {}).get("name") == EDGE_KEY)
        # cert glue (P5-1): the tenant routers the fleet edge serves pin
        # THE fleet ACME resolver — never letsencrypt (nonexistent there).
        edge_lbls = {n: s.get("labels") or []
                     for n, s in c1["services"].items()
                     if n in EDGE_SERVICES or (_website(m1) and n in WEBSITE_PUBLIC)}
        check("fleet-edge tenant routers pin certresolver=mytlschallenge",
              edge_lbls and all(
                  any(lb.endswith(f"tls.certresolver={CERT_RESOLVER}")
                      for lb in ls)
                  and any("rule=Host(`" in lb for lb in ls)
                  and not any("letsencrypt" in lb for lb in ls)
                  for ls in edge_lbls.values()))

        # website tier (generic bootstrap): storefront services, shared
        # www vhost with the /admin path slice, CMS secrets referenced
        # but never rendered ----------------------------------------------
        if _website(m1):
            www = f"{WEBSITE_VHOST_PREFIX}.{sub1}.{m1['tenant_parent']}"
            cms_lbls = " ".join(c1["services"]["cms"].get("labels") or [])
            web_lbls = " ".join(c1["services"]["web"].get("labels") or [])
            check("website tier services present",
                  {"cms", "cms-rest", "web"} <= set(c1["services"]))
            check("cms router keeps the /admin + /api slice at priority 100",
                  f"rule=Host(`{www}`) && (PathPrefix(`/admin`) "
                  "|| PathPrefix(`/api`))" in cms_lbls
                  and "priority=100" in cms_lbls)
            check("storefront catch-all at priority 50",
                  f"rule=Host(`{www}`)" in web_lbls and "priority=50" in web_lbls)
            check("security-headers middleware defined + referenced",
                  "middlewares.security-headers.headers." in cms_lbls
                  and "middlewares.security-headers.headers." in web_lbls
                  and "middlewares=security-headers@docker" in web_lbls
                  and "middlewares=security-headers@docker" in cms_lbls)
            check("cms-rest stays internal (no traefik labels)",
                  not [lb for lb in c1["services"]["cms-rest"].get("labels") or []
                       if str(lb).startswith("traefik.")])
            assigned = {ln.split("=", 1)[0] for ln in env1.splitlines()
                        if ln and not ln.startswith("#") and "=" in ln}
            check("website CMS logins hinted, never assigned",
                  all(s in env1 and s not in assigned for s in WEBSITE_SECRETS))
            check("brand seeds the website env (WEB_COMPANY_NAME=company)",
                  f"WEB_COMPANY_NAME={env_quote(m1['company'])}" in env1)
            check("dns plan carries the www row",
                  any(r.get("name") == www and r.get("type") == "CNAME"
                      for r in _FACTORY_DNS.plan(m1)))
        strays = {k: v.get("name") for k, v in nets.items()
                  if not v.get("external") and
                  not str(v.get("name", "")).startswith(f"{sub1}-")}
        check("every tenant-owned network is <sub>-prefixed", not strays, str(strays))
        strays = {k: v.get("name") for k, v in c1["volumes"].items()
                  if not str(v.get("name", "")).startswith(f"{sub1}-")}
        check("every named volume is <sub>-prefixed", not strays, str(strays))
        check("no host port publishes in the tenant project",
              all("ports" not in s for s in c1["services"].values()))
        check("no pinned per-tenant IPs",
              "ipv4_address" not in (t1 / "docker-compose.tenant.yml").read_text())
        check("bind mounts point at the suite checkout (env-overridable)",
              f"${{{SOURCE_DIR_VAR}:-.}}/postgres-init:/docker-entrypoint-initdb.d:ro"
              in (t1 / "docker-compose.tenant.yml").read_text())

        # env: no fleet-default leak, no cleartext secrets -------------------
        active = {}
        for line in env1.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                active[k] = v
        ctext = (t1 / "docker-compose.tenant.yml").read_text()
        leaks = sorted({var for var, default in INTERP_DEFAULT_RE.findall(ctext)
                        if FLEET_ZONE in default and var not in active})
        check("every fleet-defaulted domain var is overridden per tenant",
              not leaks, f"unset: {leaks}")
        secrets = sorted(set(REQUIRED_SECRET_RE.findall(
            (t1 / "docker-compose.tenant.yml").read_text())))
        check("required secrets were derived from the compose :? guards",
              bool(secrets))
        leaked = [k for k in active
                  if re.search(r"(PASSWORD|SECRET|TOKEN|_KEY)$", k) and active[k]]
        check("no cleartext secret in .env.<sub>", not leaked, str(leaked))
        missing = [s for s in secrets if s in active]
        check("required secrets referenced, never assigned", not missing, str(missing))
        hinted = all(s in env1 for s in secrets)
        check("env file names every required secret (as a comment)", hinted)
        quoted = [k for k, v in active.items() if re.search(r"[\s#]", v)
                  and not (v.startswith('"') and v.endswith('"'))]
        check("env-quote discipline (multi-word values are quoted)",
              not quoted, str(quoted))
        check("tile overlay rendered from the single source",
              all(line in env1 for line in bc.tile_overlay(m1)))

        # host_vars stub -----------------------------------------------------
        check("host_vars parses and names the project",
              hv1.get("opensme_compose_project") == sub1 and
              hv1.get("opensme_instance_subdomain") == sub1)
        th = hv1.get("opensme_tile_hosts") or {}
        want = tile_hosts(m1)
        check("host_vars tile hosts match tile_overlay",
              all(th.get(k) == v for k, v in want.items() if k in th) and
              {"PORTAL", "MAIL", "CLOUD"} <= set(th))
        check("host_vars carries seats + admins",
              hv1.get("opensme_seats") == m1.get("seats") and
              m1["admins"][0]["email"] in (hv1.get("opensme_admin_emails") or []))
        # P5-2 quota wiring: the tier (from seats) sized BOTH the compose
        # limits and the host_vars quota block — one ladder, no drift.
        fq = _load_factory_quota()
        qtier = fq.tier_for_seats(m1.get("seats"))
        qlimits = fq.service_limits(qtier)
        drifted = {n: (c1["services"][n].get("deploy") or {})
                   .get("resources", {}).get("limits")
                   for n in qlimits if n in c1["services"] and
                   (c1["services"][n].get("deploy") or {})
                   .get("resources", {}).get("limits") != qlimits[n]}
        check("tenant compose carries the tier resource limits (P5-2)",
              not drifted, str(drifted))
        q = hv1.get("opensme_quota") or {}
        check("host_vars quota block + compose x-quota match the tier (P5-2)",
              q.get("tier") == qtier and
              q.get("seat_cap") == fq.seat_max(qtier) and bool(q.get("disk")) and
              (c1.get("x-quota") or {}).get("tier") == qtier and
              (c1.get("x-quota") or {}).get("seat_cap") == fq.seat_max(qtier))
        check("host_vars carries no secret values",
              not any(re.search(r"(PASSWORD|SECRET|TOKEN|_KEY)$", k) and v
                      for k, v in (hv1 or {}).items()))
        check("domain prefix scheme matches tile_overlay (no drift)",
              tile_hosts(m1)["PORTAL"] == tenant_domains(m1)["PORTAL_DOMAIN"] and
              tile_hosts(m1)["MAIL"] == tenant_domains(m1)["SOGO_DOMAIN"] and
              tile_hosts(m1)["CLOUD"] == tenant_domains(m1)["OPENCLOUD_DOMAIN"])

        # second tenant: names must never collide ----------------------------
        m2 = {"company": "Borealis Test GmbH", "subdomain": "borealis",
              "tenant_parent": m1["tenant_parent"], "seats": 3,
              "admins": [{"email": "ada@borealis.example"}]}
        p2 = root / "borealis.yml"
        p2.write_text(yaml.safe_dump(m2))
        t2 = render(root, str(p2))
        c2 = yaml.safe_load((t2 / "docker-compose.tenant.yml").read_text())

        def owned(doc):
            """Tenant-OWNED names (external fleet networks are shared by design)."""
            return ({doc["name"]}
                    | {n["name"] for n in doc["networks"].values()
                       if not n.get("external")}
                    | {v["name"] for v in doc["volumes"].values()}
                    | {s["container_name"] for s in doc["services"].values()})
        names1, names2 = owned(c1), owned(c2)
        clash = sorted(names1 & names2)
        check("two tenants share zero project/network/volume/container names",
              not clash, str(clash))
        env2 = (t2 / ".env.borealis").read_text()
        check("second tenant env is its own project",
              "COMPOSE_PROJECT_NAME=borealis\n" in env2 and
              f"COMPOSE_PROJECT_NAME={sub1}" not in env2)
        check("website-less tenant renders NO storefront services",
              not ({"cms", "cms-rest", "web"} & set(c2["services"])))
        check("website-less tenant renders no www DNS row",
              not [r for r in _FACTORY_DNS.plan(m2)
                   if str(r.get("name", "")).startswith("www.")])
        check("website-less env has no website block",
              "Website tier" not in env2 and "WEB_COMPANY_NAME" not in env2)

        # templates fully consumed -------------------------------------------
        leftovers = [f.name for f in t1.rglob("*") if f.is_file() and "@@" in
                     f.read_text(errors="replace")]
        check("no template placeholder survives rendering", not leftovers,
              str(leftovers))

    if failures:
        print(f"[factory-selftest] FAIL — {len(failures)} invariant(s): "
              f"{', '.join(failures)}")
        return 1
    print("[factory-selftest] PASS — all isolation invariants hold")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--render", metavar="MANIFEST",
                    help="company YAML (schema: scripts/company.example.yml)")
    ap.add_argument("--out", metavar="DIR",
                    help="tenant bundle parent directory (created on demand)")
    ap.add_argument("--tenant-parent", default=None, metavar="DOMAIN",
                    help="tenant_parent override (the fleet domain)")
    ap.add_argument("--edge-network", default=EDGE_KEY, metavar="NET",
                    help="fleet traefik docker network to join (default: traefik-web)")
    ap.add_argument("--dns-dry-run", metavar="MANIFEST", dest="dns_dry_run",
                    help="render the tenant DNS record set + fleet-edge cert "
                         "glue as JSON (OFFLINE, review-only — the live zone "
                         "is never written)")
    ap.add_argument("--edge-ip", default=None, metavar="IP",
                    help="public IPv4 of the shared fleet edge host "
                         f"(default: ${EDGE_IP_ENV} or {EDGE_IP_DEFAULT})")
    ap.add_argument("--selftest", action="store_true",
                    help="render a fixture tenant fully offline and validate "
                         "the isolation invariants")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if a.dns_dry_run:
        # The factory-dns loader, not the raw bootstrap load: the SAME
        # fail-fast validation AND the P5-3 own_domain key it allows —
        # an own-domain manifest must render its --dns-dry-run plan too.
        m = effective_manifest(_FACTORY_DNS.load_manifest(a.dns_dry_run),
                               a.tenant_parent)
        print(dns_plan_text(m, a.edge_ip))
        plan = dns_plan(m, a.edge_ip)
        print(f"[factory-dns] dry-run — {len(plan['records'])} records for "
              f"{plan['tenant_base']} (review-only; publishing the zone "
              "stays an operator action, cert glue: fleet-edge "
              f"{CERT_RESOLVER})", file=sys.stderr)
        return 0
    if not (a.render and a.out):
        ap.print_help()
        return 2
    render(Path(a.out), a.render, a.tenant_parent, a.edge_network)
    return 0


if __name__ == "__main__":
    sys.exit(main())
