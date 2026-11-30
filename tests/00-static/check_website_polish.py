#!/usr/bin/env python3
"""Layer 0 pins for the website polish and consistency sweep."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402


def read(rel: str) -> str:
    path = ROOT / rel
    return path.read_text() if path.exists() else ""


WEB = "portal/web/src"
COPY = read(f"{WEB}/lib/ui-copy.ts")
EMPTY = read(f"{WEB}/components/EmptyState.tsx")
LOAD = read(f"{WEB}/components/LoadingState.tsx")
FEED = read(f"{WEB}/components/FeedColumn.tsx")
AI = read(f"{WEB}/components/AiCard.tsx")
PALETTE = read(f"{WEB}/components/QuickSwitchPalette.tsx")
BROWSER = read(f"{WEB}/components/CloudFileBrowser.tsx")
HEADER = read(f"{WEB}/components/Header.tsx")
SHELL = read(f"{WEB}/components/PortalShell.tsx")
README = read("README.md")


def main() -> int:
    result = Result("website-polish")
    result.header("Layer 0: website polish and consistency")

    def check(cond: bool, msg: str) -> None:
        if cond:
            result.ok(msg)
        else:
            result.fail(msg)

    check('feedEmpty: "Noch keine Meldungen vorhanden."' in COPY,
          "W1 shared copy module carries the German feed empty state")
    check("export default function EmptyState" in EMPTY
          and "export default function LoadingState" in LOAD,
          "W2 reusable empty/loading primitives exist")
    check("title={COPY.feedEmpty}" in FEED and "label={COPY.feedLoading}" in FEED,
          "W3 feed uses shared loading and empty copy")
    check("COPY.aiEmpty" in AI and "COPY.aiError" in AI
          and "AI unavailable" not in AI and "(empty answer)" not in AI,
          "W4 AI card has no English fallback copy")
    check("COPY.paletteSearch" in PALETTE and "COPY.paletteNoMatch" in PALETTE
          and "Jump to" not in PALETTE and "no match" not in PALETTE,
          "W5 palette is German-only")
    check("COPY.fileNewFolder" in BROWSER and "New Folder" not in BROWSER
          and "No files" not in BROWSER and "Last Modified" not in BROWSER,
          "W6 cloud browser labels are German")
    check("visibleCount" in BROWSER and "COPY.fileMore" in BROWSER
          and "aria-sort" in BROWSER,
          "W7 cloud browser has pagination and sortable headers")
    check("authenticated?: boolean" in HEADER and "authenticated={authenticated}" in SHELL,
          "W8 header renders the SSR auth flag immediately")
    check("Next.js" in README and "Rust/Axum landing page" not in README,
          "W9 README describes the current portal")
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
