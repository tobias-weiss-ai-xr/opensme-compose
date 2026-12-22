"use client";

import { useEffect, useState } from "react";
import { feedMetaLabel } from "@/lib/format";
import { fetchFeeds } from "@/lib/api";
import { useSlot } from "@/lib/bridge";
import type { FeedColumnPayload } from "@/lib/types";
import { COPY } from "@/lib/ui-copy";
import EmptyState from "./EmptyState";
import LoadingState from "./LoadingState";
import Pagination, { pageSlice } from "./Pagination";

interface FeedColumnProps {
  placeholder: { id: string; title: string };
}

const REFRESH_MS = 10 * 60 * 1000; // 10 min, matching legacy app.js

/**
 * One news column (Startup / Markt / Legal). The Rust backend aggregates
 * RSS/Atom server-side (/api/feeds, same-origin via rewrite). Entries are
 * rendered as React text nodes — feed titles are untrusted input.
 */
export default function FeedColumn({ placeholder }: FeedColumnProps) {
  const [column, setColumn] = useState<FeedColumnPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [page, setPage] = useState(0);

  useEffect(() => {
    let alive = true;
    async function load() {
      setLoading(true);
      try {
        const data = await fetchFeeds();
        if (!alive) return;
        const col = data.columns.find((c) => c.id === placeholder.id);
        setColumn(col ?? { id: placeholder.id, title: placeholder.title, entries: [] });
        setError(false);
      } catch {
        if (alive) setError(true);
      } finally {
        if (alive) setLoading(false);
      }
    }
    load();
    const id = setInterval(load, REFRESH_MS);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [placeholder.id, placeholder.title]);

  const entries = column?.entries ?? [];
  const visible = pageSlice(entries, page);

  // Portal-intercom: when the shell hosts the share-open provider, offer
  // "ins Team teilen" per entry (title + url → prefilled note). No host →
  // no affordance — the card is unchanged.
  const shareProvider = useSlot("share.open");
  // portal-tasks: when the shell hosts the task.create provider, also offer
  // "Als Aufgabe anlegen" per entry. No host → no affordance.
  const taskProvider = useSlot("task.create");

  return (
    <div className="feed-card" data-feed-column={placeholder.id}>
      <h2>{placeholder.title}</h2>
      {error && <ul><li className="error">{COPY.feedError}</li></ul>}
      {!error && loading && <LoadingState label={COPY.feedLoading} />}
      {!error && !loading && entries.length === 0 && (
        <EmptyState title={COPY.feedEmpty} />
      )}
      {!error && !loading && entries.length > 0 && (
        <ul aria-live="polite">
          {visible.map((e, i) => (
            <li key={`${e.url}-${i}`} className="feed-item">
              <a href={e.url} target="_blank" rel="noopener noreferrer">
                {e.title}
              </a>
              <span className="date">{feedMetaLabel(e)}</span>
              {(shareProvider || taskProvider) && (
                <span className="mt-1 block space-x-3">
                  {shareProvider && (
                    <button
                      type="button"
                      className="feed-share text-xs text-accent underline"
                      onClick={() =>
                        shareProvider.open({ text: e.title, url: e.url })
                      }
                    >
                      Ins Team teilen
                    </button>
                  )}
                  {taskProvider && (
                    <button
                      type="button"
                      className="feed-task text-xs text-accent underline"
                      onClick={() =>
                        taskProvider.create({ title: e.title, url: e.url })
                      }
                    >
                      Als Aufgabe anlegen
                    </button>
                  )}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {!error && !loading && (
        <Pagination page={page} total={entries.length} onPage={setPage} label={placeholder.title} />
      )}
    </div>
  );
}
