import { COPY } from "@/lib/ui-copy";

/**
 * Feature teaser for anonymous visitors. The video and poster are generated
 * by scripts/teaser (repeatable Playwright recording), served as static files.
 * Native controls keep playback accessible without client-side JS.
 */
export default function TeaserVideo() {
  return (
    <section className="mt-8" aria-labelledby="teaser-title">
      <h2 id="teaser-title" className="mb-2 text-xl font-bold">
        {COPY.teaserTitle}
      </h2>
      <p className="mb-4 text-sm text-color-dim">{COPY.teaserDetail}</p>
      <div className="aspect-video w-full overflow-hidden rounded-xl border border-border bg-card shadow-sm">
        <video
          className="h-full w-full"
          controls
          preload="metadata"
          poster="/teaser/poster.jpg"
          aria-label={COPY.teaserLabel}
        >
          <source src="/teaser/opensme-teaser.webm" type="video/webm" />
          <a href="/teaser/opensme-teaser.webm">{COPY.teaserDownload}</a>
        </video>
      </div>
      <a
        className="mt-2 inline-block text-sm text-accent underline"
        href="/teaser/opensme-teaser.webm"
        download
      >
        {COPY.teaserDownload}
      </a>
    </section>
  );
}
