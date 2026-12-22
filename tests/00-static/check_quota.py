#!/usr/bin/env python3
"""
tests/00-static/check_quota.py — P5-2 quota & metering gate.

Campaign P5-2 (quota/metering): every customer instance is sized by ONE
quota sheet computed OFFLINE from two inputs the operator already
maintains — the company manifest (`seats`) and the tier profile
(profiles/small.yml | profiles/medium.yml: `deploy.resources.limits` are
the per-service-class caps, `x-quota` carries seat_max + disk sizes).
scripts/factory-quota.py owns the tier→limits mapping and the sheet;
scripts/instance-factory.py imports it so the render and the sheet can
never disagree. This gate proves the wiring end to end, offline:

  R1 — `factory-quota.py --selftest` exits 0 (seat-cap ladder, sheet
       determinism, overlay shape, disk rows all hold).
  R2 — the RENDERED tenant compose carries the per-service-class resource
       limits verbatim (cpus AND memory for every tier-capped class the
       bundle runs) plus the `x-quota` provenance marker — the quota is
       enforced by the render, not by a runbook nobody executes. This is
       the assertion the mutation tooth flips red (drop the memory cap).
  R3 — seats from the manifest flow through: `opensme_seats` +
       `opensme_quota` (tier / seat_cap / disk) land in host_vars, the
       seat ladder re-tiers the render (seats above the small cap →
       medium limits), an over-cap manifest is FLAGGED, never clipped,
       and a manifest without seats defaults to the small tier.
  R4 — disk quota is set on the heavyweight data volumes
       (postgres-data, opencloud-data) with `<sub>-` prefixed names,
       sizes from the tier profile, mount target AT the volume `_data`
       path and loop + LVM provisioning variants (render-only runbook —
       the script never touches the host).
  R5 — no secrets in cleartext anywhere in the quota path: `.env.<sub>`
       keeps every `${VAR:?}` secret UNASSIGNED, host_vars carries names
       only, and the quota artifacts (sheet text / JSON / overlay
       fragment) carry sizing facts only — never admin e-mails, IBAN,
       invoice footer or secret-shaped key/value pairs.
  R6 — wiring: tests/run.py Layer 0, docs/VALIDATION.md row + fence,
       docs/quota-metering.md (indexed in docs/README.md), and a
       MUTATIONS tooth that flips the rendered memory cap red.

Usage:  python3 tests/00-static/check_quota.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

QUOTA = ROOT / "scripts" / "factory-quota.py"
FACTORY = ROOT / "scripts" / "instance-factory.py"
MANIFEST = ROOT / "scripts" / "company.example.yml"
DOC = ROOT / "docs" / "quota-metering.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

SECRET_KEY_RE = re.compile(r"(PASSWORD|SECRET|TOKEN|_KEY)$")
SECRET_ASSIGN_RE = re.compile(
    r"^\s*[A-Za-z_]*(password|secret|token|api_?key)[A-Za-z_]*\s*[:=]\s*\S",
    re.IGNORECASE)


def read_text(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def _load_module(path: Path, name: str):
    """Import a dash-named repo script (importlib seam)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:  # pragma: no cover - layout change
        raise RuntimeError(f"{path.name} not found")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def render(manifest: Path, out: Path) -> Path:
    """Render ONE tenant bundle via the factory CLI (the operator path)."""
    out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(FACTORY), "--render", str(manifest),
         "--out", str(out)], capture_output=True, text=True, timeout=120,
        cwd=str(ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"instance-factory --render failed: "
                           f"{(proc.stdout + proc.stderr).strip()[-400:]}")
    return out


