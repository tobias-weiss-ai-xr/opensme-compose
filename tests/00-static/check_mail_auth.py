#!/usr/bin/env python3
"""
tests/00-static/check_mail_auth.py — Layer 0 gate for P3-1 mail
deliverability: DKIM keygen+publish, SPF and DMARC, wired into the company
bootstrap.

Why this exists (the live evidence): DMARC-less senders score as spam —
docs/af-int-T3-paperless.txt recorded Stalwart filing test invoices to
"Junk Mail" (DMARC none → spam score). A company mail domain therefore
needs ALL THREE of SPF, DKIM and DMARC published, or invoice mail keeps
landing in spam regardless of IP reputation.

Division of labour (P3-1):
  * DKIM KEYGEN — Stalwart's own: mail/stalwart/provision.sh provisions
    every hosted domain with `dkimManagement: Automatic`, so the server
    generates and rotates the signing key. mail/stalwart.yml pins
    v1.2.4 — the first image whose REST `api/dns/records` dump exposes the
    generated public key (the 1.2.1 pin could not serve it at all).
  * DNS PUBLISH — scripts/bootstrap-company.py renders the record set for
    the new mail domain (SPF authorizing the fleet relay egress, DMARC
    starting at p=none, the DKIM TXT once its value is handed over) and
    publishes it through _dns_http() (IONOS hosting DNS, X-API-Key), always
    idempotently: zone records are read first, equal records are skipped,
    drifted ones are converged, missing ones are created — the same
    query-then-create discipline check_bootstrap.py pins for the org.
    The publish into the LIVE shared zone is gated (`publish_dns: true` in
    the manifest or --push-dns): rendering always happens, writing never
    happens by accident. A pending DKIM row is NEVER published.

This check pins that contract OFFLINE (no stack, no DNS API): both module
transport seams are monkeypatched with recording stubs, exactly like
check_bootstrap.py stubs _http — no real network is ever touched.

Usage:  python3 tests/00-static/check_mail_auth.py
Exit:   0 pass, 1 fail.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

COMPANY_SCRIPT = ROOT / "scripts" / "bootstrap-company.py"
STALWART_YML = ROOT / "mail" / "stalwart.yml"
PROVISION_SH = ROOT / "mail" / "stalwart" / "provision.sh"
DELIVERABILITY = ROOT / "docs" / "mail-deliverability.md"

MANIFEST_DOMAIN = "testwerk.opensme.graphwiz.ai"
FLEET_RELAY_IP = "195.90.216.140"

# A valid company manifest (schema: scripts/company.example.yml) with the
# P3-1 publish gate OPEN — the offline journeys publish through the stub.
MANIFEST_PUBLISH = f"""\
company: Testwerk GmbH
subdomain: testwerk
tenant_parent: opensme.graphwiz.ai
admins:
  - email: admin@{MANIFEST_DOMAIN}
publish_dns: true
"""

# Same manifest with the gate CLOSED (the default): render, never publish.
MANIFEST_INERT = MANIFEST_PUBLISH.replace("publish_dns: true\n", "")

# Every env knob the DNS render/publish reads — sanitized around each
# journey so an operator shell (MAIL_DOMAIN, IONOS_* exports) cannot flip
# an assertion. Restored afterwards.
DNS_ENV_KNOBS = (
    "MAIL_DKIM_SELECTOR", "MAIL_DKIM_TXT", "MAIL_SPF_IP4", "MAIL_SPF_INCLUDE",
    "MAIL_DMARC_RUA", "MAIL_DMARC_POLICY", "MAIL_DMARC_PCT", "MAIL_DNS_ZONE",
    "MAIL_DOMAIN", "MAIL_EXTRA_DOMAINS",
    "IONOS_DNS_API_PREFIX", "IONOS_DNS_API_SECRET",
    "ZITADEL_PAT", "E2E_ZITADEL_PAT", "ZITADEL_DOMAIN", "IDP_URL", "ZITADEL_API",
)


# ── module loading / env hygiene ────────────────────────────────────────────

def _load_module():
    """Import scripts/bootstrap-company.py (dash-named, ergo importlib)."""
    spec = importlib.util.spec_from_file_location(
        "bootstrap_company_mail_auth", str(COMPANY_SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def sanitized_env(**overrides):
    """Run the block with a deterministic DNS/Zitadel environment: the
    deliverability knobs are REMOVED (no ambient operator shell), then the
    given overrides applied. Everything is restored on exit."""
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
    td = tempfile.mkdtemp(prefix="opensme-mail-auth-")
    p = Path(td) / "company.yml"
    p.write_text(text, encoding="utf-8")
    return p


# ── the DNS-provider stub ───────────────────────────────────────────────────

class FakeDnsApi:
    """Recording stub for the module's _dns_http() seam: an in-memory IONOS
    hosting-DNS zone. Answers the four endpoints the bootstrap uses and
    records every call so the journeys can pin the exact write sequence."""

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


class FakeZitadelApi:
    """Recording stub for the module's _http() seam (the Zitadel org step
    must still complete for --online to reach the DNS step)."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, url, body=None, token=None, org=None, timeout=30):
        self.calls.append((method, url))
        if url.endswith("/v2/organizations/_search"):
            return 200, {"result": []}
        if url.endswith("/v2/organizations"):
            return 201, {"id": "org-1"}
        if url.endswith("/v2/users/human"):
            return 201, {"userId": "u1"}
        raise AssertionError(f"unexpected Zitadel transport call: {method} {url}")


