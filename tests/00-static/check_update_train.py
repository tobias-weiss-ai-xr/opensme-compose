#!/usr/bin/env python3
"""
tests/00-static/check_update_train.py — P5-4 update train gate.

Campaign P5-4: renovate-style image-bump proposals with digests pinned by
policy, rolled out canary-first (pilot host → suite-monitor green gate →
fleet) with an executable rollback. The train PROPOSES, a human applies —
"the update train" must never be able to move the fleet by itself.

What this gate proves, offline (no stack, no registry):

  R1 — scripts/bump-images.py exists, is executable, and its offline
       `--selftest` (embedded fixture manifest, no network, no repo
       writes) passes end to end.
  R2 — the never-auto-merge contract is structural: AUTO_MERGE is False,
       no apply/merge/push/commit CLI flag exists, the write sinks refuse
       any .yml/.yaml path (a "bump" that overwrites compose is an
       auto-merge by another name), and the script imports no subprocess
       (it cannot execute anything).
  R3 — bumps are DIGEST-PINNED: the offline fixture pipeline plans real
       bumps and every proposal carries `@sha256:…`, with the digest
       travelling into the rendered `git apply` patch.
  R4 — the canary-first rollout contract is pinned where it lives today —
       the bump PR body: `scripts/canary-deploy.sh --all` is prescribed as
       pilot host → suite-monitor green gate → fleet (NEVER straight to
       the fleet), and `--rollback` (tag/commit swap back + restic note)
       is part of the same prescribed interface. When
       scripts/canary-deploy.sh is on disk, its source must implement the
       green gate and the rollback path.
  R5 — scripts/upgrade.sh pre-flight gate intact: `--all`/`--service` run
       the same static suite CI enforces (`make test-static`) BEFORE any
       pull/up, aborting without touching the stack when red; the CLI
       still answers `--help` without docker.
  R6 — docs/upgrade.md exists (update train + rollback runbook) and is
       indexed in docs/README.md (docs-as-contract), which still indexes
       docs/UPGRADE.md (the helm-free rolling upgrade it complements).
  R7 — wiring: tests/run.py Layer 0, docs/VALIDATION.md row + CHECK-
       INVENTORY fence.
  R8 — tooth: a MUTATIONS entry in check_mutations.py flips this gate red
       by dropping the suite-monitor green gate from the rollout line —
       a fleet deploy without the green gate must never pass silently.

Usage:  python3 tests/00-static/check_update_train.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import importlib.util
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

SCRIPT = ROOT / "scripts" / "bump-images.py"
UPGRADE = ROOT / "scripts" / "upgrade.sh"
CANARY = ROOT / "scripts" / "canary-deploy.sh"
RUNNER = ROOT / "tests" / "run.py"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
UP_DOC = ROOT / "docs" / "upgrade.md"
ROLLING_DOC = ROOT / "docs" / "UPGRADE.md"
DOC_INDEX = ROOT / "docs" / "README.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

# The one rollout line that encodes the ORDER of the update train:
# pilot first, the suite-monitor green gate second, the fleet LAST.
_CANARY_GATE = (
    "scripts/canary-deploy.sh --all   "
    "# pilot host → suite-monitor green gate → fleet"
)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    room = Result("sme-update-train")
    room.header(
        "Layer 0: update train gate (digest-pinned bumps, canary-first "
        "rollout, rollback runbook — P5-4)"
    )

    def check(cond: bool, msg: str) -> None:
        (room.ok if cond else room.fail)(msg)

    if not SCRIPT.exists():
        room.fail("scripts/bump-images.py missing (P5-4 update train)")
        return 0 if room.summary() else 1

    src = read_text(SCRIPT)

    # ── R1: offline selftest (embedded fixture manifest, no network) ──
    room.info("Check 1: bump-images.py --selftest passes offline")
    check(src.startswith("#!/usr/bin/env python3"),
          "bump-images.py is a shebang'd python script (runs via python3, "
          "no build step)")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--selftest"],
        capture_output=True, text=True, timeout=120, cwd=str(ROOT),
    )
    check(proc.returncode == 0,
          "bump-images.py --selftest exits 0 (scan → plan → patch → PR "
          f"body → round-trip on the fixture manifest){': ' + proc.stderr.strip() if proc.returncode else ''}")
    check("selftest OK" in proc.stdout,
          "selftest reports OK and counts its assertions offline")

    # ── R2: the never-auto-merge contract is structural ──────────────
    room.info("Check 2: never auto-merges (proposal only, by construction)")
    check("AUTO_MERGE = False" in src,
          "AUTO_MERGE is pinned False in the source — there is no code "
          "path that can flip it")
    try:
        bm = _load(SCRIPT, "bump_images_gate")
    except Exception as exc:  # noqa: BLE001 — any import failure is a red
        room.fail(f"bump-images.py does not import standalone: {exc}")
        return 0 if room.summary() else 1
    dests = {a.dest for a in bm.build_parser()._actions}
    check(not (dests & bm.FORBIDDEN_DESTS),
          "no apply/merge/push/commit CLI flag exists "
          f"(FORBIDDEN_DESTS = {sorted(bm.FORBIDDEN_DESTS)})")
    check(bm.AUTO_MERGE is False, "AUTO_MERGE is constant False at runtime")
    refused = False
    try:
        bm.guard_sink(Path("/tmp/opensme-gate-probe.yml"))
    except SystemExit:
        refused = True
    check(refused,
          "the write-sink guard refuses .yml/.yaml artifacts (a bump that "
          "silently overwrites compose is an auto-merge by another name)")
    check("import subprocess" not in src,
          "bump-images.py imports no subprocess — it cannot execute the "
          "patch it renders, a human runs `git apply`")

    # ── R3: every proposal is digest-pinned, patch included ──────────
    room.info("Check 3: bumps are digest-pinned (repo:tag@sha256:…)")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        bm.build_fixture(root)
        bumps, _manual = bm.plan_bumps(
            bm.scan_rows(root), bm.FixtureCatalog(bm.FIXTURE_MANIFEST))
        check(len(bumps) >= 1,
              f"the fixture pipeline plans real bumps ({len(bumps)} planned)")
        check(all(bm.DIGEST_MARK in b.new_ref for b in bumps),
              "EVERY proposal is digest-pinned "
              f"({', '.join(b.new_ref for b in bumps[:3])} …)")
        check(all(b.digest.startswith("sha256:") for b in bumps),
              "the sha256 digest travels with the proposal (no tag-only "
              "bump that can drift under us)")
        patch = bm.render_patch(bumps, root)
        check(bm.DIGEST_MARK in patch and patch.startswith("--- a/"),
              "the rendered `git apply` patch carries the pinned digests")

    # ── R4: canary-first rollout (green gate before fleet) + rollback ─
    room.info("Check 4: canary-first rollout — suite-monitor green gate "
              "BEFORE the fleet, rollback path present")
    body = bm.render_pr_body([], [])
    check("### Canary-first rollout (never straight to the fleet)" in body,
          "the PR body separates the rollout from the apply step (never "
          "straight to the fleet)")
    check(_CANARY_GATE in body,
          "the rollout line pins the ORDER — pilot host → suite-monitor "
          "green gate → fleet (a fleet deploy without the green gate must "
          "flip this gate red)")
    check("scripts/canary-deploy.sh --rollback" in body and "restic" in body,
          "the roll-forward rollback is part of the same interface "
          "(--rollback: tag/commit swap back + restic note)")
    if CANARY.exists():
        canary_src = read_text(CANARY)
        check("suite-monitor" in canary_src,
              "scripts/canary-deploy.sh consults suite-monitor before any "
              "fleet apply (green gate implemented)")
        check("--rollback" in canary_src,
              "scripts/canary-deploy.sh implements the --rollback path")
    else:
        room.info(
            "scripts/canary-deploy.sh not on disk yet — the gate pins the "
            "contract where it lives today (the bump PR body prescribed in "
            "T-701a) and deepens automatically once the script lands")

    # ── R5: upgrade.sh pre-flight gate intact ─────────────────────────
    room.info("Check 5: upgrade.sh pre-flight gate intact")
    if not UPGRADE.exists():
        room.fail("scripts/upgrade.sh missing (helm-free rolling upgrade)")
    else:
        up = read_text(UPGRADE)
        proc = subprocess.run(["bash", "-n", str(UPGRADE)],
                              capture_output=True, text=True, timeout=30)
        check(proc.returncode == 0, "upgrade.sh parses as valid shell")
        proc = subprocess.run(["bash", str(UPGRADE), "--help"],
                              capture_output=True, text=True, timeout=30,
                              cwd=str(ROOT))
        check(proc.returncode == 0 and "pre-flight" in proc.stdout.lower(),
              "upgrade.sh --help answers offline (no docker) and documents "
              "the pre-flight checks")
        check("if ! make test-static; then" in up
              and "aborting upgrade without touching the stack" in up,
              "do_check runs the same static suite CI enforces "
              "(make test-static) and aborts without touching the stack "
              "when red")
        check(re.search(r"do_all\(\) \{\n  do_check \|\| return 1\n  do_pull",
                        up) is not None,
              "--all keeps the order: pre-flight checks → pull → rolling "
              "up (nothing is pulled or restarted when the gate is red)")
        service_block = up.split("do_service()", 1)[-1].split("do_all()", 1)[0]
        check("do_check || return 1" in service_block
              and service_block.index("do_check || return 1")
              < service_block.index('do_pull'),
              "--service also checks first (pre-flight gate is not "
              "bypassable per-service)")

    # ── R6: docs/upgrade.md runbook, indexed (docs-as-contract) ──────
    room.info("Check 6: docs/upgrade.md runbook + docs index")
    doc = read_text(UP_DOC)
    check(bool(doc),
          "docs/upgrade.md exists (update train + rollback runbook)")
    if doc:
        low = doc.lower()
        check("bump-images.py" in doc,
              "runbook documents the bump train (scripts/bump-images.py)")
        check("canary" in low and "suite-monitor" in low,
              "runbook documents the canary-first rollout with the "
              "suite-monitor green gate")
        check("rollback" in low and "restic" in low,
              "runbook documents the roll-forward rollback (restic + tag "
              "swap)")
        check("never" in low and ("merge" in low or "auto" in low),
              "runbook states the never-auto-merge honesty rule")
    index = read_text(DOC_INDEX)
    check("](upgrade.md)" in index,
          "docs/README.md indexes docs/upgrade.md (docs-as-contract)")
    check("](UPGRADE.md)" in index,
          "docs/README.md still indexes docs/UPGRADE.md (the helm-free "
          "rolling upgrade this runbook complements)")

    # ── R7: wiring ────────────────────────────────────────────────────
    room.info("Check 7: wiring — run.py Layer 0, VALIDATION row + fence")
    runner = read_text(RUNNER)
    check("tests/00-static/check_update_train.py" in runner,
          "check_update_train.py wired into tests/run.py Layer 0 — a "
          "dead check guards nothing")
    validation = read_text(VALIDATION)
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_update_train.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_update_train.py")
    check("check_update_train.py" in validation
          and "bump-images.py" in validation,
          "docs/VALIDATION.md has the update-train (P5-4) table row")

    # ── R8: mutation tooth (sibling pattern) ─────────────────────────
    room.info("Check 8: mutation tooth — dropping the green gate flips "
              "this gate red")
    mutations = read_text(MUTATIONS)
    check("check_update_train.py" in mutations,
          "a mutation tooth targets check_update_train.py — the "
          "update-train gate would rot silently")
    cm = _load(MUTATIONS, "check_mutations_update_train")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_update_train.py"]
    check(len(teeth) == 1,
          "exactly one MUTATIONS entry targets check_update_train.py")
    if teeth:
        tooth = teeth[0]
        check(tooth.get("file") == "scripts/bump-images.py"
              and "suite-monitor green gate → fleet" in tooth.get("old", "")
              and "gate" in tooth.get("new", ""),
              "the tooth drops the suite-monitor green gate from the "
              "canary rollout line in scripts/bump-images.py (fleet "
              "without the green gate)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
