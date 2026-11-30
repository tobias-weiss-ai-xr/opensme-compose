#!/usr/bin/env python3
"""
check_sbom_vex_delta.py — VEX delta / regression gate.

In baseline mode (SBOM_BASELINE="1") the VEX gate is warn-only, so a fresh
scan that INTRODUCES new untriaged CRITICAL vulnerabilities only bumps the
`gate_findings` counter and CI stays green — a silent regression, invisible
to the absolute baseline-flip invariant (which only checks 0 vs non-0).

This check closes that blind spot machine-side, over the COMMITTED evidence:

  * `docs/sbom/vex-report.json` must be backed by a history ledger
    (`docs/sbom/vex-report-history/vex-report-<date>.json`) holding the
    immediately-previous evidence state;
  * for every image, no NEW untriaged CRITICAL vulnerability id may appear
    in the committed report that is absent from the newest history snapshot,
    unless that (image, vuln-id) carries a `not_affected` triage exception
    in `sbom-triage.json` (the only status that clears the openSME gate);
  * the ledger must be well-formed: valid reports, `schema == 1`, a
    non-empty `gate_findings_detail`, and strictly date-ordered by
    `generated_at`.

A NEW untriaged CRITICAL is the meaningful, low-noise regression signal:
HIGH counts churn on every upstream bump, but a CRITICAL appearing without
a triage disposition is exactly what baseline mode tends to hide.

Usage: python3 tests/00-static/check_sbom_vex_delta.py
"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VEX_REPORT = ROOT / "docs" / "sbom" / "vex-report.json"
HISTORY_DIR = ROOT / "docs" / "sbom" / "vex-report-history"
TRIAGE = ROOT / "sbom-triage.json"


def critical_ids_by_image(report: dict) -> dict[str, set[str]]:
    """Map image -> set of untriaged CRITICAL vulnerability ids."""
    out: dict[str, set[str]] = {}
    for row in report.get("gate_findings_detail", []):
        if str(row.get("severity", "")).upper() != "CRITICAL":
            continue
        out.setdefault(row["image"], set()).add(row["vulnerability"])
    return out


def load_history() -> list[dict]:
    """All history snapshots ordered by generated_at. Invalid entries FAIL."""
    if not HISTORY_DIR.is_dir():
        raise ValueError(
            f"{HISTORY_DIR.relative_to(ROOT)} missing — run build_vex, then "
            f"scripts/update-vex-history.sh to open the ledger"
        )
    snapshots = []
    for path in sorted(HISTORY_DIR.glob("vex-report-*.json")):
        report = json.loads(path.read_text())
        if report.get("schema") != 1:
            raise ValueError(f"{path.name}: schema != 1 (ledger corruption)")
        if not isinstance(report.get("gate_findings_detail"), list):
            raise ValueError(f"{path.name}: missing gate_findings_detail list")
        try:
            ts = datetime.fromisoformat(report["generated_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path.name}: bad generated_at: {exc}")
        snapshots.append((ts, report))
    if not snapshots:
        raise ValueError(
            f"{HISTORY_DIR.relative_to(ROOT)} is empty — seed it with "
            f"scripts/update-vex-history.sh"
        )
    dates = [ts for ts, _ in snapshots]
    if dates != sorted(dates):
        raise ValueError("vex-report-history: snapshots not date-ordered "
                         "(generated_at must be monotonic)")
    return [report for _, report in snapshots]


def triage_not_affected_pairs() -> set[tuple[str, str]]:
    """(image, vulnerability) pairs cleared by a not_affected exception."""
    doc = json.loads(TRIAGE.read_text()) if TRIAGE.is_file() else {}
    exceptions = doc.get("exceptions", []) if isinstance(doc, dict) else []
    pairs = set()
    for entry in exceptions:
        if isinstance(entry, dict) and entry.get("status") == "not_affected" \
                and entry.get("image") and entry.get("vulnerability"):
            pairs.add((entry["image"], entry["vulnerability"]))
    return pairs


def main() -> int:
    errors = []
    if not VEX_REPORT.is_file():
        print(f"✗ {VEX_REPORT.relative_to(ROOT)} missing — regenerate evidence")
        return 1
    try:
        report = json.loads(VEX_REPORT.read_text())
        history = load_history()
    except (json.JSONDecodeError, ValueError) as exc:
        print(f"✗ VEX delta ledger: {exc}")
        print("❌ VEX delta / regression gate: FAILED")
        return 1

    # Report may never claim to be older than the newest ledger snapshot
    # (someone restored an old report over a newer ledger).
    report_ts = datetime.fromisoformat(report["generated_at"])
    newest_ts, newest = max((datetime.fromisoformat(r["generated_at"]), r)
                            for r in history)
    if report_ts < newest_ts:
        errors.append(
            f"committed report generated_at ({report_ts.isoformat()}) predates "
            f"the newest history snapshot ({newest_ts.isoformat()}) — report "
            f"regressed over the ledger"
        )

    cur = critical_ids_by_image(report)
    prev = critical_ids_by_image(newest)
    cleared = triage_not_affected_pairs()

    new_uncovered: list[tuple[str, str]] = []
    for image, ids in cur.items():
        for vid in sorted(ids - prev.get(image, set())):
            if (image, vid) not in cleared:
                new_uncovered.append((image, vid))

    if new_uncovered:
        by_img: dict[str, list[str]] = {}
        for image, vid in new_uncovered:
            by_img.setdefault(image, []).append(vid)
        for image in sorted(by_img):
            vids = ", ".join(by_img[image])
            n = len(by_img[image])
            errors.append(
                f"VEX regression: {image} gained {n} NEW untriaged CRITICAL "
                f"vulnerabilit{'y' if n == 1 else 'ies'} vs the newest ledger "
                f"snapshot ({newest_ts.date()}) with no not_affected triage "
                f"entry: {vids}"
            )

    if errors:
        for e in errors:
            print(f"  ✗ {e}")
        print("❌ VEX delta / regression gate: FAILED — triage the new "
              "CRITICALs (sbom-triage.json) or acknowledge in the ledger")
        return 1

    n_cur = sum(len(v) for v in cur.values())
    print(f"  ✅ no new untriaged CRITICAL vs newest ledger snapshot "
          f"({newest_ts.date()}, {len(history)} snapshot(s), {n_cur} CRITICAL "
          f"id(s) tracked)")
    print("✅ VEX delta / regression gate: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
