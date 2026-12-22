#!/usr/bin/env python3
"""
tests/00-static/check_factory_dns.py — Layer 0 gate for P5-1 cert+DNS
glue: per-customer domain -> ACME certificate (mytlschallenge) + DNS
record instructions, idempotent.

Why this exists (the campaign context, P5-1 "Instance factory"): a second
real company must be stand-up-able in < 1 working day with no steps
outside the playbooks. The two manual glue steps are DNS and TLS — and
the fleet traefik ALREADY runs ACME HTTP-01 via
`--certificatesresolvers.mytlschallenge` (roles/traefik template; the
in-repo counterpart is profiles/system-traefik.yml), so TLS for
`<sub>.<tenant_parent>` is AUTOMATIC once DNS points at the fleet edge.
What remains is exactly one script, scripts/factory-dns.py, that renders
and (gated) publishes the per-customer record set.

This check pins that contract OFFLINE (no stack, no DNS API, no ACME):

  1. record set — for a fixture tenant the plan is exactly 4 rows:
     CNAME <sub>.<tenant_parent> -> fleet edge (a customer own-domain
     gets an A record to FLEET_EDGE_IP instead — the P5-3 shape), TXT SPF
     (fleet relay, `~all`, never `+all`), TXT `_dmarc.` (p=none ramp),
     and the DKIM row which stays PENDING without MAIL_DKIM_TXT+SELECTOR
     (a placeholder DKIM is never rendered).
  2. cert glue — the rendered tenant-router compose labels carry the
     BACKTICK-QUOTED Host rule, websecure, tls=true and
     `tls.certresolver=mytlschallenge` (never the in-repo `letsencrypt`
     resolver, which does not exist on the fleet edge → permanent 404,
     the failure class documented in profiles/system-traefik.yml).
  3. render-always / publish-gated — the dry run (the DEFAULT) prints the
     record sheet and provably makes ZERO transport calls; `--push-dns`
     without IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET dies loudly naming
     the env vars, so nothing is ever published without explicit
     credentials AND flag.
  4. idempotence — publish is query-then-create against a recording
     in-memory zone stub: run 1 creates (pending DKIM skipped), run 2
     writes NOTHING (all records already correct), a drifted DMARC value
     is converged via exactly one PUT.

Division of labour: the SPF/DKIM/DMARC VALUES come from the P3-1 builders
in scripts/bootstrap-company.py (one source of truth — a factory tenant
must never drift from a bootstrap tenant); this gate proves the factory
reuses them and that check_mail_auth.py's record contract still holds for
factory tenants.

Usage:  python3 tests/00-static/check_factory_dns.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

FD = ROOT / "scripts" / "factory-dns.py"
INSTANCE_FACTORY = ROOT / "scripts" / "instance-factory.py"
SYSTEM_TRAEFIK = ROOT / "profiles" / "system-traefik.yml"
DOC = ROOT / "docs" / "instance-factory.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"

IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

FLEET_EDGE = "home.fleet.example"          # deterministic CNAME target
FLEET_EDGE_IP = "192.0.2.10"               # TEST-NET-3 — documentation-safe
TENANT_DOMAIN = "musterfirma.opensme.graphwiz.ai"
OWN_DOMAIN = "kanzlei-beispiel.de"         # customer own-domain (P5-3 shape)
CERT_RESOLVER = "mytlschallenge"

# Fixture tenant manifest — same schema as scripts/company.example.yml.
FIXTURE_MANIFEST = """\
company: Musterfirma GmbH
subdomain: musterfirma
tenant_parent: opensme.graphwiz.ai
admins:
  - email: chef@musterfirma.example
