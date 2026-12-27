# cms-basic-pack — openSME basic company website content model

Crap-CMS collections/globals/jobs/hooks/access that the **basic
website + shop** (`opensme-web` storefront) renders. DE-first, v1 has
no locales (plain fields, no `localized = true`).

| File | Purpose |
|---|---|
| `collections/pages.lua` | Company pages; slug `home` = homepage, `impressum` / `datenschutz` = legal |
| `collections/services.lua` | Leistungen (title, summary, description, price hint) |
| `collections/products.lua` | Basic shop: product + `payment_link_url` (Stripe Payment Link from Invoice Ninja) |
| `collections/testimonials.lua` | Kundenstimmen |
| `collections/inquiries.lua` | Contact form target; `create = anyone`, rest authenticated |
| `globals/site_settings.lua` | Company name/tagline/contact/address, accent color, logo, Impressum facts |
| `globals/navigation.lua` | Header menu items |
| `globals/footer.lua` | Footer links (Impressum/Datenschutz) + text |
| `hooks/auto_slug.lua` | Slugify fallback for `slug` fields |
| `hooks/notify_inquiry.lua` | Queues the inquiry email job on create |
| `jobs/process_inquiry.lua` | Sends the notification email to `CRAP_INQUIRY_TO` |
| `access/*.lua` | Role-free access helpers (v1: single admin user) |
| `crap-email.snippet.toml` | `[email]` SMTP section the seed script appends to `crap.toml` |

Install with `bootstrap/cms-seed.sh` (idempotent). All public content
uses `access.anyone` reads; the storefront consumes it via crap-rest
with a dedicated read-only login (see
`docs/superpowers/specs/2026-12-26-basic-web-shop-design.md`).

Products without `payment_link_url` render without a buy button —
payments never break the page.

## Generic bootstrap identity

At boot `globals/site_settings.lua` adopts `WEB_COMPANY_NAME` (and
`CMS_CONTACT_EMAIL`) from the container environment — but ONLY while the
scaffold placeholder ("Meine Firma") still stands. A later admin edit
always wins, and a no-op env leaves the pack fully idempotent. The
passthrough lives in `services/cms.yml`; the instance factory renders it
per tenant (manifest `company`), the ansible env template per host.
