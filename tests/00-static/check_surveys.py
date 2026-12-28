#!/usr/bin/env python3
"""
tests/00-static/check_surveys.py — P4-3 surveys gate (spec-level; live
survey creation is an operator one-liner).

Campaign P4-3 ("Umfragen / customer feedback"): LimeSurvey CE is already
green under the opt-in `surveys` profile (services/limesurvey.yml), and
contracts/tiles.yml carries the Umfragen tile. This gate pins the wiring
contract offline — no stack, no LimeSurvey, no network:

  1. compose   — services/limesurvey.yml renders `limesurvey` (+ the
                 uploads cloud-sync sidecar) under the `surveys` profile
                 on opensme-net with the docker-provider router labels
                 (BACKTICK-QUOTED Host rule — an unquoted Host() is parsed
                 by traefik v2 as 'not defined', the router is created
                 permanently disabled and the vhost 404s; same failure
                 class as sogo6/vc/status/ticketing/shop), websecure + TLS
                 + the fleet mytlschallenge resolver, port 8080, a curl healthcheck, resource
                 limits, the fail-closed SURVEYS_DB_PASSWORD guard, the
                 https PUBLIC_URL and the pinned image tag (no :latest).
  2. tile      — contracts/tiles.yml keeps the Umfragen catalog entry
                 resolving SURVEYS_URL via service `limesurvey` /
                 router `surveys` (host_prefix surveys); .env.example
                 declares the SURVEYS_* knobs the pass-through needs.
  3. template  — scripts/surveys-template.sh exists, is valid shell and
                 pins the standard PUBLIC customer-feedback survey
                 (`customer-feedback-v1`): anonymous respondents need NO
                 login and no SSO, no participant tokens; admin +
                 RemoteControl stay INTERNAL behind SURVEYS_ADMIN_*; the
                 apply path is idempotent (query-then-create by title —
                 list_surveys before add_survey, rerun = no-op). The
                 offline surface actually RUNS: --selftest proves the
                 template green, every contract mutation red and the
                 create-vs-noop plans; --render → --check round-trips.
  4. docs      — docs/surveys.md documents the feature and the PUBLIC
                 (respondents, no login/SSO) vs INTERNAL (admin UI +
                 RemoteControl API) distinction, docs/README.md indexes
                 it (docs-as-contract); docs/VALIDATION.md inventories
                 this check (table + CHECK-INVENTORY fence); the check is
                 wired into tests/run.py and has a mutation tooth
                 (check_mutations.py flips the Host quoting red).

Pure file inspection + offline script runs — runs on any fresh checkout
(and inside the mutation-test shadow copy).

Usage:  python3 tests/00-static/check_surveys.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

LS = ROOT / "services" / "limesurvey.yml"
TILES = ROOT / "contracts" / "tiles.yml"
ENV_EXAMPLE = ROOT / ".env.example"
TEMPLATE = ROOT / "scripts" / "surveys-template.sh"
DOC = ROOT / "docs" / "surveys.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"

SURVEYS_HOST = "${SURVEYS_DOMAIN:-surveys.${OPENSME_DOMAIN:-opensme.graphwiz.ai}}"
# BACKTICK-QUOTED on purpose — the unquoted form is parsed by traefik v2 as
# 'not defined' → router created but permanently DISABLED (vhost 404s).
SURVEYS_HOST_RULE = (
    f"traefik.http.routers.surveys.rule=Host(`{SURVEYS_HOST}`)"
)
UNQUOTED_HOST = "rule=Host(${"
IMAGE = "ghcr.io/tobias-weiss-ai-xr/opensme-compose/limesurvey:${LIMESURVEY_TAG:-"
TEMPLATE_ID = "customer-feedback-v1"
TEMPLATE_TITLE = "Ihr Feedback zur openSME Suite"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"


def run_script(*args, cwd):
    """Run the template script offline in a throwaway dir; (rc, out+err)."""
    proc = subprocess.run(
        ["bash", str(TEMPLATE), *args],
        capture_output=True, text=True, timeout=120, cwd=str(cwd),
    )
    return proc.returncode, (proc.stdout + proc.stderr)


def main() -> int:
    room = Result("surveys")
    room.header("Layer 0: P4-3 surveys gate (surveys profile + Umfragen "
                "tile + PUBLIC feedback template)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    text = LS.read_text() if LS.exists() else ""
    ls = {}
    if text:
        try:
            ls = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            room.fail(f"services/limesurvey.yml does not parse: {exc}")

    # ── 1. compose: limesurvey under the surveys profile ─────────────────
    room.info("Check 1: limesurvey (+ cloud-sync) under the surveys "
              "profile (services/limesurvey.yml)")
    svc = (ls.get("services") or {}).get("limesurvey") or {}
    sync = (ls.get("services") or {}).get("limesurvey-cloud-sync") or {}
    check(bool(svc), "services/limesurvey.yml declares the limesurvey service")
    check("surveys" in (svc.get("profiles") or []),
          "limesurvey renders under the surveys profile "
          "(docker compose --profile surveys up -d)")
    check(bool(sync) and "surveys" in (sync.get("profiles") or []),
          "the uploads cloud-sync sidecar rides the same surveys profile")
    check((svc.get("container_name")) == "opensme-limesurvey",
          "container name pinned to opensme-limesurvey (suite naming "
          "contract)")
    check("opensme-net" in (svc.get("networks") or {}),
          "limesurvey joins opensme-net (no new docker networks)")
    check((svc.get("image") or "").startswith(IMAGE),
          "the owned image stays pinned via LIMESURVEY_TAG with a versioned "
          "default (never :latest)")
    env = svc.get("environment") or {}
    check(env.get("DB_PASSWORD")
          == "${SURVEYS_DB_PASSWORD:?SURVEYS_DB_PASSWORD must be set in .env}",
          "the DB password is fail-closed (${SURVEYS_DB_PASSWORD:?…} — "
          "no placeholder boots)")
    check(env.get("PUBLIC_URL") == f"https://{SURVEYS_HOST}",
          "PUBLIC_URL is the https surveys vhost (path-format URLs)")

    room.info("Check 1b: docker-provider router labels (edge contract)")
    labels = svc.get("labels") or []
    for why, label in (
        ("router enabled", "traefik.enable=true"),
        ("backtick-quoted Host rule", SURVEYS_HOST_RULE),
        ("websecure entrypoint",
         "traefik.http.routers.surveys.entrypoints=websecure"),
        ("TLS on", "traefik.http.routers.surveys.tls=true"),
        ("fleet certresolver (mytlschallenge)",
         "traefik.http.routers.surveys.tls.certresolver=mytlschallenge"),
        ("loadbalancer port 8080",
         "traefik.http.services.surveys.loadbalancer.server.port=8080"),
    ):
        check(label in labels, f"limesurvey label: {why}")
    check(UNQUOTED_HOST not in text,
          "no unquoted Host(${SURVEYS_DOMAIN…}) rule in limesurvey.yml "
          "(unquoted Host() leaves the router permanently disabled)")

    room.info("Check 1c: healthcheck, postgres dependency, data volume, "
              "limits")
    health = (svc.get("healthcheck") or {}).get("test") or []
    check(any("curl" in str(t) for t in health),
          "the healthcheck probes the app via curl (ships in the image)")
    check((svc.get("depends_on") or {}).get("postgres") is not None,
          "limesurvey depends on postgres (service_healthy)")
    volumes = [str(v) for v in (svc.get("volumes") or [])]
    check("limesurvey-uploads:/var/www/html/upload" in volumes,
          "uploads persist in the limesurvey-uploads volume "
          "(backup.sh-covered, cloud-sync-mirrored)")
    check("limesurvey-uploads" in (ls.get("volumes") or {}),
          "top-level volumes declares the limesurvey-uploads named volume")
    limits = ((svc.get("deploy") or {}).get("resources") or {}).get(
        "limits") or {}
    check(bool(limits.get("cpus")) and bool(limits.get("memory")),
          "limesurvey carries deploy.resources.limits (cpus + memory)")
    check((sync.get("network_mode")) == "service:limesurvey"
          and "limesurvey-uploads:/data:ro" in
          [str(v) for v in (sync.get("volumes") or [])],
          "the cloud-sync sidecar shares limesurvey's netns and mounts "
          "the uploads read-only")

    # ── 2. tile: the Umfragen tile resolves SURVEYS_URL ──────────────────
    room.info("Check 2: Umfragen tile contract (contracts/tiles.yml)")
    tiles = {}
    if TILES.exists():
        try:
            tiles = yaml.safe_load(TILES.read_text()) or {}
        except yaml.YAMLError as exc:
            room.fail(f"contracts/tiles.yml does not parse: {exc}")
    entry = next((e for e in (tiles.get("catalog") or [])
                  if e.get("id") == "surveys"), None)
    check(entry is not None, "contracts/tiles.yml keeps the surveys entry")
    if entry:
        check(entry.get("tile") == "Umfragen",
              "the tile is named 'Umfragen'")
        check(entry.get("url_env") == "SURVEYS_URL",
              "the tile resolves SURVEYS_URL (empty = tile hidden)")
        check(entry.get("host_prefix") == "surveys",
              "host_prefix is surveys (the routed vhost)")
        check(entry.get("service") == "limesurvey",
              "the tile maps to compose service limesurvey")
        check(entry.get("router") == "surveys",
              "the tile maps to the traefik router named in the labels "
              "(traefik.http.routers.surveys)")
    env_example = ENV_EXAMPLE.read_text() if ENV_EXAMPLE.exists() else ""
    for var in ("SURVEYS_URL", "SURVEYS_DOMAIN", "SURVEYS_DB_PASSWORD",
                "SURVEYS_ADMIN_USER", "SURVEYS_ADMIN_PASSWORD"):
        check(re.search(rf"^{var}=", env_example, re.M) is not None,
              f".env.example declares {var}")

    # ── 3. template script: PUBLIC feedback survey, idempotent apply ─────
    room.info("Check 3: scripts/surveys-template.sh (public feedback "
              "template, idempotent)")
    script = TEMPLATE.read_text() if TEMPLATE.exists() else ""
    check(bool(script), "scripts/surveys-template.sh exists")
    if script:
        syntax = subprocess.run(["bash", "-n", str(TEMPLATE)],
                                capture_output=True, text=True, timeout=60)
        check(syntax.returncode == 0,
              "scripts/surveys-template.sh passes bash -n"
              + ("" if syntax.returncode == 0
                 else f": {syntax.stderr.strip()}"))
    check(TEMPLATE_ID in script,
          f"the standard template id is pinned ({TEMPLATE_ID})")
    check(TEMPLATE_TITLE in script,
          f"the template title is pinned ({TEMPLATE_TITLE} — apply's "
          "query-then-create matches on it)")
    check('"public": ACCESS_PUBLIC' in script
          and "ACCESS_TOKENS_REQUIRED = False" in script
          and "ACCESS_SSO = False" in script,
          "the access contract pins PUBLIC + anonymous + no tokens + no "
          "SSO (the respondent link needs no authentication)")
    check("allowpublicregistration" in script
          and '"tokenanswerspersistence": "N"' in script,
          "the participant-table knobs stay closed "
          "(allowpublicregistration/tokenanswerspersistence = N)")
    check('"anonymized": "Y"' in script,
          "the template strips respondent IPs at source (anonymized=Y) — "
          "a PUBLIC survey must not log IPs it never needs (DSGVO)")
    q_then_c = script.find("list_surveys")
    create = script.find('"add_survey"')
    check(0 < q_then_c < create,
          "apply is query-then-create: list_surveys (idempotence lookup) "
          "precedes add_survey")
    check("release_session_key" in script,
          "apply releases the RPC session key (best-effort cleanup)")
    check(re.search(r'password\s*=\s*"[^"]+"', script) is None,
          "no hardcoded credential values — the admin password only ever "
          "comes from the environment/SURVEYS_ADMIN_PASSWORD")
    check("resolve_env_file" in script,
          "credential resolution falls back to the deployed compose env "
          "file (same convention as scripts/limesurvey-rpc.sh)")

    room.info("Check 3b: the template's offline surface actually runs")
    if script and syntax.returncode == 0:
        rc, log = run_script("--selftest", cwd=tempfile.mkdtemp())
        check(rc == 0,
              "--selftest offline round-trip passes (template green, every "
              "contract mutation red, create vs no-op idempotence proven)"
              + ("" if rc == 0 else f": {log.strip()[:400]}"))
        with tempfile.TemporaryDirectory() as tmp:
            rc, doc_text = run_script("--render", cwd=tmp)
            check(rc == 0 and '"template"' in doc_text,
                  "--render prints the definition JSON offline (no network)")
            try:
                doc = json.loads(doc_text)
            except json.JSONDecodeError:
                doc = None
            check(doc is not None and doc.get("template") == TEMPLATE_ID
                  and doc.get("access", {}).get("public") is True
                  and doc.get("access", {}).get("sso") is False,
                  "--render output is the public feedback definition "
                  f"({TEMPLATE_ID}, public, no SSO)")
            check(doc is not None
                  and (doc.get("access", {}).get("properties") or {}).get(
                      "anonymized") == "Y",
                  "--render carries anonymized=Y (respondent IPs are never "
                  "stored on the public survey)")
            good = Path(tmp) / "good.json"
            good.write_text(doc_text, encoding="utf-8")
            rc, log = run_script("--check", str(good), cwd=tmp)
            check(rc == 0,
                  "--check validates the rendered definition (round-trip)")
            doc_mut = json.loads(doc_text) if doc else {}
            if doc_mut:
                doc_mut["access"]["public"] = False
                bad = Path(tmp) / "bad.json"
                bad.write_text(json.dumps(doc_mut), encoding="utf-8")
                rc, log = run_script("--check", str(bad), cwd=tmp)
                check(rc != 0 and "P1" in log,
                      "a login-gated (public: false) definition is rejected "
                      "naming the P rule")

    # ── 4. docs: public vs internal distinction + wiring ─────────────────
    room.info("Check 4: docs/surveys.md (public vs internal), index, "
              "inventory, wiring, mutation tooth")
    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/surveys.md exists")
    if doc:
        check("no login and no SSO" in doc,
              "the doc states the respondent surface is PUBLIC: no login "
              "and no SSO")
        check("INTERNAL" in doc and "SURVEYS_ADMIN_PASSWORD" in doc,
              "the doc states the admin surface stays INTERNAL behind "
              "SURVEYS_ADMIN_* (suite-local credentials)")
        check("RemoteControl" in doc and "enable-rpc" in doc,
              "the doc documents the RemoteControl RPC seam "
              "(disabled by default, scripts/limesurvey-rpc.sh enable-rpc)")
        check("surveys-template.sh" in doc and "idempotent" in doc,
              "the doc documents the template script and its idempotence")
        check("surveys.<OPENSME_DOMAIN>" in doc,
              "the doc names the public respondent link shape "
              "(surveys.<OPENSME_DOMAIN>)")
        check("anonymized" in doc and "IP" in doc,
              "the doc documents IP anonymization (anonymized=Y — no "
              "respondent IPs stored on the public surface)")
    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("[Surveys](surveys.md)" in index,
          "docs/README.md indexes docs/surveys.md ([Surveys](surveys.md))")
    validation = VALIDATION.read_text() if VALIDATION.exists() else ""
    check("check_surveys.py" in validation,
          "docs/VALIDATION.md inventories check_surveys.py")
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_surveys.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists check_surveys.py")
    runner = RUNNER.read_text() if RUNNER.exists() else ""
    check("tests/00-static/check_surveys.py" in runner,
          "check_surveys.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing")
    mutations = MUTATIONS.read_text() if MUTATIONS.exists() else ""
    check("surveys-host-rule-unquoted" in mutations
          and "check_surveys.py" in mutations,
          "a mutation tooth targets check_surveys.py — the Host-quoting "
          "invariant would rot silently")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
