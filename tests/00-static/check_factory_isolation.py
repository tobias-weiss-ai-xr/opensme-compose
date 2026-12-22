#!/usr/bin/env python3
"""
tests/00-static/check_factory_isolation.py — P5-1 isolation guard.

check_factory_core.py proves ONE tenant render is well-formed; THIS guard
proves the per-customer compose model is actually ISOLATED — the pairwise
property a single render cannot show. It renders TWO fixture tenants
(`alpha`, `beta`) through `scripts/instance-factory.py --render` and
asserts they share ZERO mutable state:

  1. project    — COMPOSE_PROJECT_NAME (and the compose `name:`) is
                  disjoint: each tenant gets exactly its own subdomain and
                  never the other tenant's project (two tenants sharing a
                  host CT must never merge into one compose project).
  2. networks   — zero shared TENANT-OWNED network names. Any network name
                  present in both projects must be declared `external:
                  true` in both (the fleet-owned `traefik-web` edge net) —
                  tenants cannot collide on a docker-created network.
  3. volumes    — zero shared named-volume names (no storage crosstalk).
  4. containers — zero shared `container_name` values (unique on a host).
  5. host ports — zero host port bindings: no `ports:` key, no long-syntax
                  `published:`, no `network_mode: host` (raw host netns is
                  an implicit port binding — the fleet SFU `vc-livekit` is
                  fleet-owned and excluded from tenant renders).
  6. references — no tenant can reach another tenant's state: every
                  service volume/network reference resolves inside its OWN
                  project, and no volume/network name in one project
                  carries the other tenant's `<sub>-` prefix.

It keeps the sibling gate contract (check_factory_core.py): the doc stays
indexed, VALIDATION.md inventories the guard, run.py wires it, and a
mutation tooth targets it — a guard nobody runs, documents or can break
is decorative, not protective.

Usage:  python3 tests/00-static/check_factory_isolation.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

FACTORY = ROOT / "scripts" / "instance-factory.py"
DOC = ROOT / "docs" / "instance-factory.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

TENANTS = ("alpha", "beta")
TENANT_PARENT = "tenant.example.org"   # same parent for both — isolation
                                       # must hold even on one fleet domain


def read_text(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def _manifest(sub: str) -> dict:
    """Minimal valid manifest (schema: scripts/company.example.yml)."""
    return {
        "company": f"{sub.capitalize()} Example GmbH",
        "subdomain": sub,
        "tenant_parent": TENANT_PARENT,
        "seats": 3,
        "admins": [{"email": f"admin@{sub}.example"}],
    }


def _network_names(doc: dict, external: bool | None = None) -> set:
    """Network NAMEs in a tenant project; `external` filters by ownership."""
    out = set()
    for key, cfg in (doc.get("networks") or {}).items():
        cfg = cfg or {}
        if external is None or bool(cfg.get("external")) == external:
            out.add(str(cfg.get("name", key)))
    return out


def _volume_names(doc: dict) -> set:
    return {str((cfg or {}).get("name", key))
            for key, cfg in (doc.get("volumes") or {}).items()}


def _container_names(doc: dict) -> set:
    return {str(s.get("container_name"))
            for s in (doc.get("services") or {}).values()
            if s.get("container_name")}


def _svc_network_keys(doc: dict) -> set:
    keys = set()
    for svc in (doc.get("services") or {}).values():
        nets = svc.get("networks")
        if isinstance(nets, dict):
            keys |= {str(k) for k in nets}
        elif isinstance(nets, list):
            keys |= {str(k) for k in nets}
    return keys


def _svc_named_volume_keys(doc: dict) -> set:
    """Volume KEYS (short syntax source) a service references."""
    keys = set()
    for svc in (doc.get("services") or {}).values():
        for spec in svc.get("volumes") or []:
            if isinstance(spec, str):
                src = spec.split(":", 1)[0]
            elif isinstance(spec, dict):
                src = str(spec.get("source", ""))
            else:
                continue
            if src and not src.startswith(("/", ".", "$")):
                keys.add(src)
    return keys


def _host_bindings(doc: dict) -> list:
    """Host-port/netns bindings a tenant project must never declare."""
    found = []
    for name, svc in (doc.get("services") or {}).items():
        if svc.get("ports"):
            found.append(f"{name}: ports={svc['ports']}")
        for spec in svc.get("ports") or []:
            if isinstance(spec, dict) and "published" in spec:
                found.append(f"{name}: long-syntax published={spec['published']}")
        if str(svc.get("network_mode", "")) == "host":
            found.append(f"{name}: network_mode=host (implicit host ports)")
    return found


def _env_project(env_text: str) -> str | None:
    for line in env_text.splitlines():
        line = line.strip()
        if line.startswith("COMPOSE_PROJECT_NAME="):
            return line.split("=", 1)[1]
    return None


def _render(out: Path, sub: str, room: Result) -> dict | None:
    """--render one fixture tenant; returns the parsed compose project."""
    mdir = out / "manifests"
    mdir.mkdir(parents=True, exist_ok=True)
    mpath = mdir / f"{sub}.yml"
    mpath.write_text(yaml.safe_dump(_manifest(sub), sort_keys=False))
    proc = subprocess.run(
        [sys.executable, str(FACTORY), "--render", str(mpath),
         "--out", str(out)], capture_output=True, text=True, timeout=120,
        cwd=str(ROOT))
    tdir = out / sub
    if proc.returncode != 0 or not (tdir / "docker-compose.tenant.yml").is_file():
        room.fail(f"--render failed for tenant {sub!r} (rc={proc.returncode})")
        for ln in (proc.stdout + proc.stderr).strip().splitlines()[-6:]:
            room.info(f"    {ln}")
        return None
    room.ok(f"--render produced the {sub!r} tenant bundle "
            f"(docker-compose.tenant.yml + .env.{sub})")
    try:
        doc = yaml.safe_load((tdir / "docker-compose.tenant.yml").read_text())
    except yaml.YAMLError as exc:
        room.fail(f"{sub!r}: docker-compose.tenant.yml does not parse: {exc}")
        return None
    if not isinstance(doc, dict):
        room.fail(f"{sub!r}: docker-compose.tenant.yml is not a mapping")
        return None
    return doc


def main() -> int:
    room = Result("factory-isolation")
    room.header("Layer 0: P5-1 isolation guard — two tenants (alpha, beta) "
                "share ZERO mutable compose state")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    if not FACTORY.exists():
        room.fail("scripts/instance-factory.py missing (P5-1 factory core)")
        return 0 if room.summary() else 1

    with tempfile.TemporaryDirectory(prefix="factory-isolation-") as td:
        out = Path(td)
        docs: dict[str, dict] = {}
        envs: dict[str, str] = {}
        for sub in TENANTS:
            doc = _render(out, sub, room)
            if doc is None:
                return 0 if room.summary() else 1
            docs[sub] = doc
            envs[sub] = read_text(out / sub / f".env.{sub}")

        first, second = TENANTS
        d1, d2 = docs[first], docs[second]

        # ── 1. project identity: disjoint COMPOSE_PROJECT_NAME ─────────
        room.info("Check 1: compose project identity is disjoint per tenant")
        proj = {sub: docs[sub].get("name") for sub in TENANTS}
        envproj = {sub: _env_project(envs[sub]) for sub in TENANTS}
        check(proj[first] == first and proj[second] == second,
              f"compose `name:` is each tenant's own subdomain "
              f"({first} / {second})")
        check(envproj[first] == first and envproj[second] == second,
              f".env.<sub> sets COMPOSE_PROJECT_NAME=<sub> for both tenants "
              f"({envproj[first]!r} / {envproj[second]!r})")
        check(proj[first] != proj[second] and envproj[first] != envproj[second],
              "COMPOSE_PROJECT_NAME + compose `name:` are disjoint across "
              "tenants (no shared project)")
        check(f"COMPOSE_PROJECT_NAME={second}\n" not in envs[first]
              and f"COMPOSE_PROJECT_NAME={first}\n" not in envs[second],
              "no tenant env file claims the OTHER tenant's project")

        # ── 2. networks: zero shared tenant-owned names ────────────────
        room.info("Check 2: networks — zero shared tenant-owned names")
        own = {sub: _network_names(docs[sub], external=False)
               for sub in TENANTS}
        clash = sorted(own[first] & own[second])
        check(bool(own[first]) and bool(own[second]) and not clash,
              "zero shared TENANT-OWNED network names "
              f"({first}: {sorted(own[first])} | {second}: "
              f"{sorted(own[second])})")
        if clash:
            room.fail(f"shared tenant network names: {clash}")
        shared_all = (_network_names(d1) & _network_names(d2))
        ext = {sub: _network_names(docs[sub], external=True)
               for sub in TENANTS}
        check(shared_all <= (ext[first] & ext[second]),
              "any network name present in BOTH projects is the fleet-owned "
              f"external edge net {sorted(shared_all)} (declared "
              "`external: true` in both — docker never creates it twice)")
        if not shared_all <= (ext[first] & ext[second]):
            room.fail(f"non-external shared network names: "
                      f"{sorted(shared_all - (ext[first] & ext[second]))}")

        # ── 3. volumes: zero shared names ──────────────────────────────
        room.info("Check 3: named volumes — zero shared names")
        vols = {sub: _volume_names(docs[sub]) for sub in TENANTS}
        clash = sorted(vols[first] & vols[second])
        check(bool(vols[first]) and bool(vols[second]) and not clash,
              "zero shared named-volume names (no storage crosstalk)")
        if clash:
            room.fail(f"shared volume names: {clash}")

        # ── 4. container names: zero shared values ─────────────────────
        room.info("Check 4: container_name — zero shared values")
        conts = {sub: _container_names(docs[sub]) for sub in TENANTS}
        clash = sorted(conts[first] & conts[second])
        check(bool(conts[first]) and bool(conts[second]) and not clash,
              "zero shared container_name values (unique on a shared host CT)")
        if clash:
            room.fail(f"shared container names: {clash}")

        # ── 5. host ports: zero bindings in either project ─────────────
        room.info("Check 5: host port bindings — zero in either project")
        bound = {sub: _host_bindings(docs[sub]) for sub in TENANTS}
        check(not bound[first] and not bound[second],
              "no tenant project declares host ports (no `ports:`, no "
              "long-syntax `published:`, no `network_mode: host` — the "
              "fleet edge/SFU own the shared host)")
        for sub in TENANTS:
            if bound[sub]:
                room.fail(f"{sub}: host bindings present: {bound[sub]}")

        # ── 6. no cross-tenant references ──────────────────────────────
        room.info("Check 6: no tenant references the other tenant's "
                  "volumes/networks")
        for mine, theirs in ((first, second), (second, first)):
            doc = docs[mine]
            vol_keys = doc.get("volumes") or {}
            refs = _svc_named_volume_keys(doc)
            unknown = sorted(refs - set(vol_keys))
            check(not unknown,
                  f"{mine}: every named-volume reference resolves inside "
                  "its OWN project (no dangling/foreign storage)")
            if unknown:
                room.fail(f"{mine}: unresolved volume refs: {unknown}")
            wrong = sorted(k for k in refs
                           if str((vol_keys.get(k) or {}).get("name", k))
                           .startswith(f"{theirs}-"))
            check(not wrong,
                  f"{mine}: no service mounts a {theirs}- volume "
                  "(cross-tenant storage reference)")
            if wrong:
                room.fail(f"{mine}: cross-tenant volume refs: {wrong}")
            net_keys = doc.get("networks") or {}
            sk = _svc_network_keys(doc)
            unknown_n = sorted(sk - set(net_keys))
            check(not unknown_n,
                  f"{mine}: every service network key resolves inside its "
                  "OWN project (no foreign network join)")
            if unknown_n:
                room.fail(f"{mine}: unresolved network keys: {unknown_n}")
            wrong_n = sorted(k for k in sk
                             if str((net_keys.get(k) or {}).get("name", k))
                             .startswith(f"{theirs}-"))
            check(not wrong_n,
                  f"{mine}: no service joins a {theirs}- network")
            if wrong_n:
                room.fail(f"{mine}: cross-tenant network joins: {wrong_n}")
            leaked = sorted(n for n in _volume_names(doc) | own[mine]
                            if n.startswith(f"{theirs}-"))
            check(not leaked,
                  f"{mine}: no volume/network NAME carries the "
                  f"{theirs}- prefix (no other-tenant state in the bundle)")
            if leaked:
                room.fail(f"{mine}: other-tenant names: {leaked}")

    # ── 7. docs + wiring: doc indexed, inventory, runner, teeth ────────
    room.info("Check 7: docs/instance-factory.md indexed + guard wired + "
              "mutation teeth")
    doc = read_text(DOC)
    check(bool(doc), "docs/instance-factory.md exists")
    for token, why in (
        ("check_factory_isolation.py", "the doc names the isolation guard"),
        ("alpha", "the doc names the two fixture tenants (alpha)"),
        ("beta", "the doc names the two fixture tenants (beta)"),
        ("factory-tenant-net-name-unprefixed",
         "the doc names the network-disjointness tooth"),
        ("factory-host-netns-sfu-included",
         "the doc names the host-netns tooth"),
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
    check("check_factory_isolation.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_factory_isolation.py")
    check("Instance factory isolation" in validation,
          "docs/VALIDATION.md has the Instance factory isolation (P5-1) "
          "table row")
    runner = read_text(RUNNER)
    check("tests/00-static/check_factory_isolation.py" in runner,
          "check_factory_isolation.py wired into tests/run.py Layer 0 — a "
          "dead check guards nothing")
    mutations = read_text(MUTATIONS)
    check("check_factory_isolation.py" in mutations,
          "a mutation tooth targets check_factory_isolation.py — the "
          "two-tenant isolation invariant would rot silently")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
