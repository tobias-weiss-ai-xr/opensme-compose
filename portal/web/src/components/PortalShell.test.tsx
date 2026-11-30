import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import PortalShell from "./PortalShell";
import { getProvider, resetBridgeForTests } from "@/lib/bridge";
import type { Service } from "@/lib/types";

const services: Service[] = [
  {
    id: "opencloud",
    name: "OpenCloud",
    description: "Cloud storage",
    url: "https://cloud.example",
  },
  {
    id: "webmail",
    name: "Webmail",
    description: "Email",
    url: "https://webmail.example",
  },
];

const base = {
  services,
  announcements: [{ level: "info" as const, text: "Willkommen" }],
  feedColumns: [{ id: "startup", title: "Startup" }],
  aiEnabled: false,
  pollsEnabled: true,
};

/**
 * Stub the same-origin API. /api/session drives the header probe (Anmelden
 * vs Abmelden); the interactive panels (intercom/polls/feeds/AI) must never
 * crash the shell — anonymous requests answer 401 (their LoginRequired
 * state), authenticated requests answer an empty body.
 */
function stubFetch(authenticated: boolean) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/session")) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () =>
            authenticated
              ? {
                  authenticated: true,
                  user: { sub: "s1", name: "Ada", email: "a@e" },
                }
              : { authenticated: false },
        });
      }
      return Promise.resolve(
        authenticated
          ? { ok: true, status: 200, json: async () => ({}) }
          : { ok: false, status: 401, json: async () => ({}) },
      );
    }),
  );
}

