#!/usr/bin/env python3
"""Layer 0 pins for the anonymous docmakerAI landing section."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402


def read(rel: str) -> str:
    path = ROOT / rel
    return path.read_text() if path.exists() else ""


WEB = "portal/web/src"
COMPONENT = read(f"{WEB}/components/DocmakerSection.tsx")
COPY = read(f"{WEB}/lib/ui-copy.ts")
SHELL = read(f"{WEB}/components/PortalShell.tsx")
TEST = read(f"{WEB}/components/DocmakerSection.test.tsx")


def main() -> int:
    result = Result("docmaker-section")
    result.header("Layer 0: docmakerAI landing section")

    def check(cond: bool, msg: str) -> None:
        if cond:
            result.ok(msg)
        else:
            result.fail(msg)

    check("docmakerTitle:" in COPY and "docmakerCopy:" in COPY
          and "docmakerCta:" in COPY,
          "D1 shared German copy keys exist")
    check("export default function DocmakerSection" in COMPONENT
          and "COPY.docmakerTitle" in COMPONENT
          and "COPY.docmakerCopy" in COMPONENT
          and "COPY.docmakerCta" in COMPONENT,
          "D2 section renders the shared German heading, copy and CTA")
    check('<TeaserVideo />' in COMPONENT
          and 'href="/api/auth/login"' in COMPONENT,
          "D3 section reuses the teaser and links to the existing OIDC login")
    check("{!authenticated && <DocmakerSection />}" in SHELL
          and "<TeaserVideo />" not in SHELL,
          "D4 shell wires the section anonymous-only and not a second teaser")
    check("DocmakerSection.test.tsx" in TEST
          or "docmakerAI ausprobieren" in TEST,
          "D5 section component test pins the CTA copy")
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