def _run_online(mod, manifest_text, zitadel, dns, extra_args=(), env=None):
    """Run --online in-process with both transport seams stubbed.
    Returns (rc, stderr). SystemExit (die) is caught and reported as rc.
    `env` adds journey-specific DNS knobs on top of the sanitized base."""
    manifest = _write_manifest(manifest_text)
    mod._http = zitadel
    mod._dns_http = dns
    err = io.StringIO()
    sink = io.StringIO()
    with sanitized_env(ZITADEL_PAT="test-pat",
                       ZITADEL_DOMAIN="auth.testwerk.example",
                       IONOS_DNS_API_PREFIX="test-prefix",
                       IONOS_DNS_API_SECRET="test-secret",
                       **(env or {})):
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(sink):
                rc = mod.main([str(manifest), "--online",
                               "--skip", "sogo", "--skip", "element",
                               *extra_args])
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
    return rc, err.getvalue()


# ── 1. DKIM keygen wiring (static) ──────────────────────────────────────────

def check_keygen_wiring(result: Result) -> None:
    result.header("Layer 0: DKIM keygen wiring (stalwart.yml / provision.sh)")
    if not STALWART_YML.is_file() or not PROVISION_SH.is_file():
        result.fail("mail/stalwart.yml or mail/stalwart/provision.sh missing")
        return

    prov = PROVISION_SH.read_text()
    domains = len(re.findall(r"dkimManagement.{0,40}Automatic", prov))
    if domains >= 1 and "x:Domain/set" in prov:
        result.ok(f"provision.sh provisions {domains} domain path(s) with "
                  "dkimManagement: Automatic — Stalwart generates the DKIM "
                  "signing key itself (keygen wired)")
    else:
        result.fail("provision.sh must provision domains with "
                    "dkimManagement: Automatic — without it no DKIM key is "
                    "generated and nothing can be signed or published")

    yml = STALWART_YML.read_text()
    if re.search(r"stalwartlabs/stalwart:v1\.2\.4", yml):
        result.ok("stalwart.yml pins v1.2.4 — the REST api/dns/records dump "
                  "exists, so the generated public key is retrievable for "
                  "publishing (1.2.1 could not serve it)")
    else:
        result.fail("stalwart.yml must pin stalwartlabs/stalwart:v1.2.4+ — "
                    "older images expose no DNS-records dump, so the DKIM "
                    "public half can never be published")

    if "MAIL_EXTRA_DOMAINS" in yml and "api/dns/records" in yml and \
            "dkimManagement" in yml:
        result.ok("stalwart.yml documents the P3-1 contract: a company mail "
                  "domain is provisioned via MAIL_EXTRA_DOMAINS (keygen) and "
                  "its public key is dumped from api/dns/records (publish)")
    else:
        result.fail("stalwart.yml must document the MAIL_EXTRA_DOMAINS → "
                    "dkimManagement keygen → api/dns/records publish "
                    "contract for company mail domains")


# ── 2. the rendered record set (offline behaviour) ──────────────────────────