"""

# Same tenant with a customer OWN-domain (P5-3 prep): not under
# tenant_parent, so the edge glue is an A record to FLEET_EDGE_IP.
OWN_DOMAIN_MANIFEST = FIXTURE_MANIFEST.replace(
    "admins:", f"company_domain: {OWN_DOMAIN}\nadmins:")

# Every env knob the render/publish reads — sanitized around each journey
# so an operator shell cannot flip an assertion. Restored afterwards.
DNS_ENV_KNOBS = (
    "FLEET_EDGE_HOST", "FLEET_EDGE_IP", "OPENSME_DOMAIN",
    "MAIL_SPF_IP4", "MAIL_SPF_INCLUDE", "MAIL_DMARC_RUA", "MAIL_DMARC_PCT",
    "MAIL_DMARC_POLICY", "MAIL_DKIM_SELECTOR", "MAIL_DKIM_TXT",
    "MAIL_DNS_ZONE", "MAIL_DOMAIN", "MAIL_EXTRA_DOMAINS",
    "IONOS_DNS_API_PREFIX", "IONOS_DNS_API_SECRET",
)


# ── module loading / env hygiene / fixtures ─────────────────────────────────

def _load_module(path=None, name=None):
    """Import a dash-named script via importlib (factory-dns.py by default;
    also used for instance-factory.py and bootstrap-company.py). Importing
    factory-dns.py proves the P3-1 value builders are importable — the
    single-source-of-truth reuse this gate pins."""
    path = Path(path) if path is not None else FD
    name = name or (path.stem.replace("-", "_") + "_check")
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def sanitized_env(**overrides):
    """Run the block with a deterministic DNS/edge environment: the knobs
    are REMOVED (no ambient operator shell), then the overrides applied.
    Everything is restored on exit."""
    saved = {k: os.environ.get(k) for k in DNS_ENV_KNOBS}
    try:
        for k in DNS_ENV_KNOBS:
            os.environ.pop(k, None)
        os.environ.update(overrides)
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _write_manifest(text: str) -> Path:
    td = tempfile.mkdtemp(prefix="opensme-factory-dns-")
    p = Path(td) / "company.yml"
    p.write_text(text, encoding="utf-8")
    return p


def _cli(manifest: Path, *args, env=None):
    """Run scripts/factory-dns.py as a subprocess (the operator journey).
    Returns (rc, stdout, stderr). The env is the sanitized base plus the
    journey overrides — never the ambient shell's DNS credentials."""
    e = dict(os.environ)
    for k in DNS_ENV_KNOBS:
        e.pop(k, None)
    e.update(env or {})
    proc = subprocess.run([sys.executable, str(FD), str(manifest), *args],
                          capture_output=True, text=True, timeout=120, env=e)
    return proc.returncode, proc.stdout, proc.stderr


class FakeDnsApi:
    """Recording stub for factory-dns._dns_http(): an in-memory IONOS
    hosting-DNS zone answering the four endpoints the publish uses, and
    recording every call so the journeys can pin the exact write sequence
    (idempotence = countable writes, not vibes)."""

    def __init__(self, zone="graphwiz.ai", zone_id="z1", records=()):
        self.zone, self.zone_id = zone, zone_id
        self.records = [dict(r) for r in records]
        self.calls = []

    def __call__(self, method, url, body=None, api_key=None, timeout=30):
        self.calls.append((method, url, json.loads(json.dumps(body or {}))))
        base = "https://api.hosting.ionos.com/dns/v1"
        if url == f"{base}/zones" and method == "GET":
            return 200, [{"id": self.zone_id, "name": self.zone}]
        if url == f"{base}/zones/{self.zone_id}" and method == "POST":
            rec = {"id": f"r{len(self.records) + 1}", **body}
            self.records.append(rec)
            return 201, {"id": rec["id"]}
        if url == f"{base}/zones/{self.zone_id}":
            return 200, {"id": self.zone_id, "name": self.zone,
                         "records": self.records}
        if f"{base}/zones/{self.zone_id}/records/" in url and method == "PUT":
            rid = url.rsplit("/", 1)[-1]
            for r in self.records:
                if r["id"] == rid:
                    r.update(body)
            return 200, {}
        raise AssertionError(f"unexpected DNS transport call: {method} {url}")

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PUT")]


# ── 1. script present + fleet ACME ground truth ─────────────────────────────

