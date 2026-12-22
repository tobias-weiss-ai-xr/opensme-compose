#!/usr/bin/env python3
"""
tests/00-static/check_owndomains.py — Layer 0 gate for P5-3 own domains:
a customer brings their OWN registered domain (manifest key `own_domain`,
e.g. kanzlei-beispiel.de — NOT a subdomain of tenant_parent) and the
factory serves the tenant from it.

Division of labour (P5-3 extends P5-1 without a second source of truth):

  * scripts/factory-dns.py owns the DNS half — the own-domain record set
    (A record to FLEET_EDGE_IP, a CNAME into a foreign zone being the
    drift the factory exists to prevent; TXT SPF/DMARC on the own domain;
    the DKIM row named with the PER-ORG selector <sub>._domainkey.<own>).
    Render-always, publish-gated: the dry run never publishes — the zone
    write needs --push-dns AND the IONOS hosting-DNS credentials.
  * scripts/instance-factory.py owns the compose half — the tenant portal
    router additionally serves the own domain on the same BACKTICK-QUOTED
    Host rule with tls.certresolver=mytlschallenge (an unquoted Host(...)
    is parsed as 'not defined' -> router permanently disabled -> 404, the
    sogo6/vc/surveys failure class).

What this gate pins OFFLINE (no stack, no DNS API, no ACME):

  1. manifest schema — the factory loader accepts `own_domain` and it
     defaults mail_domain/company_domain (explicit keys still win), while
     scripts/company.example.yml documents the key.
  2. own-domain record set — exactly 4 rows for an own_domain manifest:
     A <own> -> FLEET_EDGE_IP (never an invented IP — without the env var
     the render dies loudly), TXT SPF + _dmarc on the own domain, and the
     pending DKIM row named <sub>._domainkey.<own>; an explicit
     MAIL_DKIM_SELECTOR still wins. The base shape (no own_domain) keeps
     its CNAME <sub>.<tenant_parent> -> fleet edge row and the literal
     <selector> DKIM name.
  3. cert glue — the own domain appears BACKTICK-QUOTED in the rendered
    portal router rule (factory-dns.compose_labels AND the actual
    instance-factory render) with certresolver=mytlschallenge; without
    own_domain the base <sub>.<tenant_parent> rule is unchanged.
  4. gating — the CLI default renders the sheet and publishes nothing;
    --push-dns without IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET dies
    naming the variables.
  5. docs-as-contract — docs/instance-factory.md carries the own-domain
    section and stays indexed in docs/README.md, docs/VALIDATION.md
    inventories this check (table row + CHECK-INVENTORY fence), run.py
    wires it, and a mutation tooth targets it (self tooth-assertion, the
    check_status_page.py sibling pattern).

Usage:  python3 tests/00-static/check_owndomains.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import contextlib
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

FD = ROOT / "scripts" / "factory-dns.py"
INSTANCE_FACTORY = ROOT / "scripts" / "instance-factory.py"
EXAMPLE_MANIFEST = ROOT / "scripts" / "company.example.yml"
DOC = ROOT / "docs" / "instance-factory.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"

IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

SUB = "kanzlei"
PARENT = "opensme.graphwiz.ai"
BASE = SUB + "." + PARENT
OWN = "kanzlei-beispiel.de"            # the customer's own registered domain
EDGE_HOST = "home.fleet.example"       # deterministic CNAME target
EDGE_IP = "192.0.2.10"                 # TEST-NET-3 — documentation-safe
CERT_RESOLVER = "mytlschallenge"

FIXTURE_MANIFEST = """\
company: Kanzlei Beispiel GmbH
subdomain: kanzlei
tenant_parent: opensme.graphwiz.ai
admins:
  - email: chef@kanzlei.example
