#!/usr/bin/env python3
"""
tests/00-static/check_portal_ai_privacy.py — Layer 0 gate for portal AI
outbound privacy.

The portal AI helpers (thread summary / draft reply) send intercom thread
text to the configured LLM upstream (LiteLLM gateway or Ollama). Before it
leaves the stack the transcript must be scrubbed — the web-side twin of the
predictive-agent's privacy.scrub (contracts/agents.yml privacy.strip):
secrets, private IPs, internal hostnames, user paths.

Enforces:
  P1. portal/web/src/lib/llm.ts exports scrub() and defines all four
      regex categories (SECRET/PRIVATE_IP/INTERNAL_HOST/USER_PATH).
  P2. buildTranscript scrubs BOTH the author and the text of every note
      before rendering the prompt transcript.
  P3. The scrub regex set mirrors the predictive-agent's privacy.py
      categories (both files name the same four classes).

Usage:
    python3 tests/00-static/check_portal_ai_privacy.py

Exit codes:
    0 = all checks passed
    1 = violations found
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

LLM_TS = ROOT / "portal/web/src/lib/llm.ts"
PRIVACY_PY = ROOT / "monitoring/nix/predictive-agent/predictive_agent/privacy.py"


def check_portal_ai_privacy(result: Result) -> None:
    if not LLM_TS.is_file():
        result.fail(f"missing {LLM_TS.relative_to(ROOT)} — cannot verify AI scrub")
        return
    src = LLM_TS.read_text()

    # P1 — scrub exists with the four category regexes.
    if re.search(r"export function scrub\(", src):
        result.ok("P1: portal llm.ts exports scrub()")
    else:
        result.fail(
            "portal llm.ts does not export scrub() — outbound AI prompts "
            "have no privacy scrubber (contracts/agents.yml privacy.strip)"
        )
    for name in ("SECRET_RE", "PRIVATE_IP_RE", "INTERNAL_HOST_RE", "USER_PATH_RE"):
        if re.search(rf"const {name}\b", src):
            result.ok(f"P1: scrub regex category {name} present")
        else:
            result.fail(
                f"portal llm.ts scrub is missing the {name} category — "
                "the scrubber must cover secrets, private IPs, internal "
                "hostnames and user paths"
            )

    # P2 — buildTranscript scrubs author AND text.
    body = ""
    m = re.search(r"export function buildTranscript\(.*?\n\}", src, re.DOTALL)
    if m:
        body = m.group(0)
    if "scrub(m.author" in body and "scrub(m.text" in body:
        result.ok(
            "P2: buildTranscript scrubs note author and text before the prompt"
        )
    else:
        result.fail(
            "buildTranscript does not scrub both author and text — raw "
            "intercom content (secrets/IPs/internal hostnames) would reach "
            "the LLM upstream via summarize/draft prompts"
        )

    # P3 — the categories mirror the predictive-agent scrubber.
    if PRIVACY_PY.is_file():
        py = PRIVACY_PY.read_text()
        needed = ["_SECRET_RE", "_PRIVATE_IP_RE", "_INTERNAL_HOST_RE", "_USER_PATH_RE"]
        if all(n in py for n in needed) and all(
            f"const {n[1:]}" in src for n in needed
        ):
            result.ok(
                "P3: scrub categories mirror the predictive-agent privacy.py set"
            )
        else:
            result.fail(
                "portal scrub categories diverge from predictive-agent "
                "privacy.py — keep the four classes aligned (secrets, "
                "private IPs, internal hostnames, user paths)"
            )
    else:
        result.warn("predictive-agent privacy.py missing — parity not checked")


def main() -> int:
    result = Result("portal-ai-privacy")
    result.header("Layer 0: Portal AI outbound privacy gate")
    check_portal_ai_privacy(result)
    result.summary()
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())
