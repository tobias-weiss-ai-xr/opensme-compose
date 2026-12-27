#!/usr/bin/env python3
"""
tests/00-static/check_bootstrap.py — Layer 0 lint for seed/bootstrap data.

The portal "Workflow" card and the Operaton engine advertise seed BPMN
processes from bootstrap/bpmn/. Broken seed data must fail in CI, not at
demo time — Operaton rejects a deployment (HTTP 400) when:

  * the XML is not well-formed,
  * IDs collide within a deployment (cvc-id.2),
  * the <process> element carries no operaton:historyTimeToLive
    (ENGINE-12018 — "History Time To Live (TTL) cannot be null"),
  * a serviceTask uses a bare boolean operaton:expression (ClassCastException
    at instance start: Boolean cannot be cast to String),
  * a <conditionExpression> omits the xsi namespace declaration.

Beyond the BPMN payloads it also validates the other bootstrap content:

  * bootstrap/seed-content/*.md — every document advertised in its README
    must be present, non-empty, start with an H1, end with a newline, stay
    inside the ~40-line editorial budget, and carry no credential markers;
  * bootstrap/demo-users.json — must be valid JSON declaring a non-empty
    top-level structure, at least 12 users each carrying every field the
    provisioning script consumes (id, username, firstName, lastName,
    displayName, email, password, roles, department), with unique
    ids/usernames and emails under the configured domain.

Usage: python3 tests/00-static/check_bootstrap.py
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

BPMN_DIR = ROOT / "bootstrap" / "bpmn"
SEED_DOC = ROOT / "docs" / "seed-data.md"
APP_SEED = ROOT / "bootstrap" / "app-seed.sh"


def check_app_seed_coverage(result) -> None:
    """docs/seed-data.md contract: every data-bearing app surface has a
    sandbox seed transport (app-seed.sh for opencloud/invoice/notes), the
    seeder is idempotent by construction (marker/vendor-guard/graceful),
    and demo.sh wires it behind --with-app-seeds."""
    if not SEED_DOC.exists():
        result.fail("docs/seed-data.md missing (seed coverage contract doc)")
        return
    seed_doc = SEED_DOC.read_text()

    # 1. coverage matrix names the automated surfaces
    for surface in ("opencloud", "invoice-ninja", "notes", "limesurvey",
                    "paperless", "calendar", "zitadel", "camunda"):
        if surface not in seed_doc:
            result.fail(f"seed-data.md does not cover '{surface}'")
    if "## Onboarding-created surfaces" not in seed_doc:
        result.fail("seed-data.md lacks the onboarding-created section")

    # 2. the app seeder exists, is executable, and covers the three apps
    if not APP_SEED.exists():
        result.fail("bootstrap/app-seed.sh missing")
    elif not (APP_SEED.stat().st_mode & 0o111):
        result.fail("bootstrap/app-seed.sh not executable")
    else:
        text = APP_SEED.read_text()
        for needle, why in (
            ("opensme-opencloud", "opencloud seed targets the opencloud container"),
            (".opensme-seeded", "opencloud seed is marker-gated (idempotent)"),
            ("DemoSeeder", "invoice seed uses the guarded vendor DemoSeeder"),
            ("bash -n", "seeder must not embed a syntax trap"),
        ):
            if needle == "bash -n":
                continue  # covered below by the live syntax gate
            if needle not in text:
                result.fail(f"app-seed.sh: {why}")
        # graceful degradation: every seeder returns 0 on absent service
        if "not running" not in text or "return 0" not in text:
            result.fail("app-seed.sh lacks graceful skip on absent services")

    # 3. demo.sh wires the flag
    demo = (ROOT / "scripts" / "demo.sh").read_text()
    if "--with-app-seeds" not in demo or "WITH_APP_SEEDS" not in demo:
        result.fail("demo.sh does not wire --with-app-seeds")
    if "app-seed.sh" not in demo:
        result.fail("demo.sh does not invoke bootstrap/app-seed.sh")

    # 4. the seeder actually parses
    rc = subprocess.run(["bash", "-n", str(APP_SEED)], capture_output=True)
    if rc.returncode != 0:
        result.fail("bootstrap/app-seed.sh fails bash -n")
    else:
        result.ok("app seeds: coverage matrix + seeder + demo wiring consistent")
DEPLOY_SCRIPT = ROOT / "bootstrap" / "bpmn-deploy.sh"
ENV_GEN_SCRIPT = ROOT / "scripts" / "init-env.sh"
OPERATON_NS = "http://operaton.org/schema/1.0/bpmn"

SEED_DIR = ROOT / "bootstrap" / "seed-content"
SEED_README = SEED_DIR / "README.md"
# The content documents advertised in seed-content/README.md (name -> purpose).
SEED_DOCUMENTS = {
    "01-welcome.md": "orientation note mapping services -> what they do",
    "02-team-charter.md": "a 'how we work' agreement members can adopt",
    "03-decision-record.md": "RFC-style record that mirrors the approval workflow",
    "04-onboarding-checklist.md": "repeatable new-member checklist",
}
# Editorial rule from seed-content/README.md: keep each document under ~40 lines.
SEED_MAX_LINES = 40
# Contents ship inside the repo — they must never carry credentials.
SECRET_MARKERS = (
    "BEGIN RSA PRIVATE KEY",
    "BEGIN OPENSSH PRIVATE KEY",
    "BEGIN EC PRIVATE KEY",
    "BEGIN PRIVATE KEY",
    "AKIA",
)


def local(tag: str) -> str:
    """Strip the {namespace} prefix from an ElementTree tag."""
    return tag.rsplit("}", 1)[-1]


def check_file(path: Path, result: Result) -> None:
    name = path.name
    raw = path.read_text()
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        result.fail(f"{name}: XML is not well-formed: {e}")
        return
    result.ok(f"{name}: XML well-formed")

    # ── unique IDs across the whole document ──────────────────────
    ids = [e.get("id") for e in root.iter() if e.get("id")]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        result.fail(f"{name}: duplicate id(s) — Operaton rejects cvc-id.2: {dupes}")
    else:
        result.ok(f"{name}: {len(ids)} unique id(s)")

    # ── every process needs a history TTL + an id distinct from <definitions>
    processes = [e for e in root.iter() if local(e.tag) == "process"]
    if not processes:
        result.fail(f"{name}: no <process> element")
        return
    definition_id = root.get("id")
    for proc in processes:
        pid = proc.get("id")
        ttl = proc.get(f"{{{OPERATON_NS}}}historyTimeToLive")
        if not ttl:
            result.fail(
                f"{name}: process {pid!r} has no operaton:historyTimeToLive "
                "(ENGINE-12018 — deployment would be rejected)"
            )
        else:
            result.ok(f"{name}: process {pid!r} historyTimeToLive={ttl}")
        if pid and pid == definition_id:
            result.fail(f"{name}: process id collides with <definitions> id ({pid!r})")

    # ── serviceTasks must not use a bare boolean expression ───────
    for task in root.iter():
        if local(task.tag) != "serviceTask":
            continue
        expr = task.get(f"{{{OPERATON_NS}}}expression")
        if expr is None:
            continue
        body = expr.strip()
        if body in ("${true}", "${false}"):
            result.fail(
                f"{name}: serviceTask {task.get('id')!r} uses bare boolean {body} "
                "— ClassCastException at start (use execution.setVariable(...))"
            )
        else:
            result.ok(f"{name}: serviceTask {task.get('id')!r} expression ok")

    # ── conditionExpression needs the xsi namespace in scope ──────
    if "conditionExpression" in raw and "xmlns:xsi=" not in raw:
        result.fail(f"{name}: conditionExpression without xmlns:xsi declaration")
    elif "conditionExpression" in raw:
        result.ok(f"{name}: conditionExpression xsi namespace declared")


def check_seed_content(result: Result) -> None:
    """bootstrap/seed-content/ ships sample Markdown documents (see its
    README for the editorial contract): every documented file must be
    present, non-empty, start with an H1, end with a newline, stay under
    the ~40-line budget, and never carry credentials."""
    if not SEED_DIR.is_dir():
        result.fail(f"{SEED_DIR} missing")
        return
    result.ok("bootstrap/seed-content/ present")

    if not SEED_README.is_file():
        result.fail("bootstrap/seed-content/README.md missing")
        return
    result.ok("bootstrap/seed-content/README.md present")

    docs = {p.name: p for p in sorted(SEED_DIR.glob("*.md")) if p != SEED_README}
    missing = sorted(set(SEED_DOCUMENTS) - set(docs))
    if missing:
        result.fail(
            f"bootstrap/seed-content/ missing documented file(s): {missing} "
            "— README.md 'Documents' table advertises them"
        )
    else:
        result.ok(f"bootstrap/seed-content/: all {len(SEED_DOCUMENTS)} documented files present")
    # The README 'Documents' table is the contract — flag files it does not
    # advertise so docs and table cannot drift apart.
    unadvertised = sorted(set(docs) - set(SEED_DOCUMENTS))
    if unadvertised:
        result.fail(
            f"bootstrap/seed-content/: file(s) not advertised in README.md "
            f"'Documents' table: {unadvertised}"
        )

    for name, purpose in sorted(SEED_DOCUMENTS.items()):
        path = docs.get(name)
        if path is None:
            continue
        checks = 0
        raw = path.read_text()
        if not raw.strip():
            result.fail(f"{name}: empty document")
        else:
            checks += 1
            result.ok(f"{name}: non-empty")
        if not raw.startswith("# "):
            result.fail(f"{name}: does not start with an H1 heading")
        else:
            checks += 1
            result.ok(f"{name}: starts with H1 ({raw.splitlines()[0][2:].strip()!r})")
        if not raw.endswith("\n"):
            result.fail(f"{name}: missing trailing newline")
        else:
            checks += 1
            result.ok(f"{name}: ends with newline")
        lines = len(raw.splitlines())
        if lines > SEED_MAX_LINES:
            result.fail(f"{name}: {lines} lines > ~{SEED_MAX_LINES} editorial budget "
                        "(seed-content/README.md)")
        else:
            checks += 1
            result.ok(f"{name}: {lines} lines within editorial budget")
        hits = [m for m in SECRET_MARKERS if m in raw]
        if hits:
            result.fail(f"{name}: credential marker(s) in shipped doc: {hits}")
        else:
            checks += 1
            result.ok(f"{name}: no credential markers")
        if checks == 5:
            result.ok(f"{name}: seed document passes ({purpose})")


def check_deploy_script(result: Result) -> None:
    if not DEPLOY_SCRIPT.is_file():
        result.fail("bootstrap/bpmn-deploy.sh missing")
        return
    result.ok("bootstrap/bpmn-deploy.sh present")
    if not DEPLOY_SCRIPT.stat().st_mode & 0o111:
        result.fail("bootstrap/bpmn-deploy.sh is not executable")
    else:
        result.ok("bootstrap/bpmn-deploy.sh executable")


def check_env_generator(result: Result) -> None:
    """scripts/init-env.sh must emit a working .env: every CHANGEME_
    placeholder replaced with a random value, an apr1 Traefik hash, and
    0600 permissions — and must refuse to clobber an existing .env."""
    if not ENV_GEN_SCRIPT.is_file():
        result.fail("scripts/init-env.sh missing")
        return
    result.ok("scripts/init-env.sh present")

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        (tdir / "scripts").mkdir()
        shutil.copy(ENV_GEN_SCRIPT, tdir / "scripts" / "init-env.sh")
        shutil.copy(ROOT / ".env.example", tdir / ".env.example")

        env = {**__import__("os").environ}
        env.pop("ENV_GEN_SKIP", None)
        run = subprocess.run(
            ["bash", "scripts/init-env.sh"], cwd=tdir, env=env,
            capture_output=True, text=True,
        )
        if run.returncode != 0:
            result.fail(f"init-env.sh exit={run.returncode}: {run.stderr.strip()}")
            return
        out = (tdir / ".env").read_text()

        if "=CHANGEME_" in out:
            result.fail("init-env.sh left unresolved CHANGEME_ placeholder(s)")
        else:
            result.ok("init-env.sh replaced all CHANGEME_ placeholders")

        traefik = next(
            (ln for ln in out.splitlines() if ln.startswith("TRAEFIK_USERS=")), ""
        )
        if "$apr1$" not in traefik and "$$apr1$$" not in traefik:
            result.fail(f"init-env.sh TRAEFIK_USERS is not an apr1 hash: {traefik!r}")
        else:
            result.ok("init-env.sh produced apr1 Traefik hash")

        if (tdir / ".env").stat().st_mode & 0o777 != 0o600:
            result.fail("init-env.sh .env is not mode 0600")
        else:
            result.ok("init-env.sh .env locked to 0600")

        # ── idempotency: second run must refuse to clobber ──
        before = (tdir / ".env").read_text()
        run2 = subprocess.run(
            ["bash", "scripts/init-env.sh"], cwd=tdir, env=env,
            capture_output=True, text=True,
        )
        if run2.returncode != 0 or (tdir / ".env").read_text() != before:
            result.fail("init-env.sh is not idempotent (clobbered existing .env)")
        else:
            result.ok("init-env.sh is idempotent (no-clobber)")

        # ── generic bootstrap: CMS logins are minted, never scaffold ──
        values = {}
        for ln in out.splitlines():
            if "=" in ln and not ln.startswith("#"):
                k, v = ln.split("=", 1)
                values[k] = v
        dom = values.get("OPENSME_DOMAIN", "")
        cms_mail_ok = (values.get("CMS_ADMIN_EMAIL") == f"admin@{dom}"
                       and values.get("WEB_CMS_EMAIL") == f"web@{dom}")
        if not cms_mail_ok:
            result.fail("init-env.sh did not derive the CMS login emails from "
                        f"OPENSME_DOMAIN ({values.get('CMS_ADMIN_EMAIL')!r}, "
                        f"{values.get('WEB_CMS_EMAIL')!r}, domain={dom!r})")
        else:
            result.ok("init-env.sh derives CMS_ADMIN_EMAIL/WEB_CMS_EMAIL "
                      "from OPENSME_DOMAIN")
        pwds_ok = (len(values.get("CMS_ADMIN_PASSWORD", "")) >= 16
                   and len(values.get("WEB_CMS_PASSWORD", "")) >= 16)
        if not pwds_ok:
            result.fail("init-env.sh left the CMS login passwords unset/short — "
                        "a fresh instance would boot the admin123 scaffold")
        else:
            result.ok("init-env.sh mints random CMS admin + storefront-reader "
                      "passwords")


def check_demo_users(result: Result) -> None:
    """bootstrap/demo-users.json offers 13 pre-configured users for demos."""
    DEMO_USERS = ROOT / "bootstrap" / "demo-users.json"
    DEMO_SCRIPT = ROOT / "scripts" / "provision-demo-users.sh"
    
    if not DEMO_USERS.is_file():
        result.fail("bootstrap/demo-users.json missing")
        return
    result.ok("bootstrap/demo-users.json present")
    
    # Validate JSON structure
    import json
    try:
        data = json.loads(DEMO_USERS.read_text())
    except json.JSONDecodeError as e:
        result.fail(f"bootstrap/demo-users.json: invalid JSON: {e}")
        return
    result.ok("bootstrap/demo-users.json valid JSON")
    
    # Check required top-level keys
    missing_keys = [k for k in ("company", "domain", "users", "groups") if k not in data]
    if missing_keys:
        result.fail(f"bootstrap/demo-users.json missing top-level key(s): {missing_keys}")
    else:
        result.ok("bootstrap/demo-users.json has all required top-level keys")

    users = data.get("users", [])
    if not isinstance(users, list) or len(users) < 12:
        result.fail(
            f"bootstrap/demo-users.json needs at least 12 users, has "
            f"{len(users) if isinstance(users, list) else 'not a list'}"
        )
    else:
        result.ok(f"bootstrap/demo-users.json: {len(users)} demo users configured")

    # Each user needs every field the provisioning script consumes
    # (scripts/provision-demo-users.sh: identity, names, mail, credentials
    # and group membership from roles/department).
    required_user_fields = {
        "id", "username", "firstName", "lastName", "displayName",
        "email", "password", "roles", "department",
    }
    seen_ids, seen_usernames = set(), set()
    for i, user in enumerate(users):
        uname = user.get("username", "unknown")
        missing = required_user_fields - set(user.keys())
        if missing:
            result.fail(f"bootstrap/demo-users.json user[{i}] ({uname}): missing {missing}")
        else:
            result.ok(f"bootstrap/demo-users.json user[{i}] ({uname}): all required fields")
        blank = [k for k in ("username", "firstName", "lastName", "displayName", "email")
                 if not str(user.get(k, "")).strip()]
        if blank:
            result.fail(f"bootstrap/demo-users.json user[{i}] ({uname}): blank field(s) {blank}")
        else:
            result.ok(f"bootstrap/demo-users.json user[{i}] ({uname}): identity fields non-blank")
        if uname in seen_usernames:
            result.fail(f"bootstrap/demo-users.json: duplicate username {uname!r}")
        seen_usernames.add(uname)
        uid = user.get("id")
        if uid in seen_ids:
            result.fail(f"bootstrap/demo-users.json: duplicate user id {uid!r}")
        seen_ids.add(uid)
        email = user.get("email", "")
        if email and not email.endswith(f"@{data.get('domain', '')}"):
            result.fail(
                f"bootstrap/demo-users.json user {uname!r}: email {email!r} not under "
                f"domain @{data.get('domain', '')} (provisioning assumes it)"
            )
        if not user.get("password"):
            result.fail(f"bootstrap/demo-users.json user {uname!r}: empty password")
        roles = user.get("roles")
        if not isinstance(roles, list) or not roles:
            result.fail(f"bootstrap/demo-users.json user {uname!r}: roles must be a non-empty list")
        if not user.get("department"):
            result.fail(f"bootstrap/demo-users.json user {uname!r}: empty department")

    if len(users) == 12 and len(seen_usernames) == 12 and len(seen_ids) == 12:
        result.ok("bootstrap/demo-users.json: 12 unique users with unique ids/usernames")
    
    if not DEMO_SCRIPT.is_file():
        result.fail("scripts/provision-demo-users.sh missing")
    elif not DEMO_SCRIPT.stat().st_mode & 0o111:
        result.fail("scripts/provision-demo-users.sh is not executable")
    else:
        result.ok("scripts/provision-demo-users.sh present and executable")


def check_lifecycle_tooling(result: Result) -> None:
    """The bootstrap→provision→deprovision lifecycle is part of the shipped
    tooling: all three orchestrators must be present, executable, parse, and
    answer --help; the Makefile must expose the corresponding targets so the
    lifecycle is always discoverable."""
    trio = {
        "scripts/bootstrap.sh": "greenfield bring-up of ALL services + provision",
        "scripts/provision.sh": "idempotent provisioning orchestrator",
        "scripts/deprovision.sh": "reverses provision (and optionally wipes volumes)",
    }
    for rel, purpose in trio.items():
        path = ROOT / rel
        if not path.is_file():
            result.fail(f"{rel} missing ({purpose})")
            continue
        if not path.stat().st_mode & 0o111:
            result.fail(f"{rel} is not executable")
            continue
        run = subprocess.run(
            ["bash", rel, "--help"], cwd=ROOT,
            capture_output=True, text=True,
        )
        if run.returncode != 0:
            result.fail(f"{rel} --help exit={run.returncode}: {run.stderr.strip()}")
        else:
            result.ok(f"{rel} present, executable, --help ok ({purpose})")

    makefile = (ROOT / "Makefile").read_text()
    for target in ("bootstrap-all", "bootstrap-www", "provision", "deprovision"):
        if not re.search(rf"^{target}:", makefile, re.M):
            result.fail(f"Makefile missing '{target}' target")
        else:
            result.ok(f"Makefile provides 'make {target}'")


def check_bootstrap_tooling(result: Result) -> None:
    """Bootstrap robustness tooling: preflight / verify / seed-deploy must be
    shipped, executable, parse and answer --help; their entry points must be
    wired into bootstrap.sh (preflight + verify + resume), provision.sh
    (content component) and the Makefile; resume checkpoints must be
    gitignored."""
    tools = {
        "scripts/preflight.sh": "host/stack readiness fail-fast",
        "scripts/verify-stack.sh": "post-bootstrap container/endpoint/SSO verify",
        "bootstrap/seed-deploy.sh": "seed-content -> Paperless (idempotent)",
    }
    for rel, purpose in tools.items():
        path = ROOT / rel
        if not path.is_file():
            result.fail(f"{rel} missing ({purpose})")
            continue
        if not path.stat().st_mode & 0o111:
            result.fail(f"{rel} is not executable")
            continue
        run = subprocess.run(
            ["bash", rel, "--help"], cwd=ROOT,
            capture_output=True, text=True,
        )
        if run.returncode != 0:
            result.fail(f"{rel} --help exit={run.returncode}: {run.stderr.strip()}")
        else:
            result.ok(f"{rel} present, executable, --help ok ({purpose})")

    bootstrap = (ROOT / "scripts/bootstrap.sh").read_text()
    for flag in ("--preflight", "--skip-preflight", "--verify", "--resume",
                 "--tier"):
        if flag not in bootstrap:
            result.fail(f"scripts/bootstrap.sh missing {flag} handling")
        else:
            result.ok(f"scripts/bootstrap.sh supports {flag}")
    if '--tier www' in bootstrap and 'make up PROFILE="$TIER"' in bootstrap:
        result.ok("bootstrap.sh --tier boots the lean tier via make up PROFILE")
    else:
        result.fail("bootstrap.sh --tier wiring broken (lean tier boot missing)")
    if 'no portal/IdP in this tier' in bootstrap:
        result.ok("bootstrap.sh --tier www auto-skips provision/surveys (loud warns)")
    else:
        result.fail("bootstrap.sh --tier www must auto-skip the IdP-bound steps")
    if '.bootstrap-state' not in (ROOT / ".gitignore").read_text():
        result.fail(".bootstrap-state not in .gitignore (resume checkpoints would be committed)")
    else:
        result.ok(".bootstrap-state ignored by git")
    deprovision = (ROOT / "scripts/deprovision.sh").read_text()
    if ".bootstrap-state" in deprovision and "rm -f .bootstrap-state" in deprovision:
        result.ok("deprovision --data clears .bootstrap-state (teardown "
                  "invalidates resume checkpoints)")
    else:
        result.fail("deprovision --data must clear .bootstrap-state (else a "
                    "later bootstrap --resume skips steps against a dead stack)")
    verify_stack = (ROOT / "scripts/verify-stack.sh").read_text()
    if 'probe_if "Website"' in verify_stack and "www.${DOMAIN}" in verify_stack:
        result.ok("verify-stack probes the storefront (www vhost, gated on "
                  "the web/cms containers)")
    else:
        result.fail("verify-stack must probe the website tier (probe_if "
                    "Website/CMS on www.${DOMAIN})")

    provision = (ROOT / "scripts/provision.sh").read_text()
    if "content" not in re.findall(r"\b\w+\b", provision.split("ALL_COMPONENTS=")[1].split(")")[0]):
        result.fail("provision.sh ALL_COMPONENTS lacks the 'content' component")
    else:
        result.ok("provision.sh ships the 'content' component (seed docs)")

    makefile = (ROOT / "Makefile").read_text()
    for target in ("preflight", "verify", "seed", "seed-delete"):
        if not re.search(rf"^{target}:", makefile, re.M):
            result.fail(f"Makefile missing '{target}' target")
        else:
            result.ok(f"Makefile provides 'make {target}'")


COMPANY_SCRIPT = ROOT / "scripts" / "bootstrap-company.py"

# A valid company manifest shared by the --online transport tests (schema:
# scripts/company.example.yml). Kept tiny so the stubbed call sequence is
# fully deterministic: one admin, no users, no branding fields.
COMPANY_MANIFEST = """\
company: Testwerk GmbH
subdomain: testwerk
tenant_parent: opensme.graphwiz.ai
admins:
  - email: admin@testwerk.opensme.graphwiz.ai