"""

# The SAME tenant with the customer's OWN domain (P5-3): not under
# tenant_parent, so the edge glue is an A record to FLEET_EDGE_IP.
OWN_MANIFEST = FIXTURE_MANIFEST.replace(
    "admins:", f"own_domain: {OWN}\nadmins:")

# The tenant routed under a SUBDOMAIN of the own domain (company_domain
# explicit): the portal rule then carries BOTH names — the branch the
# own-domain-host-rule-unquoted mutation tooth flips.
OWN_AND_COMPANY_MANIFEST = OWN_MANIFEST.replace(
    "admins:", "company_domain: cloud." + OWN + "\nadmins:")

# Every env knob the render/publish reads — sanitized around each journey
# so an ambient operator shell cannot flip an assertion.
DNS_ENV_KNOBS = (
    "FLEET_EDGE_HOST", "FLEET_EDGE_IP", "OPENSME_DOMAIN",
    "MAIL_SPF_IP4", "MAIL_SPF_INCLUDE", "MAIL_DMARC_RUA", "MAIL_DMARC_PCT",
    "MAIL_DMARC_POLICY", "MAIL_DKIM_SELECTOR", "MAIL_DKIM_TXT",
    "MAIL_DNS_ZONE", "MAIL_DOMAIN", "MAIL_EXTRA_DOMAINS",
    "IONOS_DNS_API_PREFIX", "IONOS_DNS_API_SECRET",
)


# ── module loading / env hygiene / fixtures ─────────────────────────────────

def _load_module(path, name):
    """Import a dash-named script via importlib (the repo convention for
    scripts/). Importing factory-dns.py also proves the P3-1 builders stay
    importable through it (single source of truth)."""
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
    td = tempfile.mkdtemp(prefix="opensme-owndomains-")
    p = Path(td) / "company.yml"
    p.write_text(text, encoding="utf-8")
    return p


def _cli(manifest: Path, *args, env=None):
    """Run scripts/factory-dns.py as a subprocess (the operator journey).
    Returns (rc, stdout, stderr); the env is the sanitized base plus the
    journey overrides — never the ambient shell's DNS credentials."""
    e = dict(os.environ)
    for k in DNS_ENV_KNOBS:
        e.pop(k, None)
    e.update(env or {})
    proc = subprocess.run([sys.executable, str(FD), str(manifest), *args],
                          capture_output=True, text=True, timeout=120, env=e)
    return proc.returncode, proc.stdout, proc.stderr


def _rows_by(rows):
    """{(type, name): row} — the record set indexed for assertions."""
    by = {}
    for r in rows:
        by.setdefault((r["type"], r["name"]), r)
    return by


def check(condition, msg, room, failures):
    (room.ok if condition else room.fail)(msg)
    if not condition:
        failures.append(msg)


# ── 1. manifest schema: the optional own_domain key ─────────────────────────

def check_schema(room: Result, fd) -> None:
    room.header("Layer 0: P5-3 own domains — manifest schema (own_domain)")
    failures: list[str] = []
    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST, FLEET_EDGE_IP=EDGE_IP):
        m = fd.load_manifest(str(_write_manifest(OWN_MANIFEST)))
        check(fd.own_domain(m) == OWN,
              f"the factory loader accepts the optional own_domain key "
              f"({OWN}) — the customer brings their own registered domain",
              room, failures)

    example = EXAMPLE_MANIFEST.read_text(encoding="utf-8")
    check("own_domain" in example,
          "scripts/company.example.yml documents the own_domain key "
          "(the manifest schema is one file — copy-paste stays truthful)",
          room, failures)

    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST, FLEET_EDGE_IP=EDGE_IP):
        mo = fd.load_manifest(str(_write_manifest(OWN_MANIFEST)))
        check(fd.mail_domain(mo) == OWN and fd.company_domain(mo) == OWN,
              "own_domain defaults mail_domain AND company_domain (the "
              "customer's mail and routing ride their own zone)", room,
              failures)
        mb = fd.load_manifest(str(_write_manifest(FIXTURE_MANIFEST)))
        check(fd.mail_domain(mb) == BASE and fd.company_domain(mb) == BASE,
              "without own_domain the P5-1 default shape <sub>."
              "<tenant_parent> keeps working unchanged", room, failures)

    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST, FLEET_EDGE_IP=EDGE_IP):
        explicit = OWN_MANIFEST.replace("own_domain: " + OWN,
                                        f"own_domain: {OWN}\nmail_domain: "
                                        "mail.kanzlei.example", 1)
        me = fd.load_manifest(str(_write_manifest(explicit)))
        check(fd.mail_domain(me) == "mail.kanzlei.example",
              "an explicit mail_domain still wins over own_domain "
              "(the defaults are defaults, not overrides)", room, failures)

    ifx = _load_module(INSTANCE_FACTORY, "instance_factory_own_schema")
    with sanitized_env():
        mef = ifx.effective_manifest(
            fd.load_manifest(str(_write_manifest(OWN_MANIFEST))), None)
        check(mef.get("mail_domain") == OWN and
              mef.get("company_domain") == OWN,
              "instance-factory effective_manifest defaults both domains to "
              "the own domain (factory render and DNS sheet never disagree)",
              room, failures)
    return None


