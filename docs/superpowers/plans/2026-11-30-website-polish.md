# Website Polish and Consistency Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the whole openSME website consistently German, give every data surface honest loading/empty/error states, and add sortable, paginated cloud file browsing.

**Architecture:** A small shared copy module and two presentational state components are applied across existing client components. `CloudFileBrowser` gains local sort/pagination state only; all API contracts stay unchanged. A Layer-0 guard pins the contract.

**Tech Stack:** Next.js 15 / React 19 / TypeScript, Tailwind v4, Vitest + Testing Library, Python Layer-0 static checks.

---

### Task 1: RED guard for the polish contract

**Files:**
- Create: `tests/00-static/check_website_polish.py`
- Modify: `tests/run.py`, `tests/00-static/check_mutations.py`, `docs/VALIDATION.md`

- [ ] **Step 1: Create the guard**

```python
#!/usr/bin/env python3
"""Layer 0 pins for the website polish and consistency sweep."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

WEB = ROOT / "portal" / "web" / "src"
COPY = (WEB / "lib" / "ui-copy.ts").read_text()
EMPTY = (WEB / "components" / "EmptyState.tsx").read_text()
LOAD = (WEB / "components" / "LoadingState.tsx").read_text()
FEED = (WEB / "components" / "FeedColumn.tsx").read_text()
AI = (WEB / "components" / "AiCard.tsx").read_text()
PALETTE = (WEB / "components" / "QuickSwitchPalette.tsx").read_text()
BROWSER = (WEB / "components" / "CloudFileBrowser.tsx").read_text()
HEADER = (WEB / "components" / "Header.tsx").read_text()
SHELL = (WEB / "components" / "PortalShell.tsx").read_text()
README = (ROOT / "README.md").read_text()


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
    check("COPY.feedEmpty" in FEED and "COPY.feedLoading" in FEED,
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
          and 'aria-sort' in BROWSER,
          "W7 cloud browser has pagination and sortable headers")
    check("authenticated?: boolean" in HEADER and "authenticated={authenticated}" in SHELL,
          "W8 header renders the SSR auth flag immediately")
    check("Next.js" in README and "Rust/Axum landing page" not in README,
          "W9 README describes the current portal")
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 2: Register the guard** in `tests/run.py` after `("Portal event producers (cloud + session)", ...)`:

```python
    ("Website polish and consistency", "tests/00-static/check_website_polish.py"),
```

- [ ] **Step 3: Add mutation teeth** in `tests/00-static/check_mutations.py` before `events-sse-compression-exclusion`:

```python
    {
        "name": "website-feed-empty-state-removed",
        "file": "portal/web/src/components/FeedColumn.tsx",
        "old": "title={COPY.feedEmpty}",
        "new": "title={COPY.feedEmptyX}",
        "check": "tests/00-static/check_website_polish.py",
        "why": "website polish — removing the shared empty-state copy must fail Layer 0",
    },
```

- [ ] **Step 4: Add inventory line** in `docs/VALIDATION.md` after the `check_event_sync.py` block:

```markdown
- `tests/00-static/check_website_polish.py` — German shared copy, state
  primitives, honest feed/AI/palette states, sortable+paginated cloud browser,
  SSR header auth flag and current README wording.
