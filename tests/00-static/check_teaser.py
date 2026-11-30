#!/usr/bin/env python3
"""Layer 0 pins for the repeatable openSME feature teaser."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402


def read(rel: str) -> str:
    path = ROOT / rel
    return path.read_text() if path.exists() else ""


WEB = "portal/web/src"
COMPONENT = read(f"{WEB}/components/TeaserVideo.tsx")
COPY = read(f"{WEB}/lib/ui-copy.ts")
SHELL = read(f"{WEB}/components/PortalShell.tsx")
DOCMAKER = read(f"{WEB}/components/DocmakerSection.tsx")
TEST = read(f"{WEB}/components/TeaserVideo.test.tsx")
RIG_PACKAGE = read("scripts/teaser/package.json")
RIG_RECORD = read("scripts/teaser/record.mjs")
RIG_BACKEND = read("scripts/teaser/mock-backend.mjs")
RIG_README = read("scripts/teaser/README.md")
VIDEO = ROOT / "portal" / "web" / "public" / "teaser" / "opensme-teaser.webm"
POSTER = ROOT / "portal" / "web" / "public" / "teaser" / "poster.jpg"


def main() -> int:
    result = Result("teaser")
    result.header("Layer 0: repeatable feature teaser")

    def check(cond: bool, msg: str) -> None:
        if cond:
            result.ok(msg)
        else:
            result.fail(msg)

    check(
        'teaserTitle: "openSME im Überblick"' in COPY
        and 'teaserLabel: "openSME Funktionen im Überblick – Kurzvideo"' in COPY
        and "teaserDownload" in COPY,
        "T1 shared German teaser copy exists",
    )
    check(
        'poster="/teaser/poster.jpg"' in COMPONENT
        and 'src="/teaser/opensme-teaser.webm"' in COMPONENT
        and 'type="video/webm"' in COMPONENT
        and "controls" in COMPONENT
        and "aria-label={COPY.teaserLabel}" in COMPONENT
        and "COPY.teaserDownload" in COMPONENT,
        "T2 teaser renders a labeled native video with poster and fallback",
    )
    check(
        VIDEO.is_file() and VIDEO.stat().st_size > 100_000,
        "T3 generated WebM teaser exists and is non-trivial",
    )
    check(
        POSTER.is_file() and POSTER.stat().st_size > 10_000,
        "T4 generated poster image exists and is non-trivial",
    )
    check(
        '"playwright": "1.61.0"' in RIG_PACKAGE
        and "recordVideo" in RIG_RECORD
        and "__teaser/session" in RIG_RECORD
        and '"/api/ai/chat"' in RIG_BACKEND
        and '"/api/cloud/files/metadata"' in RIG_BACKEND
        and "npm run record" in RIG_README,
        "T5 repeatable Playwright + mock-backend rig is pinned and documented",
    )
    check(
        "import DocmakerSection from \"./DocmakerSection\"" in SHELL
        and "{!authenticated && <DocmakerSection />}" in SHELL
        and "<TeaserVideo />" in DOCMAKER,
        "T6 shell wires the teaser anonymously via the docmakerAI section",
    )
    check("TeaserVideo" in TEST and "poster.jpg" in TEST,
          "T7 teaser component test pins poster and source")
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
