# openSME feature teaser rig

Repeatable, CLI-only recorder for the teaser on the anonymous portal landing
page. It follows the standard Playwright + ffmpeg demo-recorder pattern:
deterministic fixtures → real browser → one video take → poster frame.

## One-shot regeneration

```bash
cd scripts/teaser
npm ci                    # pins Playwright 1.61.0
npm run install:browsers  # chromium + Playwright's bundled ffmpeg
npm run record            # writes both committed assets
```

Outputs (committed to the repo):

- `portal/web/public/teaser/opensme-teaser.webm` — VP8/WebM, 1440×900
- `portal/web/public/teaser/poster.jpg` — representative signed-in frame

## What it records

A mock backend on `127.0.0.1:8080` answers the portal's `/api/*` contract with
fixed German data. The recorder switches the session mid-take through the
backend's `/__teaser/session` control endpoint, so the **real** Next.js portal
renders first anonymously and then signed-in — no production credentials and
no running compose stack are involved.

Scenes, in order:

1. Anonymous landing page (art gallery + news)
2. Signed-in workplace (service tiles + KI-Assistent) — poster frame
3. Cloud file picker opened from the notes composer
4. Umfragen panel
5. Aufgaben panel
6. KI-Assistent answer
7. ⌘K quick-switch palette

The Next dev overlay is hidden from the capture, and a warm-up context
compiles routes before recording so no build spinners enter the take.

## Why it is repeatable

- Backend responses are literal constants in `mock-backend.mjs`; no dates,
  randomness or live services leak into frames.
- Playwright is pinned; browsers are installed by a single documented command.
- The recorder waits on real UI elements, not fixed sleeps, before each hold.
- Re-running `npm run record` overwrites both assets from scratch.

The bundled ffmpeg is Playwright's own binary
(`~/.cache/ms-playwright/ffmpeg-1011/ffmpeg-linux`); no system-wide ffmpeg or
Chrome installation is needed.
