# Basic customer website + shop — design spec

Date: 2026-12-26
Status: proposal (awaiting approval)
Scope: the customer-facing website and shop that openSME bundles deliver
(the `www.*` / `shop.*` surfaces), NOT the openSME marketing site.

## Problem

The bundles promise a company website and a shop. Reality:

- **crap-cms** (`services/cms.yml`, `www.*`) is a *headless* authoring
  backend: content model in Lua, HTMX admin, SQLite. It has **no
  public-site renderer** — every path except `/admin` serves the admin
  login. The docs previously claimed `www.*` "serves the published
  site"; corrected in this commit.
- **raisfast** (`services/store.yml`, `shop.*`) is a BaaS/headless CMS
  toolkit: a fresh instance serves only admin/API. Its `/data` is empty
  and `shop.*` 404s at `/` — there is no storefront and no products.

So the customer gets an authoring backend and an empty toolkit where a
website and a shop should be. This spec closes that gap with the most
basic design that actually works end to end.

## Grounded facts (probed 2026-12-26, live pilot + upstream)

- crap-cms `0.1.0-alpha.9` (now image-pinned): embedded templates are
  admin-UI only; `{config}/templates` + `{config}/static` are the
  sanctioned overlay; **no Lua file-IO API** (rules out render-to-disk
  inside the CMS); gRPC API with server reflection + a REST proxy;
  CSP uses per-request nonces for admin templates.
- The upstream `example.tar.gz` ships a company-site content model:
  `pages`, `services`, `testimonials`, `inquiries` (contact form),
  `posts`, plus `site_settings` / `navigation` / `footer` globals and
  inquiry email jobs. We adopt a subset of this shape.
- raisfast `0.4.2`: `app/server/db/ct/plugin/route/user` CLI — a
  backend toolkit, no storefront, pre-1.0.
- Payments: one Stripe account per company, wired **once into Invoice
  Ninja** (`docs/payments.md`). No per-service Stripe accounts, ever.

## Goal

A bundle ships a **basic customer-facing website** (German-first,
clean, fast, no client-JS) with a **basic shop** (product pages +
Stripe checkout) that a non-technical company can actually use.

Non-goals: multi-tenant hosting, themes marketplace, cart/coupons/
inventory, blog, EN localization (all later).

## Approaches considered

**A. Dedicated storefront service (recommended).** A small Rust binary
(`opensme-web`, axum + askama) fetches content from crap-cms over its
gRPC API (reflection, short-TTL in-memory cache) and renders the public
site. crap-cms stays the authoring UI. Shop = `products` collection;
buy = Stripe Payment Link created in Invoice Ninja (company gateway).
Contact form = `inquiries` collection + crap-cms email job.
Trade-off: one new (small, ours) binary on the build host; in exchange:
fresh content, no publish pipeline, no secrets in the web tier, full
control of markup.

**B. Static export publisher.** `crap-cms export` JSON → external
renderer writes static HTML to a volume → dumb static server. Ruled
out: the CMS cannot write rendered files itself (no Lua file IO), so
this still needs a renderer process *plus* a server plus a
publish-latency UX — strictly more moving parts than A for less
freshness.

**C. No-CMS static bundle.** `instance-factory.py` renders the whole
site at bundle time (no crap-cms in basic bundles). Cheapest runtime,
but companies lose self-service editing — contradicts the bundle
promise. Keep as a possible "micro plan" later, not the default.

## Architecture (approach A)

```
                    fleet edge (traefik, mytlschallenge)
                     └─ www.<domain>
                          ├─ PathPrefix(/admin)  → opensme-cms:3000   (priority 100)
                          └─ everything else     → opensme-web:8080  (priority 50)
   opensme-web ──gRPC──▶ opensme-cms (content, uploads, jobs)
   opensme-web ──▶ Stripe hosted checkout (Payment Link URLs only —
                   no keys, no PCI surface in the web tier)
```

- **`services/web.yml`** — service `web`: locally built image (build
  host, like `portal/`), `opensme-net`, no netns passenger, resource
  limits, watchtower opt-out, wget healthcheck on `/healthz`, traefik
  labels with the two-router priority split above, `security-headers@docker`
  middleware shared. No new mutable images.
- **`images/web/`** — the binary: HTTP fetch/cache/render (~800 LOC),
  askama templates, zero client-JS, one `basic.css` (system font
  stack, one accent color, ~200 lines), DE-first copy.
- **Content pack `bootstrap/cms-basic-pack/`** — crap-cms Lua:
  collections `pages`, `services`, `products`, `testimonials`,
  `inquiries`; globals `site_settings` (company name, address, contact
  → Impressum/Datenschutz), `navigation`, `footer`; an inquiry email
  job (mail relay). Shapes follow the upstream example.
- **Seed path** — `bootstrap/cms-seed.sh` (idempotent, graceful when
  the cms profile is off, modeled on `app-seed.sh`): ensures the pack
  collections/globals exist, imports demo content only in demo
  profiles. Instance-factory copies the pack into tenant bundles and
  renders the initial admin password (replacing `admin123`).
- **Fallback** — CMS unreachable → serve last-good snapshot from the
  cache (stale-while-error), log a warning; never render an error page
  to a visitor's homepage.

## Shop flow (v1, "basic")

1. Company creates a product in the CMS admin: name, summary, price,
   image, `payment_link_url`.
2. Company creates a Stripe Payment Link in Invoice Ninja (the company
   gateway is already wired) and pastes the URL into the product.
3. Storefront product page renders "Jetzt kaufen" → Stripe hosted
   checkout. Money lands in the company's Stripe/Invoice Ninja. No
   cart, no session state, no secrets in `web`, PCI stays with Stripe.

Products without a `payment_link_url` render without a buy button.

## Error handling

| Case | Behavior |
|---|---|
| CMS gRPC down | last-good snapshot (stale-while-error), warn log |
| content missing (fresh install) | minimal scaffold page with company name from `site_settings` |
| product w/o payment link | no buy button |
| inquiry email job fails | crap-cms job retry budget; inquiry row persists |

## Testing

- **`tests/00-static/check_web.py`** — pins: the two-router priority
  split on `www.*`, no `:latest`, netns discipline, resource limits,
  healthcheck, watchtower opt-out, pack files present, no JS bundles,
  DE-first legal pages wired from `site_settings`.
- **`check_cms.py`** extension — pack collections/globals exist in the
  pack dir; seed script is idempotent (dry-run mode).
- **Spec layer** — `specs/services.yml` entry for `web`;
  `contracts/tiles.yml` Shop tile target decision (below).
- **Live e2e** — `www.` renders Home with the company name;
  `/produkte` lists a seeded product; `/admin` still serves the CMS
  login.

## Open decisions (need the user)

1. **Shop tile target**: point the portal *Shop* tile at
   `www.*/produkte` (v1 shop) or keep `shop.*` (raisfast, later)?
   Recommendation: `www.*/produkte`; raisfast stays an experimental
   opt-in, out of the basic bundle.
2. **raisfast disposition**: keep experimental opt-in (recommended) or
   drop `services/store.yml` + tile from bundles entirely?
3. **Locale**: DE-only v1 (recommended; crap-cms supports per-field
   localization when EN comes).

## Effort

web binary + Dockerfile (build host) ≈ 1 day; theme + content pack +
seed ≈ 1 day; gates + docs + factory wiring ≈ 0.5 day. Suitable for a
single implementation plan; theme/pack quality-sensitive parts by hand,
mechanical parts af-able.