# ── 2. the own-domain record set ────────────────────────────────────────────

def check_record_set(room: Result, fd) -> None:
    room.header("Layer 0: P5-3 own domains — per-record DNS instructions")
    failures: list[str] = []

    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST, FLEET_EDGE_IP=EDGE_IP):
        rows = fd.plan(fd.load_manifest(str(_write_manifest(OWN_MANIFEST))))
    if len(rows) != 4:
        room.fail(f"own-domain plan() must render exactly 4 rows (A + SPF + "
                  f"DMARC + DKIM) — got {len(rows)}: "
                  f"{[r['name'] for r in rows]}")
        return
    room.ok("own-domain plan() renders exactly 4 rows: A + SPF + DMARC + DKIM")

    by = _rows_by(rows)
    edge = by.get(("A", OWN))
    check(edge is not None and edge["value"] == EDGE_IP,
          f"edge glue: A {OWN} -> {EDGE_IP} (the fleet edge IPv4 — a CNAME "
          "into a zone we do not control is the drift the factory exists "
          "to prevent)", room, failures)
    check("mytlschallenge" in (edge or {}).get("purpose", ""),
          "the A row's purpose names certresolver mytlschallenge — the "
          "operator sheet shows WHY the certificate is automatic", room,
          failures)
    spf = (by.get(("TXT", OWN)) or {}).get("value", "")
    check(spf.startswith("v=spf1") and spf.endswith("~all"),
          f"SPF TXT row on the own domain ({OWN}) — fleet relay egress, "
          "soft-fail ~all", room, failures)
    dmarc = (by.get(("TXT", "_dmarc." + OWN)) or {}).get("value", "")
    check(dmarc.startswith("v=DMARC1"),
          "DMARC TXT row at _dmarc.<own-domain> (p=none ramp start)", room,
          failures)
    dkim = next((r for r in rows if "._domainkey." in r["name"]), None)
    check(dkim is not None and dkim["name"] == f"{SUB}._domainkey.{OWN}",
          "the DKIM row names the PER-ORG selector <sub>._domainkey."
          "<own-domain> — the sheet shows the concrete DNS row the "
          "operator must create in the customer's zone", room, failures)
    check(dkim is not None and dkim.get("pending") is True,
          "the DKIM row stays PENDING without MAIL_DKIM_TXT (a placeholder "
          "is never rendered — docs/mail-deliverability.md)", room, failures)

    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST, FLEET_EDGE_IP=EDGE_IP,
                       MAIL_DKIM_SELECTOR="sep2026", MAIL_DKIM_TXT="v=DKIM1; k=rsa; p=MIGf"):
        rows_sel = fd.plan(fd.load_manifest(str(_write_manifest(OWN_MANIFEST))))
    dkim_sel = next((r for r in rows_sel if "._domainkey." in r["name"]), None)
    check(dkim_sel is not None and dkim_sel["name"] ==
          f"sep2026._domainkey.{OWN}" and dkim_sel.get("pending") is False,
          "an explicit MAIL_DKIM_SELECTOR still wins over the per-org "
          "default (bootstrap semantics, one selector table)", room,
          failures)

    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST):
        try:
            fd.plan(fd.load_manifest(str(_write_manifest(OWN_MANIFEST))))
            check(False, "own-domain render without FLEET_EDGE_IP must die "
                  "loudly (an invented A record blackholes the tenant)",
                  room, failures)
        except SystemExit:
            room.ok("own-domain render without FLEET_EDGE_IP dies loudly — "
                    "the factory never invents an edge address")

    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST, FLEET_EDGE_IP=EDGE_IP):
        base_rows = fd.plan(fd.load_manifest(
            str(_write_manifest(FIXTURE_MANIFEST))))
    by_b = _rows_by(base_rows)
    cname = by_b.get(("CNAME", BASE))
    check(cname is not None and cname["value"] == EDGE_HOST,
          f"own_domain absent: the base shape keeps CNAME {BASE} -> "
          f"{EDGE_HOST} (P5-1 tenants unaffected by the P5-3 extension)",
          room, failures)
    check(not any(r["type"] == "A" for r in base_rows),
          "own_domain absent: no A record is rendered (no own-domain glue "
          "leaks into the base shape)", room, failures)
    dkim_b = next((r for r in base_rows if "._domainkey." in r["name"]), None)
    check(dkim_b is not None and
          dkim_b["name"] == f"<selector>._domainkey.{BASE}",
          "own_domain absent: the DKIM row keeps the literal <selector> "
          "name (the per-org rename is own-domain-only)", room, failures)


