#!/usr/bin/env python3
"""
tests/00-static/check_handbooks.py — P6 handbooks gate.

The P6 launch plan names three handbooks. This gate keeps them real:

  R1 — the three files exist: docs/runbook-operator.md (operator runbook:
       CI gates, backup/restore, reboot recovery, the upgrade train),
       docs/admin-guide.md (tenant administration, one page per topic) and
       docs/pricing.md (the pricing / service-model note).
  R2 — docs-as-contract: every handbook is indexed in docs/README.md (the
       same commit rule every docs/*.md obeys — a handbook nobody can find
       is a handbook that rots).
  R3 — the runbook cites the executable counterparts it walks an operator
       through (scripts/upgrade.sh, scripts/restore.sh,
       scripts/suite-monitor.sh) and EVERY scripts/… path cited in any
       handbook resolves to a real file — a runbook whose commands 404 is
       worse than no runbook.
  R4 — the admin guide is the promised page-per-topic guide (≥ 10 H2
       sections) covering the manifest → instance-factory tenant path,
       quota, users, SSO apps and secret rotation.
  R5 — pricing.md stays consulting-only: it carries the Apache-2.0 +
       consulting-only + contact anchors, and NEVER license-tier /
       open-core / "Supported-Lizenz" language or a service-count claim
       ("N services") — the software is free Apache-2.0 FOSS and the only
       thing sold is consulting (README.md License section is the source).
  R6 — wiring: tests/run.py Layer 0 + docs/VALIDATION.md (table row before
       the CHECK-INVENTORY fence + a fence entry inside it).
  R7 — tooth: a MUTATIONS entry in check_mutations.py flips THIS gate red
       by inserting license-tier language into pricing.md — the pricing
       page must not be able to rot back into a software-shop story
       silently.

Usage:  python3 tests/00-static/check_handbooks.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import importlib.util
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

DOCS = ROOT / "docs"
RUNBOOK = DOCS / "runbook-operator.md"
ADMIN = DOCS / "admin-guide.md"
PRICING = DOCS / "pricing.md"
DOC_INDEX = DOCS / "README.md"
VALIDATION = DOCS / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

HANDBOOKS = (RUNBOOK, ADMIN, PRICING)

# R3: the three scripts the runbook MUST walk the operator through.
REQUIRED_RUNBOOK_SCRIPTS = (
    "scripts/upgrade.sh",
    "scripts/restore.sh",
    "scripts/suite-monitor.sh",
)
# R4: the executable counterparts the admin guide must name.
REQUIRED_ADMIN_SCRIPTS = (
    "scripts/instance-factory.py",
    "scripts/bootstrap-company.py",
    "scripts/factory-quota.py",
    "scripts/rotate-client-secret.py",
)
SCRIPT_REF_RE = re.compile(r"scripts/[A-Za-z0-9][A-Za-z0-9._/-]*")
H2_RE = re.compile(r"^## ", re.MULTILINE)

# R5: pricing.md describes a free-software project with a consulting
# service model — never a software shop. These substrings must not appear.
FORBIDDEN_IN_PRICING = (
    "open-core",
    "open core",
    "edition",            # Community/Enterprise/… editions are not ours to sell
    "enterprise",
    "lizenz",             # German license-speak ("Supported-Lizenz", …)
    "licence",
    "license tier",
    "licence tier",
    "paid tier",
    "free tier",
    "premium tier",
    "premium plan",
    "freemium",
)
# ... and no service-count claims ("40+ services", "25 services", …).
SERVICE_COUNT_RE = re.compile(r"\b\d[\d.,]*\s*\+?\s*services\b", re.IGNORECASE)
# R5 anchors: the FOSS + consulting-only + contact message must stay.
REQUIRED_IN_PRICING = (
    "Apache-2.0",
    "consulting",
    "opensme@graphwiz.ai",
    "mailto:opensme@graphwiz.ai",
)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    room = Result("sme-handbooks")
    room.header(
        "Layer 0: P6 handbooks gate (operator runbook + admin guide + "
        "consulting-only pricing note)"
    )

    def check(cond: bool, msg: str) -> None:
        (room.ok if cond else room.fail)(msg)

    # ── R1: the three handbooks exist ────────────────────────────────
    room.info("Check 1: the three P6 handbooks exist")
    for path in HANDBOOKS:
        check(path.exists(), f"{path.relative_to(ROOT)} exists")
    if not all(p.exists() for p in HANDBOOKS):
        return 0 if room.summary() else 1

    # ── R2: docs-as-contract — indexed in docs/README.md ─────────────
    room.info("Check 2: every handbook is indexed in docs/README.md")
    index = read_text(DOC_INDEX)
    for path in HANDBOOKS:
        name = path.name
        check(f"]({name})" in index,
              f"docs/README.md links {name} (docs-as-contract, same-commit rule)")

    # ── R3: the runbook cites real scripts ───────────────────────────
    room.info("Check 3: runbook cites its scripts — and every cited script exists")
    runbook = read_text(RUNBOOK)
    for script in REQUIRED_RUNBOOK_SCRIPTS:
        check(script in runbook,
              f"runbook-operator.md references {script}")
    for path, label in ((RUNBOOK, "runbook-operator.md"),
                        (ADMIN, "admin-guide.md"),
                        (PRICING, "pricing.md")):
        for ref in sorted(set(SCRIPT_REF_RE.findall(read_text(path)))):
            check((ROOT / ref).exists(),
                  f"{label} script reference exists: {ref}")

    # ── R4: admin guide = the promised page-per-topic guide ──────────
    room.info("Check 4: admin guide is the page-per-topic guide (≥ 10 sections)")
    admin = read_text(ADMIN)
    h2 = H2_RE.findall(admin)
    check(len(h2) >= 10,
          f"admin-guide.md has ≥ 10 H2 sections (found {len(h2)}) — one page per topic")
    for topic in ("company.example.yml", "quota", "users", "sso",
                  "rotate-client-secret", "instance-factory"):
        check(topic in admin.lower(),
              f"admin-guide.md covers {topic!r}")

    # ── R5: pricing.md stays consulting-only ─────────────────────────
    room.info("Check 5: pricing.md = free Apache-2.0 FOSS + consulting only")
    pricing = read_text(PRICING)
    low = pricing.lower()
    for anchor in REQUIRED_IN_PRICING:
        check(anchor in pricing,
              f"pricing.md states the anchor {anchor!r}")
    for token in FORBIDDEN_IN_PRICING:
        check(token not in low,
              f"pricing.md free of license-shop language: {token!r} absent")
    check(not SERVICE_COUNT_RE.search(pricing),
          "pricing.md makes no service-count claim (no '<N> services')")

    # ── R6: wiring — runner + VALIDATION.md row + fence ──────────────
    room.info("Check 6: wired into run.py Layer 0 + docs/VALIDATION.md")
    runner = read_text(RUNNER)
    check("tests/00-static/check_handbooks.py" in runner,
          "tests/run.py Layer 0 runs check_handbooks.py")
    validation = read_text(VALIDATION)
    head, _, fence = validation.partition(IV_START)
    check("check_handbooks.py" in head,
          "docs/VALIDATION.md has the handbooks (P6) table row")
    fenced = fence.split(IV_END, 1)[0] if fence else ""
    check(bool(fenced) and "check_handbooks.py" in fenced,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists check_handbooks.py")

    # ── R7: self tooth-assertion (sibling pattern) ───────────────────
    room.info("Check 7: mutation tooth — license-tier language flips THIS gate red")
    mutations = read_text(MUTATIONS)
    check("check_handbooks.py" in mutations,
          "a mutation tooth targets check_handbooks.py — the pricing page "
          "would otherwise rot back into license language silently")
    cm = _load(MUTATIONS, "check_mutations_handbooks_gate")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_handbooks.py"]
    check(len(teeth) == 1,
          "exactly one MUTATIONS entry targets check_handbooks.py")
    if teeth:
        tooth = teeth[0]
        check(tooth.get("file") == "docs/pricing.md"
              and "license tier" in tooth.get("new", ""),
              "the tooth inserts license-tier language into docs/pricing.md")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