def check_record_set(result: Result, mod) -> None:
    result.header("Layer 0: P3-1 record set rendered by bootstrap-company.py")
    rows = None
    with sanitized_env():
        try:
            rows = mod.dns_records({"mail_domain": MANIFEST_DOMAIN})
        except Exception as e:  # noqa: BLE001 — any failure is a red test
            result.fail(f"dns_records() raised: {e}")
            return
    if not rows or len(rows) != 3:
        result.fail(f"dns_records() must render exactly 3 rows "
                    f"(SPF, DMARC, DKIM) — got {rows!r}")
        return
    by_name = {r["name"]: r for r in rows}

    # SPF — authorizes the fleet relay, soft-fails the world.
    spf = by_name.get(MANIFEST_DOMAIN, {}).get("value", "")
    if spf.startswith("v=spf1") and f"ip4:{FLEET_RELAY_IP}" in spf:
        result.ok(f"SPF authorizes the fleet relay egress "
                  f"(ip4:{FLEET_RELAY_IP}): {spf}")
    else:
        result.fail(f"SPF must start with v=spf1 and include the fleet relay "
                    f"ip4:{FLEET_RELAY_IP} — got {spf!r}")
    if spf.endswith("~all"):
        result.ok("SPF soft-fails the rest (~all) — forwarders survive, "
                  "the world does not pass")
    else:
        result.fail(f"SPF must end in ~all (softfail), never +all — got {spf!r}")

    # DMARC — starts at p=none (the documented ramp), reports to the domain.
    dmarc = by_name.get(f"_dmarc.{MANIFEST_DOMAIN}", {}).get("value", "")
    if dmarc.startswith("v=DMARC1; p=none;") and \
            f"rua=mailto:dmarc-report@{MANIFEST_DOMAIN}" in dmarc and \
            "adkim=s; aspf=s" in dmarc:
        result.ok(f"DMARC starts at p=none with rua + strict alignment: {dmarc}")
    else:
        result.fail(f"DMARC must be 'v=DMARC1; p=none; rua=mailto:dmarc-"
                    f"report@<domain>; adkim=s; aspf=s' — got {dmarc!r}")

    # the ramp is executable: MAIL_DMARC_POLICY moves the published record,
    # an invalid policy dies instead of rendering garbage.
    with sanitized_env(MAIL_DMARC_POLICY="quarantine", MAIL_DMARC_PCT="20"):
        ramped = mod.dmarc_value(MANIFEST_DOMAIN)
    if "p=quarantine" in ramped and "pct=20" in ramped:
        result.ok("MAIL_DMARC_POLICY/PCT render the next ramp step — the "
                  "documented none→quarantine→reject ramp is a bootstrap "
                  "rerun that converges the record in place")
    else:
        result.fail(f"MAIL_DMARC_POLICY=quarantine must render the ramp step "
                    f"(p=quarantine, pct) — got {ramped!r}")
    with sanitized_env(MAIL_DMARC_POLICY="p=whatever"):
        try:
            mod.dmarc_value(MANIFEST_DOMAIN)
            result.fail("an invalid MAIL_DMARC_POLICY must fail fast, not "
                        "render an unparsable DMARC record")
        except SystemExit:
            result.ok("an invalid MAIL_DMARC_POLICY fails fast (die), never "
                      "renders garbage into the zone")

    # DKIM — pending without the public half, concrete once handed over.
    dkim = by_name.get(f"<selector>._domainkey.{MANIFEST_DOMAIN}")
    if dkim and dkim.get("pending") and "api/dns/records" in dkim.get("retrieval", ""):
        result.ok("DKIM row is PENDING when the public key was not handed "
                  "over, and carries the v1.2.4 api/dns/records retrieval "
                  "command (keygen happens inside Stalwart)")
    else:
        result.fail("without MAIL_DKIM_TXT the DKIM row must stay pending "
                    "and document the api/dns/records retrieval — a guessed "
                    "TXT would hard-fail at every receiver")

    with sanitized_env(MAIL_DKIM_SELECTOR="v1-rsa-20261201",
                       MAIL_DKIM_TXT="v=DKIM1; k=rsa; p=TESTPUBLICKEY"):
        concrete = mod.dkim_record(MANIFEST_DOMAIN)
    if concrete["name"] == f"v1-rsa-20261201._domainkey.{MANIFEST_DOMAIN}" and \
            concrete["value"] == "v=DKIM1; k=rsa; p=TESTPUBLICKEY" and \
            not concrete.get("pending"):
        result.ok("with MAIL_DKIM_SELECTOR/MAIL_DKIM_TXT the DKIM row is "
                  "concrete (selector._domainkey + the public half)")
    else:
        result.fail(f"MAIL_DKIM_SELECTOR/TXT must produce a concrete DKIM "
                    f"row — got {concrete!r}")


# ── 3. the idempotent publish journey (both transport seams stubbed) ────────