# ── 3. cert glue: the backtick-quoted own-domain Host rule ─────────────────

UNQUOTED_HOST = re.compile(r"Host\((?!`)")   # Host( not followed by a backtick


def _label_issues(labels, router, expect_hosts, absent_hosts):
    """Shared assertion core for the rendered router labels: backtick-quoted
    Host rules on every expected host, cert glue, no unquoted Host()."""
    issues = []
    joined = "\n".join(labels)
    for host in expect_hosts:
        if f"Host(`{host}`)" not in joined:
            issues.append(f"missing backtick-quoted Host(`{host}`)")
    for host in absent_hosts:
        if host in joined:
            issues.append(f"unexpected own host {host} in the rule")
    if f"traefik.http.routers.{router}.tls.certresolver={CERT_RESOLVER}" \
            not in labels:
        issues.append(f"no tls.certresolver={CERT_RESOLVER} on {router}")
    if "letsencrypt" in joined:
        issues.append("the in-repo letsencrypt resolver leaked into a "
                      "tenant router (does not exist on the fleet edge)")
    if UNQUOTED_HOST.search(joined):
        issues.append("an UNQUOTED Host(...) rule — traefik parses it as "
                      "'not defined' -> router permanently disabled -> 404")
    return issues


def check_cert_glue(room: Result, fd, ifx) -> None:
    room.header("Layer 0: P5-3 own domains — tenant router Host rule + "
                "certresolver glue")
    failures: list[str] = []
    router = "tenant-" + SUB

    with sanitized_env(FLEET_EDGE_HOST=EDGE_HOST, FLEET_EDGE_IP=EDGE_IP):
        labels = fd.compose_labels(
            fd.load_manifest(str(_write_manifest(OWN_MANIFEST))))
    issues = _label_issues(labels, router, [OWN], [])
    check(not issues,
          "factory-dns compose_labels: the own domain rides a "
          f"BACKTICK-QUOTED Host rule with tls.certresolver={CERT_RESOLVER}"
          + ("; " + "; ".join(issues) if issues else ""), room, failures)

    with sanitized_env():
        mo = ifx.effective_manifest(
            fd.load_manifest(str(_write_manifest(OWN_MANIFEST))), None)
        doc = ifx.render_compose(mo)
    portal = (doc.get("services") or {}).get("portal") or {}
    plabels = portal.get("labels") or []
    issues = _label_issues(plabels, f"{SUB}-portal", [OWN], [])
    check(not issues,
          "the RENDERED tenant compose serves the own domain on the portal "
          f"router (backtick-quoted, certresolver={CERT_RESOLVER})"
          + ("; " + "; ".join(issues) if issues else ""), room, failures)
    vhost = ifx.tenant_vhost(mo, "portal")
    check(f"Host(`{vhost}`) || Host(`{OWN}`)"
          in "\n".join(plabels),
          f"the own domain is APPENDED to the tenant-vhost rule (Host("
          f"`{vhost}`) || Host(`{OWN}`) — the per-service vhosts stay on "
          "the fleet-managed parent zone; one router fronts both names)",
          room, failures)

    # The tenant can also ride a subdomain OF the own domain (explicit
    # company_domain): the portal rule carries BOTH names — exactly the
    # branch the own-domain-host-rule-unquoted tooth flips red.
    with sanitized_env():
        ms = ifx.effective_manifest(
            fd.load_manifest(str(_write_manifest(OWN_AND_COMPANY_MANIFEST))),
            None)
        doc_s = ifx.render_compose(ms)
    plabels_s = ((doc_s.get("services") or {}).get("portal") or {}) \
        .get("labels") or []
    issues = _label_issues(plabels_s, f"{SUB}-portal",
                           ["cloud." + OWN, OWN], [])
    check(not issues,
          "an explicit company_domain under the own domain keeps BOTH "
          "hosts backtick-quoted on the portal rule (the appended own "
          "domain is a Host of its own, never folded away)"
          + ("; " + "; ".join(issues) if issues else ""), room, failures)

    with sanitized_env():
        mb = ifx.effective_manifest(
            fd.load_manifest(str(_write_manifest(FIXTURE_MANIFEST))), None)
        doc_b = ifx.render_compose(mb)
    plabels_b = ((doc_b.get("services") or {}).get("portal") or {}) \
        .get("labels") or []
    issues = _label_issues(plabels_b, f"{SUB}-portal", [BASE], [OWN])
    check(not issues,
          "own_domain absent: the portal rule serves <sub>.<tenant_parent> "
          "only — the P5-3 rule extension never leaks into the base shape"
          + ("; " + "; ".join(issues) if issues else ""), room, failures)

    with sanitized_env():
        plan_doc = ifx.dns_plan(mo)
    own_recs = [r for r in plan_doc.get("records", [])
                if r.get("name") == OWN]
    check(bool(own_recs) and
          all(r.get("tls", {}).get("certresolver") == CERT_RESOLVER
              for r in own_recs),
          "the --dns-dry-run plan records the own domain with the fleet "
          f"certresolver ({CERT_RESOLVER}) — the offline review shows the "
          "whole glue", room, failures)

    # The CLI journey (the operator command) must accept the own-domain
    # manifest through the SAME factory-dns loader — not the raw bootstrap
    # load, which would fail-fast on the unknown key.
    import json as _json
    e = dict(os.environ)
    for k in DNS_ENV_KNOBS:
        e.pop(k, None)
    proc = subprocess.run(
        [sys.executable, str(INSTANCE_FACTORY), "--dns-dry-run",
         str(_write_manifest(OWN_MANIFEST))],
        capture_output=True, text=True, timeout=120, env=e)
    try:
        doc = _json.loads(proc.stdout)
    except ValueError:
        doc = {}
    names = {r.get("name") for r in doc.get("records", [])}
    check(proc.returncode == 0 and OWN in names,
          "instance-factory --dns-dry-run accepts the own_domain manifest "
          "and records the own domain in the offline plan "
          f"(rc={proc.returncode})", room, failures)