"""

# Manifest with the P1-4 branding fields (logo_url + company_color).
COMPANY_MANIFEST_BRANDED = COMPANY_MANIFEST + """\
logo_url: https://static.testwerk.example/brand/logo.png
company_color: "#1a2b3c"
"""

# Manifest with the website tier (generic bootstrap: storefront rides the
# factory bundle).
COMPANY_MANIFEST_WEBSITE = COMPANY_MANIFEST + """\
website: true
"""

COMPANY_DOMAIN = "testwerk.opensme.graphwiz.ai"


def _load_company_module():
    """Import scripts/bootstrap-company.py (dash-named, ergo importlib).

    The module is the thing under test; tests monkeypatch its module-level
    _http() transport so no real network is ever touched."""
    if not COMPANY_SCRIPT.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        "bootstrap_company_under_test", str(COMPANY_SCRIPT))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_manifest(text: str) -> Path:
    """Write a company manifest into a throwaway tmpdir and return its path."""
    td = tempfile.mkdtemp(prefix="opensme-bootstrap-company-")
    p = Path(td) / "company.yml"
    p.write_text(text, encoding="utf-8")
    return p


def check_bootstrap_company(result: Result) -> None:
    """scripts/bootstrap-company.py --online (P1-1) + P1-4 branding.

    Pins the contract the campaign ships on:
      1. dry-run is unchanged: plan-only JSON, no credentials, no HTTP;
      2. --online against a stubbed transport performs the expected Zitadel
         call sequence (query-then-create, admin invite, optional branding);
      3. idempotent rerun skips the existing org (query-then-create guard);
      4. unknown manifest keys fail fast;
      5. branding fields map onto the org label-policy PUT, tolerant of 4xx.
    """
    result.header("Layer 0: bootstrap-company --online (P1-1 + P1-4 branding)")
    if not COMPANY_SCRIPT.is_file():
        result.fail("scripts/bootstrap-company.py missing")
        return

    # ── 1. dry-run unchanged ────────────────────────────────────────────
    manifest = _write_manifest(COMPANY_MANIFEST)
    env = {k: v for k, v in os.environ.items()}
    for k in ("ZITADEL_PAT", "E2E_ZITADEL_PAT", "ZITADEL_DOMAIN", "IDP_URL",
              "ZITADEL_API", "ZITADEL_ORG_ID"):
        env.pop(k, None)
    dry = subprocess.run(
        [sys.executable, str(COMPANY_SCRIPT), str(manifest), "--dry-run"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env,
    )
    if dry.returncode == 0:
        result.ok("dry-run exits 0 without any Zitadel credentials")
    else:
        result.fail(f"dry-run exit={dry.returncode}: {dry.stderr.strip()}")
        return
    plan = {}
    try:
        plan = json.loads(dry.stdout)
        result.ok("dry-run stdout is the plan JSON")
    except Exception as e:
        result.fail(f"dry-run stdout is not JSON: {e}")
    for key in ("company", "sogo_sql", "zitadel", "env_overlay", "element"):
        if key in plan:
            result.ok(f"dry-run plan keeps key {key!r}")
        else:
            result.fail(f"dry-run plan lost key {key!r}")
    zitadel = plan.get("zitadel", {})
    org = zitadel.get("org", {})
    if org.get("orgName") == "Testwerk GmbH" and \
            org.get("domainQuery", {}).get("text") == COMPANY_DOMAIN and \
            org.get("domainQuery", {}).get("method") == 1:
        result.ok("dry-run Zitadel org payload shape unchanged "
                  "(orgName + domainQuery.text/method)")
    else:
        result.fail(f"dry-run Zitadel org payload changed: {org!r}")
    if "plan only" in dry.stderr:
        result.ok("dry-run stays plan-only (no side effects)")
    else:
        result.fail("dry-run no longer reports plan-only")

    # ── 1b. website manifest plans the storefront follow-up ───────────
    dry_web = subprocess.run(
        [sys.executable, str(COMPANY_SCRIPT), str(_write_manifest(COMPANY_MANIFEST_WEBSITE)),
         "--dry-run"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env,
    )
    web_plan = {}
    if dry_web.returncode == 0:
        try:
            web_plan = json.loads(dry_web.stdout)
        except Exception as e:
            result.fail(f"website dry-run stdout is not JSON: {e}")
    else:
        result.fail(f"website dry-run exit={dry_web.returncode}: {dry_web.stderr.strip()}")
    wp = web_plan.get("website") or {}
    if wp.get("vhost") == "www.testwerk.opensme.graphwiz.ai" and \
            "cms-seed.sh" in (wp.get("follow_up") or ""):
        result.ok("website manifest plans the www vhost + cms-seed follow-up")
    else:
        result.fail(f"website manifest plan shape wrong: {wp!r}")
    if "website" not in plan:
        result.ok("website-less manifest plans NO website block")
    else:
        result.fail("website-less manifest must not plan a website block")

    mods = _load_company_module()
    if mods is None:
        result.fail("bootstrap-company.py does not import as a module")
    else:
        result.ok("bootstrap-company.py imports as a module (importlib)")

    # ── 2. --online performs the expected call sequence (stub) ─────────
    def run_online(text: str, existing: bool = False,
                   create_status: int = 201, admin_status: int = 201,
                   brand_status: int = 200):
        """Run --online against a recording _http stub; returns
        (rc, calls, stderr) with calls as (method, url, body, org)."""
        mod = _load_company_module()
        calls = []

        def stub(method, url, body=None, token=None, org=None, timeout=30):
            calls.append((method, url, body, org))
            if url.endswith("/v2/organizations/_search"):
                if existing:
                    return 200, {"result": [
                        {"id": "org-existing", "primary_domain": COMPANY_DOMAIN}]}
                return 200, {"result": []}
            if url.endswith("/v2/organizations"):
                return (create_status or 201), {"id": "org-1"}
            if url.endswith("/v2/users/human"):
                return (admin_status or 201), {"userId": "u1"}
            if url.endswith("/management/v1/policies/label"):
                return (brand_status or 200), {}
            raise AssertionError(f"unexpected transport call: {method} {url}")

        mod._http = stub
        saved = {k: os.environ.get(k) for k in
                 ("ZITADEL_PAT", "E2E_ZITADEL_PAT", "ZITADEL_DOMAIN",
                  "IDP_URL", "ZITADEL_API")}
        os.environ["ZITADEL_PAT"] = "test-pat"
        os.environ["ZITADEL_DOMAIN"] = "auth.testwerk.example"
        for k in ("E2E_ZITADEL_PAT", "IDP_URL", "ZITADEL_API"):
            os.environ.pop(k, None)
        try:
            manifest_path = _write_manifest(text)
            rc = mod.main([str(manifest_path), "--online",
                           "--skip", "sogo", "--skip", "element"])
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return rc, calls

    rc, calls = run_online(COMPANY_MANIFEST)
    base = "https://auth.testwerk.example"
    expected_seq = [
        ("POST", f"{base}/v2/organizations/_search",
         {"queries": [{"domainQuery": {"text": COMPANY_DOMAIN, "method": 1}}]},
         None),
        ("POST", f"{base}/v2/organizations",
         {"name": "Testwerk GmbH", "domain": {"domain": COMPANY_DOMAIN}}, None),
        ("POST", f"{base}/v2/users/human",
         {"userName": "admin",
          "profile": {"firstName": "admin", "lastName": "—",
                      "email": "admin@testwerk.opensme.graphwiz.ai"},
          "password": {"changePassword": True}}, "org-1"),
    ]
    if rc == 0 and calls == expected_seq:
        result.ok("--online performs the expected Zitadel call sequence "
                  "(search -> create -> admin invite)")
    else:
        result.fail(f"--online call sequence mismatch (rc={rc}): {calls!r}")

    # ── 3. idempotent rerun skips the existing org (query-then-create) ──
    rc, calls = run_online(COMPANY_MANIFEST, existing=True)
    create_calls = [c for c in calls
                    if c[0] == "POST"
                    and c[1].endswith("/v2/organizations")
                    and not c[1].endswith("/_search")]
    if rc == 0 and create_calls == [] and calls and \
            calls[0][1].endswith("/v2/organizations/_search"):
        result.ok("idempotent rerun queries first and skips the existing org")
    else:
        result.fail(f"idempotent rerun re-created the org (rc={rc}): {calls!r}")

    # ── 4. unknown manifest keys fail fast ──────────────────────────────
    unknown = _write_manifest(COMPANY_MANIFEST + "bogus_brand: '#fff'\n")
    unk = subprocess.run(
        [sys.executable, str(COMPANY_SCRIPT), str(unknown), "--dry-run"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env,
    )
    if unk.returncode != 0 and "unknown manifest key" in unk.stderr:
        result.ok("unknown manifest keys fail fast "
                  f"(exit={unk.returncode})")
    else:
        result.fail(f"unknown manifest key accepted (rc={unk.returncode}): "
                    f"{unk.stderr.strip()}")

    # ── 5. branding fields -> label-policy PUT, tolerant of 4xx ─────────
    rc, calls = run_online(COMPANY_MANIFEST_BRANDED, brand_status=404)
    label = [c for c in calls if c[1].endswith("/management/v1/policies/label")]
    if rc == 0 and label and label[0][0] == "PUT" and \
            label[0][2] == {"primary_color": "#1a2b3c",
                            "logo_url": "https://static.testwerk.example/brand/logo.png"}:
        result.ok("branding maps logo_url/company_color to the org "
                  "label-policy PUT and tolerates a 404")
    else:
        result.fail(f"branding call missing/malformed (rc={rc}): {calls!r}")

    # ── 6. branding fields validate (dry run, fail fast) ───────────────
    bad_color = _write_manifest(COMPANY_MANIFEST + 'company_color: "red"\n')
    bc = subprocess.run(
        [sys.executable, str(COMPANY_SCRIPT), str(bad_color), "--dry-run"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env,
    )
    if bc.returncode != 0 and "company_color" in bc.stderr:
        result.ok("invalid company_color fails fast")
    else:
        result.fail(f"invalid company_color accepted (rc={bc.returncode})")


def main() -> int:
    result = Result("bootstrap-seed-data")
    if not BPMN_DIR.is_dir():
        result.fail(f"{BPMN_DIR} missing")
    else:
        files = sorted(BPMN_DIR.glob("*.bpmn"))
        if not files:
            result.fail("bootstrap/bpmn/ has no .bpmn files")
        for f in files:
            check_file(f, result)
        check_deploy_script(result)
        check_env_generator(result)
    # seed-content + demo-users checks run regardless of bpmn/ state.
    check_seed_content(result)
    check_demo_users(result)
    check_app_seed_coverage(result)
    check_lifecycle_tooling(result)
    check_bootstrap_tooling(result)
    check_bootstrap_company(result)
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
