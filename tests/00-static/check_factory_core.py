#!/usr/bin/env python3
"""
tests/00-static/check_factory_core.py — P5-1 instance-factory gate.

Campaign P5-1 (per-customer instances): scripts/instance-factory.py turns
one company manifest (schema: scripts/company.example.yml) into ONE
SELF-CONTAINED docker-compose project per customer — isolation lives at
the compose-project level (customers may share a host CT):

  1. project     — COMPOSE_PROJECT_NAME = <sub> (the compose `name:` too);
                   the fleet edge services (built-in traefik pair) are
                   dropped — the fleet traefik fronts every tenant.
  2. prefixing   — tenant-owned docker networks, named volumes and
                   container_names are ALL `<sub>-` prefixed. NO unprefixed
                   shared name may survive: two tenants on one host must
                   never collide on a name or mount each other's storage
                   (the fleet edge network `traefik-web` stays shared
                   external BY DESIGN — it is fleet-owned).
  3. secrets     — .env.<sub> NEVER embeds a cleartext secret: every
                   `${VAR:?}`-guarded secret stays unassigned (a comment
                   hint only), so `docker compose up` fails loudly until
                   the operator provides it in the environment.
  4. tiles       — the tile URLs point at the TENANT zone
                   (<role>.<sub>.<tenant_parent>, single source:
                   bootstrap-company.tile_overlay — never a fleet default).
  5. host_vars   — host_vars/<sub>.yaml is valid YAML (ansible stub for
                   the opensme_suite role) naming the project and carrying
                   names-only secrets list.

The factory keeps `--selftest` (offline fixture render + invariants); this
gate runs it AND re-proves the core invariants independently by rendering
the fixture tenant into a throwaway dir — a factory regression must flip
THIS check red, not only the factory's own selftest.

Usage:  python3 tests/00-static/check_factory_core.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import importlib.util
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

FACTORY = ROOT / "scripts" / "instance-factory.py"
MANIFEST = ROOT / "scripts" / "company.example.yml"
DOC = ROOT / "docs" / "instance-factory.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

RFC1918 = re.compile(
    r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b")
SECRET_KEY_RE = re.compile(r"(PASSWORD|SECRET|TOKEN|_KEY)$")
REQUIRED_SECRET_RE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*):\?")


def read_text(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def main() -> int:
    room = Result("factory-core")
    room.header("Layer 0: P5-1 instance-factory gate (per-customer compose "
                "projects: <sub> prefixing + secretless env + host_vars)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    if not FACTORY.exists():
        room.fail("scripts/instance-factory.py missing (P5-1 factory core)")
        return 0 if room.summary() else 1

    # ── 1. the factory's own offline selftest must stay green ───────────
    room.info("Check 1: scripts/instance-factory.py --selftest (offline)")
    proc = subprocess.run([sys.executable, str(FACTORY), "--selftest"],
                          capture_output=True, text=True, timeout=120,
                          cwd=str(ROOT))
    check(proc.returncode == 0,
          "instance-factory.py --selftest exits 0 (all isolation "
          "invariants hold)")
    if proc.returncode != 0:
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-12:]
        for ln in tail:
            room.info(f"  selftest: {ln}")

    # ── 2. render the fixture tenant into a throwaway dir ───────────────
    room.info("Check 2: fixture render (company.example.yml → tenants/)")
    bc_spec = importlib.util.spec_from_file_location(
        "bootstrap_company", str(ROOT / "scripts" / "bootstrap-company.py"))
    bc = importlib.util.module_from_spec(bc_spec)
    bc_spec.loader.exec_module(bc)
    m = bc.load(str(MANIFEST))
    sub = m["subdomain"]
    parent = m.get("tenant_parent", "opensme.graphwiz.ai")
    base = f"{sub}.{parent}"

    with tempfile.TemporaryDirectory(prefix="factory-gate-") as td:
        tdir = Path(td) / sub
        proc = subprocess.run(
            [sys.executable, str(FACTORY), "--render", str(MANIFEST),
             "--out", td], capture_output=True, text=True, timeout=120,
            cwd=str(ROOT))
        check(proc.returncode == 0 and tdir.is_dir(),
              f"--render produces the self-contained bundle <out>/{sub}/")

        compose_path = tdir / "docker-compose.tenant.yml"
        env_path = tdir / f".env.{sub}"
        hv_path = tdir / "host_vars" / f"{sub}.yaml"
        for f, why in (
            (compose_path, "docker-compose.tenant.yml rendered"),
            (env_path, f".env.{sub} rendered"),
            (hv_path, f"host_vars/{sub}.yaml rendered"),
            (tdir / "postgres-init", "postgres-init/ copied in "
             "(tenant dir boots standalone)"),
        ):
            check(f.exists(), why)

        compose = {}
        try:
            compose = yaml.safe_load(read_text(compose_path)) or {}
        except yaml.YAMLError as exc:
            room.fail(f"docker-compose.tenant.yml does not parse: {exc}")
        env_text = read_text(env_path)
        hv_text = read_text(hv_path)
        try:
            hv = yaml.safe_load(hv_text) or {}
            hv_ok = True
        except yaml.YAMLError as exc:
            hv_ok = False
            hv = {}
            room.fail(f"host_vars/{sub}.yaml is not valid YAML: {exc}")

        # active env lines (comments never assign a value)
        active = {}
        for line in env_text.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                active[k] = v

        # ── 3. project identity ─────────────────────────────────────────
        room.info("Check 3: compose project identity (COMPOSE_PROJECT_NAME)")
        check(compose.get("name") == sub,
              f"compose `name:` is the subdomain ({sub})")
        check(active.get("COMPOSE_PROJECT_NAME") == sub,
              f".env.{sub} sets COMPOSE_PROJECT_NAME={sub}")
        check(active.get("OPENSME_TENANT_BASE") == base,
              f".env.{sub} pins the tenant base {base}")
        check("traefik-docker-proxy" not in compose.get("services", {})
              and "traefik" not in compose.get("services", {}),
              "the fleet edge pair is dropped (the fleet traefik fronts "
              "every tenant)")

        # ── 4. <sub>- prefixing: no unprefixed shared names ─────────────
        room.info("Check 4: <sub>- prefix on networks/volumes/containers")
        bad_cont = {n: s.get("container_name")
                    for n, s in (compose.get("services") or {}).items()
                    if not str(s.get("container_name", "")).startswith(
                        f"{sub}-")}
        check(not bad_cont,
              "every container_name is <sub>-prefixed (unique on a "
              "shared host CT)")
        if bad_cont:
            room.fail(f"unprefixed container names: {bad_cont}")
        nets = compose.get("networks") or {}
        stray_nets = {k: (v or {}).get("name") for k, v in nets.items()
                      if not (v or {}).get("external")
                      and not str((v or {}).get("name", "")).startswith(
                          f"{sub}-")}
        check(bool(nets) and not stray_nets,
              "every tenant-OWNED network is <sub>-prefixed (external "
              "fleet nets are shared by design)")
        if stray_nets:
            room.fail(f"unprefixed tenant networks: {stray_nets}")
        vols = compose.get("volumes") or {}
        stray_vols = {k: (v or {}).get("name") for k, v in vols.items()
                      if not str((v or {}).get("name", "")).startswith(
                          f"{sub}-")}
        check(bool(vols) and not stray_vols,
              "every named volume is <sub>-prefixed (no storage "
              "crosstalk between tenants on one host)")
        if stray_vols:
            room.fail(f"unprefixed volumes: {stray_vols}")

        # ── 4b. pull-only tenant bundles (no build contexts) ────────────
        room.info("Check 4b: pull-only bundle (no build:, pullable images)")
        builds = {n: s.get("build")
                  for n, s in (compose.get("services") or {}).items()
                  if s.get("build")}
        check(not builds,
              "no rendered service carries a build: context — tenant "
              "bundles are PULL-ONLY (a tenant host has no openSME "
              "checkout and often no builder at all)")
        if builds:
            room.fail(f"build-carrying services in the bundle: {list(builds)}")
        noimg = [n for n, s in (compose.get("services") or {}).items()
                 if not s.get("image")]
        check(not noimg,
              "every rendered service pins image: (compose must never "
              "derive an untagged project-local image for a tenant)")
        if noimg:
            room.fail(f"services without image pin: {noimg}")
        check("events-gateway" not in (compose.get("services") or {}),
              "events-gateway stays out of tenant bundles (opt-in fleet "
              "feature, not tenant material)")
        # version coherence: the factory's pinned tenant refs must exist
        # in the artifacts CI actually publishes.
        factory_src = read_text(FACTORY)
        check("opensme-compose/portal:0.1.0" in factory_src
              and "opensme-compose/portal-web:0.1.0" in factory_src
              and "opensme-compose/web:0.1.0" in factory_src,
              "factory pins the ghcr.io/.../opensme-compose/{portal,"
              "portal-web,web} refs for the pull-only bundle")
        portal_nix = read_text(ROOT / "nix" / "portal.nix")
        check('version = "0.1.0"' in portal_nix,
              "nix/portal.nix publishes portal 0.1.0 (matches the "
              "factory's tenant pin)")
        wf = read_text(ROOT / ".github/workflows/nix-images.yml")
        check("-f images/web/Dockerfile" in wf
              and "IMAGE_OWNER/web:$web_tag" in wf
              and "-f portal/web/Dockerfile" in wf
              and "IMAGE_OWNER/portal-web:$portal_web_tag" in wf,
              "nix-images.yml builds web + portal-web from the repo "
              "Dockerfiles (the tenant pull-only tier)")
        check('version = "0.1.0"' in read_text(ROOT / "images" / "web" / "Cargo.toml")
              and '"version": "0.1.0"' in read_text(
                  ROOT / "portal" / "web" / "package.json"),
              "images/web Cargo.toml + portal/web package.json publish "
              "version 0.1.0 (matches the factory's tenant pins)")
        check((tdir / "scripts" / "broadcast-fanout.sh").is_file(),
              "broadcast-fanout.sh ships inside the bundle (portal-web's "
              "source-relative bind resolves in-bundle by default)")

        # ── 5. secrets are referenced, never embedded ───────────────────
        room.info("Check 5: .env.<sub> carries NO cleartext secrets")
        leaked = [k for k, v in active.items()
                  if SECRET_KEY_RE.search(k) and v]
        check(not leaked,
              "no PASSWORD/SECRET/TOKEN/KEY variable has a value in "
              f".env.{sub} (referenced, never embedded)")
        if leaked:
            room.fail(f"cleartext secrets in .env.{sub}: {leaked}")
        compose_text = read_text(compose_path)
        required = sorted(set(REQUIRED_SECRET_RE.findall(compose_text)))
        check(bool(required),
              "the tenant compose keeps ${VAR:?} guards (fails loudly "
              "until the operator provides the secrets)")
        assigned = [s for s in required if s in active]
        check(not assigned,
              "required secrets stay UNASSIGNED in .env.<sub> (comment "
              "hints only)")
        check(all(f"#   {s}" in env_text for s in required),
              ".env.<sub> names every required secret as a hint comment")

        # ── 6. tile URLs point at the TENANT zone ───────────────────────
        room.info("Check 6: tile URLs resolve inside <sub>.<tenant_parent>")
        overlay = dict(kv.split("=", 1) for kv in bc.tile_overlay(m))
        check(bool(overlay) and all(v in env_text for v in overlay.values()),
              "every tile_overlay URL is rendered verbatim (single "
              "source: bootstrap-company.tile_overlay)")
        url_hosts = {k: urlparse(v).hostname
                     for k, v in active.items() if k.endswith("_URL")
                     and v.startswith("https://")}
        bad_tiles = {k: h for k, h in url_hosts.items()
                     if not str(h).endswith(f".{base}")}
        check(url_hosts and not bad_tiles,
              f"every *_URL host lives under {base} (never a fleet "
              "default zone)")
        if bad_tiles:
            room.fail(f"tile URLs outside the tenant zone: {bad_tiles}")
        check(urlparse(overlay.get("PORTAL_URL", "")).hostname
              == f"home.{base}",
              f"PORTAL_URL points at home.{base} (portal tile)")

        # ── 7. host_vars stub is valid YAML and names the project ──────
        room.info("Check 7: ansible host_vars stub (valid YAML)")
        check(hv_ok and bool(hv),
              f"host_vars/{sub}.yaml parses as YAML (opensme_suite role "
              "stub)")
        check(hv.get("opensme_compose_project") == sub
              and hv.get("opensme_instance_subdomain") == sub,
              "host_vars names the compose project + subdomain")
        check(not any(SECRET_KEY_RE.search(str(k)) and v
                      for k, v in hv.items()),
              "host_vars carries no secret VALUES (names only)")

    # ── 8. docs + wiring: instance-factory.md, index, inventory, teeth ──
    room.info("Check 8: docs/instance-factory.md indexed + gate wired + "
              "mutation tooth")
    doc = read_text(DOC)
    check(bool(doc), "docs/instance-factory.md exists")
    for token, why in (
        ("scripts/instance-factory.py", "the doc names the factory"),
        ("company.example.yml", "the doc names the manifest schema"),
        ("COMPOSE_PROJECT_NAME", "the doc pins the project identity"),
        ("<sub>-", "the doc states the <sub>- prefix discipline"),
        ("docker-compose.tenant.yml", "the doc names the rendered compose"),
        (".env.", "the doc names the tenant env file"),
        ("host_vars", "the doc names the ansible stub"),
        ("traefik-web", "the doc names the fleet edge network"),
        ("postgres-init", "the doc notes the self-contained tenant dir"),
        ("OPENSME_SOURCE_DIR", "the doc documents the suite-checkout seam"),
        ("byte-identical", "the doc states the determinism contract"),
        ("--selftest", "the doc points at the offline selftest"),
        ("check_factory_core.py", "the doc names the gate that enforces it"),
        ("factory-volume-prefix-dropped",
         "the doc names the mutation tooth"),
    ):
        check(token in doc, f"docs/instance-factory.md: {why}")
    check(not RFC1918.search(doc),
          "no RFC1918 literals in docs/instance-factory.md (not even in "
          "comments)")

    index = read_text(DOC_INDEX)
    check("instance-factory.md" in index,
          "docs/README.md indexes docs/instance-factory.md "
          "(docs-as-contract)")
    validation = read_text(VALIDATION)
    check("check_factory_core.py" in validation,
          "docs/VALIDATION.md inventories check_factory_core.py")
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_factory_core.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_factory_core.py")
    check("Instance factory" in validation,
          "docs/VALIDATION.md has the Instance factory (P5-1) table row")
    runner = read_text(RUNNER)
    check("tests/00-static/check_factory_core.py" in runner,
          "check_factory_core.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing")
    mutations = read_text(MUTATIONS)
    check("check_factory_core.py" in mutations,
          "a mutation tooth targets check_factory_core.py — the "
          "<sub>- prefix invariant would rot silently")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