def check_script_and_fleet_edge(room: Result) -> None:
    room.header("Layer 0: P5-1 factory DNS — script + fleet ACME resolver")
    if FD.is_file():
        room.ok("scripts/factory-dns.py exists (the cert+DNS glue, P5-1)")
    else:
        room.fail("scripts/factory-dns.py MISSING — no DNS/ACME glue, "
                  "P5-1 is manual steps outside the playbook")

    fleet = SYSTEM_TRAEFIK.read_text() if SYSTEM_TRAEFIK.is_file() else ""
    check = lambda c, m: (room.ok if c else room.fail)(m)  # noqa: E731
    check("certresolver=mytlschallenge" in fleet,
          "the fleet edge really owns ACME HTTP-01: profiles/"
          "system-traefik.yml pins certresolver=mytlschallenge (roles/"
          "traefik runs --certificatesresolvers.mytlschallenge) — TLS for "
          "<sub>.<tenant_parent> is automatic once DNS resolves")

    text = FD.read_text() if FD.is_file() else ""
    check('CERT_RESOLVER = "mytlschallenge"' in text,
          "factory-dns.py names the fleet resolver exactly once "
          "(CERT_RESOLVER = mytlschallenge)")


# ── 2. the rendered record set (offline behaviour) ──────────────────────────

def check_record_set(room: Result, fd) -> None:
    room.header("Layer 0: P5-1 record set rendered by factory-dns.py")
    check = lambda c, m: (room.ok if c else room.fail)(m)  # noqa: E731
    m_path = _write_manifest(FIXTURE_MANIFEST)
    with sanitized_env(FLEET_EDGE_HOST=FLEET_EDGE):
        man = fd.load_manifest(str(m_path))
        rows = fd.plan(man)

    if len(rows) != 4:
        room.fail(f"plan() must render exactly 4 rows (edge + SPF + DMARC + "
                  f"DKIM) — got {len(rows)}: {[r['name'] for r in rows]}")
        return
    room.ok("plan() renders exactly 4 rows: edge glue + SPF + DMARC + DKIM")

    by = {}
    for r in rows:
        by.setdefault((r["type"], r["name"]), r)
    edge = by.get(("CNAME", TENANT_DOMAIN))
    check(edge is not None and edge["value"] == FLEET_EDGE,
          f"edge glue: CNAME {TENANT_DOMAIN} -> {FLEET_EDGE} (the fleet "
          "edge; mytlschallenge then issues the certificate)")
    spf = by.get(("TXT", TENANT_DOMAIN), {}).get("value", "")
    check(spf.startswith("v=spf1") and spf.endswith("~all") and "+all" not in spf,
          "SPF authorizes the fleet relay egress and soft-fails the rest "
          "(~all — never +all)")
    dmarc = by.get(("TXT", f"_dmarc.{TENANT_DOMAIN}"), {}).get("value", "")
    check(dmarc.startswith("v=DMARC1"),
          "DMARC row present at _dmarc.<tenant> (p=none ramp start — a "
          "DMARC-less tenant scores as spam)")
    dkim = next((r for r in rows if "._domainkey." in r["name"]), None)
    check(dkim is not None and dkim.get("pending") is True,
          "DKIM row present but PENDING without MAIL_DKIM_TXT+SELECTOR "
          "(never rendered as a placeholder)")
    check(sum(1 for r in rows if r.get("pending")) == 1,
          "exactly one row is pending (DKIM) — the deliverability trio "
          "minus the key the server still has to generate")

    # The values must be the P3-1 builders' values, not factory-local
    # duplicates (one source of truth: check_mail_auth.py pins the same).
    import importlib.util as _ilu
    bspec = _ilu.spec_from_file_location(
        "bootstrap_company_factory_check",
        str(ROOT / "scripts" / "bootstrap-company.py"))
    bmod = _ilu.module_from_spec(bspec)
    bspec.loader.exec_module(bmod)
    with sanitized_env():
        check(fd.plan(man)[1]["value"] == bmod.spf_value()
              and fd.plan(man)[2]["value"] == bmod.dmarc_value(TENANT_DOMAIN),
              "SPF/DMARC values are the bootstrap-company P3-1 builders' "
              "output (one source of truth — no factory drift)")

    # Customer OWN-domain (P5-3 shape): A record to FLEET_EDGE_IP …
    with sanitized_env(FLEET_EDGE_HOST=FLEET_EDGE, FLEET_EDGE_IP=FLEET_EDGE_IP):
        own = fd.plan(fd.load_manifest(str(_write_manifest(OWN_DOMAIN_MANIFEST))))
    a = next((r for r in own if r["type"] == "A" and r["name"] == OWN_DOMAIN),
             None)
    check(a is not None and a["value"] == FLEET_EDGE_IP,
          f"own-domain {OWN_DOMAIN} gets an A record to FLEET_EDGE_IP "
          "(a CNAME into a zone we do not control is the drift the "
          "factory exists to prevent)")
    check(any(r["type"] == "TXT" and r["name"] == OWN_DOMAIN for r in own),
          "own-domain mail rows land on the own domain (mail_domain "
          "defaults to company_domain)")
    # … and REFUSES to invent an IP: no FLEET_EDGE_IP -> die, not guess.
    with sanitized_env(FLEET_EDGE_HOST=FLEET_EDGE):
        try:
            fd.plan(fd.load_manifest(str(_write_manifest(OWN_DOMAIN_MANIFEST))))
            room.fail("own-domain without FLEET_EDGE_IP must die loudly "
                      "(an invented A record blackholes the tenant)")
        except SystemExit as e:
            room.ok(f"own-domain without FLEET_EDGE_IP dies loudly "
                    f"(rc={e.code}) — no invented edge IP")


