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
