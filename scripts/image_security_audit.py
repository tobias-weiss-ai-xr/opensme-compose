#!/usr/bin/env python3
"""
image_security_audit.py — audit provenance, secrets, CVEs, and pinning for
all canonical compose images.

Usage:
    python3 scripts/image_security_audit.py [--output REPORT.json]
                         [--inventory_FILE] [--scan-dir DIR] [--skip-scan]

Produces an actionable report covering:
- Pinning status (mutable tag / digest / allowlist)
- CVEs by severity per image
- Images without SBOM/scan evidence
- Local-build images CI cannot resolve (skipped with a recorded reason —
  see tobias-weiss-ai-xr/opensme-compose#44)
- Recommendations (prefer digest-pin via pinned-images.env, then semantic tag)

The owned-image CRITICAL gate (live-block semantics) is unchanged: CRITICALs
on registry-owned images still fail this script regardless of baseline mode.
"""

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def load_json(path):
    with open(path) as f:
        return json.load(f)

def inventory_images(inventory_path):
    """Load canonical images from fleet-inventory.tsv."""
    images = []
    with open(inventory_path) as f:
        next(f)  # skip header
        for line in f:
            parts = line.strip().split("\t")
            if len(parts) >= 2 and parts[1]:
                images.append(parts[1])
    return sorted(set(images))


def inventory_sources(inventory_path) -> dict[str, str]:
    """Map each canonical image to its fleet-inventory.tsv source column
    ('local-build', 'owned', 'upstream', 'host-infra'). Last row wins, which
    matches how the inventory is generated (host-infra rows are appended)."""
    sources: dict[str, str] = {}
    with open(inventory_path) as f:
        next(f)  # skip header
        for line in f:
            parts = line.strip().split("\t")
            if len(parts) >= 4 and parts[1]:
                sources[parts[1]] = parts[3]
    return sources


def registry_qualified(image: str) -> bool:
    """True when the reference names a registry host — the first path
    component carries a dot or a port (ghcr.io/…, registry.openedusuite.org/…,
    localhost:5000/…). Bare names (invoiceninja-pg:5, raisfast:0.4.2) default
    to docker.io and are NOT registry-resolvable for local-build images."""
    if "/" not in image:
        return False
    first = image.split("/", 1)[0]
    return "." in first or ":" in first


def pin_status(image, allowlist):
    """Classify image: digest-pinned, tagged, mutable-allowlisted, or FAIL."""
    # a digest anywhere in the reference pins the artifact
    # (name:tag@sha256:... is the canonical pinned-images.env form)
    if "@sha256:" in image:
        return "digest-pinned", "OK"
    if ":" not in image:
        return "untagged", "FAIL"
    if image.endswith(":latest"):
        tag = image
        for al in allowlist:
            if al.strip() and not al.strip().startswith("#"):
                al_img = al.split("|")[0].strip()
                if al_img == tag:
                    return "allowlisted", "OK"
        return "mutable-latest", "FAIL"
    return "tagged", "OK"

def load_scans(scan_dir):
    """Load all Trivy scan results from scan_dir/*.trivy.json + meta.json."""
    scans = {}
    for meta_path in scan_dir.glob("*.meta.json"):
        # meta files: <safe_name>-<hash>.meta.json
        # trivy files: <safe_name>-<hash>.trivy.json
        # meta: name-<hash>.meta.json -> stem = name-<hash>.meta
        # trivy: name-<hash>.trivy.json
        base_stem = meta_path.stem  # removes .json
        if base_stem.endswith(".meta"):
            base_stem = base_stem[:-5]  # remove .meta
        trivy_name = base_stem + ".trivy.json"
        trivy_path = meta_path.parent / trivy_name
        if not trivy_path.exists():
            continue
        meta = load_json(str(meta_path))
        img = meta.get("image", "")
        if not img:
            continue
        try:
            scan = load_json(str(trivy_path))
        except Exception:
            continue
        # Also try to match with normalized form
        scans[img] = scan
        # Add normalized lowercased for lookup
        scans[img.lower()] = scan
        # Digest-pinned inventory refs (name:tag@sha256:…) must resolve to
        # the scan taken under the bare name:tag — the digest only hardens
        # the reference, the scanned artifact is keyed on the tag.
        bare = img.split("@", 1)[0]
        scans.setdefault(bare, scan)
        scans.setdefault(bare.lower(), scan)
    return scans

def image_hash(img):
    return hashlib.sha256(img.encode()).hexdigest()[:16]

def severity_tally(vulns):
    tally = defaultdict(int)
    for v in vulns:
        sev = v.get("Severity", "UNKNOWN")
        tally[sev] += 1
    return dict(tally)

def vulns_for(doc):
    """Extract all vulnerabilities from a Trivy scan doc."""
    vulns = []
    for r in doc.get("Results", []):
        ext = r.get("Result", r)
        for v in ext.get("Vulnerabilities", []):
            vulns.append(v)
    return vulns

