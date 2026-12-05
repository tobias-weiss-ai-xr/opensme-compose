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


def gate_ids_by_image(report: dict, severity: str) -> dict[str, set[str]]:
    """Map image -> set of vulnerability ids at `severity` in the committed
    gate_findings_detail (i.e. C/H findings without a not_affected VEX)."""
    out: dict[str, set[str]] = {}
    for row in report.get("gate_findings_detail", []):
        if str(row.get("severity", "")).upper() != severity:
            continue
        out.setdefault(row["image"], set()).add(row["vulnerability"])
    return out


def critical_ids_by_image(report: dict) -> dict[str, set[str]]:
    """Map image -> set of untriaged CRITICAL vulnerability ids."""
    return gate_ids_by_image(report, "CRITICAL")


def live_attested_images() -> set[str]:
    """Images the fleet actually runs, per the committed attestation ledger
    (same source build_vex.py's --block-critical-from uses). Empty set if the
    ledger is absent (the live-scope teeth then have nothing to attach to)."""
    ledger = ROOT / "docs" / "sbom" / "fleet-attestations.tsv"
    if not ledger.is_file():
        return set()
    live = set()
    for line in ledger.read_text().splitlines():
        if not line or line.startswith("#") or "\t" not in line:
            continue
        ref = line.split("\t")[0].strip()
        if ref == "image":
            continue
        live.add(ref.split("@", 1)[0])
    return live


def triaged_any_pairs() -> set[tuple[str, str]]:
    """(image, vulnerability) pairs carrying ANY reviewed triage disposition.
    For the live-HIGH regression teeth an entry of any status means 'someone
    looked and scheduled the debt' — the same philosophy as build_vex.py's
    live-block tier (which clears on any status, not only not_affected)."""
    doc = json.loads(TRIAGE.read_text()) if TRIAGE.is_file() else {}
    exceptions = doc.get("exceptions", []) if isinstance(doc, dict) else []
    pairs = set()
    for entry in exceptions:
        if isinstance(entry, dict) and entry.get("image") and entry.get("vulnerability") \
                and entry.get("status"):
            pairs.add((entry["image"], entry["vulnerability"]))
    return pairs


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

    # Live-scope HIGH regression teeth: baseline mode is warn-only fleet-wide,
    # so a fresh scan that adds a NEW untriaged HIGH to an image the fleet
    # actually runs would otherwise ride silently. This extends the CRITICAL
    # regression rule to HIGH, but ONLY over the live-attested set (not the
    # whole 4k-finding upstream backlog) and clears on any reviewed triage
    # disposition — a new HIGH on a running image needs a disposition, full
    # stop. Delta-scoped, so it never demands the one-time baseline sweep.
    live = live_attested_images()
    cur_high = gate_ids_by_image(report, "HIGH")
    prev_high = gate_ids_by_image(newest, "HIGH")
    triaged_any = triaged_any_pairs()
    new_high_uncovered: list[tuple[str, str]] = []
    if live:
        for image in sorted(set(cur_high) & live):
            for vid in sorted(cur_high[image] - prev_high.get(image, set())):
                if (image, vid) not in triaged_any:
                    new_high_uncovered.append((image, vid))
    if new_high_uncovered:
        by_img: dict[str, list[str]] = {}
        for image, vid in new_high_uncovered:
            by_img.setdefault(image, []).append(vid)
        for image in sorted(by_img):
            vids = ", ".join(by_img[image])
            n = len(by_img[image])
            errors.append(
                f"VEX regression: {image} (live-attested) gained {n} NEW "
                f"untriaged HIGH vulnerability{'s' if n != 1 else ''} vs the "
                f"newest ledger snapshot ({newest_ts.date()}) with no triage "
                f"disposition: {vids}"
            )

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
    n_high = sum(len(v) for v in cur_high.values())
    print(f"  ✅ no new untriaged CRITICAL vs newest ledger snapshot "
          f"({newest_ts.date()}, {len(history)} snapshot(s), {n_cur} CRITICAL "
          f"id(s) tracked); {n_high} HIGH id(s) tracked over "
          f"{len(live)} live-attested image(s)")
    print("✅ VEX delta / regression gate: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