def check_publish_journeys(result: Result, mod) -> None:
    result.header("Layer 0: P3-1 publish journey (stubbed DNS transport)")

    # 3a. gate OPEN (manifest publish_dns: true) + concrete DKIM → creates.
    zit, dns = FakeZitadelApi(), FakeDnsApi()
    rc, err = _run_online(
        mod, MANIFEST_PUBLISH, zit, dns,
        env={"MAIL_DKIM_SELECTOR": "v1-rsa-20261201",
             "MAIL_DKIM_TXT": "v=DKIM1; k=rsa; p=TESTPUBLICKEY"})
    creates = {(c[2].get("type"), c[2].get("name"), c[2].get("content"))
               for c in dns.writes() if c[0] == "POST"}
    expected = {
        ("TXT", MANIFEST_DOMAIN, mod.spf_value()),
        ("TXT", f"_dmarc.{MANIFEST_DOMAIN}", mod.dmarc_value(MANIFEST_DOMAIN)),
        ("TXT", f"v1-rsa-20261201._domainkey.{MANIFEST_DOMAIN}",
         "v=DKIM1; k=rsa; p=TESTPUBLICKEY"),
    }
    if rc == 0 and not any(c[0] == "PUT" for c in dns.writes()) and \
            creates == expected and \
            all("api.hosting.ionos.com" in c[1] for c in dns.writes()):
        result.ok("gate-open --online publishes SPF + DMARC + DKIM via "
                  "query-then-create (zone read first, 3 creates, 0 updates)")
    else:
        result.fail(f"gate-open publish mismatch (rc={rc}): "
                    f"writes={dns.writes()!r} expected={expected!r} "
                    f"stderr={err!r}")

    # 3b. idempotent rerun — everything already correct → ZERO writes.
    published = [dict(id=f"r{i}", name=n, type="TXT", content=v)
                 for i, (t, n, v) in enumerate(sorted(expected), 1)]
    zit, dns = FakeZitadelApi(), FakeDnsApi(records=published)
    rc, err = _run_online(
        mod, MANIFEST_PUBLISH, zit, dns,
        env={"MAIL_DKIM_SELECTOR": "v1-rsa-20261201",
             "MAIL_DKIM_TXT": "v=DKIM1; k=rsa; p=TESTPUBLICKEY"})
    if rc == 0 and dns.writes() == [] and len(zit.calls) >= 2:
        result.ok("idempotent rerun reads the zone first and skips every "
                  "already-correct record (query-then-create, 0 writes)")
    else:
        result.fail(f"idempotent rerun must not write (rc={rc}, "
                    f"writes={dns.writes()!r}) — the publish would thrash "
                    "the zone on every company bootstrap")

    # 3c. drift convergence — an outdated record is updated in place.
    drifted = [dict(id="r1", name=MANIFEST_DOMAIN, type="TXT",
                    content="v=spf1 -all"),
               dict(id="r2", name=f"_dmarc.{MANIFEST_DOMAIN}", type="TXT",
                    content=mod.dmarc_value(MANIFEST_DOMAIN)),
               dict(id="r3", name="v1-rsa-20261201._domainkey." + MANIFEST_DOMAIN,
                    type="TXT", content="v=DKIM1; k=rsa; p=TESTPUBLICKEY")]
    zit, dns = FakeZitadelApi(), FakeDnsApi(records=drifted)
    rc, err = _run_online(
        mod, MANIFEST_PUBLISH, zit, dns,
        env={"MAIL_DKIM_SELECTOR": "v1-rsa-20261201",
             "MAIL_DKIM_TXT": "v=DKIM1; k=rsa; p=TESTPUBLICKEY"})
    puts = [c for c in dns.writes() if c[0] == "PUT"]
    if rc == 0 and len(puts) == 1 and puts[0][2].get("content") == mod.spf_value():
        result.ok("drifted record is converged in place (PUT) while correct "
                  "records stay untouched")
    else:
        result.fail(f"drift must converge via PUT of the rendered value "
                    f"(rc={rc}, writes={dns.writes()!r})")

    # 3d. pending DKIM is NEVER published — no placeholder TXT, ever.
    zit, dns = FakeZitadelApi(), FakeDnsApi()
    rc, err = _run_online(mod, MANIFEST_PUBLISH, zit, dns)  # no MAIL_DKIM_* env
    dkim_writes = [c for c in dns.writes() if "_domainkey" in c[2].get("name", "")]
    if rc == 0 and not dkim_writes and "NOT published" in err and \
            "api/dns/records" in err:
        result.ok("pending DKIM row is skipped with the retrieval command — "
                  "no placeholder TXT ever reaches the zone")
    else:
        result.fail(f"a pending DKIM row must not be published "
                    f"(rc={rc}, dkim_writes={dkim_writes!r}, stderr={err!r})")

    # 3e. gate CLOSED (the default) — rendering only, zero DNS writes.
    zit, dns = FakeZitadelApi(), FakeDnsApi()
    rc, err = _run_online(mod, MANIFEST_INERT, zit, dns)
    if rc == 0 and dns.calls == []:
        result.ok("default --online (no publish_dns, no --push-dns) renders "
                  "the record set but performs ZERO DNS calls — the live "
                  "shared zone is never written by accident")
    else:
        result.fail(f"gate-closed --online must not touch the DNS API "
                    f"(rc={rc}, calls={dns.calls!r}) — publishing is an "
                    "external control-plane write and stays opt-in")

    # 3f. --push-dns is the CLI equivalent of the manifest gate.
    zit, dns = FakeZitadelApi(), FakeDnsApi()
    rc, _ = _run_online(
        mod, MANIFEST_INERT, zit, dns, extra_args=("--push-dns",),
        env={"MAIL_DKIM_SELECTOR": "v1-rsa-20261201",
             "MAIL_DKIM_TXT": "v=DKIM1; k=rsa; p=TESTPUBLICKEY"})
    if rc == 0 and len([c for c in dns.writes() if c[0] == "POST"]) == 3:
        result.ok("--push-dns opens the gate from the CLI (manifest stays "
                  "gate-free)")
    else:
        result.fail(f"--push-dns must publish like publish_dns: true "
                    f"(rc={rc}, writes={dns.writes()!r})")

    # 3g. gate open WITHOUT credentials → fail fast, before any DNS call.
    zit, dns = FakeZitadelApi(), FakeDnsApi()
    manifest = _write_manifest(MANIFEST_PUBLISH)
    err = io.StringIO()
    sink = io.StringIO()
    with sanitized_env(ZITADEL_PAT="test-pat",
                       ZITADEL_DOMAIN="auth.testwerk.example"):
        mod._http, mod._dns_http = zit, dns
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(sink):
                rc = mod.main([str(manifest), "--online", "--skip", "sogo",
                               "--skip", "element"])
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
    out = err.getvalue()
    if rc != 0 and "IONOS_DNS_API_PREFIX" in out and dns.calls == []:
        result.ok("publish without DNS credentials fails fast (no silent "
                  "skip that leaves the domain believing it is protected)")
    else:
        result.fail(f"missing DNS credentials must fail fast before any DNS "
                    f"call (rc={rc}, stderr={out!r})")