```

- [ ] **Step 5: Verify RED**

Run: `python3 tests/00-static/check_website_polish.py`
Expected: FAIL with W1–W9 missing.

- [ ] **Step 6: Commit**

```bash
git add tests/00-static/check_website_polish.py tests/run.py tests/00-static/check_mutations.py docs/VALIDATION.md
git commit -m "test(layer0): pin website polish contract (RED)"
```

### Task 2: Shared copy module and state primitives

**Files:**
- Create: `portal/web/src/lib/ui-copy.ts`
- Create: `portal/web/src/components/EmptyState.tsx`
- Create: `portal/web/src/components/LoadingState.tsx`
- Test: `portal/web/src/components/StatePrimitives.test.tsx`

- [ ] **Step 1: Create the copy module**

```typescript
/** Shared German UI copy for stateful surfaces. */
export const COPY = {
  feedLoading: "Lade Meldungen…",
  feedEmpty: "Noch keine Meldungen vorhanden.",
  feedError: "Feed derzeit nicht verfügbar",
  aiEmpty: "Keine Antwort erhalten. Bitte Frage präzisieren.",
  aiError: "KI derzeit nicht verfügbar. Bitte später erneut versuchen.",
  paletteSearch: "Dienst suchen…",
  paletteNoMatch: "Keine Treffer",
  paletteHelp: "↑↓ auswählen · Enter öffnen · Esc schließen",
  fileUpload: "Hochladen",
  fileNewFolder: "Neuer Ordner",
  fileDelete: "Löschen",
  fileSelectAll: "Alle auswählen",
  fileDeselectAll: "Auswahl aufheben",
  fileRefresh: "Aktualisieren",
  fileLoading: "Dateien werden geladen…",
  fileEmpty: "Keine Dateien in diesem Ordner",
  fileName: "Name",
  fileType: "Typ",
  fileSize: "Größe",
  fileModified: "Geändert",
  fileMore: "Mehr anzeigen",
  fileCount: (shown: number, total: number) =>
    `${shown} von ${total} Einträgen`,
} as const;
```

- [ ] **Step 2: Create the state primitives**

```tsx
interface EmptyStateProps {
  title: string;
  detail?: string;
  action?: React.ReactNode;
}

