#!/usr/bin/env python3
"""
tests/00-static/check_audit_tier.py — P6 audit-log tier gate.

Campaign P6 (trust/compliance): audit-relevant log streams (identity,
authorization, admin actions) are PERSONAL DATA. The DPA (Art. 28(3) DSGVO)
obliges the processor to erase personal data once the processing purpose
ends, and Art. 5(1)(e) forbids keeping it forever — so "Loki keeps
everything" is not a control, it is a finding. scripts/audit-archive.py
ENFORCES the agreed tier as one idempotent command:

    hot   Loki                      audit streams older than 14 d
                                    (HOT_RETENTION_DAYS) → exported ONCE
                                    into a restic snapshot (label
                                    tier=audit-cold + selector/through),
                                    then the hot copy is deleted from Loki.
    cold  restic snapshot archive   audit-cold snapshots older than 180 d
                                    (COLD_RETENTION_DAYS = 6 months) are
                                    forgotten + pruned — the data is gone
                                    for good. Only tier-labelled snapshots
                                    are ever purge candidates.

What this gate proves, offline (no stack, no Loki, no restic):

  R1 — the script exists and is executable, the tier constants are exactly
       14 d hot / 180 d cold, and the boundary predicates bite: a 15 d-old
       audit stream is archived, a 13 d-old one is not (exactly 14 d stays
       hot — strictly older), a non-audit stream is never in the tier, a
       7-month-old cold snapshot is purged, a 90 d-old one survives, and a
       FOREIGN (unlabelled) snapshot is never touched whatever its age.
  R2 — --dry-run lists exactly what WOULD be archived/purged and touches
       NOTHING: the fixture state is byte-identical after the run, verdict
       is "planned", and the transport seams (_restic / _loki_http /
       _loki_export / _loki_delete) are poisoned with tripwires that
       explode on any call (the bootstrap-company.py seam pattern).
  R3 — a real run (--yes) against a fixture actually moves the data: the
       15 d-old stream leaves Loki and lands in ONE tier-labelled snapshot
       (selector + through labels, policy carried in every label), the
       13 d-old stream stays hot, the 7-month-old snapshot is purged and
       the 90 d-old one survives; re-running is IDEMPOTENT (a covered
       stream is reported already_archived, never snapshotted twice, and
       its leftover hot copy is purged so the ≤ 14 d window holds).
  R4 — a real run REFUSES to start without --yes (exit 2, state untouched):
       it deletes hot copies in Loki and prunes the cold repository.
  R5 — the retention policy is documented in DPA language (Art. 28(3) +
       Art. 5(1)(e) DSGVO, 14 d hot / 6 months cold / then purge) in
       docs/monitoring.md and docs/backup-restore.md, and BOTH docs are
       still indexed in docs/README.md (docs-as-contract).
  R6 — wiring: tests/run.py Layer 0, docs/VALIDATION.md row + CHECK-
       INVENTORY fence, and a MUTATIONS tooth that moves the purge boundary
       to 1 d and goes red (a 90 d-old cold snapshot must survive).

Usage:  python3 tests/00-static/check_audit_tier.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

SCRIPT = ROOT / "scripts" / "audit-archive.py"
RUNNER = ROOT / "tests" / "run.py"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
DOC_INDEX = ROOT / "docs" / "README.md"
MONITORING = ROOT / "docs" / "monitoring.md"
BACKUP_DOC = ROOT / "docs" / "backup-restore.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

HOT = 14
COLD = 180
NOW = "2026-12-22T00:00:00Z"
SELECTOR_A = '{service="zitadel"}'      # 15 d old → archived
SELECTOR_B = '{service="portal"}'       # 13 d old → stays hot
SELECTOR_C = '{service="operaton"}'     # exactly 14 d old → stays hot
SELECTOR_D = '{service="limesurvey"}'   # non-audit → outside the tier

# Transport seams the LIVE path uses — poisoned around every fixture journey.
SEAMS = ("_restic", "_loki_http", "_loki_export", "_loki_delete")


# ── fixture (the schema docs/monitoring.md §Audit-log tier pins) ──────────

def _ts(days_ago: float) -> str:
    dt = datetime(2026, 12, 22, tzinfo=timezone.utc) - timedelta(days=days_ago)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def base_state() -> dict:
    """Offline Loki + restic state covering every boundary of the tier.

    loki.streams[]: selector / audit flag / newest_entry (+ entry/byte
    counts); restic.snapshots[]: id / created / labels (tier, selector,
    through) — the fixture form of a restic snapshot; the live form
    (key=value `tags`) is read too, both by snap_label().
    """
    return {
        "now": NOW,
        "loki": {"streams": [
            {"selector": SELECTOR_A, "audit": True,
             "newest_entry": _ts(15), "entries": 120, "bytes": 45000},
            {"selector": SELECTOR_B, "audit": True,
             "newest_entry": _ts(13), "entries": 40, "bytes": 9000},
            {"selector": SELECTOR_C, "audit": True,
             "newest_entry": _ts(14), "entries": 10, "bytes": 2000},
            {"selector": SELECTOR_D, "audit": False,
             "newest_entry": _ts(400), "entries": 9, "bytes": 800},
        ]},
        "restic": {"snapshots": [
            {"id": "audit-00-service--zitadel-20260604T000000Z",
             "created": _ts(201),  # ~6.7 months old → purge
             "labels": {"tier": "audit-cold", "selector": SELECTOR_A,
                        "through": _ts(201), "entries": "7",
                        "bytes": "1234"}},
            {"id": "audit-01-service--paperless-20260923T000000Z",
             "created": _ts(90),   # ~3 months old → survives
             "labels": {"tier": "audit-cold", "selector": '{service="paperless"}',
                        "through": _ts(90), "entries": "3", "bytes": "500"}},
            # a snapshot some OTHER system wrote — never a purge candidate
            {"id": "nightly-20260101", "created": _ts(355),
             "labels": {"tier": "nightly", "selector": "volumes"}},
        ]},
    }


# ── helpers ────────────────────────────────────────────────────────────────

def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _poison_transports(mod):
    """Fixture mode must NEVER touch a transport: every seam becomes a
    tripwire that fails the journey loudly (this is how R2 proves a
    dry-run — and a fixture archive — is offline)."""
    def _boom(*_a, **_k):
        raise AssertionError("fixture mode called a transport seam — the "
                             "offline path is not offline")
    for seam in SEAMS:
        setattr(mod, seam, _boom)


def run_cli(*args):
    """Run the CLI against a fresh fixture state; returns
    (rc, stdout, stderr, state_text_before, state_text_after_or_None).
    The post-run state is always requested for real runs (never for a
    dry-run — --out-state is a real-run artifact)."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("LOKI_URL", "RESTIC_REPOSITORY", "RESTIC_PASSWORD")}
    with tempfile.TemporaryDirectory(prefix="opensme-audit-") as td:
        state = Path(td) / "state.json"
        state.write_text(json.dumps(base_state(), indent=1), encoding="utf-8")
        out_state = Path(td) / "out.json"
        argv = [sys.executable, str(SCRIPT), "--state", str(state), *args]
        if "--dry-run" not in args:
            argv += ["--out-state", str(out_state)]
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=120, cwd=str(ROOT), env=env)
        after = out_state.read_text(encoding="utf-8") if out_state.exists() \
            else None
        return proc.returncode, proc.stdout, proc.stderr, \
            state.read_text(encoding="utf-8"), after


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _cold_snaps(state: dict) -> list[dict]:
    return [s for s in state["restic"]["snapshots"]
            if (s.get("labels") or {}).get("tier") == "audit-cold"]