# ── 4. docs ─────────────────────────────────────────────────────────────────

def check_docs(result: Result) -> None:
    result.header("Layer 0: docs/mail-deliverability.md P3-1 section")
    if not DELIVERABILITY.is_file():
        result.fail("docs/mail-deliverability.md missing")
        return
    doc = DELIVERABILITY.read_text()
    # phrase checks are wrap-tolerant: markdown reflows, the contract must not
    flat = re.sub(r"\s+", " ", doc)
    if "bootstrap-company.py" in flat and "--push-dns" in flat:
        result.ok("doc wires the company bootstrap publish step "
                  "(bootstrap-company.py --push-dns / publish_dns)")
    else:
        result.fail("docs/mail-deliverability.md must document the automatic "
                    "publish via scripts/bootstrap-company.py "
                    "(--push-dns / manifest publish_dns)")
    if all(p in flat for p in ("p=none", "p=quarantine", "p=reject")):
        result.ok("DMARC ramp documented: start p=none → quarantine → reject")
    else:
        result.fail("docs must document the DMARC ramp (p=none → "
                    "p=quarantine → p=reject) — a domain parked at p=none "
                    "forever gets no protection, one flipped straight to "
                    "reject eats legitimate mail")
    if "score as spam" in flat and "af-int-T3-paperless" in flat:
        result.ok("spam-score rationale documented with the live evidence "
                  "(DMARC-less senders score as spam — invoices filed to Junk)")
    else:
        result.fail("docs must carry the spam-score rationale and cite the "
                    "live evidence (docs/af-int-T3-paperless.txt: DMARC-less "
                    "senders score as spam, test invoices filed to Junk)")


def main() -> int:
    result = Result("mail-auth-deliverability")
    check_keygen_wiring(result)

    if not COMPANY_SCRIPT.is_file():
        result.fail("scripts/bootstrap-company.py missing")
        return 1 if result.summary() else 1
    try:
        mod = _load_module()
    except Exception as e:  # noqa: BLE001
        result.fail(f"bootstrap-company.py does not import: {e}")
        return 1 if result.summary() else 1

    check_record_set(result, mod)
    check_publish_journeys(result, mod)
    check_docs(result)
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
