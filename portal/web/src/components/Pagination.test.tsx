import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import Pagination, { PAGE_SIZE, pageCount, pageSlice } from "./Pagination";

describe("pageCount", () => {
  it("splits 12 entries into 3 pages of 5", () => {
    expect(pageCount(12)).toBe(3);
  });

  it("single page for ≤ PAGE_SIZE entries", () => {
    expect(pageCount(0)).toBe(1);
    expect(pageCount(PAGE_SIZE)).toBe(1);
  });
});

describe("pageSlice", () => {
  const items = Array.from({ length: 12 }, (_, i) => i);

  it("returns the first 5 on page 0", () => {
    expect(pageSlice(items, 0)).toEqual([0, 1, 2, 3, 4]);
  });

  it("returns exactly the remainder on the last page", () => {
    expect(pageSlice(items, 2)).toEqual([10, 11]);
  });

  it("clamps an out-of-range page to the last page", () => {
    expect(pageSlice(items, 99)).toEqual([10, 11]);
  });
});

describe("Pagination control", () => {
  it("renders no control for a single page", () => {
    render(<Pagination page={0} total={5} onPage={vi.fn()} label="News" />);
    expect(screen.queryByRole("navigation")).toBeNull();
  });

  it("pages forward and back through 12 entries", () => {
    const onPage = vi.fn();
    render(<Pagination page={0} total={12} onPage={onPage} label="Aufgaben" />);
    expect(screen.getByText("Seite 1/3")).toBeInTheDocument();
    const next = screen.getByRole("button", { name: "Aufgaben: nächste Seite" });
    expect(next).toBeEnabled();
    fireEvent.click(next);
    expect(onPage).toHaveBeenCalledWith(1);
  });

  it("disables prev on the first page", () => {
    render(<Pagination page={0} total={12} onPage={vi.fn()} label="Notizen" />);
    expect(screen.getByRole("button", { name: "Notizen: vorherige Seite" })).toBeDisabled();
  });
});