def main() -> int:
    parser = argparse.ArgumentParser(description="Image security audit")
    parser.add_argument("--output", default=str(ROOT / "docs/sbom/image-security-audit.json"))
    parser.add_argument("--inventory", default=str(ROOT / "docs/sbom/fleet-inventory.tsv"))
    parser.add_argument("--scan-dir", default=str(ROOT / "docs/sbom/artifacts/scan"))
    parser.add_argument("--allowlist", default=str(ROOT / "scripts/no-latest-allowlist.txt"))
    parser.add_argument("--skip-scan", action="store_true")
    args = parser.parse_args()

    inventory_path = Path(args.inventory)
    scan_dir = Path(args.scan_dir)
    allowlist_path = Path(args.allowlist)
    output_path = Path(args.output)

    if not inventory_path.exists():
        print(f"Error: inventory not found: {inventory_path}", file=sys.stderr)
        return 1

    # Load allowlist
    allowlist = []
    if allowlist_path.exists():
        with open(allowlist_path) as f:
            for line in f:
                allowlist.append(line.rstrip("\n"))

    images = inventory_images(inventory_path)
    sources = inventory_sources(inventory_path)
    # Digest coverage: rows whose reference (or digest column) carries a
    # sha256 pin are counted as digest-pinned.
    digest_rows = 0
    with open(inventory_path) as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3 or parts[0] == "service":
                continue
            if "@sha256:" in parts[1] or (parts[2] and parts[2] != "-"):
                digest_rows += 1
    scans = {}
    scan_docs = {}
    if not args.skip_scan and scan_dir.exists():
        scans = load_scans(scan_dir)

    # Build findings
    report = {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inventory_digest": hashlib.sha256("\n".join(images).encode()).hexdigest(),
        "summary": {"total_images": len(images), "scanned": 0, "unscanned": 0, "local_build_skipped": 0},
        "pinning": {"digest_pinned": digest_rows, "tagged": 0, "allowlisted": 0, "fail": 0},
        "cve_totals": {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "UNKNOWN": 0},
        "images": {},
        "recommendations": [],
    }

    for img in images:
        # Pin status
        pin_status_val, pin_ok = pin_status(img, allowlist)
        key = pin_status_val.replace("-", "_")
        report["pinning"][key] = report["pinning"].get(key, 0) + 1
        if pin_status_val == "fail":
            report["recommendations"].append(
                f"{img}: replace mutable/untagged reference with specific tag or digest"
            )

        # Scan status - try exact match, lowercased, and the digest-stripped
        # form (inventory refs may be digest-pinned: name:tag@sha256:…).
        img_lower = img.lower()
        img_bare = img.split("@", 1)[0]
        scan = (
            scans.get(img)
            or scans.get(img_lower)
            or scans.get(img_bare)
            or scans.get(img_bare.lower())
        )
        skip_reason = ""
        if scan:
            report["summary"]["scanned"] += 1
            scan_docs[img] = scan
            vulns = vulns_for(scan)
            tally = severity_tally(vulns)
            for sev, cnt in tally.items():
                report["cve_totals"][sev] = report["cve_totals"].get(sev, 0) + cnt
        else:
            report["summary"]["unscanned"] += 1
            if sources.get(img) == "local-build" and not registry_qualified(img):
                # tobias-weiss-ai-xr/opensme-compose#44: a bare local-build
                # (no registry host, e.g. invoiceninja-pg:5) cannot be pulled
                # in CI — syft falls through to a docker.io pull and dies
                # UNAUTHORIZED. The CI SBOM/scan steps skip it by design, so
                # record WHY it is unscanned instead of reporting a plain
                # gap. The scan evidence for it comes from the build host,
                # where the image exists locally. Registry-backed local builds
                # (owned ghcr) stay on the normal "no scan" path: CI CAN pull
                # them, so a missing scan there is a real gap.
                skip_reason = (
                    "local build, not registry-backed — cannot be pulled or "
                    "built in CI (tobias-weiss-ai-xr/opensme-compose#44); "
                    "scan evidence must come from the build host"
                )
                report["summary"]["local_build_skipped"] += 1
                report["recommendations"].append(
                    f"{img}: SKIPPED — {skip_reason}"
                )
            else:
                # Relative path in committed evidence: an absolute build-host
                # path (e.g. /home/<user>/git/…) is a host-filesystem leak
                # that the CI internal-ref scan correctly rejects.
                scan_rel = Path(args.scan_dir).resolve().relative_to(ROOT) if Path(args.scan_dir).resolve().is_relative_to(ROOT) else Path(args.scan_dir)
                report["recommendations"].append(
                    f"{img}: no Trivy scan found in {scan_rel}"
                )

        report["images"][img] = {
            "pin": pin_status_val,
            "pin_ok": pin_ok == "OK",
            "has_scan": scan is not None,
            "owned": img.startswith("ghcr.io/tobias-weiss-ai-xr/"),
            "source": sources.get(img, ""),
            **({"skip_reason": skip_reason} if skip_reason else {}),
            "cve_tally": severity_tally(vulns_for(scan)) if scan else {},
        }

    # ── VEX-justified findings ───────────────────────────────────────
    # A not_affected statement in docs/sbom/openvex.json (built from
    # sbom-triage.json by build_vex.py, justification REQUIRED) marks a
    # (image, CVE) pair as triaged. The owned gate below counts only
    # UNJUSTIFIED CRITICALs — a justified exception unblocks the image
    # without hiding the raw counts, mirroring the VEX gate semantics.
    justified = set()
    openvex_path = ROOT / "docs/sbom/openvex.json"
    if openvex_path.exists():
        try:
            openvex = load_json(openvex_path)
            for st in openvex.get("statements", []):
                if st.get("status") != "not_affected":
                    continue
                vid = (st.get("vulnerability") or {}).get("name")
                for prod in st.get("products", []) or []:
                    pid = prod.get("@id", "").split("@", 1)[0]
                    if vid:
                        justified.add((pid, vid))
        except (json.JSONDecodeError, KeyError):
            pass  # malformed VEX: gate on raw counts, the VEX gate also fails

    # ── Owned-image CRITICAL gate ────────────────────────────────────
    # Images under the repo-owned ghcr namespace are ours to fix: a
    # CRITICAL there blocks. CRITICALs in upstream images stay warning-
    # only until the SBOM_BASELINE triage lands (tracked, not excused).
    # CRITICALs carrying a VEX not_affected statement (justified,
    # reviewed in sbom-triage.json) do not block — the raw tally keeps
    # counting them so the exception stays visible.
    owned_crit = []
    for img, t in sorted(report["images"].items()):
        if not t.get("owned"):
            continue
        raw = t.get("cve_tally", {}).get("CRITICAL", 0)
        if raw <= 0:
            continue
        doc = scan_docs.get(img)
        scan_vulns = vulns_for(doc) if doc else []
        just = sum(
            1
            for v in scan_vulns
            if (v.get("Severity") or "").upper() == "CRITICAL"
            and (img.split("@", 1)[0], v.get("VulnerabilityID")) in justified
        )
        unj = raw - just
        if unj > 0:
            owned_crit.append(
                f"{img}: {unj} CRITICAL"
                + (f" ({just} justified via VEX)" if just else "")
            )
        elif just:
            report.setdefault("vex_justified_review", []).append(
                f"{img}: {raw} CRITICAL justified via VEX — keep exceptions reviewed"
            )
    report["owned_critical_gate"] = {
        "fail": bool(owned_crit),
        "findings": owned_crit,
    }

    # Sort recommendations for determinism
    report["recommendations"] = sorted(set(report["recommendations"]))
    report["vex_justified_review"] = sorted(set(report.get("vex_justified_review", [])))

    # Upgrade critical recommendations
    ml = report["pinning"].get("mutable_latest", 0)
    untagged = report["pinning"].get("untagged", 0)
    if ml > 0:
        report["recommendations"].append(
            f"Pinning: {ml} image(s) use :latest without allowlist entry — "
            "add to scripts/no-latest-allowlist.txt or use specific tags"
        )
    if untagged > 0:
        report["recommendations"].append(
            f"Pinning: {untagged} image(s) are untagged — "
            "pin by digest via pinned-images.env"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(report, f, indent=2)

    # Print summary
    pin = report["pinning"]
    ml = pin.get("mutable_latest", 0)
    unt = pin.get("untagged", 0)
    print(f"Pinning: {pin.get('digest_pinned', 0)} digest / {pin.get('tagged', 0)} tagged / "
          f"{pin.get('allowlisted', 0)} allowlisted / {ml} mutable-latest FAIL / {unt} untagged FAIL")
    print(f"Scanned: {report['summary']['scanned']}/{report['summary']['total_images']}")
    if report["summary"]["local_build_skipped"]:
        print(f"Local-build skipped (not resolvable in CI): "
              f"{report['summary']['local_build_skipped']}")
    print(f"CVEs: {report['cve_totals']}")
    if report["recommendations"]:
        print(f"\nRecommendations ({len(report['recommendations'])}):")
        for r in report["recommendations"][:10]:
            print(f"  - {r}")
        if len(report["recommendations"]) > 10:
            print(f"  ... and {len(report['recommendations']) - 10} more")
    else:
        print("\nNo recommendations — all images pinned and scanned.")

    if report["owned_critical_gate"]["fail"]:
        print("\nOWNED-CRITICAL GATE FAIL:")
        for f_ in report["owned_critical_gate"]["findings"]:
            print(f"  - {f_}")
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
