# DocmakerAI Landing Section Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Show the existing feature teaser inside a new anonymous-only docmakerAI section on the openSME landing page, with German copy and a working CTA.

**Architecture:** A new server component `DocmakerSection` composes heading, paragraph, the existing `TeaserVideo` primitive and a CTA. It replaces the standalone teaser in `PortalShell` for anonymous visitors only. Shared German copy lives in `ui-copy.ts`; a Layer-0 guard pins the contract.

**Tech Stack:** Next.js 15 / React 19 / TypeScript, Tailwind v4, Vitest + Testing Library, Python Layer-0 static checks.

---

### Task 1: RED guard for the docmakerAI contract

**Files:**
- Create: `tests/00-static/check_docmaker_section.py`
- Modify: `tests/run.py`, `tests/00-static/check_mutations.py`, `docs/VALIDATION.md`

- [x] **Step 1: Create the guard**

```python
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
COPY = read(f"{WEB}/lib/ui-copy.ts")
SECTION = read(f"{WEB}/components/DocmakerSection.tsx")
BARREL = read(f"{WEB}/components/index.ts")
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

    check('docmakerTitle: "docmakerAI — KI-gestützte Dokumente"' in COPY
          and 'docmakerCta: "docmakerAI ausprobieren"' in COPY
          and "docmakerCopy:" in COPY,
          "D1 shared German copy carries the docmakerAI strings")
    check("export default function DocmakerSection" in SECTION
          and "<TeaserVideo" in SECTION
          and "COPY.docmakerTitle" in SECTION
          and "COPY.docmakerCopy" in SECTION
          and "COPY.docmakerCta" in SECTION,
          "D2 section composes heading, copy, teaser and CTA")
    check('href="/api/auth/login"' in SECTION,
          "D3 CTA points to the existing OIDC login entry")
    check("export { default as DocmakerSection }" in BARREL
          and "{!authenticated && <DocmakerSection />}" in SHELL
          and "<TeaserVideo" not in SHELL,
          "D4 shell renders the section anonymously and the bare teaser is gone")
    check("getByRole(\"heading\"" in TEST
          and "/api/auth/login" in TEST
          and "querySelectorAll(\"video\")" in TEST,
          "D5 section test pins heading, CTA href and a single video")

    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
```

- [x] **Step 2: Register the guard** in `tests/run.py`, directly after the `Website polish and consistency` entry:

```python
            ("DocmakerAI landing section", "tests/00-static/check_docmaker_section.py"),
```

- [x] **Step 3: Add mutation teeth** in `tests/00-static/check_mutations.py` before `website-feed-empty-state-removed`:

```python
    {
        "name": "docmaker-cta-href-removed",
        "file": "portal/web/src/components/DocmakerSection.tsx",
        "old": 'href="/api/auth/login"',
        "new": 'href="/api/auth/loginX"',
        "check": "tests/00-static/check_docmaker_section.py",
        "why": "docmakerAI section — a broken CTA target must fail Layer 0",
    },
```

- [x] **Step 4: Add inventory line** in `docs/VALIDATION.md` after the `check_website_polish.py` block:

```markdown
- [x] `check_docmaker_section.py` — anonymous-only docmakerAI section: shared
      German copy, single reused teaser, working OIDC CTA and shell wiring.
```

- [x] **Step 5: Verify RED**

Run: `python3 tests/00-static/check_docmaker_section.py`
Expected: FAIL with D1–D5 missing.

- [x] **Step 6: Commit**

```bash
git add tests/00-static/check_docmaker_section.py tests/run.py tests/00-static/check_mutations.py docs/VALIDATION.md
git commit -m "test(layer0): pin docmakerAI section contract (RED)"
```

### Task 2: DocmakerSection component and copy

**Files:**
- Modify: `portal/web/src/lib/ui-copy.ts`
- Create: `portal/web/src/components/DocmakerSection.tsx`
- Modify: `portal/web/src/components/index.ts`
- Test: `portal/web/src/components/DocmakerSection.test.tsx`

- [x] **Step 1: Add shared copy** to `portal/web/src/lib/ui-copy.ts`, after `teaserDownload`:

```typescript
  docmakerTitle: "docmakerAI — KI-gestützte Dokumente",
  docmakerCopy:
    "docmakerAI ergänzt die openSME-Suite um KI-gestützte Dokumenterstellung. Der Kurzfilm zeigt die Arbeitsumgebung: Dienste, Cloud, Umfragen, Aufgaben und KI-Assistent.",
  docmakerCta: "docmakerAI ausprobieren",
```

- [x] **Step 2: Write the failing test**

```tsx
import { render, screen } from "@testing-library/react";
import DocmakerSection from "./DocmakerSection";
import { COPY } from "@/lib/ui-copy";

describe("DocmakerSection", () => {
  it("renders German heading, copy, one teaser and the OIDC CTA", () => {
    render(<DocmakerSection />);
    expect(
      screen.getByRole("heading", { name: COPY.docmakerTitle }),
    ).toBeInTheDocument();
    expect(screen.getByText(COPY.docmakerCopy)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: COPY.docmakerCta })).toHaveAttribute(
      "href",
      "/api/auth/login",
    );
    expect(document.querySelectorAll("video")).toHaveLength(1);
    expect(document.querySelector("video")).toHaveAttribute(
      "poster",
      "/teaser/poster.jpg",
    );
  });
});
```

