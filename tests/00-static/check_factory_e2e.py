#!/usr/bin/env python3
"""
tests/00-static/check_factory_e2e.py — P5-1 e2e acceptance:
"second company in <1 day".

The P5-1 product claim: standing up the NEXT company is a FACTORY job, not a
project — ONE manifest in, a complete hand-edit-free tenant bundle plus the
review-ready plan/record set out, entirely OFFLINE (dry-run, no `--online`,
no credentials). This gate runs that exact pipeline END-TO-END for a fixture
manifest (subdomain `zweitfirma`) and asserts no step outside the factory is
needed:

  1. render   — scripts/instance-factory.py --render <fixture> --out tenants/
                → docker-compose.tenant.yml + .env.<sub> + host_vars/<sub>.yaml
                (+ postgres-init/), zero `@@` template leftovers (nothing to
                fill in by hand), secrets kept names-only.
  2. plan     — scripts/bootstrap-company.py <fixture> --dry-run (NO
                `--online`) → Zitadel org + admin invite + tile overlay +
                mail TXT record set — green with an EMPTY credential
                environment (nothing but the manifest and env, no network).
  3. DNS set  — scripts/instance-factory.py --dns-dry-run <fixture> → the
                tenant record set: every vhost an explicit A record on the
                shared fleet edge, plus the `*.<base>` catch-all.
  4. cert glue— the bundle joins the fleet edge network (`traefik-web`,
                external) and every DNS row terminates TLS on the fleet edge
                via certresolver `mytlschallenge` (ACME HTTP-01) — DNS name,
                edge network and challenge close into one working vhost per
                tile, with no manual certificate step.
  5. no manual steps — the pipeline consumes ONLY the fixture manifest: a
                full second run into a fresh directory is byte-identical and
                the bundle file set is exactly what the pipeline emits.

It keeps the sibling gate contract (check_factory_core.py /
check_factory_isolation.py): docs/instance-factory.md documents the e2e and
stays indexed in docs/README.md, docs/VALIDATION.md inventories the gate
(CHECK-INVENTORY fence + table row), tests/run.py wires it, and a mutation
tooth targets it — a gate nobody runs, documents or can break is decorative,
not protective.

Usage:  python3 tests/00-static/check_factory_e2e.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

FACTORY = ROOT / "scripts" / "instance-factory.py"
BOOTSTRAP = ROOT / "scripts" / "bootstrap-company.py"
DOC = ROOT / "docs" / "instance-factory.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

# The fixture "second company" — a manifest, nothing else (no repo state,
# no fleet zone assumptions beyond tenant_parent).
SUB = "zweitfirma"
PARENT = "fleet.example.org"
COMPANY = "Zweitfirma Demo GmbH"
BASE = f"{SUB}.{PARENT}"
EDGE_NETWORK = "traefik-web"
CERT_RESOLVER = "mytlschallenge"
REQUIRED_SECRET_RE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*):\?")
BUNDLE_FILES = ("docker-compose.tenant.yml", f".env.{SUB}",
                f"host_vars/{SUB}.yaml", "postgres-init/00-create-databases.sql")


def read_text(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def bare_env() -> dict:
    """Minimal environment: NO credentials of any provider. The dry-run
    pipeline must be green on the manifest alone."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", str(ROOT))}


def _run(room: Result, label: str, argv: list[str], cwd: Path):
    """Run one pipeline stage offline (no provider credentials in env)."""
    proc = subprocess.run([sys.executable, *argv], capture_output=True,
                          text=True, timeout=120, cwd=str(cwd),
                          env=bare_env())
    if proc.returncode != 0:
        room.fail(f"{label} failed (rc={proc.returncode}): "
                  f"{' '.join(argv)}")
        for ln in (proc.stdout + proc.stderr).strip().splitlines()[-6:]:
            room.info(f"    {ln}")
    return proc


def _manifest() -> dict:
    """The fixture company — schema: scripts/company.example.yml."""
    return {
        "company": COMPANY,
        "subdomain": SUB,
        "tenant_parent": PARENT,
        "seats": 3,
        "admins": [{"email": f"admin@{SUB}.example"}],
        "users": [{"email": "max@example.org", "cn": "Max Beispiel"}],
    }


