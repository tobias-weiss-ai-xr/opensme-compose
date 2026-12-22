"use client";

import { useEffect } from "react";

/**
 * Pagination (Umbruch nach 5 Einträgen) — shared by the news-feed columns,
 * the team-notes panel and the tasks panel. Renders the ‹ 1/3 › control row
 * only when there is more than one page.
 */

export const PAGE_SIZE = 5;

export function pageCount(total: number): number {
  return total > 0 ? Math.ceil(total / PAGE_SIZE) : 1;
}

interface PaginationProps {
  page: number;
  total: number;
  onPage: (next: number) => void;
  /** Accessible name for the control row (e.g. "News", "Notizen", "Aufgaben"). */
  label: string;
}

export default function Pagination({ page, total, onPage, label }: PaginationProps) {
  const pages = pageCount(total);
  // Clamp when the underlying list shrinks (poll delta, delete) so the
  // control never points past the last page.
  const current = Math.min(page, pages - 1);
  useEffect(() => {
    if (current !== page) onPage(current);
  }, [current, page, onPage]);
  if (pages <= 1) return null;
  return (
    <nav className="pager mt-2 flex items-center gap-2 text-xs text-dim" aria-label={`${label} Seiten`}>
      <button
        type="button"
        className="pager-prev px-1 disabled:opacity-40"
        aria-label={`${label}: vorherige Seite`}
        disabled={current === 0}
        onClick={() => onPage(current - 1)}
      >
        ‹
      </button>
      <span className="pager-status">
        Seite {current + 1}/{pages}
      </span>
      <button
        type="button"
        className="pager-next px-1 disabled:opacity-40"
        aria-label={`${label}: nächste Seite`}
        disabled={current >= pages - 1}
        onClick={() => onPage(current + 1)}
      >
        ›
      </button>
    </nav>
  );
}

/** Slice helper for the current page (returns up to PAGE_SIZE entries). */
export function pageSlice<T>(items: T[], page: number): T[] {
  const start = Math.min(page, pageCount(items.length) - 1) * PAGE_SIZE;
  return items.slice(start, start + PAGE_SIZE);
}