- [x] **Step 3: Run test to verify it fails**

Run: `cd portal/web && bun run test DocmakerSection.test.tsx`
Expected: FAIL — module `./DocmakerSection` not found.

- [x] **Step 4: Create the component**

```tsx
import { COPY } from "@/lib/ui-copy";
import TeaserVideo from "./TeaserVideo";

/** Anonymous landing block: docmakerAI pitch around the single teaser video. */
export default function DocmakerSection() {
  return (
    <section className="card mt-8 p-5" aria-labelledby="docmaker-title">
      <h2 id="docmaker-title" className="mb-2 text-xl font-bold">
        {COPY.docmakerTitle}
      </h2>
      <p className="mb-4 text-sm text-dim">{COPY.docmakerCopy}</p>
      <TeaserVideo />
      <a
        href="/api/auth/login"
        className="btn btn-primary mt-4 inline-block px-4 py-2"
      >
        {COPY.docmakerCta}
      </a>
    </section>
  );
}
```

- [x] **Step 5: Export it** in `portal/web/src/components/index.ts`, after `CloudPickerProvider`:

```typescript
export { default as DocmakerSection } from "./DocmakerSection";
```

- [x] **Step 6: Run test to verify it passes**

Run: `cd portal/web && bun run test DocmakerSection.test.tsx`
Expected: PASS (1 test).

- [x] **Step 7: Commit**

```bash
git add portal/web/src/lib/ui-copy.ts portal/web/src/components/DocmakerSection.tsx portal/web/src/components/index.ts portal/web/src/components/DocmakerSection.test.tsx
git commit -m "feat(portal-web): add docmakerAI landing section component"
```

### Task 3: Wire the section into PortalShell

**Files:**
- Modify: `portal/web/src/components/PortalShell.tsx`
- Test: `portal/web/src/components/PortalShell.test.tsx`

- [x] **Step 1: Add failing shell tests** to `PortalShell.test.tsx` (inside its `describe`):

```tsx
  it("shows the docmakerAI section with exactly one teaser when anonymous", () => {
    render(
      <PortalShell
        services={[]}
        announcements={[]}
        feedColumns={[]}
        aiEnabled={false}
        pollsEnabled={false}
        authenticated={false}
      />,
    );
    expect(screen.getByText(COPY.docmakerTitle)).toBeInTheDocument();
    expect(document.querySelectorAll("video")).toHaveLength(1);
  });

  it("shows neither docmakerAI section nor teaser when signed in", () => {
    render(
      <PortalShell
        services={[]}
        announcements={[]}
        feedColumns={[]}
        aiEnabled={false}
        pollsEnabled={false}
        authenticated
      />,
    );
    expect(screen.queryByText(COPY.docmakerTitle)).not.toBeInTheDocument();
    expect(document.querySelector("video")).toBeNull();
  });
```

Ensure the file imports `COPY` if needed:

```tsx
import { COPY } from "@/lib/ui-copy";
```

- [x] **Step 2: Run tests to verify they fail**

Run: `cd portal/web && bun run test PortalShell.test.tsx`
Expected: FAIL — docmaker title absent (standalone teaser still rendered).

- [x] **Step 3: Replace the teaser import**

```typescript
import DocmakerSection from "./DocmakerSection";
```

Remove the existing `import TeaserVideo from "./TeaserVideo";` line.

- [x] **Step 4: Replace the render site**

Old:
```tsx
        {!authenticated && <TeaserVideo />}
```
New:
```tsx
        {!authenticated && <DocmakerSection />}
```

- [x] **Step 5: Run tests to verify they pass**

Run: `cd portal/web && bun run test PortalShell.test.tsx`
Expected: PASS.

- [x] **Step 6: Commit**

```bash
git add portal/web/src/components/PortalShell.tsx portal/web/src/components/PortalShell.test.tsx
git commit -m "feat(portal-web): show docmakerAI section instead of bare teaser"
```

### Task 4: Full verification and plan closeout

**Files:**
- Modify: `docs/superpowers/plans/2026-11-30-docmakerai-section.md`

- [x] **Step 1: Verify all gates**

```bash
python3 tests/run.py --static
python3 tests/00-static/check_mutations.py
cd portal/web && bun run test && bun run typecheck
```

Expected: static gate green, mutation suite green (all wired guards targeted), all Vitest tests pass, typecheck clean.

- [x] **Step 2: Close plan boxes**

Set every real `- [x]` step in this plan to `- [x]`; keep the line-3 syntax example unchanged.

- [x] **Step 3: Commit and push**

```bash
git add docs/superpowers/plans/2026-11-30-docmakerai-section.md
git commit -m "docs(portal): close docmakerAI section plan"
git push
```
