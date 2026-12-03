#!/usr/bin/env python3
"""check_pipeline_rubric.py — Layer 0 guard for the pipeline rubric machine.

Pure-function contract (no server, no third-party imports): the validator
MUST reject fudged arithmetic, out-of-range or unknown criteria, missing
verified sources and failed gates; the stage machine MUST enforce the legal
transition table and the human-only reopen rule. Provenance: the rubric is
copied from the marketing-research corpus (upstream of record) — a
cross-repo drift test runs when MARKETING_RESEARCH_DIR is exported.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pipeline"))
from conftest import Result  # noqa: E402

import validate as V  # noqa: E402
import app as A  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _lead(**over):
    lead = {"scores": {"fit": 4, "region": 3, "size": 5, "evidence": 4, "timing": 2},
            "score": 4 * .35 + 3 * .25 + 5 * .15 + 4 * .15 + 2 * .10,
            "gates": {"b2b": True, "region_reachable": True},
            "sources": [{"url": "https://example.com/case", "verified": True}]}
    lead.update(over)
    return lead


def main() -> int:
    r = Result("pipeline-rubric")
    r.header("Layer 0: pipeline rubric + stage machine")

    def check(name, cond):
        (r.ok if cond else (lambda m="": r.fail(m)))(name)

    check("rubric weights sum to 1.0", abs(sum(V.RUBRIC["weights"].values()) - 1) < 1e-9)
    check("rubric pins a version", bool(V.rubric_version()))
    check("provenance header present", "marketing-research" in V.RUBRIC.get("_provenance", ""))

    ok, lead = A.create_lead(_lead(), "ada", "human")
    check("valid lead accepted (201)", ok == 201)
    check("total recomputed not echoed", lead["score"] == round(4*.35+3*.25+5*.15+4*.15+2*.10, 6))
    check("rubric version pinned on record", lead["rubric_version"] == V.rubric_version())

    bad = _lead(score=5.0)
    code, body = A.create_lead(bad, "ada", "human")
    check("fudged arithmetic rejected (422)", code == 422 and any(
        e["field"] == "score" for e in body["errors"]))

    code, _ = A.create_lead(_lead(scores={**_lead()["scores"], "fit": 6}), "ada", "human")
    check("out-of-range score rejected", code == 422)
    code, _ = A.create_lead(_lead(scores={**_lead()["scores"], "vibes": 3}), "ada", "human")
    check("unknown criterion rejected", code == 422)
    code, _ = A.create_lead(_lead(gates={"b2b": False, "region_reachable": True}), "ada", "human")
    check("hard gate rejection", code == 422)
    code, _ = A.create_lead(_lead(sources=[{"url": "http://plain.example", "verified": True}]),
                            "ada", "human")
    check("http (non-https) source rejected", code == 422)
    code, _ = A.create_lead(_lead(sources=[{"url": "https://x.example", "verified": False}]),
                            "ada", "human")
    check("unverified source count rejected", code == 422)

    opp = {"stage": "meeting", "history": []}
    check("legal transition", A.transition(opp, "quote", "ada", "agent")[0] == 200)
    opp = {"stage": "lost", "history": []}
    check("agent reopen denied (403)", A.transition(opp, "new", "bot", "agent")[0] == 403)
    opp = {"stage": "lost", "history": []}
    check("human reopen allowed", A.transition(opp, "new", "ada", "human")[0] == 200)
    opp = {"stage": "new", "history": []}
    check("illegal skip rejected (409)", A.transition(opp, "won", "ada", "human")[0] == 409)

    # version parity: compose default tag == pipeline/VERSION (mirrors the
    # intercom-broker discipline — source of truth can never drift from the
    # default reference or the CI-built tag)
    ver = (ROOT / "pipeline" / "VERSION").read_text().strip()
    svc = (ROOT / "services" / "pipeline.yml").read_text()
    check("compose default pins the VERSION file",
          f"${{PIPELINE_IMAGE:-ghcr.io/tobias-weiss-ai-xr/opensme-compose/pipeline:{ver}}}" in svc)

    ext = os.environ.get("MARKETING_RESEARCH_DIR")
    if ext:  # opt-in cross-repo drift test
        src = Path(ext) / "leads" / "leads.yaml"
        raw = json.loads((ROOT.parent / "pipeline" / "rubric.json").read_text()
                         if not src.exists() else "{}")
        text = src.read_text() if src.exists() else ""
        for w in V.RUBRIC["weights"].values():
            if f"{w:.2f}".rstrip("0").rstrip(".") not in text.replace("0.35", "0.35"):
                r.fail(f"rubric weight {w} not found upstream ({src})")
        check("upstream rubric still declares all criteria",
              all(c in text for c in V.RUBRIC["criteria"]))

    return 0 if r.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
