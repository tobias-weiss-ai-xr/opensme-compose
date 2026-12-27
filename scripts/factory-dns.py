#!/usr/bin/env python3
"""factory-dns.py — P5-1 cert+DNS glue for the instance factory.

One record set per customer instance: the glue that puts
`<sub>.<tenant_parent>` (or a customer own-domain, P5-3) on the fleet edge
so the fleet traefik can do its job — it already runs ACME HTTP-01 via
`--certificatesresolvers.mytlschallenge` (roles/traefik template), so the
TLS certificate for the customer vhost is issued AUTOMATICALLY as soon as
the DNS record below resolves. No cert CSV, no manual acme.sh, no secrets
in the factory.

The record set (render-always, publish-gated — the P3-1 discipline):

  * CNAME `<sub>.<tenant_parent>` → the fleet edge host (routing glue;
    a customer own-domain gets an A record to FLEET_EDGE_IP instead —
    a CNAME at a foreign zone apex is not allowed and a CNAME into a
    zone we do not control is the drift this factory exists to prevent).
  * TXT SPF / DMARC / DKIM for the customer mail domain — the SAME values
    bootstrap-company.py renders for P3-1 deliverability. This module
    imports those value builders, so there is exactly ONE source of truth
    for what an openSME mail domain publishes (a factory tenant must never
    drift from the bootstrap tenant). An OWN-DOMAIN record set (P5-3,
    manifest key `own_domain`) names the DKIM row with the PER-ORG
    selector (the manifest subdomain), so the instruction sheet shows the
    concrete row the operator must create in the customer's zone.

Idempotence and gating:

  * `factory-dns.py manifest.yml` (and `--dry-run`, `--json`) RENDER ONLY:
    the record sheet is printed review-ready, zero side effects, no
    credentials are read, no network is touched.
  * Publishing into the LIVE shared zone needs BOTH the explicit flag
    (`--push-dns`) AND the IONOS hosting-DNS credentials
    (IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET). Without the credentials
    it dies loudly naming them — a silent skip would leave the tenant
    believing it is reachable.
  * The publish itself is idempotent the same way every other writer in
    this repo is: zone records are READ first, equal records are skipped,
    drifted ones are converged (PUT), missing ones are created (POST) —
    query-then-create. A pending DKIM row is NEVER published (a
    placeholder TXT is worse than none; docs/mail-deliverability.md).

Offline-testable by construction: the only I/O seams are `_dns_http`
(stubbed by tests/00-static/check_factory_dns.py) and stdout.

Usage:
    scripts/factory-dns.py company.yml [--dry-run] [--json] [--labels]
                                        [--push-dns]
"""
import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

# Tenant parent fallback — same default bootstrap-company.py assumes for a
# manifest that omits tenant_parent (the pilot fleet zone).
DEFAULT_TENANT_PARENT = "opensme.graphwiz.ai"
DEFAULT_FLEET_DOMAIN = "opensme.graphwiz.ai"
DNS_TTL = 3600