def write_manifest(root: Path, m: dict) -> str:
    """A throwaway manifest file (gate fixtures)."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{m['subdomain']}.yml"
    path.write_text(yaml.safe_dump(m, sort_keys=False), encoding="utf-8")
    return str(path)


def main() -> int:
    room = Result("quota-metering")
    room.header("Layer 0: P5-2 quota & metering gate (manifest seats → tier "
                "caps + per-service-class limits + disk quota, render-only)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    if not QUOTA.exists() or not FACTORY.exists():
        room.fail("scripts/factory-quota.py + scripts/instance-factory.py "
                  "missing (P5-2 quota wiring)")
        return 0 if room.summary() else 1

    fq = _load_module(QUOTA, "factory_quota_gate")

    # ── 1. the quota sheet's own offline selftest must stay green ──────
    room.info("Check 1: scripts/factory-quota.py --selftest (offline)")
    proc = subprocess.run([sys.executable, str(QUOTA), "--selftest"],
                          capture_output=True, text=True, timeout=120,
                          cwd=str(ROOT))
    check(proc.returncode == 0,
          "factory-quota.py --selftest exits 0 (seat-cap ladder, limits "
          "round-trip, overlay shape, disk rows)")
    if proc.returncode != 0:
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-12:]
        for ln in tail:
            room.info(f"  selftest: {ln}")

    # ── 2..5 render the fixture tenant and prove the quota invariants ──
    fq_manifest = fq.load_manifest(str(MANIFEST))
    sub = fq_manifest["subdomain"]
    with tempfile.TemporaryDirectory(prefix="quota-gate-") as td:
        root = Path(td)
        try:
            tdir = render(MANIFEST, root) / sub
        except RuntimeError as exc:
            room.fail(str(exc))
            return 0 if room.summary() else 1

        compose_path = tdir / "docker-compose.tenant.yml"
        env_path = tdir / f".env.{sub}"
        hv_path = tdir / "host_vars" / f"{sub}.yaml"
        for f, why in (
            (compose_path, "docker-compose.tenant.yml rendered"),
            (env_path, f".env.{sub} rendered"),
            (hv_path, f"host_vars/{sub}.yaml rendered"),
        ):
            check(f.exists(), why)

        compose = yaml.safe_load(read_text(compose_path)) or {}
        hv = yaml.safe_load(read_text(hv_path)) or {}
        env_text = read_text(env_path)
        plan = fq.quota_plan(fq_manifest)
        limits = plan["services"]

        # ── 2. rendered compose carries the per-service-class limits ───
        room.info("Check 2: rendered compose carries the tier resource "
                  "limits (cpus + memory, per service class)")
        bad = fq.assert_compose(compose, plan)
        check(not bad, "factory-quota.assert_compose: rendered limits == "
              f"tier '{plan['tier']}' limits on every capped class"
              + ("; ".join(bad) if bad else ""))
        run_capped = sorted(n for n in limits if n in (compose.get("services")
                                                       or {}))
        check(bool(run_capped),
              "the tenant bundle actually runs tier-capped service classes "
              f"({len(run_capped)}: {', '.join(run_capped[:5])}…)")
        for name in run_capped:
            lim = (((compose["services"][name] or {}).get("deploy") or {})
                   .get("resources") or {}).get("limits") or {}
            check(bool(lim.get("cpus")) and bool(lim.get("memory")),
                  f"{name}: rendered deploy.resources.limits carries BOTH "
                  f"cpus and memory (got {lim or 'nothing'})")
        marker = compose.get("x-quota") or {}
        check(marker.get("tier") == plan["tier"]
              and marker.get("seat_cap") == plan["seat_cap"]
              and marker.get("seats") == plan["seats"],
              "the compose x-quota marker matches the sheet "
              f"(tier/seats/cap: {marker})")

        # ── 3. seats flow: manifest → host_vars quota block + ladder ──
        room.info("Check 3: seats from the manifest flow into host_vars "
                  "opensme_quota (tier / seat_cap / disk)")
        check(hv.get("opensme_seats") == fq_manifest.get("seats"),
              f"host_vars opensme_seats == manifest seats "
              f"({fq_manifest.get('seats')})")
        q = hv.get("opensme_quota") or {}
        check(q.get("tier") == plan["tier"]
              and q.get("seat_cap") == fq.seat_max(plan["tier"]),
              "host_vars opensme_quota names the tier + seat cap "
              f"({q.get('tier')}/{q.get('seat_cap')})")
        over = fq.quota_plan(dict(fq_manifest, seats=10 ** 6))
        check(over["seats_fit"] is False
              and over["tier"] == list(fq.TIERS)[-1],
              "a manifest above every cap is FLAGGED (seats_fit False), "
              "never silently clipped or stretched")
        check(fq.tier_for_seats(None) == fq.DEFAULT_TIER,
              "a manifest without seats defaults to the small tier")

        # the ladder re-tiers the RENDER, not just the sheet
        m_med = dict(fq_manifest, seats=fq.seat_max("small") + 1)
        plan_med = fq.quota_plan(m_med)
        try:
            tdir_med = render(Path(write_manifest(root / "medium", m_med)),
                              root / "medium") / sub
            compose_med = yaml.safe_load(
                read_text(tdir_med / "docker-compose.tenant.yml")) or {}
            hv_med = yaml.safe_load(
                read_text(tdir_med / "host_vars" / f"{sub}.yaml")) or {}
        except RuntimeError as exc:
            room.fail(str(exc))
            return 0 if room.summary() else 1
        check(plan_med["tier"] == "medium"
              and plan_med["services"]["postgres"] == {"cpus": "4",
                                                       "memory": "4G"},
              "seats above the small cap map the SHEET to the medium tier "
              "(postgres 4 CPUs / 4G)")
        check((((compose_med.get("services") or {}).get("postgres") or {})
               .get("deploy") or {}).get("resources", {}).get("limits")
              == {"cpus": "4", "memory": "4G"},
              "the medium-tier RENDER carries the medium limits (postgres "
              "4 CPUs / 4G)")
        check(not fq.assert_compose(compose_med, plan_med),
              "assert_compose is clean on the medium-tier render too")
        q_med = hv_med.get("opensme_quota") or {}
        check(q_med.get("tier") == "medium"
              and q_med.get("seat_cap") == fq.seat_max("medium"),
              "the medium render's host_vars quota block follows the ladder "
              f"({q_med.get('tier')}/{q_med.get('seat_cap')})")

        # ── 4. disk quota on the heavyweight data volumes ──────────────
        room.info("Check 4: disk quota rows for postgres-data + "
                  "opencloud-data (loop + LVM, render-only)")
        rows = {r["volume"]: r for r in plan["disk"]}
        want = {f"{sub}-{v}" for v in fq.DISK_VOLUMES}
        check(set(rows) == want,
              f"disk quota covers exactly the {len(fq.DISK_VOLUMES)} "
              "heavyweight data volumes, <sub>-prefixed "
              f"(got {sorted(rows)})")
        tier_disk = (fq.tier_cfg(plan["tier"]).get("disk") or {})
        for name, row in sorted(rows.items()):
            check(row["size"] == tier_disk.get(row["volume"].split("-", 1)[1]),
                  f"{name}: size {row['size']} comes from the tier profile "
                  "x-quota block")
            check(row["target"] == f"{fq.DOCKER_VOL_ROOT}/{name}/_data",
                  f"{name}: mount target is AT the volume _data path "
                  f"({row['target']})")
            check(name in json.dumps(hv.get("opensme_quota") or {}),
                  f"{name}: the host_vars quota block carries the size so "
                  "the opensme_suite role can provision it")
            check(any("docker volume create" in c for c in row["loop"])
                  and any("truncate -s" in c for c in row["loop"]),
                  f"{name}: loop-image provisioning variant present")
            check(any("lvcreate" in c for c in row["lvm"])
                  and fq.LVM_VG in " ".join(row["lvm"]),
                  f"{name}: LVM provisioning variant present "
                  f"(vg {fq.LVM_VG})")
        pg_ref = ((compose.get("volumes") or {}).get("postgres-data") or {})
        check(pg_ref.get("name") == f"{sub}-postgres-data",
              "the rendered compose mounts the quota'd volume under its "
              f"<sub>-prefixed name ({pg_ref.get('name')})")
        med_disk = {r["volume"]: r["size"] for r in plan_med["disk"]}
        check(med_disk[f"{sub}-opencloud-data"] != rows[f"{sub}-opencloud-data"]["size"],
              "disk sizes come from the tier profile (medium ≠ small)")

        # ── 5. no secrets in cleartext anywhere in the quota path ──────
        room.info("Check 5: no cleartext secrets — .env unassigned guards, "
                  "host_vars names-only, sheet carries sizing facts only")
        active = {}
        for line in env_text.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                active[k] = v
        leaked = [k for k, v in active.items() if SECRET_KEY_RE.search(k) and v]
        check(not leaked,
              f".env.{sub} keeps every PASSWORD/SECRET/TOKEN/KEY var "
              f"UNASSIGNED (referenced, never embedded)"
              + (f" — leaked: {leaked}" if leaked else ""))
        required = sorted(set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*):\?",
                                         read_text(compose_path))))
        check(bool(required) and not [s for s in required if s in active],
              "the ${VAR:?} secret guards stay unassigned in .env.<sub> "
              "(docker compose up fails loudly until the operator "
              "provides them)")
        check(not any(SECRET_KEY_RE.search(str(k)) and v
                      for k, v in hv.items()),
              "host_vars carries no secret VALUES (opensme_secrets_required "
              "names only)")
        check(all(re.fullmatch(r"[A-Z_][A-Z0-9_]*", s)
                  for s in hv.get("opensme_secrets_required") or []),
              "opensme_secrets_required lists env var NAMES only (no "
              "key=value pairs)")
        # the quota ARTIFACTS (sheet text / JSON / overlay) are review
        # artifacts that leave the repo — they must carry sizing facts
        # only, never commercial identity or credential-shaped values.
        sheet_text = fq.quota_text(plan)
        sheet_json = json.dumps(plan, ensure_ascii=False)
        overlay = fq.overlay_text(plan)
        artifacts = {"sheet": sheet_text, "sheet-json": sheet_json,
                     "overlay": overlay}
        pii = [fq_manifest.get("invoice", {}).get("iban"),
               (fq_manifest.get("invoice") or {}).get("footer")]
        pii += [a.get("email") for a in fq_manifest.get("admins", [])]
        pii += [u.get("email") for u in fq_manifest.get("users", [])]
        pii = [p for p in pii if p]
        for label, art in artifacts.items():
            hits = [p for p in pii if p in art]
            check(not hits,
                  f"{label}: carries sizing facts only — no IBAN, invoice "
                  "footer, admin/user e-mail"
                  + (f" — leaked: {hits}" if hits else ""))
            leaks = [ln.strip() for ln in art.splitlines()
                     if SECRET_ASSIGN_RE.match(ln)]
            check(not leaks,
                  f"{label}: no secret-shaped key/value pair"
                  + (f" — leaked: {leaks[:2]}" if leaks else ""))
        check(fq_manifest["company"] in sheet_text,
              "the sheet names the org + tenant (identity, not secrets)")

    # ── 6. wiring: docs/quota-metering.md, index, VALIDATION, runner, tooth ─
    room.info("Check 6: wiring — docs/quota-metering.md indexed, VALIDATION "
              "row + fence, run.py Layer 0, mutation tooth")
    doc = read_text(DOC)
    check(bool(doc), "docs/quota-metering.md exists")
    for token, why in (
        ("scripts/factory-quota.py", "the doc names the quota sheet script"),
        ("seats", "the doc pins the manifest seats as the commercial input"),
        ("x-quota", "the doc names the profile x-quota sizing block"),
        ("seat_max", "the doc names the seat ceiling knob"),
        ("deploy.resources.limits", "the doc names the per-service-class "
         "cap mechanism"),
        ("docker-compose.quota.yml", "the doc names the overlay fragment"),
        ("opensme_quota", "the doc names the host_vars quota block"),
        ("postgres-data", "the doc names the postgres data volume quota"),
        ("opencloud-data", "the doc names the opencloud data volume quota"),
        ("loop", "the doc carries the loop-image provisioning variant"),
        ("LVM", "the doc carries the LVM provisioning variant"),
        ("render-always/publish-never", "the doc states the zero-side-effect "
         "contract"),
        ("--selftest", "the doc points at the offline selftest"),
        ("check_quota.py", "the doc names the gate that enforces it"),
        ("quota-memory-limit-dropped", "the doc names the mutation tooth"),
    ):
        check(token in doc, f"docs/quota-metering.md: {why}")

    index = read_text(DOC_INDEX)
    check("quota-metering.md" in index,
          "docs/README.md indexes docs/quota-metering.md (docs-as-contract)")
    validation = read_text(VALIDATION)
    check("check_quota.py" in validation,
          "docs/VALIDATION.md inventories check_quota.py")
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_quota.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists check_quota.py")
    check("Quota" in validation,
          "docs/VALIDATION.md has the Quota & metering (P5-2) table row")
    runner = read_text(RUNNER)
    check("tests/00-static/check_quota.py" in runner,
          "check_quota.py wired into tests/run.py Layer 0 — a dead check "
          "guards nothing")
    mutations = read_text(MUTATIONS)
    check("check_quota.py" in mutations,
          "a mutation tooth targets check_quota.py — the rendered memory "
          "cap would rot silently")
    cm = _load_module(MUTATIONS, "check_mutations_quota_gate")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_quota.py"]
    check(len(teeth) == 1,
          "exactly one MUTATIONS entry targets check_quota.py")
    if teeth:
        tooth = teeth[0]
        check(tooth.get("file") == "scripts/instance-factory.py"
              and "memory" in tooth.get("new", "")
              and 'res["limits"] = dict(tier_limits[name])' in tooth.get("old", ""),
              "the tooth drops the memory cap from the factory's rendered "
              "limits (scripts/instance-factory.py)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