# ── 4. render-always / publish-gated (the operator journeys) ────────────────

def check_gating(room: Result) -> None:
    room.header("Layer 0: P5-3 own domains — dry run publishes nothing, "
                "publish needs creds AND flag")
    failures: list[str] = []
    m_path = _write_manifest(OWN_MANIFEST)

    rc, out, err = _cli(m_path, env={"FLEET_EDGE_HOST": EDGE_HOST,
                                     "FLEET_EDGE_IP": EDGE_IP})
    check(rc == 0 and OWN in out and "A " in out,
          f"the default invocation renders the own-domain sheet (rc={rc}) "
          "— zero side effects", room, failures)
    check("nothing published" in err,
          "the dry run SAYS nothing was published (render-always, "
          "publish-gated)", room, failures)

    rc, out, err = _cli(m_path, "--json",
                        env={"FLEET_EDGE_HOST": EDGE_HOST,
                             "FLEET_EDGE_IP": EDGE_IP})
    check(rc == 0 and '"type": "A"' in out and OWN in out,
          "--json emits the own-domain record set machine-readable (the "
          "factory pipeline seam)", room, failures)

    rc, out, err = _cli(m_path, "--push-dns",
                        env={"FLEET_EDGE_HOST": EDGE_HOST,
                             "FLEET_EDGE_IP": EDGE_IP})
    check(rc != 0 and "IONOS_DNS_API_PREFIX" in err,
          "--push-dns without IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET "
          f"dies loudly naming the variables (rc={rc}) — a tenant is never "
          "published into the live zone without credentials", room,
          failures)