def check_cert_glue(room: Result, fd) -> None:
    room.header("Layer 0: P5-1 cert glue — tenant routers on mytlschallenge")
    check = lambda c, m: (room.ok if c else room.fail)(m)  # noqa: E731
    with sanitized_env(FLEET_EDGE_HOST=FLEET_EDGE):
        man = fd.load_manifest(str(_write_manifest(FIXTURE_MANIFEST)))
        labels = fd.compose_labels(man)
    joined = "\n".join(labels)
    r = fd.router_name(man)
    check(f"traefik.http.routers.{r}.tls.certresolver={CERT_RESOLVER}"
          in labels,
          f"the tenant router carries tls.certresolver={CERT_RESOLVER} "
          "(ACME HTTP-01 on the fleet edge — the cert half of the glue)")
    check(f"traefik.http.routers.{r}.rule=Host(`{TENANT_DOMAIN}`)" in labels,
          "the Host rule is BACKTICK-QUOTED (unquoted Host() is parsed as "
          "'not defined' → router permanently disabled → 404)")
    check(f"traefik.http.routers.{r}.entrypoints=websecure" in labels
          and f"traefik.http.routers.{r}.tls=true" in labels,
          "the tenant router terminates TLS on websecure (tls=true)")
    check("letsencrypt" not in joined,
          "NO letsencrypt resolver on a tenant router — that resolver "
          "only exists under the in-repo built-in traefik profile, not on "
          "the fleet edge (nonexistent-resolver → permanent 404)")
    check("traefik.enable=true" in labels
          and f"traefik.docker.network={fd.FLEET_NETWORK}" in labels,
          f"router is enabled and attached to {fd.FLEET_NETWORK} (the "
          "network the fleet traefik resolves tenant services on)")