export default function EmptyState({ title, detail, action }: EmptyStateProps) {
  return (
    <div className="px-4 py-6 text-center text-sm text-dim">
      <p className="font-medium">{title}</p>
      {detail && <p className="mt-1">{detail}</p>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  );
}
```

```tsx
interface LoadingStateProps {
  label: string;
}

export default function LoadingState({ label }: LoadingStateProps) {
  return (
    <div className="px-4 py-6 text-center text-sm text-dim" role="status">
      {label}
    </div>
  );
}
```

- [ ] **Step 3: Add tests**

```tsx
import { render, screen } from "@testing-library/react";
import EmptyState from "./EmptyState";
import LoadingState from "./LoadingState";

describe("state primitives", () => {
  it("renders a titled empty state with optional detail", () => {
    render(<EmptyState title="Keine Treffer" detail="Filter anpassen" />);
    expect(screen.getByText("Keine Treffer")).toBeInTheDocument();
    expect(screen.getByText("Filter anpassen")).toBeInTheDocument();
  });

  it("announces loading copy as a status", () => {
    render(<LoadingState label="Lade Meldungen…" />);
    expect(screen.getByRole("status")).toHaveTextContent("Lade Meldungen…");
  });
});
```

- [ ] **Step 4: Verify**

Run: `cd portal/web && bun run test --src/components/StatePrimitives.test.tsx`
Expected: PASS. Run `bun run typecheck` — clean.

- [ ] **Step 5: Commit**

```bash
git add portal/web/src/lib/ui-copy.ts portal/web/src/components/EmptyState.tsx portal/web/src/components/LoadingState.tsx portal/web/src/components/StatePrimitives.test.tsx
git commit -m "feat(portal-web): add shared German copy and state primitives"
```

### Task 3: Feed, AI card, palette, header and theme sweep

**Files:**
- Modify: `portal/web/src/components/FeedColumn.tsx`, `AiCard.tsx`, `QuickSwitchPalette.tsx`, `Header.tsx`, `ThemeToggle.tsx`, `PortalShell.tsx`
- Test: the matching `*.test.tsx` files

- [ ] **Step 1: FeedColumn honest states**

Replace the single `column` state with explicit loading:

```tsx
import EmptyState from "./EmptyState";
import LoadingState from "./LoadingState";
import { COPY } from "@/lib/ui-copy";

const [column, setColumn] = useState<FeedColumnPayload | null>(null);
const [loading, setLoading] = useState(true);
const [error, setError] = useState(false);

async function load() {
  setLoading(true);
  try {
    const data = await fetchFeeds();
    if (!alive) return;
    const col = data.columns.find((c) => c.id === placeholder.id);
    setColumn(col ?? { id: placeholder.id, title: placeholder.title, entries: [] });
    setError(false);
  } catch {
    if (alive) setError(true);
  } finally {
    if (alive) setLoading(false);
  }
}
```

Render:

```tsx
{error && <ul><li className="error">{COPY.feedError}</li></ul>}
{!error && loading && <LoadingState label={COPY.feedLoading} />}
{!error && !loading && entries.length === 0 && (
  <EmptyState title={COPY.feedEmpty} />
)}
{!error && !loading && entries.length > 0 && (
  <ul aria-live="polite">
    {entries.map((e, i) => (
      <li key={`${e.url}-${i}`} className="feed-item">
        <a href={e.url} target="_blank" rel="noopener noreferrer">{e.title}</a>
        <span className="date">{feedMetaLabel(e)}</span>
        {(shareProvider || taskProvider) && (
          <span className="mt-1 block space-x-3">
            {shareProvider && (
              <button type="button" className="feed-share text-xs text-accent underline"
                onClick={() => shareProvider.open({ text: e.title, url: e.url })}>
                Ins Team teilen
              </button>
            )}
            {taskProvider && (
              <button type="button" className="feed-task text-xs text-accent underline"
                onClick={() => taskProvider.create({ title: e.title, url: e.url })}>
                Als Aufgabe anlegen
              </button>
            )}
          </span>
        )}
      </li>
    ))}
  </ul>
)}
```

Update `FeedColumn.test.tsx`: keep the loading assertion on `Lade Meldungen…`; change the unknown-id test to expect `Noch keine Meldungen vorhanden.` after the effect settles.

- [ ] **Step 2: AI card German fallbacks**

```tsx
import { COPY } from "@/lib/ui-copy";

setAnswer(d.answer || COPY.aiEmpty);
setAnswer(`${COPY.aiError} (${err instanceof Error ? err.message : String(err)})`);
```

Update `AiCard.test.tsx` expectations from `(empty answer)` / `AI unavailable: HTTP 503` to `Keine Antwort erhalten...` / `KI derzeit nicht verfügbar...`.

- [ ] **Step 3: Palette German copy**

```tsx
import { COPY } from "@/lib/ui-copy";

placeholder={COPY.paletteSearch}
aria-label={COPY.paletteSearch}
...
{COPY.paletteNoMatch}
...
{COPY.paletteHelp}
```

Replace `Jump to` / `no match` / `↑↓ navigate…` in `QuickSwitchPalette.test.tsx` with `Dienst suchen` / `Keine Treffer` / `↑↓ auswählen…`.

- [ ] **Step 4: Header SSR auth flag**

```tsx
interface HeaderProps {
  activeTab?: string;
  onTabChange?: (tab: string) => void;
  tabs?: Tab[];
  authenticated?: boolean;
}

export default function Header({ activeTab, onTabChange, tabs = [], authenticated }: HeaderProps) {
  const [authed, setAuthed] = useState<boolean | null>(authenticated ?? null);

  useEffect(() => {
    let live = true;
    fetch("/api/session", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (live) setAuthed(Boolean(data?.authenticated));
      })
      .catch(() => {
        // probe must never break the header; SSR value is the safe default
        if (live) setAuthed(authenticated ?? false);
      });
    return () => { live = false; };
  }, [authenticated]);
```

In `PortalShell.tsx` line 100 pass `authenticated={authenticated}`.

Add a test to `Header.test.tsx`:

```tsx
it("renders the auth action from the SSR flag before the probe settles", () => {
  vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
  render(<Header authenticated />);
  expect(screen.getByRole("button", { name: "Abmelden" })).toBeInTheDocument();
});
```

- [ ] **Step 5: Theme placeholder label**

In `ThemeToggle.tsx`, change the pre-mount placeholder body from `…` to `Darstellung` (keep `disabled` and `aria-label="Farbschema wechseln"`). Add to `ThemeToggle.test.tsx`:

```tsx
it("shows a labeled placeholder before mount", () => {
  render(<ThemeToggle />);
  expect(screen.getByRole("button", { name: "Farbschema wechseln" })).toHaveTextContent("Darstellung");
});
```

- [ ] **Step 6: Verify**

Run: `cd portal/web && bun run test` and `bun run typecheck`. Expected: all tests pass, typecheck clean. Run `python3 tests/00-static/check_website_polish.py` — W1–W5 may still fail until Task 4.

- [ ] **Step 7: Commit**

```bash
git add portal/web/src/components portal/web/src/components/*.test.tsx
git commit -m "feat(portal-web): polish feed, AI, palette, header and theme copy"
```

### Task 4: Sortable and paginated cloud browser

**Files:**
- Modify: `portal/web/src/components/CloudFileBrowser.tsx`, `CloudFileBrowser.test.tsx`

- [ ] **Step 1: Add sort and pagination state**

```tsx
import { useState, useEffect, useCallback, useMemo } from "react";
import EmptyState from "./EmptyState";
import LoadingState from "./LoadingState";
import { COPY } from "@/lib/ui-copy";

type SortKey = "name" | "modified_at";
type SortDir = "asc" | "desc";
const PAGE_SIZE = 50;

const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({
  key: "name",
  dir: "asc",
});
const [visibleCount, setVisibleCount] = useState(PAGE_SIZE);

useEffect(() => setVisibleCount(PAGE_SIZE), [currentPath]);

const sortedFiles = useMemo(() => {
  const dirs = (a: CloudFile, b: CloudFile) => Number(b.is_dir) - Number(a.is_dir);
  const cmp = (a: CloudFile, b: CloudFile) => {
    if (sort.key === "modified_at") {
      return (a.modified_at ?? "").localeCompare(b.modified_at ?? "");
    }
    return a.name.localeCompare(b.name);
  };
  return [...files].sort((a, b) => {
    const base = dirs(a, b) || cmp(a, b);
    return sort.dir === "asc" ? base : -base;
  });
}, [files, sort]);

const visibleFiles = sortedFiles.slice(0, visibleCount);

function toggleSort(key: SortKey) {
  setSort((prev) => ({
    key,
    dir: prev.key === key && prev.dir === "asc" ? "desc" : "asc",
  }));
}
```

- [ ] **Step 2: German action bar and accessible headers**

Replace action-bar labels with `COPY.fileUpload`, `COPY.fileNewFolder`, `COPY.fileDelete(selected.size)`, `COPY.fileSelectAll`/`COPY.fileDeselectAll`, and `title={COPY.fileRefresh}`. Add an accessible name to the select-all checkbox:

```tsx
<input
  type="checkbox"
  aria-label={COPY.fileSelectAll}
  checked={files.length > 0 && selected.size === files.length}
  onChange={selectAll}
/>
```

Header cells:

```tsx
<th className="w-10 px-2 py-2 text-left">
  <input type="checkbox" aria-label={COPY.fileSelectAll}
    checked={files.length > 0 && selected.size === files.length}
    onChange={selectAll} />
</th>
<th className="px-4 py-2 text-left" aria-sort={sort.key === "name" ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
  <button type="button" onClick={() => toggleSort("name")}>{COPY.fileName}</button>
</th>
<th className="px-4 py-2 text-left">{COPY.fileType}</th>
<th className="w-24 px-4 py-2 text-right">{COPY.fileSize}</th>
<th className="w-40 px-4 py-2 text-left" aria-sort={sort.key === "modified_at" ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
  <button type="button" onClick={() => toggleSort("modified_at")}>{COPY.fileModified}</button>
</th>
```

- [ ] **Step 3: Loading/empty rows and pagination footer**

```tsx
{loading ? (
  <tr><td colSpan={5}><LoadingState label={COPY.fileLoading} /></td></tr>
) : files.length === 0 ? (
  <tr><td colSpan={5}><EmptyState title={COPY.fileEmpty} /></td></tr>
) : (
  visibleFiles.map((file) => (
    <tr key={file.path}
      className={`border-b border-color-border hover:bg-color-accent-light hover:bg-opacity-50 ${selected.has(file.path) ? "bg-color-accent-light bg-opacity-20" : ""}`}
      onClick={(e) => {
        const target = e.target as HTMLElement;
        if (target.tagName !== "INPUT" && target.tagName !== "BUTTON" && !target.closest("button")) {
          handleSelectItem(file);
        }
      }}>
      <td className="px-2 py-2">
        <input type="checkbox" aria-label={`${file.name} auswählen`}
          checked={selected.has(file.path)}
          onChange={(e) => { e.stopPropagation(); toggleSelect(file.path); }}
          className="w-4 h-4" />
      </td>
      <td className="px-4 py-2">
        <span className="flex items-center gap-2">
          <span aria-hidden="true">{file.is_dir ? "📁" : "📄"}</span>
          <span className={file.is_dir ? "font-medium text-color-accent" : ""}>{file.name}</span>
        </span>
      </td>
      <td className="px-4 py-2 text-color-dim">
        {file.is_dir ? "Ordner" : file.type === "symlink" ? "Verknüpfung" : "Datei"}
      </td>
      <td className="px-4 py-2 text-right text-color-dim">
        {file.is_dir ? "-" : formatSize(file.size)}
      </td>
      <td className="px-4 py-2 text-color-dim">{formatDate(file.modified_at)}</td>
    </tr>
  ))
)}
```

After the table:

```tsx
{files.length > 0 && (
  <div className="flex items-center justify-between gap-3 py-3 text-sm text-dim">
    <span>{COPY.fileCount(visibleFiles.length, sortedFiles.length)}</span>
    {visibleCount < sortedFiles.length && (
      <button type="button" className="btn btn-secondary text-sm px-3 py-1"
        onClick={() => setVisibleCount((n) => n + PAGE_SIZE)}>
        {COPY.fileMore}
      </button>
    )}
  </div>
)}
```

Dialog labels: `Neuer Ordner`, `Ordnername`, `Ordnernamen eingeben`, `Abbrechen`, `Anlegen`.

- [ ] **Step 4: Update and extend tests**

Change existing button/placeholder queries to the German labels (`/neuer ordner/i`, `/ordnername/i`, `/^anlegen$/i`, `/^löschen/i`). Add tests:

```tsx
it("sorts by name and shows a paginated count", async () => {
  const many = Array.from({ length: 51 }, (_, i) => ({
    name: `file-${String(51 - i).padStart(2, "0")}.pdf`,
    path: `file-${String(51 - i).padStart(2, "0")}.pdf`,
    size: 1, is_dir: false, modified_at: null, type: "file" as const,
  }));
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ files: many, path: "" }), { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);

  render(<CloudFileBrowser />);
  await waitFor(() => expect(screen.getByText("50 von 51 Einträgen")).toBeTruthy());
  expect(screen.getByRole("button", { name: "Mehr anzeigen" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Name" }));
  expect(screen.getByText("file-00.pdf")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Mehr anzeigen" }));
  expect(screen.getByText("51 von 51 Einträgen")).toBeTruthy();
});

it("shows the German empty state for an empty directory", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ files: [], path: "" }), { status: 200 }),
  ));
  render(<CloudFileBrowser />);
  expect(await screen.findByText("Keine Dateien in diesem Ordner")).toBeTruthy();
});
```

- [ ] **Step 5: Verify**

Run: `cd portal/web && bun run test` and `bun run typecheck`. Expected: all tests pass. Run `python3 tests/00-static/check_website_polish.py` — all W1–W9 pass.

- [ ] **Step 6: Commit**

```bash
git add portal/web/src/components/CloudFileBrowser.tsx portal/web/src/components/CloudFileBrowser.test.tsx
git commit -m "feat(portal-web): sortable paginated German cloud browser"
```

### Task 5: README, plan closeout and full verification

**Files:**
- Modify: `README.md`, `docs/superpowers/plans/2026-11-30-website-polish.md`

- [ ] **Step 1: Fix README portal description**

Replace the sentence calling the portal a `Rust/Axum landing page` with:

```markdown
The portal is a Next.js/React frontend (`portal/web`) in front of the
Rust/Axum backend (`portal/`), with server-rendered landing content and a
session-walled workplace shell.
```

- [ ] **Step 2: Close plan boxes**

Set every real `- [ ]` step in `docs/superpowers/plans/2026-11-30-website-polish.md` to `- [x]`; keep the line-3 syntax example unchanged.

- [ ] **Step 3: Full verification**

```bash
python3 tests/run.py --static
python3 tests/00-static/check_mutations.py
cd portal/web && bun run test && bun run typecheck
```

Expected: static gate green, mutation suite green, all Vitest tests pass, typecheck clean.

- [ ] **Step 4: Commit and push**

```bash
git add README.md docs/superpowers/plans/2026-11-30-website-polish.md
git commit -m "docs(portal): close website polish plan and update README"
git push
```
