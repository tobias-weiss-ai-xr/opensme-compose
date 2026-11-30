# Website Polish and Consistency Design

**Date:** 2026-11-30
**Scope:** the whole openSME website (`portal/web`): signed-in portal, logged-out
page, cloud browser/picker, command palette, feeds, AI card, header/footer and
the top-level README description.

## Goal

Make every visible surface speak one language (German), distinguish loading,
empty and error states honestly, and reduce the density of the cloud file view
without changing backend contracts or introducing a visual redesign.

## Approach: shared primitives + sweep

Add a small, reusable foundation instead of scattering one-off strings:

- `src/lib/ui-copy.ts` — the shared German strings used by more than one
  surface (loading, empty, error, no-match, auth labels).
- `src/components/EmptyState.tsx` — presentational empty state with `title`,
  optional `detail` and optional `action`.
- `src/components/LoadingState.tsx` — labeled loading indicator with an
  accessible status role.

No new styling system. Reuse the existing Tailwind utility classes and CSS
custom properties from `src/app/globals.css` / `src/lib/brand.ts`.

## Surface changes

### Header and theme

- Render the login/logout control immediately from the server-provided
  `authenticated` flag; the existing `/api/session` client probe remains as a
  background revalidation only.
- Replace the pre-mount disabled “…” theme toggle with a stable labeled
  control using the same shared copy.

### Cloud browser and picker

- German labels for all controls and headers, including the select-all
  checkbox (which currently has no accessible name).
- Clearer file-vs-folder icons.
- Client-side sorting by **Name** and **Datum**; the header shows which column
  is active and toggles direction.
- Client-side pagination: show 50 entries initially with an explicit
  `X von Y Einträgen` count and a “Mehr anzeigen” button; never silently hide
  entries.
- Real empty state: `Keine Dateien in diesem Ordner`.

### Feeds, AI card and palette

- Feeds distinguish loading, error and empty; an existing feed with zero
  entries must not remain on `Lade Meldungen…` forever.
- AI card replaces `AI unavailable` / `(empty answer)` with German, actionable
  copy.
- Command palette uses German placeholder and `Keine Treffer` copy.

### Documentation

- Update the stale top-level `README.md` line that still describes the portal
  as a Rust/Axum landing page.

## Verification and guard

- Unit tests (Vitest) for every changed state: empty feed, palette no-match,
  cloud sorting/pagination, German fallback copy and header auth control.
- New Layer-0 guard `tests/00-static/check_website_polish.py` pins the shared
  copy module, both primitives, the German file-browser labels, the
  pagination contract and the empty-state usage. Register it in `tests/run.py`
  and `docs/VALIDATION.md` with a mutation that has teeth.
- `bun run test`, `bun run typecheck`, and `python3 tests/run.py --static`
  must all pass. No Rust build is required for this UI-only change.

## Non-goals

- No visual redesign, new color tokens or font changes.
- No backend/API changes to file listing, feed delivery or session handling.
- No changes to the OpenSpec portal-catalog capability beyond the README copy.
