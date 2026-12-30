#!/usr/bin/env python3
"""
sbom_strict_report.py - strict-mode burn-down PLANNER (offline, stdlib only).

Reads the same evidence the VEX gate reads (docs/sbom/artifacts/scan/*.trivy.json
plus sbom-triage.json), joins findings against the triage file exactly the way
scripts/build_vex.py does, and reports the CRITICAL/HIGH findings that are
still WITHOUT a reviewed `not_affected` disposition - the exact debt that keeps
`SBOM_BASELINE=0` (strict mode) from flipping.

This is a PLANNING tool, not a gate and not an excuse machine:

  * it never writes anything - the scan artifacts, the triage file, the VEX
    report and the ledger are opened read-only, so running it can never
    "improve" the evidence it reports on;
  * it never decides that a finding is harmless. Every tranche below is a
    CLASS of findings whose disposition can be verified mechanically in bulk
    (kernel headers, Go stdlib rebuilt by the image, distro-fixed base
    packages, upstream-unfixed) - each still needs a reviewed, reasoned
    sbom-triage.json entry before it leaves the gate counter;
  * it exits 0 even with findings present (the debt is the input, not a
    failure of the report).

Usage:
    python3 scripts/sbom_strict_report.py            # readable text summary
    python3 scripts/sbom_strict_report.py --json     # machine-readable plan
    python3 scripts/sbom_strict_report.py --list kernel-headers
        # read-only dump of the (image, vulnerability, package, installed)
        # rows of one tranche - the mechanically derived input a bulk triage
        # entry set is built from (never hand-typed).

Output (--json): {gate_findings, by_package, by_image, tranches,
recommended_tranches} where `recommended_tranches` is the same list under its
long name for readers that prefer it.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

# The join, the finding dedup and the triage validation are the gate's own
# logic; importing build_vex (module-level only defines constants and pure
# helpers, main() is never called) keeps this report from drifting away from
# the counter it is supposed to explain.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_vex  # noqa: E402  (sibling script, see above)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCAN = ROOT / "docs" / "sbom" / "artifacts" / "scan"
DEFAULT_TRIAGE = ROOT / "sbom-triage.json"

# Debian/Alpine packages that ship kernel HEADERS only. The vulnerable
# subsystem (ksmbd, netfilter, ...) is kernel code; no kernel image or module
# is present in a container filesystem and the container executes the HOST
# kernel, so `component_not_present` is the matching OpenVEX justification.
KERNEL_HEADER_PACKAGES = {"linux-libc-dev", "linux-kernel-headers"}
KERNEL_HEADER_PREFIXES = ("linux-headers-", "kernel-headers-")

TRANCHE_ORDER = (
    "kernel-headers",
    "go-stdlib-rebuild",
    "base-image-refresh",
    "upstream-unfixed",
    "residual",
)


def is_kernel_header(pkg: str) -> bool:
    return pkg in KERNEL_HEADER_PACKAGES or pkg.startswith(KERNEL_HEADER_PREFIXES)


def class_index(docs: list[dict]) -> dict[tuple, str]:
    """(image, vulnerability, pkg, installed) -> Trivy result Class.

    build_vex.findings_for() drops the result block metadata (it does not need
    it); the tranche classifier does, so it is re-indexed here from the very
    same documents, keyed exactly like build_vex's dedup key.
    """
    index: dict[tuple, str] = {}
    for doc in docs:
        image = doc["meta"].get("image", "")
        for result in doc["scan"].get("Results", []) or []:
            for vuln in result.get("Vulnerabilities", []) or []:
                vid, pkg = vuln.get("VulnerabilityID"), vuln.get("PkgName")
                if not vid or not pkg:
                    continue
                index[(image, vid, pkg, vuln.get("InstalledVersion"))] = (
                    result.get("Class") or ""
                )
    return index


def tranche_of(finding: dict, result_class: str) -> str:
    """Bulk-verifiable class of one open gate finding (first match wins)."""
    if is_kernel_header(finding["pkg"]):
        return "kernel-headers"
    if result_class == "lang-pkgs" and finding["pkg"] == "stdlib" and finding["fixed"]:
        return "go-stdlib-rebuild"
    if result_class == "os-pkgs" and finding["fixed"]:
        return "base-image-refresh"
    if not finding["fixed"]:
        return "upstream-unfixed"
    return "residual"


TRANSCHE_RATIONALE = {
    "kernel-headers": (
        "Debian linux-libc-dev and friends ship kernel headers under "
        "/usr/include/linux only; no kernel image or module is in the "
        "container filesystem and containers execute the host kernel, so the "
        "vulnerable code is not present (component_not_present) - verifiable "
        "per (image, vulnerability) in one pass."
    ),
    "go-stdlib-rebuild": (
        "Go stdlib findings are compiled into the image's Go binaries; a fixed "
        "toolchain exists, so the debt clears with an image rebuild (an "
        "upstream bump), not with per-CVE reasoning."
    ),
    "base-image-refresh": (
        "Distro packages with a published fixed version; a base-image refresh "
        "(Debian security update) clears them wholesale without per-CVE triage."
    ),
    "upstream-unfixed": (
        "No fixed version is published anywhere, so these cannot be excused "
        "yet - track them until upstream ships a fix or the package is dropped."
    ),
    "residual": (
        "Everything else (mixed lang-pkgs, vendored modules): needs per-CVE "
        "review before strict mode can flip; no bulk argument applies."
    ),
}


def open_findings(docs: list[dict], triage: list[dict]) -> list[dict]:
    """CRITICAL/HIGH findings without a not_affected triage disposition.

    Same join build_vex.py uses: exceptions are keyed by
    (image, vulnerability); a finding leaves the gate counter only through a
    `not_affected` entry (any other status is scheduled debt, still counted).
    """
    exceptions = {
        (entry.get("image"), entry.get("vulnerability")): entry for entry in triage
    }
    findings = [f for doc in docs for f in build_vex.findings_for(doc)]
    return [
        f for f in findings
        if f["severity"] in build_vex.GATE_SEVERITIES
        and exceptions.get((f["image"], f["vulnerability"]), {}).get("status")
        != "not_affected"
    ]


def build_plan(docs: list[dict], open_gate: list[dict],
               classes: dict[tuple, str]) -> dict:
    by_package = Counter(f["pkg"] for f in open_gate)
    by_image = Counter(f["image"] for f in open_gate)
    per_tranche: dict[str, list[dict]] = {name: [] for name in TRANCHE_ORDER}
    for f in open_gate:
        result_class = classes.get(
            (f["image"], f["vulnerability"], f["pkg"], f["installed"]), ""
        )
        per_tranche[tranche_of(f, result_class)].append(f)

    def _top(counter: Counter, limit: int = 3) -> list[str]:
        return [name for name, _ in counter.most_common(limit)]

    tranches = []
    for name in sorted(
        TRANCHE_ORDER,
        key=lambda n: (-len(per_tranche[n]), TRANCHE_ORDER.index(n)),
    ):
        rows = per_tranche[name]
        if not rows:
            continue
        tranches.append({
            "name": name,
            "count": len(rows),
            "rationale": TRANSCHE_RATIONALE[name],
            "packages": _top(Counter(f["pkg"] for f in rows)),
            "images": _top(Counter(f["image"] for f in rows)),
        })
    return {
        "gate_findings": len(open_gate),
        "by_package": dict(sorted(by_package.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_image": dict(sorted(by_image.items(), key=lambda kv: (-kv[1], kv[0]))),
        "tranches": tranches,
        "recommended_tranches": tranches,
        "planning_only": True,
    }


def text_report(plan: dict, scan_count: int, triage_count: int) -> str:
    gate = plan["gate_findings"]
    lines = [
        "SBOM strict-mode burn-down plan (planning only, nothing is excused)",
        f"  scan artifacts: {scan_count} image scan(s)",
        f"  triage entries: {triage_count}",
        f"  open CRITICAL/HIGH without a not_affected disposition: {gate}",
        "",
        "top packages (open findings):",
    ]
    for pkg, count in list(plan["by_package"].items())[:10]:
        lines.append(f"  {count:5d}  {pkg}")
    lines.append("")
    lines.append("top images (open findings):")
    for image, count in list(plan["by_image"].items())[:10]:
        lines.append(f"  {count:5d}  {image}")
    lines.append("")
    lines.append("next three tranches (bulk-verifiable classes, ranked):")
    for tranche in plan["tranches"][:3]:
        lines.append(f"  {tranche['count']:5d}  {tranche['name']}")
        lines.append(f"          {tranche['rationale']}")
        lines.append(
            "          packages: "
            + ", ".join(tranche["packages"])
            + " | images: "
            + ", ".join(tranche["images"])
        )
    lines.append("")
    lines.append(
        "this report plans; it never justifies. Every finding above still "
        "needs a reviewed sbom-triage.json entry."
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="strict-mode burn-down planner over the SBOM scan evidence"
    )
    parser.add_argument("--scan-dir", default=str(DEFAULT_SCAN))
    parser.add_argument("--triage", default=str(DEFAULT_TRIAGE))
    parser.add_argument("--json", action="store_true",
                        help="emit the machine-readable plan on stdout")
    parser.add_argument("--list", metavar="TRANCHE",
                        choices=list(TRANCHE_ORDER),
                        help="read-only dump of one tranche's findings "
                             "(image, vulnerability, package, installed) - "
                             "the mechanically derived input for a bulk "
                             "triage entry set")
    args = parser.parse_args()

    scan_dir = Path(args.scan_dir)
    docs = build_vex.scan_files(scan_dir)
    if not docs:
        print(f"sbom_strict_report: no scan artifacts under {scan_dir}",
              file=sys.stderr)
        return 1
    try:
        triage = build_vex.load_triage(Path(args.triage))
    except Exception as exc:
        print(f"sbom_strict_report: {exc}", file=sys.stderr)
        return 1

    open_gate = open_findings(docs, triage)

    if args.list:
        classes = class_index(docs)
        rows = [
            f for f in open_gate
            if tranche_of(
                f, classes.get((f["image"], f["vulnerability"], f["pkg"],
                                f["installed"]), "")
            ) == args.list
        ]
        rows.sort(key=lambda f: (f["image"], f["vulnerability"]))
        print(json.dumps([
            {
                "image": f["image"],
                "vulnerability": f["vulnerability"],
                "package": f["pkg"],
                "installed": f["installed"],
                "fixed": f["fixed"],
                "severity": f["severity"],
            }
            for f in rows
        ], indent=2))
        return 0

    plan = build_plan(docs, open_gate, class_index(docs))
    if args.json:
        print(json.dumps(plan, indent=2))
    else:
        print(text_report(plan, len(docs), len(triage)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
