/**
 * Repeatable openSME feature-teaser recorder.
 *
 * Pattern (the well-known Playwright + ffmpeg demo-recorder rig): a
 * deterministic fixture backend, a real Next.js portal driven by Playwright,
 * one continuous video take, and a poster grabbed from a representative
 * scene. No hand-editing of the output — `npm run record` regenerates both
 * committed assets from scratch.
 *
 *   cd scripts/teaser
 *   npm ci && npm run install:browsers
 *   npm run record
 *
 * Output: portal/web/public/teaser/opensme-teaser.webm + poster.jpg
 */
import { spawn, execFileSync } from "node:child_process";
import { mkdir, mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "../..");
const WEB = path.join(ROOT, "portal", "web");
const OUT = path.join(WEB, "public", "teaser");
const VIDEO_OUT = path.join(OUT, "opensme-teaser.webm");
const POSTER_OUT = path.join(OUT, "poster.jpg");

const BACKEND_PORT = Number(process.env.TEASER_BACKEND_PORT || 8080);
const WEB_PORT = Number(process.env.TEASER_WEB_PORT || 3100);
const BACKEND = `http://127.0.0.1:${BACKEND_PORT}`;
const BASE = `http://127.0.0.1:${WEB_PORT}`;

const VIEWPORT = { width: 1440, height: 900 };
const children = [];
let tmpDir;

const log = (msg) => console.log(`[teaser] ${msg}`);

function startChild(cmd, args, env, label) {
  const child = spawn(cmd, args, {
    cwd: label === "backend" ? HERE : WEB,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  child.stdout.on("data", (b) => process.stdout.write(`[${label}] ${b}`));
  child.stderr.on("data", (b) => process.stderr.write(`[${label}] ${b}`));
  children.push(child);
  return child;
}

async function waitFor(url, label, timeoutMs = 120_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url, { signal: AbortSignal.timeout(2000) });
      if (res.ok || res.status === 204) return;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  throw new Error(`${label} did not become ready within ${timeoutMs}ms`);
}

async function setSession(authenticated) {
  const res = await fetch(`${BACKEND}/__teaser/session`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ authenticated }),
  });
  if (!res.ok) throw new Error("could not switch teaser session");
}

/** Hide the Next dev overlay; it is not part of the product we are showing. */
async function cleanFrame(page) {
  await page.addStyleTag({ content: "nextjs-portal{display:none!important}" }).catch(() => {});
}

async function main() {
  await mkdir(OUT, { recursive: true });
  tmpDir = await mkdtemp(path.join(os.tmpdir(), "opensme-teaser-"));

  const webEnv = {
    ...process.env,
    BACKEND_URL: BACKEND,
    PORTAL_DOMAIN: "portal.opensme.test",
    OPENSME_DOMAIN: "opensme.test",
    PORTAL_FEEDS: JSON.stringify([
      { id: "startup", title: "Startup" },
      { id: "markt", title: "Markt" },
      { id: "legal", title: "Legal" },
    ]),
    PORTAL_ANNOUNCEMENTS: JSON.stringify([
      { level: "info", text: "Neu: Die openSME-Wissensbasis ist jetzt überall erreichbar." },
    ]),
    POLLS_ENABLED: "1",
    INTERCOM_BROADCAST: "1",
    AI_API_URL: `${BACKEND}/api/ai/chat`,
  };

  log("starting fixture backend");
  startChild(process.execPath, ["mock-backend.mjs"], {
    ...process.env,
    TEASER_BACKEND_PORT: String(BACKEND_PORT),
  }, "backend");
  await waitFor(`${BACKEND}/api/session`, "fixture backend");

  log("starting portal-web");
  const nextBin = path.join(WEB, "node_modules", ".bin", "next");
  startChild(nextBin, ["dev", "--port", String(WEB_PORT), "--turbopack"], webEnv, "web");
  await waitFor(`${BASE}/health`, "portal-web");

  const browser = await chromium.launch({ headless: true });
  try {
    // Warm-up context compiles every route before recording starts, so the
    // take contains UI instead of webpack spinners.
    log("warming routes");
    const warm = await browser.newContext({ viewport: VIEWPORT });
    const warmPage = await warm.newPage();
    await warmPage.goto(BASE, { waitUntil: "domcontentloaded" });
    await warmPage.getByText("Startup").first().waitFor({ timeout: 60_000 }).catch(() => {});
    await warm.close();

    log("recording take");
    const context = await browser.newContext({
      viewport: VIEWPORT,
      deviceScaleFactor: 1,
      reducedMotion: "reduce",
      recordVideo: { dir: tmpDir, size: VIEWPORT },
    });
    const page = await context.newPage();
    const video = page.video();
    const hold = async (ms) => page.waitForTimeout(ms);

    // 1 — anonymous landing page (art gallery + news)
    await page.goto(BASE, { waitUntil: "domcontentloaded" });
    await cleanFrame(page);
    await page.getByText("Startup").first().waitFor({ timeout: 30_000 });
    await hold(2200);

    // 2 — signed-in workplace: service grid + AI card
    await setSession(true);
    await page.reload({ waitUntil: "domcontentloaded" });
    await cleanFrame(page);
    await page.getByRole("heading", { name: "Dienste" }).first().waitFor({ timeout: 30_000 });
    await page.getByText("openSME Cloud").first().waitFor({ timeout: 30_000 });
    await hold(2600);
    await page.screenshot({ path: POSTER_OUT, type: "jpeg", quality: 85 });

    // 3 — cloud picker from the notes composer
    await page.getByRole("tab", { name: "Notizen" }).click();
    await page.getByRole("button", { name: /Aus der Cloud anhängen/ }).click();
    await page.getByText("Projektplan.pdf").first().waitFor({ timeout: 30_000 });
    await hold(2600);
    await page.keyboard.press("Escape");

    // 4 — polls
    await page.getByRole("tab", { name: "Umfragen" }).click();
    await page.getByText("Team-Feedback 2026").first().waitFor({ timeout: 30_000 });
    await hold(2400);

    // 5 — team tasks
    await page.getByRole("tab", { name: "Aufgaben" }).click();
    await page.getByText("Onboarding-Checkliste prüfen").first().waitFor({ timeout: 30_000 });
    await hold(2400);

    // 6 — AI assistant answer
    await page.getByRole("tab", { name: "Dienste" }).click();
    await page.getByRole("textbox", { name: "Frage", exact: true })
      .fill("Was ist der nächste Schritt beim Projektplan?");
    await page.getByRole("button", { name: "Stellen" }).click();
    await page.getByText(/Nächster Schritt: Freigabe/).first().waitFor({ timeout: 30_000 });
    await hold(2600);

    // 7 — quick-switch palette
    await page.keyboard.press("Control+k");
    await page.getByLabel("Dienst suchen").waitFor({ timeout: 30_000 });
    await hold(2000);

    await page.close();
    await context.close();
    await video.saveAs(VIDEO_OUT);
    log(`wrote ${path.relative(ROOT, VIDEO_OUT)}`);
    log(`wrote ${path.relative(ROOT, POSTER_OUT)}`);
  } finally {
    await browser.close();
  }
}

try {
  await main();
} catch (err) {
  console.error(err);
  process.exitCode = 1;
} finally {
  for (const child of children) child.kill("SIGTERM");
  if (tmpDir) await rm(tmpDir, { recursive: true, force: true });
}