def check_factory_render_glue(room: Result) -> None:
    """The COMPOSE half of the glue as the factory actually renders it:
    scripts/instance-factory.py must attach fleet-edge router labels —
    certresolver=mytlschallenge, backtick-quoted Host rule, <sub>-
    prefixed router names, no letsencrypt — to every service the edge
    fronts (EDGE_SERVICES)."""
    room.header("Layer 0: P5-1 cert glue — the RENDERED tenant compose "
                "(instance-factory.py)")
    check = lambda c, m: (room.ok if c else room.fail)(m)  # noqa: E731
    ifx = _load_module(INSTANCE_FACTORY, "instance_factory_dns_check")
    bc = _load_module(ROOT / "scripts" / "bootstrap-company.py",
                      "bootstrap_company_dns_check")
    m_path = _write_manifest(FIXTURE_MANIFEST)
    with sanitized_env():
        man = ifx.effective_manifest(bc.load(str(m_path)), None)
        doc = ifx.render_compose(man)
    sub = man["subdomain"]
    portal = doc["services"].get("portal")
    labels = (portal or {}).get("labels") or []
    joined = "\n".join(labels)
    r = f"{sub}-portal"
    check(portal is not None and bool(labels),
          "the factory renders fleet-edge labels on the tenant portal "
          "(EDGE_SERVICES) — the compose half of the cert glue")
    check(f"traefik.http.routers.{r}.tls.certresolver={CERT_RESOLVER}"
          in labels,
          f"the RENDERED tenant router {r} pins "
          f"tls.certresolver={CERT_RESOLVER} (the fleet edge issues the "
          "certificate once the DNS record resolves)")
    check(f"traefik.http.routers.{r}.rule=Host(`{ifx.tenant_vhost(man, 'portal')}`)"
          in joined,
          "the rendered Host rule is BACKTICK-QUOTED for the tenant portal "
          f"vhost ({ifx.tenant_vhost(man, 'portal')}) — unquoted Host() "
          "leaves the router permanently disabled")
    check(man.get("tenant_parent") and
          f"Host(`{sub}.{man['tenant_parent']}`)" in joined,
          "the rendered portal router also serves the customer domain "
          "<sub>.<tenant_parent> (the name the factory-dns CNAME row "
          "routes) — DNS row and router rule cover each other")
    check(f"traefik.http.routers.{r}-http.entrypoints=web" in labels
          and "middlewares=https-redirect@file" in joined,
          "the web router redirects to websecure (https-redirect@file, "
          "the system-traefik shape)")
    check(f"traefik.http.services.{r}.loadbalancer.server.port="
          f"{ifx.EDGE_SERVICE_PORTS.get('portal', '8080')}" in labels,
          "the upstream port is pinned explicitly (the edge never guesses)")
    check("letsencrypt" not in joined,
          "NO letsencrypt resolver in the rendered tenant compose — "
          "that resolver does not exist on the fleet edge")
    check(f"traefik.docker.network={ifx.EDGE_KEY}" in labels,
          f"the rendered labels pin traefik.docker.network={ifx.EDGE_KEY} "
          "(the fleet edge resolves the tenant container there)")
    check(all(lb.startswith(("traefik.enable=", "traefik.docker.network=",
                             f"traefik.http.routers.{sub}-",
                             f"traefik.http.services.{sub}-"))
              for lb in labels),
          "every rendered router/service name is <sub>-prefixed (two "
          "tenants on one fleet edge must never define the same router)")
    check(getattr(ifx, "CERT_RESOLVER", None) == CERT_RESOLVER,
          "instance-factory.py reuses the ONE resolver name from "
          "factory-dns.py (CERT_RESOLVER) — the DNS and compose halves of "
          "the glue can never disagree")



# ── 3. render-always / publish-gated (the operator journeys) ────────────────

def check_dry_run_gating(room: Result, fd) -> None:
    room.header("Layer 0: P5-1 gating — dry run publishes nothing, publish "
                "needs creds AND flag")
    m_path = _write_manifest(FIXTURE_MANIFEST)

    # 3a. the DEFAULT is render-only: the record sheet, zero side effects.
    rc, out, err = _cli(m_path, env={"FLEET_EDGE_HOST": FLEET_EDGE})
    room.ok if rc == 0 else room.fail
    (room.ok if rc == 0 else room.fail)(
        f"default invocation exits 0 (rc={rc}) — rendering is always safe")
    (room.ok if "CNAME" in out and "_dmarc." in out and "._domainkey." in out
     else room.fail)(
        "the dry run prints the full record sheet (CNAME + SPF + DMARC + "
        "DKIM) — review-ready for the DNS UI")
    (room.ok if "nothing published" in err else room.fail)(
        "the dry run says so: 'nothing published' (no accidental zone "
        "writes)")

    # 3b. --json: machine-readable plan incl. the cert-glue labels.
    rc, out, err = _cli(m_path, "--json", env={"FLEET_EDGE_HOST": FLEET_EDGE})
    try:
        doc = json.loads(out)
    except json.JSONDecodeError:
        doc = None
    (room.ok if doc and len(doc.get("records", [])) == 4 else room.fail)(
        "--json emits the 4-record plan (factory pipeline consumable)")
    (room.ok if doc and any(
        "certresolver=mytlschallenge" in lbl for lbl in doc.get("labels", []))
     else room.fail)(
        "--json carries the cert-glue labels (certresolver=mytlschallenge)")

    # 3c. --push-dns WITHOUT credentials must die loudly naming the vars —
    # never a silent skip (the tenant would believe it is reachable).
    rc, out, err = _cli(m_path, "--push-dns",
                        env={"FLEET_EDGE_HOST": FLEET_EDGE})
    (room.ok if rc != 0 and "IONOS_DNS_API_PREFIX" in err else room.fail)(
        "--push-dns without creds dies loudly naming IONOS_DNS_API_PREFIX/"
        "IONOS_DNS_API_SECRET (fail-fast, not a silent skip)")

    # 3d. the NO-NETWORK proof: dry run through a transport that explodes
    # on ANY call — if it returns, nothing was published.
    calls: list = []

    def exploding_transport(*a, **kw):
        calls.append(a)
        raise AssertionError("dry run touched the DNS API")

    original_transport = fd._dns_http
    fd._dns_http = exploding_transport  # noqa: SLF001 — the seam itself
    try:
        with sanitized_env(FLEET_EDGE_HOST=FLEET_EDGE):
            with contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                rc = fd.main([str(m_path), "--dry-run"])
    finally:
        fd._dns_http = original_transport  # real delegating seam restored
    (room.ok if rc == 0 and not calls else room.fail)(
        "dry run makes ZERO transport calls (render-only proven against an "
        "exploding seam)")


