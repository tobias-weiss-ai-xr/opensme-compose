import { render, screen } from "@testing-library/react";
import TeaserVideo from "./TeaserVideo";

describe("TeaserVideo", () => {
  it("renders a labeled, poster-backed teaser with German copy", () => {
    render(<TeaserVideo />);

    expect(
      screen.getByRole("heading", { name: "openSME im Überblick" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Ein kurzer Rundgang durch Dienste, Cloud, Umfragen, Aufgaben und KI-Assistent.",
      ),
    ).toBeInTheDocument();

    const video = screen.getByLabelText(
      "openSME Funktionen im Überblick – Kurzvideo",
    );
    expect(video).toHaveAttribute("poster", "/teaser/poster.jpg");
    expect(video).toHaveAttribute("controls");
    expect(video).toHaveAttribute("preload", "metadata");

    const source = video.querySelector("source");
    expect(source).toHaveAttribute("src", "/teaser/opensme-teaser.webm");
    expect(source).toHaveAttribute("type", "video/webm");

    const downloads = screen.getAllByRole("link", {
      name: "Video herunterladen",
    });
    expect(downloads).toHaveLength(2);
    downloads.forEach((link) =>
      expect(link).toHaveAttribute("href", "/teaser/opensme-teaser.webm"),
    );
  });
});