# ── 5. docs-as-contract + wiring + mutation tooth ───────────────────────────

def check_docs_and_wiring(room: Result) -> None:
    room.header("Layer 0: P5-3 own domains — docs-as-contract, runner, "
                "mutation tooth")
    failures: list[str] = []

    doc = DOC.read_text(encoding="utf-8") if DOC.is_file() else ""
    check(bool(doc) and "own_domain" in doc and "FLEET_EDGE_IP" in doc,
          "docs/instance-factory.md carries the P5-3 own-domain section "
          "(key, A-record glue, per-org DKIM selector)", room, failures)
    check("check_owndomains.py" in doc,
          "docs/instance-factory.md names the gate that enforces it "
          "(docs convention: executable counterpart)", room, failures)

    index = DOC_INDEX.read_text(encoding="utf-8")
    check("instance-factory.md" in index,
          "docs/README.md still indexes docs/instance-factory.md "
          "(check_docs_index contract)", room, failures)

    validation = VALIDATION.read_text(encoding="utf-8")
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_owndomains.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_owndomains.py", room, failures)
    table = validation.split(IV_START, 1)[0] if IV_START in validation \
        else validation
    check("check_owndomains.py" in table,
          "docs/VALIDATION.md test-layer table has a P5-3 own-domains row",
          room, failures)

    runner = RUNNER.read_text(encoding="utf-8")
    check("tests/00-static/check_owndomains.py" in runner,
          "check_owndomains.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing", room, failures)

    # Self tooth-assertion (sibling pattern: check_status_page.py) — a
    # check whose invariant no mutation flips red rots silently.
    mutations = MUTATIONS.read_text(encoding="utf-8")
    if "check_owndomains.py" in mutations:
        room.ok("a mutation tooth targets check_owndomains.py — the "
                "own-domain Host-quoting invariant cannot rot silently")
    else:
        room.fail("no mutation tooth targets check_owndomains.py — add a "
                  "MUTATIONS entry that flips the backtick-quoted "
                  "own-domain Host rule red")


def main() -> int:
    room = Result("factory-own-domains")
    room.header("Layer 0: P5-3 own domains — manifest own_domain -> "
                "per-record DNS instructions + certresolver automation")

    fd = _load_module(FD, "factory_dns_own_check")
    ifx = _load_module(INSTANCE_FACTORY, "instance_factory_own_check")

    check_schema(room, fd)
    check_record_set(room, fd)
    check_cert_glue(room, fd, ifx)
    check_gating(room)
    check_docs_and_wiring(room)

    room.summary()
    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