# ── 4. idempotence (query-then-create against the stub zone) ────────────────

def check_idempotence(room: Result, fd) -> None:
    room.header("Layer 0: P5-1 publish idempotence (query-then-create)")
    m_path = _write_manifest(FIXTURE_MANIFEST)
    dns = FakeDnsApi(zone="graphwiz.ai")
    with sanitized_env(FLEET_EDGE_HOST=FLEET_EDGE, MAIL_DNS_ZONE="graphwiz.ai",
                       IONOS_DNS_API_PREFIX="test-prefix",
                       IONOS_DNS_API_SECRET="test-secret"):
        man = fd.load_manifest(str(m_path))
        fd._dns_http = dns
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()):
            ok1 = fd.publish(man)
        (room.ok if ok1 else room.fail)("publish #1 succeeds")
        posts = [c for c in dns.writes() if c[0] == "POST"]
        (room.ok if len(posts) == 3 else room.fail)(
            f"publish #1 creates exactly 3 records (CNAME + SPF + DMARC); "
            f"got {len(posts)} writes")
        (room.ok if not any("PUT" == c[0] for c in dns.writes()) else room.fail)(
            "publish #1 PUTs nothing (nothing existed yet)")
        names = {r["name"] for r in dns.records}
        (room.ok if TENANT_DOMAIN in names
         and f"_dmarc.{TENANT_DOMAIN}" in names else room.fail)(
            "the zone now holds the edge CNAME and the _dmarc TXT")
        (room.ok if not any("._domainkey." in n for n in names) else room.fail)(
            "the PENDING DKIM row is NEVER published (a placeholder DKIM "
            "is worse than none — docs/mail-deliverability.md)")

        before = json.dumps(dns.records, sort_keys=True)
        w1 = len(dns.writes())
        with contextlib.redirect_stderr(io.StringIO()), \
                contextlib.redirect_stdout(io.StringIO()):
            ok2 = fd.publish(man)
        (room.ok if ok2 and len(dns.writes()) == w1 else room.fail)(
            "publish #2 writes NOTHING — rerun is a no-op (query-then-"
            "create idempotence)")
        (room.ok if before == json.dumps(dns.records, sort_keys=True)
         else room.fail)("publish #2 leaves the zone byte-identical")

        # drift: the DMARC value moved (policy ramp) — converge via ONE PUT.
        for r in dns.records:
            if r["name"] == f"_dmarc.{TENANT_DOMAIN}":
                r["content"] = "v=DMARC1; p=reject; drifted"
        w2 = len(dns.writes())
        with contextlib.redirect_stderr(io.StringIO()), \
                contextlib.redirect_stdout(io.StringIO()):
            ok3 = fd.publish(man)
        puts = [c for c in dns.writes()[w2:] if c[0] == "PUT"]
        (room.ok if ok3 and len(puts) == 1 else room.fail)(
            f"a drifted DMARC value converges via exactly one PUT "
            f"(got {len(puts)})")
        converged = next((r for r in dns.records
                          if r["name"] == f"_dmarc.{TENANT_DOMAIN}"), {})
        with sanitized_env():
            want = fd.dmarc_value(TENANT_DOMAIN) \
                if hasattr(fd, "dmarc_value") else fd._bc.dmarc_value(TENANT_DOMAIN)
        (room.ok if converged.get("content") == want else room.fail)(
            "the drifted record is converged to the canonical DMARC value")
        # creds missing -> die, even with the gate flag already checked.
        os.environ.pop("IONOS_DNS_API_PREFIX", None)
        os.environ.pop("IONOS_DNS_API_SECRET", None)
        try:
            fd._bc._dns_api_key()  # must die
            room.fail("missing DNS credentials must die, not silently skip")
        except SystemExit:
            room.ok("credential lookup dies loudly when the env vars are "
                    "missing (never a silent skip)")
        fd._dns_http = (lambda method, url, body=None, api_key=None,
                        timeout=30: fd._bc._dns_http(method, url, body,
                                                     api_key, timeout))


