import { COPY } from "@/lib/ui-copy";
import TeaserVideo from "./TeaserVideo";

/**
 * Anonymous landing block for docmakerAI: short German pitch, the shared
 * feature teaser and one sign-in CTA. The video renders exactly once here —
 * the shell no longer mounts TeaserVideo on its own.
 */
export default function DocmakerSection() {
  return (
    <section className="mt-8" aria-labelledby="docmaker-title">
      <h2 id="docmaker-title" className="mb-2 text-xl font-bold">
        {COPY.docmakerTitle}
      </h2>
      <p className="mb-4 text-sm text-dim">{COPY.docmakerCopy}</p>
      <TeaserVideo />
      {/* Real navigation on purpose: /api/auth/login is a route handler that
          answers with a 302 to the IdP and sets cookies on the way back —
          client-side routing would swallow both. no-html-link-for-pages only
          guards app PAGES, which this is not. */}
      {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
      <a href="/api/auth/login" className="btn btn-primary mt-4 inline-block">
        {COPY.docmakerCta}
      </a>
    </section>
  );
}
