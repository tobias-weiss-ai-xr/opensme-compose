import { render, screen } from "@testing-library/react";
import DocmakerSection from "./DocmakerSection";

describe("DocmakerSection", () => {
  it("renders the German pitch and a working sign-in CTA", () => {
    render(<DocmakerSection />);
    expect(
      screen.getByRole("heading", {
        name: "docmakerAI — KI-gestützte Dokumente",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/docmakerAI ergänzt die openSME-Suite/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "docmakerAI ausprobieren" }),
    ).toHaveAttribute("href", "/api/auth/login");
  });

  it("renders the shared feature teaser exactly once", () => {
    const { container } = render(<DocmakerSection />);
    expect(container.querySelectorAll("video")).toHaveLength(1);
  });
});
