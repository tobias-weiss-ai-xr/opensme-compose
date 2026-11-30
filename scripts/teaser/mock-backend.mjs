/**
 * Deterministic backend for the teaser recording.
 *
 * The portal's SSR session probe (portal/web/src/lib/session.ts) only needs
 * `{ authenticated: boolean }` from BACKEND_URL/api/session, and every other
 * /api/* request is transparently proxied there by the catch-all app route.
 * Serving those endpoints locally makes the LIVE portal render a stable,
 * signed-in workplace without a running compose stack.
 *
 * The control endpoint /__teaser/session is intentionally NOT under /api/ —
 * the recorder calls it directly to switch anonymous → signed-in mid-take.
 */
import http from "node:http";

const PORT = Number(process.env.TEASER_BACKEND_PORT || 8080);

let authenticated = false;

const SERVICES = [
  { id: "cloud", name: "openSME Cloud", description: "Dateien, Freigaben und Teamordner", url: "https://cloud.opensme.test" },
  { id: "office", name: "Office Suite", description: "Dokumente, Tabellen und Präsentationen", url: "https://office.opensme.test" },
  { id: "mail", name: "Mail & Kalender", description: "Postfach, Termine und Kontakte", url: "https://mail.opensme.test" },
  { id: "notes", name: "Wissensbasis", description: "Notizen, Team-Posts und Anhänge", url: "https://notes.opensme.test" },
  { id: "tasks", name: "Aufgaben", description: "Team-Aufgaben und Fristen", url: "https://tasks.opensme.test" },
  { id: "polls", name: "Umfragen", description: "Abstimmungen und Feedback", url: "https://polls.opensme.test" },
];

const FEEDS = [
  {
    id: "startup",
    title: "Startup",
    entries: [
      { title: "Neue openSME-Version veröffentlicht", url: "https://news.opensme.test/release", date: "2026-11-24T09:00:00Z", source: "opensme.test" },
      { title: "Team-Workshop: Automatisierung", url: "https://news.opensme.test/workshop", date: "2026-11-20T09:00:00Z", source: "t3n.de" },
    ],
  },
  {
    id: "markt",
    title: "Markt",
    entries: [
      { title: "Digitale Souveränität im Fokus", url: "https://news.opensme.test/souveraenitaet", date: "2026-11-22T09:00:00Z", source: "heise.de" },
    ],
  },
  {
    id: "legal",
    title: "Legal",
    entries: [
      { title: "DSGVO: Praxisleitfaden aktualisiert", url: "https://news.opensme.test/dsgvo", date: "2026-11-18T09:00:00Z", source: "lto.de" },
    ],
  },
];

const CLOUD_FILES = [
  { name: "Projektplan.pdf", size: 248320, is_directory: false, content_type: "application/pdf" },
  { name: "Budget-2026.xlsx", size: 81920, is_directory: false, content_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" },
  { name: "Teamfoto.png", size: 512000, is_directory: false, content_type: "image/png" },
  { name: "Vertrag-Entwurf.docx", size: 64512, is_directory: false, content_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" },
  { name: "Angebote", size: null, is_directory: true, content_type: null },
];

const MESSAGES = [
  { id: 3, text: "Willkommen im Team-Kanal — hier laufen die Notizen zusammen.", author: "Ada", created_at: "2026-11-28T09:00:00Z", attachment: null },
  { id: 2, text: "Die Freigabe für den Projektplan ist erstellt.", author: "Ben", created_at: "2026-11-27T14:00:00Z", attachment: null },
  { id: 1, text: "Kurze Einführung in die Wissensbasis", author: "Ada", created_at: "2026-11-26T11:00:00Z", attachment: null },
];

const TASKS = [
  { id: 3, title: "Onboarding-Checkliste prüfen", description: "Neue Kolleginnen und Kollegen", assignee: "Ada", author: "Ben", priority: "high", due: "2026-12-05", status: "open", source_url: null, created_at: "2026-11-25T10:00:00Z" },
  { id: 2, title: "Projektplan aktualisieren", description: null, assignee: "Ben", author: "Ada", priority: "normal", due: "2026-12-01", status: "open", source_url: null, created_at: "2026-11-24T10:00:00Z" },
  { id: 1, title: "Server-Upgrade dokumentieren", description: null, assignee: "Ada", author: "Ada", priority: "low", due: null, status: "done", source_url: null, created_at: "2026-11-20T10:00:00Z" },
];

const json = (res, value, status = 200) => {
  const body = JSON.stringify(value);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(body),
    "cache-control": "no-store",
  });
  res.end(body);
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || "/", `http://127.0.0.1:${PORT}`);
  const path = url.pathname;

  // Recorder-only control plane (never proxied by portal-web).
  if (path === "/__teaser/session" && req.method === "POST") {
    let raw = "";
    req.on("data", (chunk) => { raw += chunk; });
    req.on("end", () => {
      try {
        const body = JSON.parse(raw || "{}");
        authenticated = body.authenticated === true;
        json(res, { authenticated });
      } catch {
        json(res, { error: "bad json" }, 400);
      }
    });
    return;
  }

  switch (path) {
    case "/api/session":
      return json(res, { authenticated });
    case "/api/services":
      return json(res, { services: authenticated ? SERVICES : [] });
    case "/api/announcements":
      return json(res, { announcements: [] });
    case "/api/feeds":
      return json(res, { columns: FEEDS });
    case "/api/intercom":
      return json(res, { messages: authenticated ? MESSAGES : [], latest: 3 });
    case "/api/tasks":
      return json(res, { tasks: authenticated ? TASKS : [], latest: 3 });
    case "/api/cloud/files/metadata":
      return json(res, { files: authenticated ? CLOUD_FILES : [] });
    case "/api/cloud/health":
      return json(res, { healthy: authenticated });
    case "/api/tasks/users":
      return json(res, { users: ["Ada", "Ben"] });
    // 404 here intentionally triggers the portal route's hermetic German
    // mock surveys (scripts/teaser/README.md — scene 4).
    case "/api/polls":
      return json(res, { error: "no polls feature" }, 404);
    case "/api/events":
      // SSE consumers retry silently; an empty stream keeps the tour calm.
      res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store" });
      return res.end();
    default:
      break;
  }

  if (path === "/api/ai/chat" && req.method === "POST") {
    let raw = "";
    req.on("data", (chunk) => { raw += chunk; });
    req.on("end", () => {
      // Visible thinking pause so the loading state appears in the take.
      setTimeout(() => json(res, {
        answer: "Der Projektplan ist aktuell. Nächster Schritt: Freigabe durch das Team und Veröffentlichung in der Wissensbasis.",
      }), 900);
    });
    return;
  }

  // Unknown endpoints stay quiet instead of throwing panel errors on screen.
  return json(res, {});
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`[teaser-backend] listening on http://127.0.0.1:${PORT}`);
});
