#!/usr/bin/env python3
"""
tests/00-static/check_restore_drill.py — Layer 0 gate for the P6 restore
drill (automated monthly restore-to-scratch).

"A backup you have never restored is a hypothesis." The e2e drill
(tests/05-e2e/restore_drill.py) proves the round trip interactively against
the live stack; scripts/restore-drill.sh makes it cheap enough to run from a
monthly timer. This check pins the drill's contract with pure file
inspection + three offline subprocess runs (--check-target / --selftest —
no docker, no stack), so it works on any fresh checkout:

  1. Script fundamentals — restore-drill.sh exists, is executable, uses the
     bash shebang + `set -euo pipefail`, passes `bash -n`, and drives
     scripts/restore.sh itself (no second restore implementation).
  2. Scratch-target contract — the drill defaults to a throwaway Compose
     project (RESTORE_DRILL_PROJECT=opensme-restore-drill) and REFUSES the
     production project (opensme-compose); `--check-target` proves the
     refusal offline (production → non-zero, scratch → zero). Isolation is
     real, not nominal: a generated `!override` overlay renames the fixed
     container_name and detaches postgres from the fleet network
     (opensme-net's postgres/pgbouncer/redis/memcached aliases would
     otherwise be hijacked by the drill container), and restore.sh runs
     with RESTORE_NO_START=1 (data only — no second full stack).
  3. Marker verification — the planted one-row database (restore_drill.drill)
     must come back byte-for-byte from inside the restored dump (`--plant`
     writes the expected value to restore-drill-marker.txt; the drill
     compares the restored row against it).
  4. RTO/RPO JSON — the drill times the run and emits rto_seconds /
     rpo_seconds in JSON shaped like the status-page feed (components +
     checks, operational/degraded/down vocabulary taken from
     scripts/status_page.py itself) so the report can be published next to
     status.json; `--selftest` exercises the real emitter offline.
  5. Schedule — the monthly systemd timer is DOCUMENTED in
     docs/backup-restore.md (unit + timer, OnCalendar, Persistent,
     ExecStart restore-drill.sh, the enable command). The operator installs
     the timer; the doc is the wiring contract.
  6. Wiring — the check is wired into tests/run.py Layer 0, inventoried in
     docs/VALIDATION.md (table row + CHECK-INVENTORY fence), has a mutation
     tooth (check_mutations.py flips the production refusal red), and
     docs/backup-restore.md stays indexed in docs/README.md.

Usage: python3 tests/00-static/check_restore_drill.py
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

DRILL = ROOT / "scripts" / "restore-drill.sh"
RESTORE = ROOT / "scripts" / "restore.sh"
STATUS_PAGE = ROOT / "scripts" / "status_page.py"
DOC = ROOT / "docs" / "backup-restore.md"
README_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
RUNNER = ROOT / "tests" / "run.py"

SHEBANG = "#!/usr/bin/env bash"
PIPEFAIL = "set -euo pipefail"
PRODUCTION_PROJECT = "opensme-compose"
SCRATCH_DEFAULT = "opensme-restore-drill"
MARKER_DB = "restore_drill"
MARKER_TABLE = "drill"
MARKER_STATE = "restore-drill-marker.txt"
TIMER_NAME = "opensme-restore-drill.timer"
SERVICE_NAME = "opensme-restore-drill.service"
ON_CALENDAR = "OnCalendar=*-*-02 03:30:00"

_IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
_IV_END = "<!-- CHECK-INVENTORY-END -->"


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def grep(text: str | None, needle: str) -> bool:
    return bool(text) and needle in text


def run_drill(*args: str, env_extra: dict[str, str] | None = None,
              timeout: int = 60) -> tuple[int, str]:
    """Run restore-drill.sh offline (no docker needed for the probe modes)."""
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        ["bash", str(DRILL), *args],
        capture_output=True, text=True, timeout=timeout,
        cwd=str(ROOT), env=env,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def status_page_vocabulary() -> set[str]:
    """The feed vocabulary, taken from scripts/status_page.py itself —
    `drill JSON is consumable by status_page.py` means exactly this set."""
    text = read_text(STATUS_PAGE) or ""
    m = re.search(r"STATUS_RANK\s*=\s*\{([^}]*)\}", text)
    if not m:
        return set()
    return set(re.findall(r'"([a-z]+)"\s*:', m.group(1)))


# ── 1. fundamentals ──────────────────────────────────────────────────────
def fundamentals(room: Result) -> list[str]:
    failures: list[str] = []
    if not DRILL.exists():
        failures.append("scripts/restore-drill.sh missing — the P6 monthly "
                        "restore drill does not exist")
        return failures
    if os.access(DRILL, os.X_OK):
        room.ok("scripts/restore-drill.sh is executable")
    else:
        failures.append("scripts/restore-drill.sh is not executable")
    text = read_text(DRILL)
    if text and text.splitlines()[0].strip() == SHEBANG:
        room.ok("restore-drill.sh starts with the bash shebang")
    else:
        failures.append(f"restore-drill.sh must start with '{SHEBANG}'")
    if grep(text, PIPEFAIL):
        room.ok("restore-drill.sh contains 'set -euo pipefail'")
    else:
        failures.append("restore-drill.sh must contain 'set -euo pipefail'")
    try:
        proc = subprocess.run(["bash", "-n", str(DRILL)],
                              capture_output=True, text=True, timeout=30)
        if proc.returncode == 0:
            room.ok("restore-drill.sh passes bash -n")
        else:
            failures.append(f"restore-drill.sh fails bash -n: "
                            f"{(proc.stderr or '').strip()[:200]}")
    except (OSError, subprocess.SubprocessError) as exc:
        failures.append(f"could not run bash -n on restore-drill.sh: {exc}")

    # the drill drives the operator's own restore tooling — never a second
    # restore implementation that could drift from the real path
    if grep(text, "scripts/restore.sh"):
        room.ok("restore-drill.sh drives scripts/restore.sh (the operator "
                "tooling, not a parallel re-implementation)")
    else:
        failures.append("restore-drill.sh must invoke scripts/restore.sh — "
                        "a drill of a parallel restore path proves nothing")
    return failures


# ── 2. scratch-target contract ───────────────────────────────────────────
def scratch_contract(room: Result, text: str | None) -> list[str]:
    failures: list[str] = []
    if text is None:
        return failures

    if grep(text, f'RESTORE_DRILL_PROJECT:-{SCRATCH_DEFAULT}'):
        room.ok(f"drill defaults to the throwaway project {SCRATCH_DEFAULT}")
    else:
        failures.append(
            f"restore-drill.sh must default RESTORE_DRILL_PROJECT to "
            f"{SCRATCH_DEFAULT} (a throwaway, never production)")
    if grep(text, f'PRODUCTION_PROJECT="{PRODUCTION_PROJECT}"'):
        room.ok(f"drill names the production project ({PRODUCTION_PROJECT}) "
                "it must never take")
    else:
        failures.append(
            f"restore-drill.sh lost PRODUCTION_PROJECT=\"{PRODUCTION_PROJECT}\" "
            "— the refusal needs the production name pinned")
    if grep(text, '[ "$DRILL_PROJECT" = "$PRODUCTION_PROJECT" ]'):
        room.ok("drill REFUSES the production project name in its guard")
    else:
        failures.append(
            "restore-drill.sh lost the production refusal "
            '([ "$DRILL_PROJECT" = "$PRODUCTION_PROJECT" ]) — the monthly '
            "drill could target production, which is the disaster itself")

    # isolation is real: fixed container_name renamed, fleet network detached
    if grep(text, "container_name:") and grep(text, "!override"):
        room.ok("drill generates a compose overlay: container_name renamed + "
                "!override network detach (two projects cannot share "
                "opensme-postgres or the fleet aliases)")
    else:
        failures.append(
            "restore-drill.sh must generate a scratch overlay that overrides "
            "`container_name` and `networks: !override` — otherwise the drill "
            "postgres collides with the live container name and hijacks the "
            "fleet DNS aliases (postgres/pgbouncer/redis/memcached)")
    if grep(text, "drill-scratch-net"):
        room.ok("drill postgres gets its own scratch network "
                "(drill-scratch-net, project-scoped)")
    else:
        failures.append("drill overlay must attach postgres to a project-"
                        "scoped scratch network (drill-scratch-net)")

    restore_text = read_text(RESTORE)
    if grep(text, "RESTORE_NO_START=1"):
        room.ok("drill runs restore.sh with RESTORE_NO_START=1 (data only)")
    else:
        failures.append("drill must run restore.sh with RESTORE_NO_START=1 — "
                        "a second full stack would fight production for "
                        "fixed container names / host ports")
    if grep(restore_text, "RESTORE_NO_START"):
        room.ok("restore.sh honours RESTORE_NO_START (drill mode skips the "
                "service restart)")
    else:
        failures.append("scripts/restore.sh lost the RESTORE_NO_START hook "
                        "the drill depends on")
    if grep(text, "printf 'yes\\n'"):
        room.ok("drill answers restore.sh's confirm prompt (piped 'yes')")
    else:
        failures.append("drill must feed 'yes' to restore.sh's interactive "
                        "confirm on stdin (an unattended timer cannot answer)")
    if grep(text, "--pg-only"):
        room.ok("drill offers --pg-only (databases-only scope)")
    else:
        failures.append("drill lost the --pg-only passthrough")
    if not failures:
        room.ok("scratch-target contract: throwaway project by default, "
                "production refused, overlay-isolated, data-only restore")

    # functional proof, offline: --check-target runs ONLY the guard
    rc, out = run_drill("--check-target")
    if rc == 0 and "scratch target" in out:
        room.ok("--check-target accepts the default scratch target (rc=0)")
    else:
        failures.append(f"--check-target must accept the scratch target "
                        f"(rc=0), got rc={rc}: {out.strip()[:160]}")
    rc, out = run_drill("--check-target",
                        env_extra={"RESTORE_DRILL_PROJECT": PRODUCTION_PROJECT})
    if rc != 0 and "refus" in out.lower():
        room.ok("--check-target REFUSES the production project offline "
                f"(RESTORE_DRILL_PROJECT={PRODUCTION_PROJECT} → rc={rc})")
    else:
        failures.append(
            f"--check-target must REFUSE {PRODUCTION_PROJECT} with a refusal "
            f"message and non-zero exit, got rc={rc}: {out.strip()[:160]}")
    return failures


# ── 3. marker verification ───────────────────────────────────────────────
def marker_contract(room: Result, text: str | None) -> list[str]:
    failures: list[str] = []
    if text is None:
        return failures
    if grep(text, MARKER_DB) and grep(text, MARKER_TABLE):
        room.ok(f"drill verifies the marker row (database {MARKER_DB}, "
                f"table {MARKER_TABLE} — the row rides INSIDE the backup set)")
    else:
        failures.append(f"drill lost the marker contract ({MARKER_DB}."
                        f"{MARKER_TABLE}) — restore.sh's own comment names "
                        "the marker row as the round-trip verdict")
    if grep(text, "SELECT note FROM drill"):
        room.ok("drill SELECTs the marker row from the restored scratch "
                "postgres")
    else:
        failures.append("drill lost the marker SELECT (SELECT note FROM "
                        "drill) — verification is data, not exit codes")
    if grep(text, MARKER_STATE):
        room.ok(f"drill compares byte-for-byte against the planted value "
                f"({MARKER_STATE})")
    else:
        failures.append(f"drill lost the byte-for-byte comparison against "
                        f"{MARKER_STATE} — 'a marker row exists' is weaker "
                        "than 'THE marker row came back'")
    if grep(text, "--plant"):
        room.ok("drill ships --plant (idempotent one-time marker planting)")
    else:
        failures.append("drill lost --plant — without planting there is no "
                        "marker inside the backup set to resurrect")
    if not failures:
        room.ok("marker contract: planted once → rides every backup set → "
                "compared byte-for-byte after the scratch restore")
    return failures


# ── 4. RTO/RPO JSON ──────────────────────────────────────────────────────
def rto_rpo_contract(room: Result, text: str | None) -> list[str]:
    failures: list[str] = []
    if text is None:
        return failures
    for needle, why in (
        ("rto_seconds", "RTO (restore start → marker verified)"),
        ("rpo_seconds", "RPO (drill start − backup timestamp = the "
                        "data-loss window)"),
        ("marker_verified", "the marker verdict as a boolean"),
        ("backup_prefix", "which backup set was drilled"),
    ):
        if grep(text, needle):
            room.ok(f"drill JSON carries {needle} ({why})")
        else:
            failures.append(f"drill JSON lost {needle} ({why})")
    if grep(text, "%s") or re.search(r"\+\s*%\s*s\b", text):
        room.ok("drill measures wall-clock seconds (date +%s)")
    else:
        failures.append("drill lost the wall-clock measurement (date +%s) — "
                        "RTO/RPO must be real seconds, not vibes")
    if grep(text, "-u +'%Y-%m-%dT%H:%M:%SZ'"):
        room.ok("drill emits a UTC Z timestamp (status-page convention)")
    else:
        failures.append("drill lost the UTC Z `generated` timestamp "
                        "(status-page convention)")

    vocab = status_page_vocabulary()
    if not vocab:
        failures.append("could not read the status vocabulary from "
                        "scripts/status_page.py (STATUS_RANK) — the "
                        "'consumable by status_page.py' claim is unanchored")
        return failures
    if grep(text, "scripts/status_page.py"):
        room.ok(f"drill documents its status-page consumability "
                f"(vocabulary {sorted(vocab)} read from "
                "scripts/status_page.py)")
    else:
        failures.append("drill no longer mentions scripts/status_page.py — "
                        "the JSON's consumer contract went undocumented")

    # functional proof: --selftest exercises the REAL emitter, offline
    rc, out = run_drill("--selftest")
    if rc != 0:
        failures.append(f"--selftest exited {rc}: {out.strip()[:200]}")
        return failures
    try:
        feed = json.loads(out)
    except json.JSONDecodeError as exc:
        failures.append(f"--selftest stdout is not valid JSON: {exc}")
        return failures
    room.ok("--selftest: the real emitter produces valid JSON, offline")

    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
                        str(feed.get("generated", ""))):
        failures.append(f"--selftest generated not UTC Z: "
                        f"{feed.get('generated')!r}")
    for key in ("rto_seconds", "rpo_seconds"):
        value = feed.get(key)
        if not isinstance(value, int) or value < 0:
            failures.append(f"--selftest {key} must be a non-negative int, "
                            f"got {value!r}")
    if feed.get("marker_verified") is not True:
        failures.append(f"--selftest marker_verified must be true, got "
                        f"{feed.get('marker_verified')!r}")
    if feed.get("drill") != "restore-to-scratch":
        failures.append(f"--selftest drill must be 'restore-to-scratch', "
                        f"got {feed.get('drill')!r}")
    if not failures:
        room.ok("--selftest JSON: UTC generated, int RTO/RPO, marker "
                "verdict, drill identity")

    # status-page shape: components → checks, worst-of vocabulary
    components = feed.get("components")
    if not isinstance(components, list) or not components:
        failures.append("--selftest JSON has no components — the drill "
                        "report would not fold into the status feed")
        return failures
    rank = {s: i for i, s in enumerate(sorted(vocab))}
    shape_ok = True
    for comp in components:
        if not isinstance(comp, dict) or "name" not in comp \
                or "status" not in comp or not isinstance(
                    comp.get("checks"), list) or not comp["checks"]:
            shape_ok = False
            continue
        if comp["status"] not in vocab:
            shape_ok = False
        check_statuses = []
        for check in comp["checks"]:
            if not isinstance(check, dict) or "name" not in check \
                    or check.get("status") not in vocab:
                shape_ok = False
                continue
            check_statuses.append(check["status"])
        if check_statuses:
            worst = max(check_statuses, key=lambda s: rank[s])
            if worst != comp["status"]:
                failures.append(
                    f"--selftest component '{comp['name']}' status "
                    f"'{comp['status']}' is not the worst of its checks "
                    f"('{worst}') — status_page.py renders worst-of-checks")
    if not shape_ok:
        failures.append("--selftest components must be status-page shaped "
                        "({name, status, checks:[{name, status}]} with the "
                        "scripts/status_page.py vocabulary)")
    else:
        room.ok("--selftest components are status-page shaped (name/status/"
                "checks, worst-of-checks, vocabulary "
                f"{sorted(vocab)})")

    # --json writes the file (the publish path a timer uses)
    with tempfile.TemporaryDirectory(prefix="sme-drill-gate-") as tmp:
        out_file = Path(tmp) / "restore-drill.json"
        rc, _ = run_drill("--selftest", "--json", str(out_file))
        if rc != 0 or not out_file.exists():
            failures.append(f"--selftest --json must write the report file, "
                            f"got rc={rc}, exists={out_file.exists()}")
        else:
            try:
                json.loads(out_file.read_text(encoding="utf-8"))
                room.ok("--selftest --json writes the consumable report "
                        "file (the timer's publish path)")
            except json.JSONDecodeError as exc:
                failures.append(f"--selftest --json file is not valid JSON: "
                                f"{exc}")
    return failures


# ── 5. documented timer ──────────────────────────────────────────────────
def timer_contract(room: Result) -> list[str]:
    failures: list[str] = []
    doc = read_text(DOC)
    if doc is None:
        failures.append("docs/backup-restore.md missing — the drill's "
                        "schedule and runbook live there")
        return failures
    for needle, why in (
        (TIMER_NAME, "the monthly timer unit"),
        (SERVICE_NAME, "the oneshot service unit"),
        (ON_CALENDAR, "the monthly cadence"),
        ("Persistent=true", "catch-up after downtime"),
        ("scripts/restore-drill.sh", "what the timer runs"),
        ("systemctl enable --now opensme-restore-drill.timer",
         "the operator install step"),
        ("--plant", "the one-time marker planting"),
        ("restore-drill.json", "where the RTO/RPO JSON lands"),
    ):
        if grep(doc, needle):
            room.ok(f"docs/backup-restore.md documents {why} ({needle})")
        else:
            failures.append(f"docs/backup-restore.md lost {why} ({needle}) "
                            "— the timer is operator-installed, so the doc "
                            "IS the wiring")
    return failures


# ── 6. wiring ────────────────────────────────────────────────────────────
def wiring_contract(room: Result) -> list[str]:
    failures: list[str] = []
    runner = read_text(RUNNER)
    if runner is None or "check_restore_drill.py" not in runner:
        failures.append("check_restore_drill.py not wired into tests/run.py "
                        "Layer 0 — a dead check guards nothing")
    else:
        room.ok("check wired into tests/run.py Layer 0")

    validation = read_text(VALIDATION)
    if validation is None:
        failures.append("docs/VALIDATION.md missing")
    else:
        start = validation.find(_IV_START)
        end = validation.find(_IV_END)
        fenced = validation[start:end] if 0 <= start < end else ""
        if "check_restore_drill.py" in fenced:
            room.ok("docs/VALIDATION.md inventories the check inside the "
                    "CHECK-INVENTORY fence")
        else:
            failures.append("docs/VALIDATION.md's CHECK-INVENTORY fence must "
                            "list check_restore_drill.py")
        if "Restore drill (P6)" in validation:
            room.ok("docs/VALIDATION.md has the Restore drill (P6) table row")
        else:
            failures.append("docs/VALIDATION.md lost the Restore drill (P6) "
                            "layer-table row")

    mutations = read_text(MUTATIONS)
    if mutations is None or "check_restore_drill.py" not in mutations:
        failures.append("no mutation tooth targets check_restore_drill.py — "
                        "the production-refusal invariant would rot silently")
    elif "restore-drill-allows-production" not in mutations:
        failures.append("check_mutations.py lost the "
                        "restore-drill-allows-production tooth")
    else:
        room.ok("mutation tooth restore-drill-allows-production targets "
                "this check")

    readme_index = read_text(README_INDEX)
    if readme_index is None or \
            "[backup-restore.md](backup-restore.md)" not in readme_index:
        failures.append("docs/README.md lost the backup-restore.md index "
                        "entry — the drill's runbook would dangle")
    else:
        room.ok("docs/README.md still indexes docs/backup-restore.md "
                "(the drill's runbook)")
    return failures


def main() -> int:
    room = Result("restore-drill")
    room.header("Layer 0: P6 restore drill (scratch restore + marker + "
                "RTO/RPO)")

    text = read_text(DRILL)
    failures = fundamentals(room) \
        + scratch_contract(room, text) \
        + marker_contract(room, text) \
        + rto_rpo_contract(room, text) \
        + timer_contract(room) \
        + wiring_contract(room)
    for f in failures:
        room.fail(f)
    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