def _load_bootstrap():
    """Import scripts/bootstrap-company.py (dash-named, ergo importlib).

    Reused on purpose: the P3-1 value builders (spf/dmarc/dkim) and the
    zone/credential helpers stay in ONE place, so a factory tenant and a
    bootstrap tenant always publish identical record values.
    """
    spec = importlib.util.spec_from_file_location(
        "bootstrap_company_factory_dns",
        str(Path(__file__).resolve().parent / "bootstrap-company.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_bc = _load_bootstrap()
# P5-3: the factory manifest gains the optional `own_domain` key (the
# customer brings their own domain, e.g. kanzlei-beispiel.de). The shared
# loader's ALLOWED gate is extended HERE — one line, one owner: the factory
# consumes the key, and extending it in factory-dns.py keeps
# scripts/bootstrap-company.py untouched while the manifest is still
# validated by the SAME fail-fast load() (guarded, so a loader that learns
# the key itself later stays compatible).
if "own_domain" not in _bc.ALLOWED:
    _bc.ALLOWED.append("own_domain")
load_manifest = _bc.load          # same manifest schema, same fail-fast validation
DNS_API_BASE = _bc.DNS_API_BASE


def die(msg, code=2):
    print(f"[factory-dns] x {msg}", file=sys.stderr)
    sys.exit(code)


def fleet_edge():
    """The fleet edge hostname the customer CNAME points at.

    FLEET_EDGE_HOST overrides; the default is the tenant-portal vhost on
    the fleet zone (`home.<OPENSME_DOMAIN>`), the host the wildcard-serving
    traefik answers on. A CNAME (not A) is used so the fleet IP can move
    without touching every customer zone.
    """
    host = os.getenv("FLEET_EDGE_HOST", "").strip().rstrip(".")
    if host:
        return host
    fleet = os.getenv("OPENSME_DOMAIN", "").strip().rstrip(".") \
        or DEFAULT_FLEET_DOMAIN
    return f"home.{fleet}"


def own_domain(m):
    """The customer's OWN domain (P5-3, optional manifest key): the domain
    the customer registered themselves and wants the tenant served from —
    e.g. `kanzlei-beispiel.de`, NOT a subdomain of tenant_parent. Empty
    when the manifest does not carry the key (the default
    `<sub>.<tenant_parent>` shape applies)."""
    return str(m.get("own_domain") or "").strip().rstrip(".").lower()


def company_domain(m):
    """The customer's routing domain: manifest company_domain, else the
    own_domain (P5-3), else `<subdomain>.<tenant_parent>` (the P5-1
    default shape)."""
    dom = m.get("company_domain") or own_domain(m) or (
        m["subdomain"] + "." + (m.get("tenant_parent") or DEFAULT_TENANT_PARENT))
    return str(dom).strip().rstrip(".")


def mail_domain(m):
    """The customer's mail domain: manifest mail_domain, else the own
    domain (P5-3 — the customer's mail rides their own zone), else the
    routing domain (same default bootstrap-company.py applies)."""
    dom = m.get("mail_domain") or own_domain(m) or company_domain(m)
    return str(dom).strip().rstrip(".")


def edge_record(m):
    """The ROUTING record — the actual cert glue.

    Under the fleet-managed parent zone: a CNAME to the fleet edge (the
    mytlschallenge ACME HTTP-01 resolver then answers the challenge on the
    edge and issues the certificate automatically). A customer OWN-domain
    (not under tenant_parent, the P5-3 shape) instead gets an A record to
    FLEET_EDGE_IP — required, because a CNAME into a zone we do not
    control is exactly the drift this factory exists to prevent.
    """
    dom = company_domain(m)
    parent = (m.get("tenant_parent") or "").strip().rstrip(".")
    if parent and (dom == parent or dom.endswith("." + parent)):
        return {"type": "CNAME", "name": dom, "value": fleet_edge(),
                "pending": False, "ttl": DNS_TTL,
                "purpose": "customer edge -> fleet traefik; certresolver "
                           "mytlschallenge (ACME HTTP-01) issues the TLS "
                           "certificate once this record resolves"}
    ip = os.getenv("FLEET_EDGE_IP", "").strip()
    if not ip:
        die(f"{dom} is a customer own-domain (not under "
            f"{parent or '<tenant_parent>'}) — set FLEET_EDGE_IP (the fleet "
            "edge public IPv4) to render the A record")
    return {"type": "A", "name": dom, "value": ip,
            "pending": False, "ttl": DNS_TTL,
            "purpose": "customer own-domain -> fleet edge IPv4; certresolver "
                       "mytlschallenge (ACME HTTP-01) issues the TLS "
                       "certificate once this record resolves"}


def dkim_row(m, dom):
    """The DKIM row for `dom` — the P3-1 builder's row (one source of
    truth), with the PER-ORG selector default for a customer own-domain
    (P5-3): the zone the customer controls signs under the org's own
    selector (the manifest subdomain) instead of a literal `<selector>`
    placeholder name, so the instruction sheet names the concrete DNS row
    the operator must create. An explicit MAIL_DKIM_SELECTOR still wins
    (bootstrap semantics), and without MAIL_DKIM_TXT the row stays
    PENDING — never published as a placeholder."""
    row = dict(_bc.dkim_record(dom))
    org = str(m.get("subdomain") or "").strip().strip(".")
    if org and own_domain(m) and not os.getenv("MAIL_DKIM_SELECTOR", "").strip():
        row["name"] = f"{org}._domainkey.{dom}"
    return row


def plan(m):
    """The full per-customer record set: routing glue (CNAME/A) plus the
    P3-1 deliverability rows with the bootstrap-company values — for the
    fleet subdomain shape AND for a customer own_domain (P5-3) alike."""
    dom = mail_domain(m)
    spf = {"type": "TXT", "name": dom, "value": _bc.spf_value(),
           "pending": False, "ttl": DNS_TTL,
           "purpose": "SPF — authorizes the fleet relay egress, soft-fails "
                      "the rest (never +all)"}
    dmarc = {"type": "TXT", "name": f"_dmarc.{dom}",
             "value": _bc.dmarc_value(dom),
             "pending": False, "ttl": DNS_TTL,
             "purpose": "DMARC — p=none ramp start "
                        "(docs/mail-deliverability.md)"}
    return [edge_record(m), *website_record(m), spf, dmarc, dkim_row(m, dom)]


def website_record(m):
    """The website-tier routing row (manifest website: true): the shared
    www.<sub>.<tenant_parent> vhost follows the SAME fleet-edge shape as
    edge_record — CNAME into the fleet edge under the managed parent
    zone, A record to FLEET_EDGE_IP for a customer own-domain. Rendered
    always (auditable), published only via the same push gates."""
    if not m.get("website"):
        return []
    base = f"{str(m.get('subdomain') or '').strip().strip('.')}"
    parent = (m.get("tenant_parent") or "").strip().rstrip(".")
    if not base or not parent:
        return []
    name = f"www.{base}.{parent}"
    if parent and (name == parent or name.endswith("." + parent)):
        return [{"type": "CNAME", "name": name, "value": fleet_edge(),
                 "pending": False, "ttl": DNS_TTL,
                 "purpose": "website vhost -> fleet traefik; shared edge "
                            "cert glue (cms /admin + storefront catch-all)"}]
    ip = os.getenv("FLEET_EDGE_IP", "").strip()
    if not ip:
        die(f"{name} is a customer own-domain (not under {parent}) — set "
            "FLEET_EDGE_IP (the fleet edge public IPv4) to render the A record")
    return [{"type": "A", "name": name, "value": ip,
             "pending": False, "ttl": DNS_TTL,
             "purpose": "website vhost -> fleet edge IPv4 (customer "
                        "own-domain shape)"}]


# The cert glue, in one name: the fleet edge traefik runs ACME HTTP-01 via
# `--certificatesresolvers.mytlschallenge` (roles/traefik template) — a
# tenant router pointing at that resolver gets its certificate for
# <customer-domain> issued automatically once the DNS record resolves.
# NEVER the in-repo `letsencrypt` resolver: that one exists only under the
# built-in traefik profile, not on the fleet edge (the nonexistent-resolver
# 404 failure mode is documented in profiles/system-traefik.yml).
CERT_RESOLVER = "mytlschallenge"


def router_name(m):
    """Traefik router name for the customer vhost (factory convention
    `tenant-<subdomain>` — unique per customer on the shared edge)."""
    return f"tenant-{m['subdomain']}"


# The fleet edge docker network — the network the fleet traefik resolves
# tenant containers on (instance-factory.EDGE_KEY; the in-repo counterpart
# profiles/system-traefik.yml pins the same `traefik.docker.network`).
FLEET_NETWORK = os.getenv("FLEET_EDGE_NETWORK", "").strip() or "traefik-web"


def compose_labels(m):
    """The compose labels the factory renders onto EVERY tenant vhost —
    the router half of the cert+DNS glue (factory-dns.py publishes the DNS
    half). Backtick-QUOTED Host rule on purpose: an unquoted Host(...) is
    parsed by traefik v2 as 'not defined' → the router is created but
    permanently DISABLED and the vhost 404s (same failure class as
    sogo6/vc/surveys)."""
    dom = company_domain(m)
    r = router_name(m)
    return [
        "traefik.enable=true",
        f"traefik.docker.network={FLEET_NETWORK}",
        f"traefik.http.routers.{r}.rule=Host(`{dom}`)",
        f"traefik.http.routers.{r}.entrypoints=websecure",
        f"traefik.http.routers.{r}.tls=true",
        f"traefik.http.routers.{r}.tls.certresolver={CERT_RESOLVER}",
    ]


def _dns_http(method, url, body=None, api_key=None, timeout=30):
    """The ONE transport seam (delegates to the shared bootstrap transport:
    same hosting-DNS API, same X-API-Key auth, same 4xx-returned-not-raised
    contract). tests/00-static/check_factory_dns.py stubs THIS name — no
    real network is ever touched by the suite."""
    return _bc._dns_http(method, url, body, api_key, timeout)


def _zone_id(base, key, zone):
    """Resolve the zone id by name from the zone list (query-before-write)."""
    status, payload = _dns_http("GET", f"{base}/zones", api_key=key)
    if status not in (200, 201):
        die(f"DNS zone list failed ({status}): {payload}")
    zones = payload if isinstance(payload, list) else payload.get("zones", []) or []
    for z in zones:
        if (z.get("name") or "").rstrip(".").lower() == zone.lower():
            return z.get("id")
    die(f"DNS zone {zone!r} not in the API zone list — set MAIL_DNS_ZONE")


def _zone_records(base, key, zone_id):
    """All records of the zone as (name, TYPE, content, id) — the
    idempotence query for publish(). TXT content comes back unquoted."""
    status, payload = _dns_http("GET", f"{base}/zones/{zone_id}", api_key=key)
    if status not in (200, 201):
        die(f"DNS zone detail failed ({status}): {payload}")
    recs = payload.get("records", []) if isinstance(payload, dict) else payload or []
    return [((r.get("name") or "").rstrip("."),
             (r.get("type") or "").upper(),
             (r.get("content") or "").strip().strip('"'),
             r.get("id")) for r in recs]


def _dns_api_key():
    """X-API-Key credential for the hosting DNS API (`prefix.secret`).

    Local re-check on purpose (not `_bc._dns_api_key`): the die() must
    carry the FACTORY prefix and name the exact env vars — a publish that
    fails with someone else's label is how silent skips are born. Fail
    FAST, never skip silently.
    """
    prefix = os.getenv("IONOS_DNS_API_PREFIX", "").strip()
    secret = os.getenv("IONOS_DNS_API_SECRET", "").strip()
    if not (prefix and secret):
        die("DNS publish requested but IONOS_DNS_API_PREFIX/"
            "IONOS_DNS_API_SECRET are not set (the hosting DNS API "
            "authenticates with the API key header <prefix>.<secret>, see "
            "docs/mail-deliverability.md)")
    return f"{prefix}.{secret}"


def publish(m):
    """Publish plan(m) into the LIVE zone — idempotent query-then-create.

    Equal records are skipped, drifted ones converged (PUT), missing ones
    created (POST); a pending DKIM row is NEVER published. The caller must
    already have the gate open (--push-dns); the credentials are checked
    here (fail-fast, naming the env vars) — a missing credential must die,
    not silently skip.
    """
    key = _dns_api_key()
    dom = mail_domain(m)
    zone = _bc._dns_zone(dom)
    zid = _zone_id(DNS_API_BASE, key, zone)
    existing = _zone_records(DNS_API_BASE, key, zid)  # IDEMPOTENCE GUARD: query-then-create
    created = converged = kept = failed = 0
    for want in plan(m):
        if want.get("pending"):
            print(f"[factory-dns] ! {want['type']} {want['name']} NOT "
                  "published — value pending (set MAIL_DKIM_TXT + "
                  "MAIL_DKIM_SELECTOR)", file=sys.stderr)
            continue
        body = {"name": want["name"], "type": want["type"],
                "content": want["value"], "ttl": want.get("ttl", DNS_TTL)}
        match = next((r for r in existing
                      if r[0] == want["name"].rstrip(".") and r[1] == want["type"]),
                     None)
        if match and match[2] == want["value"]:
            kept += 1
            print(f"[factory-dns] = {want['type']} {want['name']} "
                  "already published (skip)")
            continue
        if match:
            status, payload = _dns_http(
                "PUT", f"{DNS_API_BASE}/zones/{zid}/records/{match[3]}",
                body, api_key=key)
            if status in (200, 201, 204):
                converged += 1
                print(f"[factory-dns] ~ converged {want['type']} {want['name']}")
            else:
                failed += 1
                print(f"[factory-dns] ! {want['type']} {want['name']} update "
                      f"failed ({status}): {payload}", file=sys.stderr)
            continue
        status, payload = _dns_http(
            "POST", f"{DNS_API_BASE}/zones/{zid}", body, api_key=key)
        if status in (200, 201):
            created += 1
            print(f"[factory-dns] ~ published {want['type']} {want['name']}")
        else:
            failed += 1
            print(f"[factory-dns] ! {want['type']} {want['name']} create "
                  f"failed ({status}): {payload}", file=sys.stderr)
    print(f"[factory-dns] ~ DNS for {dom!r}: {created} created, {converged} "
          f"converged, {kept} already correct, {failed} failed "
          "(rerun converges — query-then-create)")
    return failed == 0


def instructions(m, rows):
    """The review-ready record sheet (render-always, zero side effects):
    exactly what the operator pastes into the DNS UI when no API
    credentials are available."""
    dom = mail_domain(m)
    zone = _bc._dns_zone(dom)
    out = [f"[factory-dns] DNS record set for {dom} "
           f"(zone {zone}, TTL {DNS_TTL}):"]
    for r in rows:
        value = r["value"] if not r.get("pending") \
            else "<pending — set MAIL_DKIM_TXT + MAIL_DKIM_SELECTOR; never " \
                 "publish a placeholder>"
        out.append(f"[factory-dns]   {r['type']:5} {r['name']}")
        out.append(f"[factory-dns]       {value}")
        if r.get("purpose"):
            out.append(f"[factory-dns]       ; {r['purpose']}")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest", help="company manifest (same schema as "
                                     "scripts/bootstrap-company.py)")
    ap.add_argument("--dry-run", action="store_true",
                    help="render the record set only (this is the default — "
                         "publishing needs --push-dns AND the credentials)")
    ap.add_argument("--json", action="store_true",
                    help="print the record set as JSON (for the factory "
                         "pipeline / docs rendering)")
    ap.add_argument("--labels", action="store_true",
                    help="print the tenant-router compose labels (the cert "
                         f"glue: tls.certresolver={CERT_RESOLVER} — the fleet "
                         "edge issues the certificate once DNS resolves)")
    ap.add_argument("--push-dns", action="store_true",
                    help="publish the record set into the live zone "
                         "(REQUIRES IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET; "
                         "idempotent — query-then-create)")
    a = ap.parse_args(argv)
    m = load_manifest(a.manifest)
    # P5-3: an own_domain manifest defaults BOTH domains to the customer's
    # own domain (explicit mail_domain/company_domain keys still win).
    default_dom = own_domain(m) or (
        m["subdomain"] + "." + (m.get("tenant_parent") or DEFAULT_TENANT_PARENT))
    m.setdefault("mail_domain", default_dom)
    m.setdefault("company_domain", default_dom)
    rows = plan(m)
    if a.json:
        print(json.dumps({"zone": _bc._dns_zone(mail_domain(m)),
                          "records": rows,
                          "labels": compose_labels(m)}, indent=2))
    elif a.labels:
        for lbl in compose_labels(m):
            print(lbl)
    else:
        print(instructions(m, rows))
    if a.push_dns:
        return 0 if publish(m) else 1
    print("[factory-dns] plan only — nothing published (add --push-dns AND "
          "IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET to write the zone)",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