# ── the gate ────────────────────────────────────────────────────────────────

def main() -> int:
    room = Result("audit-tier")
    room.header("Layer 0: P6 audit-log tier gate (14 d hot Loki → 6 months "
                "cold restic snapshot archive → purge, offline)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    if not SCRIPT.exists():
        room.fail("scripts/audit-archive.py missing (P6 audit-log tier)")
        return 0 if room.summary() else 1

    # ── 1. script present, executable, constants pinned, boundaries bite ──
    room.info("Check 1: script present, 14 d/180 d constants, boundary "
              "predicates bite")
    check(os.access(SCRIPT, os.X_OK),
          "scripts/audit-archive.py exists and is executable (retention "
          "tooling that needs a chmod first never runs at 3am)")
    mod = _load(SCRIPT, "audit_archive_gate")
    check(getattr(mod, "HOT_RETENTION_DAYS", None) == HOT,
          f"HOT_RETENTION_DAYS is exactly {HOT} d (the hot Loki window is "
          "the DPA retention, as code)")
    check(getattr(mod, "COLD_RETENTION_DAYS", None) == COLD,
          f"COLD_RETENTION_DAYS is exactly {COLD} d = 6 months (the cold "
          "restic window before the purge)")
    check(getattr(mod, "TIER", "") == "audit-cold",
          "the cold tier label is audit-cold (the purge only ever touches "
          "snapshots this tier owns)")
    check(mod.needs_archive(NOW, {"audit": True, "newest_entry": _ts(15)}),
          "a 15 d-old audit stream NEEDS archiving (outside the hot window)")
    check(not mod.needs_archive(NOW, {"audit": True, "newest_entry": _ts(13.9)}),
          "a 13 d-old audit stream stays hot (inside the window)")
    check(not mod.needs_archive(NOW, {"audit": True, "newest_entry": _ts(14)}),
          "a stream exactly 14 d old stays hot (strictly-older boundary — "
          "the window is 14 FULL days)")
    check(not mod.needs_archive(NOW, {"audit": False, "newest_entry": _ts(400)}),
          "a non-audit stream is NEVER in this tier (ordinary logs follow "
          "Loki's own retention)")
    check(mod.needs_purge(NOW, {"created": _ts(210),
                                "labels": {"tier": "audit-cold"}}),
          "a 7-month-old cold snapshot NEEDS purging (beyond 6 months)")
    check(not mod.needs_purge(NOW, {"created": _ts(90),
                                    "labels": {"tier": "audit-cold"}}),
          "a 90 d-old cold snapshot survives (inside the 6-month window)")
    check(not mod.needs_purge(NOW, {"created": _ts(400),
                                    "labels": {"tier": "nightly"}}),
          "a FOREIGN snapshot is never a purge candidate, whatever its age "
          "(the tool only deletes what the tier owns)")

    # ── 2. dry-run: lists, touches nothing, no transport ────────────────
    room.info("Check 2: --dry-run lists the moves and touches nothing")
    _poison_transports(mod)
    try:
        state = base_state()
        log, code = mod.run_fixture(state, dry_run=True)
        check(code == 0 and log["verdict"] == "planned",
              "dry-run exits 0 with verdict 'planned'")
        check(json.dumps(state, sort_keys=True)
              == json.dumps(base_state(), sort_keys=True),
              "in-process dry-run left the state untouched (byte-equal)")
        archive_step, purge_step = log["steps"][0], log["steps"][1]
        check(archive_step["status"] == "planned"
              and SELECTOR_A in archive_step["detail"]["to_archive"],
              "the plan LISTS the 15 d-old stream as to_archive")
        check(SELECTOR_B in archive_step["detail"]["kept_hot"]
              and SELECTOR_C in archive_step["detail"]["kept_hot"],
              "the plan keeps the 13 d-old and exactly-14 d-old streams hot")
        check(SELECTOR_D not in archive_step["detail"]["to_archive"]
              + archive_step["detail"]["kept_hot"]
              + archive_step["detail"]["already_archived"],
              "the non-audit stream never appears in the plan")
        check(purge_step["detail"]["to_purge"]
              == ["audit-00-service--zitadel-20260604T000000Z"],
              "the plan lists ONLY the 7-month-old snapshot for purge")
        check("audit-01-service--paperless-20260923T000000Z"
              in purge_step["detail"]["kept_cold"],
              "the 90 d-old snapshot is planned to survive")
        check(log["policy"] == {"hot_system": "loki", "hot_days": HOT,
                                "cold_system": "restic", "cold_days": COLD,
                                "hot_window_end": _ts(HOT),
                                "cold_cutoff": _ts(COLD)},
              "every log carries the policy it ran under (an auditor can "
              "diff the DPA wording against what actually happened)")
    except Exception as e:  # noqa: BLE001 — a broken journey is a red gate
        room.fail(f"dry-run journey crashed: {type(e).__name__}: {e}")

    # CLI dry-run: exit code, mode flags, and the plan content
    try:
        rc, out, err, before, _ = run_cli("--dry-run")
        check(rc == 0, "CLI --dry-run exits 0")
        log = json.loads(out)
        check(log["mode"] == "fixture" and log["dry_run"] is True,
              "CLI --dry-run reports mode=fixture, dry_run=true")
        cli_plan = log["steps"][0]["detail"]
        check(SELECTOR_A in cli_plan["to_archive"],
              "CLI --dry-run lists the 15 d-old stream")
    except Exception as e:  # noqa: BLE001
        room.fail(f"CLI dry-run journey crashed: {type(e).__name__}: {e}")

    # byte-identity of the state file across the CLI dry-run
    try:
        with tempfile.TemporaryDirectory(prefix="opensme-audit-") as td:
            sp = Path(td) / "s.json"
            sp.write_text(json.dumps(base_state(), indent=1), encoding="utf-8")
            env = {k: v for k, v in os.environ.items()
                   if k not in ("LOKI_URL", "RESTIC_REPOSITORY",
                                "RESTIC_PASSWORD")}
            digest_before = sha(sp.read_text(encoding="utf-8"))
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--state", str(sp), "--dry-run"],
                capture_output=True, text=True, timeout=120, cwd=str(ROOT),
                env=env)
            check(proc.returncode == 0
                  and sha(sp.read_text(encoding="utf-8")) == digest_before,
                  "CLI --dry-run left the fixture state FILE byte-identical "
                  "(dry-run moves nothing, on disk either)")
    except Exception as e:  # noqa: BLE001
        room.fail(f"CLI dry-run byte-identity crashed: {type(e).__name__}: {e}")

    # ── 3. real run: moves the data, purges, idempotent ──────────────────
    room.info("Check 3: real run (--yes) archives 15 d-old, keeps 13 d-old "
              "hot, purges 7-month-old cold")
    try:
        rc, out, err, _before, after_text = run_cli("--yes")
        check(rc == 0 and json.loads(out)["verdict"] == "archived",
              "real run exits 0 with verdict 'archived'")
        state = json.loads(after_text)
        hot = [s["selector"] for s in state["loki"]["streams"]]
        check(SELECTOR_A not in hot,
              "the 15 d-old stream left Loki (the hot copy is GONE — the "
              "data moved, it did not multiply)")
        check(SELECTOR_B in hot and SELECTOR_C in hot,
              "the 13 d-old and exactly-14 d-old streams are still hot")
        check(SELECTOR_D in hot,
              "the non-audit stream is untouched by the tier")
        cold = _cold_snaps(state)
        new = [s for s in cold if (s["labels"] or {}).get("selector") == SELECTOR_A
               and s["id"] != "audit-00-service--zitadel-20260604T000000Z"]
        check(len(new) == 1,
              "exactly ONE new audit-cold snapshot exists for the archived "
              "stream (exported ONCE)")
        labels = new[0]["labels"] if new else {}
        check(labels.get("tier") == "audit-cold"
              and labels.get("selector") == SELECTOR_A
              and labels.get("through") == _ts(14),
              "the new snapshot is tier-labelled with selector + through="
              "hot-window-end (the ledger that makes reruns idempotent)")
        check(labels.get("hot_retention_days") == "14"
              and labels.get("cold_retention_days") == "180",
              "the snapshot labels carry the retention policy it was taken "
              "under (auditable where the data lives)")
        ids = [s["id"] for s in state["restic"]["snapshots"]]
        check("audit-01-service--paperless-20260923T000000Z" in ids,
              "the 90 d-old snapshot SURVIVED the purge (inside 6 months)")
        check("audit-00-service--zitadel-20260604T000000Z" not in ids,
              "the 7-month-old snapshot was PURGED (beyond 6 months)")
        check("nightly-20260101" in ids,
              "the FOREIGN nightly snapshot survived (never a purge target)")
        log = json.loads(out)
        purge_detail = log["steps"][1]["detail"]
        check(purge_detail["to_purge"]
              == ["audit-00-service--zitadel-20260604T000000Z"]
              and purge_detail["purged"]
              == ["audit-00-service--zitadel-20260604T000000Z"],
              "the purge log names exactly the snapshot it removed")
    except Exception as e:  # noqa: BLE001
        room.fail(f"real-run journey crashed: {type(e).__name__}: {e}")

    # idempotence: a covered stream is never snapshotted twice
    room.info("Check 4: idempotence — a covered stream is never "
              "snapshotted twice")
    try:
        state = base_state()
        state["loki"]["streams"] = [  # only the covered stream stays hot
            s for s in state["loki"]["streams"] if s["selector"] == SELECTOR_A]
        state["restic"]["snapshots"] = [{
            "id": "audit-00-service--zitadel-20261221T000000Z",
            "created": _ts(1),
            "labels": {"tier": "audit-cold", "selector": SELECTOR_A,
                       "through": _ts(14)}},  # through ≥ newest_entry
        ]
        with tempfile.TemporaryDirectory(prefix="opensme-audit-") as td:
            sp = Path(td) / "half.json"
            sp.write_text(json.dumps(state), encoding="utf-8")
            op = Path(td) / "out.json"
            env = {k: v for k, v in os.environ.items()
                   if k not in ("LOKI_URL", "RESTIC_REPOSITORY",
                                "RESTIC_PASSWORD")}
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--state", str(sp), "--yes",
                 "--out-state", str(op)],
                capture_output=True, text=True, timeout=120, cwd=str(ROOT),
                env=env)
            log = json.loads(proc.stdout)
            after = json.loads(op.read_text(encoding="utf-8"))
        detail = log["steps"][0]["detail"]
        check(log["verdict"] == "archived"
              and detail["already_archived"] == [SELECTOR_A]
              and detail["to_archive"] == [],
              "the covered stream is reported already_archived — NO second "
              "snapshot (re-running cannot duplicate audit data)")
        check(len(_cold_snaps(after)) == 1,
              "the cold repository still holds exactly ONE snapshot for the "
              "stream (no duplicate)")
        check(after["loki"]["streams"] == [],
              "the leftover hot copy of the covered stream was purged — the "
              "≤ 14 d hot window holds even after a half-finished move")
    except Exception as e:  # noqa: BLE001
        room.fail(f"idempotence journey crashed: {type(e).__name__}: {e}")

    # ── 5. refusal without --yes ──────────────────────────────────────────
    room.info("Check 5: a real run refuses to start without --yes")
    try:
        with tempfile.TemporaryDirectory(prefix="opensme-audit-") as td:
            sp = Path(td) / "s.json"
            sp.write_text(json.dumps(base_state(), indent=1), encoding="utf-8")
            digest = sha(sp.read_text(encoding="utf-8"))
            env = {k: v for k, v in os.environ.items()
                   if k not in ("LOKI_URL", "RESTIC_REPOSITORY",
                                "RESTIC_PASSWORD")}
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--state", str(sp)],
                capture_output=True, text=True, timeout=120, cwd=str(ROOT),
                env=env)
            check(proc.returncode == 2 and "--yes" in proc.stderr,
                  "without --yes the real run exits 2 and names the flag "
                  "(it deletes hot copies and prunes the cold repository)")
            check(sha(sp.read_text(encoding="utf-8")) == digest,
                  "the refused run left the fixture state byte-identical")
    except Exception as e:  # noqa: BLE001
        room.fail(f"refusal journey crashed: {type(e).__name__}: {e}")

    # ── 6. DPA retention language in the docs (docs-as-contract) ─────────
    room.info("Check 6: the retention is documented in DPA language and the "
              "docs stay indexed")
    monitoring = read_text(MONITORING)
    backup = read_text(BACKUP_DOC)
    index = read_text(DOC_INDEX)
    for token, why in (
        ("audit-archive.py", "monitoring.md names the tier tool"),
        ("14", "monitoring.md pins the 14 d hot window"),
        ("180", "monitoring.md pins the 180 d / 6-month cold window"),
        ("Art. 28(3)", "monitoring.md grounds the tier in the DPA "
         "processor duty (Art. 28(3) DSGVO)"),
        ("Art. 5(1)(e)", "monitoring.md grounds the tier in the storage-"
         "limitation principle (Art. 5(1)(e) DSGVO)"),
        ("purge", "monitoring.md documents the final purge"),
        ("loki", "monitoring.md names the hot system"),
        ("restic", "monitoring.md names the cold system"),
    ):
        check(token in monitoring, f"docs/monitoring.md: {why}")
    for token, why in (
        ("audit-archive.py", "backup-restore.md names the tier tool"),
        ("6 months", "backup-restore.md states the 6-month cold retention"),
        ("purge", "backup-restore.md documents the final purge"),
        ("restic", "backup-restore.md names the cold system"),
        ("forget", "backup-restore.md documents the restic forget/prune "
         "that enforces the purge"),
    ):
        check(token in backup, f"docs/backup-restore.md: {why}")
    check("monitoring.md" in index and "backup-restore.md" in index,
          "docs/README.md still indexes docs/monitoring.md AND "
          "docs/backup-restore.md (docs-as-contract)")
    check("audit-log" in index.lower() or "audit tier" in index.lower(),
          "docs/README.md surfaces the audit-log tier from its index "
          "descriptions")

    # ── 7. wiring: runner, VALIDATION row + fence, mutation tooth ────────
    room.info("Check 7: wiring — runner, VALIDATION row + fence, MUTATIONS "
              "tooth")
    runner = read_text(RUNNER)
    check("tests/00-static/check_audit_tier.py" in runner,
          "check_audit_tier.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing")
    validation = read_text(VALIDATION)
    check("check_audit_tier.py" in validation,
          "docs/VALIDATION.md inventories check_audit_tier.py")
    check("audit-log tier" in validation.lower()
          or "audit tier" in validation.lower(),
          "docs/VALIDATION.md has the audit-log tier (P6) table row")
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_audit_tier.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists check_audit_tier.py")
    mutations = read_text(MUTATIONS)
    check("check_audit_tier.py" in mutations,
          "a mutation tooth targets check_audit_tier.py — the purge "
          "boundary would rot silently")
    cm = _load(MUTATIONS, "check_mutations_audit_tier")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_audit_tier.py"]
    check(len(teeth) == 1,
          "exactly one MUTATIONS entry targets check_audit_tier.py")
    if teeth:
        tooth = teeth[0]
        check(tooth.get("file") == "scripts/audit-archive.py"
              and "COLD_RETENTION_DAYS = 1" in tooth.get("new", "")
              and f"COLD_RETENTION_DAYS = {COLD}" in tooth.get("old", ""),
              "the tooth moves the purge boundary from 6 months to 1 d in "
              "scripts/audit-archive.py (cold audit evidence gone after a "
              "day)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