describe("PortalShell — Dienste tiles only for signed-in visitors", () => {
  beforeEach(() => {
    resetBridgeForTests();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("hides the service tiles and offers login for anonymous visitors", () => {
    stubFetch(false);
    render(<PortalShell {...base} authenticated={false} />);

    // public chrome still renders (announcement, heading, news)
    expect(screen.getByText("Willkommen")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Dienste" }),
    ).toBeInTheDocument();

    // no service tile anywhere on the anonymous page
    expect(screen.queryByText("OpenCloud")).not.toBeInTheDocument();
    expect(screen.queryByText("Webmail")).not.toBeInTheDocument();

    // login prompt with the OIDC entry instead of the grid
    expect(
      screen.getAllByText("Diese Funktion ist nur für angemeldete Nutzer:innen verfügbar.")
        .length,
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByRole("link", { name: /Anmelden/ }).length,
    ).toBeGreaterThan(0);

    // no quick-switch launcher over the (hidden) catalog
    expect(
      screen.queryByLabelText("Quick switch (Ctrl+K)"),
    ).not.toBeInTheDocument();

    // News stay public for visitors
    expect(screen.getByRole("heading", { name: "News" })).toBeInTheDocument();
  });

  it("renders the service tiles for signed-in visitors", () => {
    stubFetch(true);
    render(<PortalShell {...base} authenticated={true} />);

    expect(screen.getByText("OpenCloud")).toBeInTheDocument();
    expect(screen.getByText("Webmail")).toBeInTheDocument();

    const tile = screen.getByRole("link", { name: /OpenCloud/ });
    expect(tile).toHaveAttribute("href", "https://cloud.example");
    expect(tile).toHaveAttribute("target", "_blank");

    expect(screen.getAllByText("Öffnen").length).toBeGreaterThanOrEqual(2);
    // quick-switch launcher available to signed-in users
    expect(
      screen.getByLabelText("Quick switch (Ctrl+K)"),
    ).toBeInTheDocument();

    // no login prompt while signed in
    expect(
      screen.queryByText("Diese Funktion ist nur für angemeldete Nutzer:innen verfügbar."),
    ).not.toBeInTheDocument();
  });

  it("keeps the Umfragen tab only when polls are enabled", () => {
    stubFetch(true);
    render(<PortalShell {...base} authenticated={true} pollsEnabled={false} />);
    expect(screen.queryByRole("tab", { name: "Umfragen" })).not.toBeInTheDocument();
  });

  it("forwards broadcastEnabled to the notes panel (operator broadcast box)", async () => {
    // pollsEnabled=false: the generic stub answers /api/polls with {} which
    // crashes PollsPanel on a later tick — irrelevant to the broadcast box.
    stubFetch(true);
    render(
      <PortalShell {...base} authenticated={true} pollsEnabled={false} broadcastEnabled={true} />,
    );
    fireEvent.click(screen.getByRole("tab", { name: "Notizen" }));
    expect(
      await screen.findByRole("button", { name: "Broadcast an alle" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Broadcast an alle")).toBeInTheDocument();
  });

  it("shows the art gallery only for anonymous visitors", () => {
    stubFetch(false);
    render(<PortalShell {...base} authenticated={false} />);
    expect(screen.getByTestId("art-gallery")).toBeInTheDocument();
  });

  it("renders no art gallery for signed-in visitors", () => {
    stubFetch(true);
    render(<PortalShell {...base} authenticated={true} />);
    expect(screen.queryByTestId("art-gallery")).not.toBeInTheDocument();
  });

  it("shows the teaser video only for anonymous visitors", () => {
    stubFetch(false);
    render(<PortalShell {...base} authenticated={false} />);
    expect(
      screen.getByRole("heading", { name: "openSME im Überblick" }),
    ).toBeInTheDocument();
  });

  it("renders no teaser video for signed-in visitors", () => {
    stubFetch(true);
    render(<PortalShell {...base} authenticated={true} />);
    expect(
      screen.queryByRole("heading", { name: "openSME im Überblick" }),
    ).not.toBeInTheDocument();
  });

  it("registers the share.open provider that prefills the notes composer and switches to the Notizen tab", async () => {
    stubFetch(true);
    render(<PortalShell {...base} authenticated={true} />);

    const share = getProvider("share.open");
    expect(share).not.toBeNull();

    // a source component calls the slot (e.g. FeedColumn) — the shell
    // switches into the notes tab and forwards the prefill
    act(() => {
      share!.open({ text: "t3n — KI-Briefing", url: "https://feeds.example/a1" });
    });

    // the shell's notes section (outer region) becomes visible
    const notesPanels = screen.getAllByRole("region", { name: "Notizen" });
    expect(notesPanels[0]).not.toHaveAttribute("hidden");
    await screen.findByText("Aus Quelle übernommen — Text anpassen und senden.");
    const ta = (await screen.findByLabelText("Nachricht")) as HTMLTextAreaElement;
    expect(ta.value).toContain("t3n — KI-Briefing");
    expect(ta.value).toContain("https://feeds.example/a1");
  });

  it("registers the task.create provider that prefills the task form and switches to the Aufgaben tab", async () => {
    stubFetch(true);
    render(<PortalShell {...base} authenticated={true} />);

    const create = getProvider("task.create");
    expect(create).not.toBeNull();

    // a source component (feed card, note, cloud file row) calls the slot
    act(() => {
      create!.create({ title: "Cloud-Datei sichten", url: "https://cloud.example/s/abc" });
    });

    const aufgabenPanels = screen.getAllByRole("region", { name: "Aufgaben" });
    expect(aufgabenPanels[0]).not.toHaveAttribute("hidden");
    const titleInput = (await screen.findByPlaceholderText(
      "Titel der Aufgabe",
    )) as HTMLInputElement;
    expect(titleInput.value).toBe("Cloud-Datei sichten");
    const urlInput = (await screen.findByPlaceholderText(
      "Quellen-Link (https://…)",
    )) as HTMLInputElement;
    expect(urlInput.value).toBe("https://cloud.example/s/abc");
  });

  it("offers the Aufgaben tab in the header", () => {
    stubFetch(true);
    render(<PortalShell {...base} authenticated={true} />);
    expect(screen.getByRole("tab", { name: "Aufgaben" })).toBeInTheDocument();
  });

  it("shows the docmakerAI section with exactly one teaser for anonymous visitors", () => {
    stubFetch(false);
    const { container } = render(<PortalShell {...base} authenticated={false} />);
    expect(
      screen.getByRole("heading", {
        name: "docmakerAI — KI-gestützte Dokumente",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "docmakerAI ausprobieren" }),
    ).toHaveAttribute("href", "/api/auth/login");
    expect(container.querySelectorAll("video")).toHaveLength(1);
  });

  it("hides the docmakerAI section and the teaser for signed-in visitors", () => {
    stubFetch(true);
    const { container } = render(<PortalShell {...base} authenticated={true} />);
    expect(
      screen.queryByRole("heading", {
        name: "docmakerAI — KI-gestützte Dokumente",
      }),
    ).not.toBeInTheDocument();
    expect(container.querySelectorAll("video")).toHaveLength(0);
  });
});
