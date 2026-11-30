// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import CloudFileBrowser from "./CloudFileBrowser";

const FILES = [
  {
    name: "report.pdf",
    path: "report.pdf",
    size: 12,
    is_dir: false,
    modified_at: null,
    type: "file" as const,
  },
];

const listing = () =>
  Promise.resolve(
    new Response(JSON.stringify({ files: FILES, path: "" }), {
      status: 200,
      headers: { "content-type": "application/json" },
    }),
  );

describe("CloudFileBrowser built-in actions", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("creates a folder via POST /api/cloud/files/mkdir", async () => {
    const fetchMock = vi
      .fn()
      .mockImplementationOnce(() => listing())
      .mockImplementationOnce((url: string, init: RequestInit) => {
        expect(url).toBe("/api/cloud/files/mkdir");
        expect(init.method).toBe("POST");
        expect(JSON.parse(String(init.body))).toEqual({ path: "notes" });
        return Promise.resolve(new Response(null, { status: 201 }));
      })
      .mockImplementationOnce(() => listing());
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudFileBrowser />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: /neuer ordner/i }));
    fireEvent.change(screen.getByPlaceholderText(/ordnernamen eingeben/i), {
      target: { value: "notes" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^anlegen$/i }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
  });

  it("deletes a file via DELETE /api/cloud/files/<encoded path>", async () => {
    const fetchMock = vi
      .fn()
      .mockImplementationOnce(() => listing())
      .mockImplementationOnce((url: string, init: RequestInit) => {
        expect(url).toBe("/api/cloud/files/report.pdf");
        expect(init.method).toBe("DELETE");
        return Promise.resolve(new Response(null, { status: 204 }));
      })
      .mockImplementationOnce(() => listing());
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudFileBrowser />);
    await waitFor(() => expect(screen.getByText("report.pdf")).toBeTruthy());
    fireEvent.click(screen.getByRole("checkbox", { name: "report.pdf auswählen" }));
    fireEvent.click(screen.getByRole("button", { name: /^löschen/i }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
  });

  it("shows the server error when mkdir fails", async () => {
    const fetchMock = vi
      .fn()
      .mockImplementationOnce(() => listing())
      .mockImplementationOnce(() =>
        Promise.resolve(
          new Response(
            JSON.stringify({ error: "directory already exists" }),
            {
              status: 409,
              headers: { "content-type": "application/json" },
            },
          ),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudFileBrowser />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: /neuer ordner/i }));
    fireEvent.change(screen.getByPlaceholderText(/ordnernamen eingeben/i), {
      target: { value: "notes" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^anlegen$/i }));
    await waitFor(() =>
      expect(screen.getByText(/directory already exists/i)).toBeTruthy(),
    );
  });

  it("sorts by name and paginates large directories", async () => {
    const many = Array.from({ length: 51 }, (_, i) => {
      const name = `file-${String(51 - i).padStart(2, "0")}.pdf`;
      return {
        name,
        path: name,
        size: 1,
        is_dir: false,
        modified_at: null,
        type: "file" as const,
      };
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ files: many, path: "" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    );

    render(<CloudFileBrowser />);
    await waitFor(() =>
      expect(screen.getByText("50 von 51 Einträgen")).toBeTruthy(),
    );
    expect(screen.getByRole("button", { name: "Mehr anzeigen" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Name" }));
    expect(screen.getByText("file-51.pdf")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Mehr anzeigen" }));
    expect(screen.getByText("51 von 51 Einträgen")).toBeTruthy();
  });

  it("shows the German empty state for an empty directory", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ files: [], path: "" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    );

    render(<CloudFileBrowser />);
    expect(
      await screen.findByText("Keine Dateien in diesem Ordner"),
    ).toBeTruthy();
  });
});
