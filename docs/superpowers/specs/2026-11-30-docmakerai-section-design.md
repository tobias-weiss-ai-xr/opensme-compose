# docmakerAI Landing Section — Design

**Date:** 2026-11-30
**Status:** Design approved by user ("fine"); awaiting user review of this spec
**Scope:** anonymous portal landing page only — no new route, no backend changes

## Context

The repeatable teaser rig (`scripts/teaser/`) and its landing integration
(`portal/web/src/components/TeaserVideo.tsx`) are landed and pushed. The user
asked to "also add the teaser in the docmakerai section page"; no docmaker
surface exists in this repository, and the user clarified "Create it in
openSME", then chose a **section on the landing page** and content of
**heading + copy + teaser + CTA**.

The anonymous landing already renders `TeaserVideo` as a standalone block in
`PortalShell.tsx`, directly above `ArtGallery`. That becomes the home of the
new section: the teaser appears exactly once, now framed as part of the
docmakerAI story.

## Goals

- Give the anonymous visitor a German, self-contained docmakerAI block: heading,
  short explanatory paragraph, the existing teaser video, and one CTA.
- Keep the video rendered exactly once and reuse the existing `TeaserVideo`
  primitive unchanged.
- Keep all strings in the shared `COPY` module, consistent with the earlier
  website-polish sweep.
- Pin the contract with a Layer-0 guard plus mutation teeth.

## Non-goals

- No new `/docmakerai` route, no service-detail template, no navigation entry.
- No new video, no changes to `scripts/teaser/` or the generated assets.
- No invented external product URL and no new CSS/layout system.
- No changes to the signed-in shell beyond the existing anonymous-only gate.

## Architecture

### Placement

`portal/web/src/components/PortalShell.tsx` currently has, in the anonymous
branch:

```tsx
{!authenticated && <TeaserVideo />}
{!authenticated && <ArtGallery />}
```

Replace the first line with:

```tsx
{!authenticated && <DocmakerSection />}
```

`DocmakerSection` sits in the same position (above the art gallery and the
News section). Signed-in visitors see neither the section nor the teaser,
preserving the existing "anonymous surfaces only" rule.

### `DocmakerSection.tsx`

New **server** component (no `"use client"`; it contains no state or handlers),
located at `portal/web/src/components/DocmakerSection.tsx`:

- `<section className="mt-8" aria-labelledby="docmaker-title">`
- `<h2 id="docmaker-title">{COPY.docmakerTitle}</h2>`
- `<p className="mt-2 max-w-2xl text-sm text-dim">{COPY.docmakerCopy}</p>`
- `<TeaserVideo />`
- CTA: `<a href="/api/auth/login" className="btn btn-primary mt-4 inline-block">{COPY.docmakerCta}</a>`

Rendering order is heading → copy → video → CTA. The CTA reuses the same OIDC
entry point as `Header.tsx` (`/api/auth/login`); no other destination is
introduced. Add the component to `portal/web/src/components/index.ts` barrel.

### Copy

Add three keys to `COPY` in `portal/web/src/lib/ui-copy.ts`:

| Key | Value |
| --- | --- |
| `docmakerTitle` | `docmakerAI — KI-gestützte Dokumente` |
| `docmakerCopy` | `docmakerAI ergänzt die openSME-Suite um KI-gestützte Dokumenterstellung. Der Kurzfilm zeigt die Arbeitsumgebung: Dienste, Cloud, Umfragen, Aufgaben und KI-Assistent.` |
| `docmakerCta` | `docmakerAI ausprobieren` |

No new styling primitives: the section reuses the classes already used by
`TeaserVideo`, `ArtGallery` and the portal buttons.

### Data flow

None. The section is static server-rendered content; it adds no fetch, no
props and no client state. `TeaserVideo` keeps sole ownership of the `<video>`
element and its static assets (`/teaser/opensme-teaser.webm`,
`/teaser/poster.jpg`).

## Testing & Verification

### Component tests

`portal/web/src/components/DocmakerSection.test.tsx` (jsdom):

- renders the German heading and paragraph from `COPY`;
- renders a CTA link with `href="/api/auth/login"` and label
  `docmakerAI ausprobieren`;
- asserts exactly one `<video>` element (the reused `TeaserVideo`) and that
  its poster/source paths remain the committed teaser assets.

`portal/web/src/components/PortalShell.test.tsx`: add/keep assertions that an
anonymous shell renders the docmaker section with one teaser, and a signed-in
shell renders neither.

### Layer-0 guard

New `tests/00-static/check_docmaker_section.py` with checks D1–D5:

- **D1** `DocmakerSection.tsx` exists and uses `COPY.docmakerTitle`,
  `COPY.docmakerCopy`, `COPY.docmakerCta` plus `<TeaserVideo />`.
- **D2** the CTA points to `/api/auth/login` (no invented external URL).
- **D3** the three copy keys exist in `ui-copy.ts` with the agreed German values.
- **D4** `PortalShell.tsx` renders `{!authenticated && <DocmakerSection />}` and
  no longer renders a standalone `{!authenticated && <TeaserVideo />}`.
- **D5** `DocmakerSection.test.tsx` exists and asserts the CTA href and the
  single-video invariant.

Register it in `tests/run.py` after the teaser check, add an inventory line to
`docs/VALIDATION.md`, and add a mutation in `tests/00-static/check_mutations.py`
(e.g. change the CTA href to a bogus URL) so D2 has teeth.

### Full gate

```bash
python3 tests/run.py --static
python3 tests/00-static/check_mutations.py
cd portal/web && bun run test && bun run typecheck
```

Expected: static gate green, all mutations caught, all Vitest tests pass,
typecheck clean.

## Decisions & risks

- **One video, not two:** wrapping the existing `TeaserVideo` avoids duplicate
  `<video>` elements and guarantees the CTA/section change cannot desync from
  the recorded asset.
- **CTA destination:** `/api/auth/login` is the only login entry that is known
  to exist in this codebase; using it avoids a dead external link.
- **Honest copy:** the paragraph says the film shows the openSME workplace in
  which docmakerAI works — it does not claim the film is a docmakerAI demo.
- **No visual companion:** the user previously asked for CLI-only work; the
  design was reviewed as text and approved.

## Deliverables

1. `portal/web/src/components/DocmakerSection.tsx` + barrel export
2. three new `COPY` keys in `portal/web/src/lib/ui-copy.ts`
3. `PortalShell.tsx` wiring change
4. `DocmakerSection.test.tsx` and PortalShell test updates
5. `tests/00-static/check_docmaker_section.py` + registration + mutation +
   `docs/VALIDATION.md` entry
6. implementation plan in `docs/superpowers/plans/`