# ── 5. docs, index, inventory, wiring, mutation tooth ───────────────────────

def check_docs_wiring(room: Result) -> None:
    room.header("Layer 0: P5-1 docs-as-contract (instance-factory.md, "
                "index, VALIDATION inventory, runner, mutation tooth)")
    check = lambda c, m: (room.ok if c else room.fail)(m)  # noqa: E731
    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/instance-factory.md exists")
    if doc:
        check("factory-dns.py" in doc,
              "the doc names scripts/factory-dns.py (executable "
              "counterpart, docs convention 3)")
        check("mytlschallenge" in doc,
              "the doc explains the cert glue: the fleet resolver "
              "mytlschallenge issues the certificate once DNS resolves")
        check("CNAME" in doc and "_dmarc." in doc and "_domainkey." in doc,
              "the doc shows the record set shape (CNAME/A + TXT "
              "SPF/DMARC/DKIM)")
        check("idempotent" in doc,
              "the doc documents idempotence (query-then-create, rerun "
              "converges)")
        check("--push-dns" in doc and "IONOS_DNS_API_PREFIX" in doc,
              "the doc pins the publish gate: --push-dns AND the IONOS "
              "hosting-DNS credentials, never a write without both")
        check("dry-run" in doc or "dry run" in doc,
              "the doc documents the dry run (render-always default)")
        check("mytlschallenge" in doc and "letsencrypt" in doc,
              "the doc warns tenant routers OFF letsencrypt (fleet-edge "
              "404 failure class)")
        check("instance-factory.py" in doc
              and "certresolver=mytlschallenge" in doc
              and "EDGE_SERVICES" in doc,
              "the doc pins the COMPOSE half: the factory renders "
              "certresolver=mytlschallenge on the EDGE_SERVICES tenant "
              "routers")
    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("[Instance factory](instance-factory.md)" in index,
          "docs/README.md indexes docs/instance-factory.md ([Instance "
          "factory](instance-factory.md)) — docs-as-contract")
    validation = VALIDATION.read_text() if VALIDATION.exists() else ""
    check("check_factory_dns.py" in validation,
          "docs/VALIDATION.md inventories check_factory_dns.py")
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_factory_dns.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_factory_dns.py")
    runner = RUNNER.read_text() if RUNNER.exists() else ""
    check("tests/00-static/check_factory_dns.py" in runner,
          "check_factory_dns.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing")
    mutations = MUTATIONS.read_text() if MUTATIONS.exists() else ""
    check("check_factory_dns.py" in mutations
          and "factory-dns-dmarc-dropped" in mutations,
          "a mutation tooth targets check_factory_dns.py (drop the DMARC "
          "record → the record-set assertion must go red)")


# ── main ────────────────────────────────────────────────────────────────────

def main() -> int:
    room = Result("factory-dns")
    room.header("Layer 0: P5-1 cert+DNS glue (factory-dns.py — per-customer "
                "domain -> mytlschallenge ACME cert + DNS records)")

    if not FD.is_file():
        room.fail("scripts/factory-dns.py missing — P5-1 glue absent")
        return 0 if room.summary() else 1

    check_script_and_fleet_edge(room)
    fd = _load_module(FD, "factory_dns_check")
    check_record_set(room, fd)
    check_cert_glue(room, fd)
    if INSTANCE_FACTORY.is_file():
        check_factory_render_glue(room)
    else:
        room.fail("scripts/instance-factory.py missing — the compose half "
                  "of the cert glue has no renderer")
    check_dry_run_gating(room, fd)
    check_idempotence(room, fd)
    check_docs_wiring(room)
    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