def _write_manifest(dir_: Path) -> Path:
    dir_.mkdir(parents=True, exist_ok=True)
    path = dir_ / f"{SUB}.yml"
    path.write_text(yaml.safe_dump(_manifest(), sort_keys=False))
    return path


def _env_domains(env_text: str) -> dict:
    """{VAR: host} — the rendered per-service domain lines."""
    doms = {}
    for var in ("OPENSME_DOMAIN", "PORTAL_DOMAIN", "OPENCLOUD_DOMAIN",
                "MAIL_DOMAIN", "SOGO_DOMAIN", "COLLABORA_DOMAIN",
                "ZITADEL_DOMAIN", "CALENDAR_DOMAIN", "VC_DOMAIN"):
        for line in env_text.splitlines():
            if line.startswith(f"{var}="):
                doms[var] = line.split("=", 1)[1].strip()
    return doms


def _tile_hosts(overlay: list[str]) -> set:
    hosts = set()
    for kv in overlay or []:
        url = kv.split("=", 1)[1]
        hosts.add(url.split("://", 1)[1].split("/", 1)[0])
    return hosts


def _host_in_zone(host: str, base: str) -> bool:
    return host.endswith("." + base)


def main() -> int:
    room = Result("factory-e2e")
    room.header("Layer 0: P5-1 e2e acceptance — the 'second company in "
                "<1 day' dry-run: one manifest in, tenant + plan + DNS + "
                "cert glue out, NO step outside the factory")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    for script in (FACTORY, BOOTSTRAP):
        if not script.exists():
            room.fail(f"{script.relative_to(ROOT)} missing (P5-1 pipeline)")
            return 0 if room.summary() else 1

    with tempfile.TemporaryDirectory(prefix="factory-e2e-") as td:
        root = Path(td)
        mpath = _write_manifest(root / "manifests")

        # ── stage 1: factory render ─────────────────────────────────
        room.info("Stage 1: instance-factory.py --render (offline)")
        p = _run(room, "--render", [str(FACTORY), "--render", str(mpath),
                                    "--out", str(root / "tenants")], root)
        tdir = root / "tenants" / SUB
        compose_p = tdir / "docker-compose.tenant.yml"
        env_p = tdir / f".env.{SUB}"
        hv_p = tdir / "host_vars" / f"{SUB}.yaml"
        if p.returncode != 0 or not compose_p.is_file():
            return 0 if room.summary() else 1
        check(all((tdir / f).is_file() for f in BUNDLE_FILES),
              "the render produced the complete bundle in one command "
              "(compose + .env.<sub> + host_vars/<sub>.yaml + postgres-init/)")
        try:
            compose = yaml.safe_load(compose_p.read_text())
        except yaml.YAMLError as exc:
            room.fail(f"docker-compose.tenant.yml does not parse: {exc}")
            return 0 if room.summary() else 1
        env_text = read_text(env_p)
        hv = yaml.safe_load(read_text(hv_p)) if read_text(hv_p) else None
        check(isinstance(compose, dict) and compose.get("name") == SUB
              and f"COMPOSE_PROJECT_NAME={SUB}\n" in env_text,
              f"the bundle is project-complete: compose `name:` + "
              f"COMPOSE_PROJECT_NAME = {SUB} (no operator naming step)")

        # ── stage 2: bootstrap plan (offline, NO --online) ──────────
        room.info("Stage 2: bootstrap-company.py --dry-run (no --online, "
                  "empty credential env)")
        bp = _run(room, "bootstrap plan",
                  [str(BOOTSTRAP), str(mpath), "--dry-run"], root)
        plan = {}
        if bp.returncode == 0:
            try:
                plan = json.loads(bp.stdout)
            except json.JSONDecodeError as exc:
                room.fail(f"bootstrap --dry-run did not print a JSON plan: "
                          f"{exc}")
        check(bool(plan),
              "the plan-only bootstrap renders org/invite/tile/DNS without "
              "--online and without any provider credential")
        org = (plan.get("zitadel") or {}).get("org") or {}
        users = (plan.get("zitadel") or {}).get("users") or []
        check(org.get("orgName") == COMPANY
              and org.get("domainQuery", {}).get("text") == BASE,
              "plan names the Zitadel org for the new company "
              f"(orgName={org.get('orgName')!r}, domainQuery={BASE})")
        users = [u for u in users
                 if u.get("profile", {}).get("email") == "max@example.org"]
        check(bool(users) and users[0].get("userName") == "max",
              "plan carries the human-user invite payload(s) the --online "
              "flow posts (admins are invited there from the same manifest)")
        overlay = plan.get("env_overlay") or []
        check(bool(overlay) and all(
            _host_in_zone(h, BASE) for h in _tile_hosts(overlay)),
            f"tile overlay points every tile into the tenant zone "
            f"*.{BASE} (single source bootstrap-company.tile_overlay)")
        check(bool(plan.get("dns")) and
              all(r.get("name", "").endswith("." + PARENT)
                  for r in plan["dns"]),
              "plan renders the mail TXT record set (SPF/DMARC/DKIM) into "
              "the tenant zone — auditable, zero side effects")

        # ── stage 3: tenant DNS record set (offline dry-run) ────────
        room.info("Stage 3: instance-factory.py --dns-dry-run (offline "
                  "record set)")
        dp = _run(room, "--dns-dry-run",
                  [str(FACTORY), "--dns-dry-run", str(mpath)], root)
        dns = {}
        if dp.returncode == 0:
            try:
                dns = json.loads(dp.stdout)
            except json.JSONDecodeError as exc:
                room.fail(f"--dns-dry-run did not print a JSON record set: "
                          f"{exc}")
        records = {r.get("name"): r for r in (dns.get("records") or [])}
        check(dns.get("tenant_base") == BASE and bool(records),
              f"DNS dry-run renders the record set for {BASE} offline "
              f"({len(records)} rows)")
        vhosts = set(_env_domains(env_text).values()) | _tile_hosts(overlay)
        vhosts = {h for h in vhosts if h}
        missing = sorted(h for h in vhosts if h not in records)
        check(not missing,
              "EVERY tenant vhost has an explicit A record (all "
              f"{len(vhosts)} hosts from .env domains + tile overlay)"
              + (f" — missing: {missing}" if missing else ""))
        check(f"*.{BASE}" in records,
              "the *.<base> catch-all covers overlays added later")
        check(dns.get("publish", "").startswith("review-only"),
              "the DNS step stays a dry-run: the live zone is never written "
              "by the factory (publish stays an operator action)")

        # ── stage 4: cert glue ──────────────────────────────────────
        room.info("Stage 4: cert glue — fleet edge terminates TLS "
                  f"(certresolver {CERT_RESOLVER})")
        rows_missing_resolver = sorted(
            name for name, r in records.items()
            if (r.get("tls") or {}).get("certresolver") != CERT_RESOLVER)
        check(bool(records) and not rows_missing_resolver,
              f"every DNS row terminates TLS on the fleet edge via "
              f"certresolver {CERT_RESOLVER} (ACME HTTP-01 answers on the "
              "recorded name)"
              + (f" — rows without it: {rows_missing_resolver}"
                 if rows_missing_resolver else ""))
        check(all((r.get("tls") or {}).get("entrypoint") == "websecure"
                  for r in records.values()),
              "the fleet edge websecure entrypoint serves every tenant "
              "vhost")
        check(f"OPENSME_EDGE_NETWORK={EDGE_NETWORK}\n" in env_text,
              f".env.{SUB} glues the tenant project to the fleet edge "
              f"network ({EDGE_NETWORK})")
        nets = compose.get("networks") or {}
        edge = nets.get(EDGE_NETWORK) or {}
        check(bool(edge.get("external")),
              f"the tenant compose joins '{EDGE_NETWORK}' external (fleet-"
              "owned edge — the tenant runs no edge of its own)")
        glue_text = dp.stdout + dp.stderr
        check(CERT_RESOLVER in glue_text and
              CERT_RESOLVER in read_text(DOC),
              f"cert glue is explicit end-to-end: {CERT_RESOLVER} appears "
              "in the DNS dry-run output AND in docs/instance-factory.md")

        # ── stage 5: no manual steps ────────────────────────────────
        room.info("Stage 5: no manual steps — the pipeline consumes ONLY "
                  "the manifest")
        leftovers = sorted(f.relative_to(tdir).as_posix() for f in
                           tdir.rglob("*") if f.is_file()
                           and "@@" in f.read_text(errors="replace"))
        check(not leftovers,
              "no template placeholder survives anywhere in the bundle — "
              "nothing is left to fill in by hand"
              + (f" — leftovers: {leftovers}" if leftovers else ""))
        secrets = sorted(set(REQUIRED_SECRET_RE.findall(
            compose_p.read_text())))
        unassigned = [s for s in secrets
                      if re.search(rf"^{s}=.*\S", env_text, re.M)]
        check(bool(secrets) and not unassigned and
              all(f"#   {s}" in env_text for s in secrets),
              "the only operator inputs are env-provided secrets: every "
              f"${{VAR:?}} stays an unassigned hint ({len(secrets)} names), "
              "never a value in the bundle")
        check(isinstance(hv, dict) and hv.get("opensme_secrets_required"),
              "host_vars/<sub>.yaml carries the names-only secrets list "
              "for the opensme_suite role (ansible consumes it — no extra "
              "hand-off file)")
        # full second run into a fresh directory: byte-identical everywhere
        root2 = root / "rerun"
        m2 = _write_manifest(root2 / "manifests")
        p2 = _run(room, "--render rerun",
                  [str(FACTORY), "--render", str(m2),
                   "--out", str(root2 / "tenants")], root2)
        b2 = root2 / "tenants" / SUB
        bp2 = _run(room, "bootstrap plan rerun",
                   [str(BOOTSTRAP), str(m2), "--dry-run"], root2)
        dp2 = _run(room, "--dns-dry-run rerun",
                   [str(FACTORY), "--dns-dry-run", str(m2)], root2)
        same_files = p2.returncode == 0 and all(
            (tdir / f).read_bytes() == (b2 / f).read_bytes()
            for f in BUNDLE_FILES)
        check(same_files,
              "a second full run in a fresh directory is byte-identical "
              "(deterministic — no hand-edited file can hide in the flow)")
        check(bp2.stdout == bp.stdout and dp2.stdout == dp.stdout,
              "plan + DNS record set re-render byte-identical (review "
              "artifacts are diffable, no operator touch)")

    # ── sibling gate contract: docs + wiring + teeth ─────────────────
    room.info("Check 6: docs/instance-factory.md e2e documented + indexed + "
              "gate wired + mutation teeth")
    doc = read_text(DOC)
    check(bool(doc), "docs/instance-factory.md exists")
    for token, why in (
        ("check_factory_e2e.py", "the doc names the e2e acceptance gate"),
        ("--dns-dry-run", "the doc documents the DNS/cert-glue dry-run"),
        ("second company", "the doc states the 'second company' acceptance"),
        ("factory-env-file-dropped", "the doc names the no-manual-file tooth"),
        ("factory-dns-cert-glue-dropped",
         "the doc names the cert-glue tooth"),
    ):
        check(token in doc, f"docs/instance-factory.md: {why}")
    index = read_text(DOC_INDEX)
    check("instance-factory.md" in index,
          "docs/README.md keeps indexing docs/instance-factory.md "
          "(docs-as-contract)")
    validation = read_text(VALIDATION)
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_factory_e2e.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_factory_e2e.py")
    check("Instance factory e2e" in validation,
          "docs/VALIDATION.md has the Instance factory e2e (P5-1) table row")
    runner = read_text(RUNNER)
    check("tests/00-static/check_factory_e2e.py" in runner,
          "check_factory_e2e.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing")
    mutations = read_text(MUTATIONS)
    check("check_factory_e2e.py" in mutations,
          "a mutation tooth targets check_factory_e2e.py — the no-manual-"
          "steps acceptance would rot silently")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
