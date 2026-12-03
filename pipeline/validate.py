# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""Rubric validator — stdlib-only so it is importable by tests without deps.

Enforces the published lead rubric (rubric.json): integer criteria within the
score range, weighted total recomputed server-side (fudged arithmetic is a
reject), and hard gates. Source entries must be https URLs; the
`verified` flag records that the citation resolves and supports the claim —
resolution itself is checked by the live validator path, not here.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

RUBRIC = json.loads((Path(__file__).parent / "rubric.json").read_text())

_URL = re.compile(r"^https://[^\s]+$")
_EPS = 1e-9


def _err(field: str, expected, actual, msg: str) -> dict:
    return {"field": field, "expected": expected, "actual": actual, "message": msg}


def validate_lead(lead: dict, rubric: dict | None = None) -> list[dict]:
    r = rubric or RUBRIC
    lo, hi = r["score_range"]
    errors: list[dict] = []

    if abs(sum(r["weights"].values()) - 1.0) > 1e-6:
        errors.append(_err("rubric.weights", "sum == 1.0",
                            sum(r["weights"].values()), "published weights must sum to 1.0"))

    scores = lead.get("scores") or {}
    for crit in r["criteria"]:
        v = scores.get(crit)
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            errors.append(_err(f"scores.{crit}", f"integer {lo}-{hi}", v,
                               "criterion score out of range or not an integer"))
    for extra in set(scores) - set(r["criteria"]):
        errors.append(_err(f"scores.{extra}", "declared criterion only", None,
                           "unknown criterion cannot be scored"))

    recomputed = None
    if not any(e["field"].startswith("scores.") for e in errors):
        recomputed = round(sum(scores[c] * r["weights"][c] for c in r["criteria"]), 6)
        declared = lead.get("score")
        if not isinstance(declared, (int, float)) or abs(float(declared) - recomputed) > 1e-6:
            errors.append(_err("score", recomputed, declared,
                               "weighted total must equal the recomputed sum (no fudging)"))

    gates = lead.get("gates") or {}
    for gate, want in r["gates"].items():
        if gate == "min_verified_sources":
            n = sum(1 for s in lead.get("sources", []) if s.get("verified"))
            if n < want:
                errors.append(_err("sources", f">= {want} verified", n,
                                   "at least one verified source is required"))
        elif gates.get(gate) is not want:
            errors.append(_err(f"gates.{gate}", want, gates.get(gate),
                               "hard gate failed — lead is rejected, not rescored"))

    for i, s in enumerate(lead.get("sources", [])):
        u = s.get("url", "")
        if not _URL.match(u):
            errors.append(_err(f"sources[{i}].url", "https URL", u,
                               "every claim needs a resolving source URL"))
    return errors


def rubric_version() -> str:
    return RUBRIC["version"]
