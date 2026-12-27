# Website storefront (`opensme-web`)

The public customer website + basic shop at `www.${OPENSME_DOMAIN}`.
Renders content authored in the crap-cms admin (see `docs/cms.md`)
through the internal JSON gateway (`cms-rest`). Compose fragment:
`services/web.yml`, image built locally from `images/web/`
(see `images/web/BUILD.md`), enabled with the **`www`** profile.

## Architecture

```
Browser ── traefik ── www.* ──┬─ /admin + /api → cms (priority 100)
                              └─ everything else → web (priority 50)
web ── http://cms-rest:8080 ── gRPC ── cms ── cms-data (SQLite + uploads)
```

- **Path-scoped split on the shared `Host(www.*)` vhost:** the cms
  router is `… && (PathPrefix(/admin) || PathPrefix(/api))` with
  `priority=100`, the storefront is the `Host(www.*)` catch-all with
  `priority=50`. Host()-only rules on BOTH routers would make priority
  decide every path — cms (100) would swallow the whole vhost and the
  storefront would never see a request (caught live 2026-12-26 before
  e2e). Gate-pinned by `check_web.py`.
- **cms-rest** (`ghcr.io/dkluhzeb/crap-rest:0.1.0-alpha.9`, version-locked
  to the cms alpha train) is the JSON re-exposure of the CMS gRPC API.
  It is INTERNAL ONLY — no traefik labels, reachable solely on
  `opensme-net`. The storefront never talks gRPC itself.
- **Stateless web tier:** the storefront keeps no volumes, no sessions,
  no secrets. Content lives in the `cms-data` volume; rendered pages
  are re-fetched every `WEB_CACHE_TTL_SECS` (default 60).
- **In-repo image build:** no registry carries `opensme/web`; the
  multi-stage Dockerfile compiles the static musl binary inside docker
  and `services/web.yml` carries the matching `build:` section, so
  compose auto-builds the image whenever it is missing (fresh demo/CI
  hosts need no manual step). Fleet/VPS hosts without build capacity
  import a prebuilt binary instead — see `images/web/BUILD.md`.

## Resilience: stale-while-error

If the CMS (or the gateway) is down, the storefront serves the **last
good snapshot** per content key instead of an error page. On a fresh
install with no snapshot it falls back to a minimal scaffold with
`WEB_COMPANY_NAME` as the brand. The homepage never breaks.

## Content model

Authored in the cms admin, shipped by `bootstrap/cms-basic-pack`
(installed idempotently with `bootstrap/cms-seed.sh`):

| Collection / global | Renders |
|---|---|
| `pages` (slug `home`) | homepage hero + intro |
| `pages` (slug `impressum` / `datenschutz`) | legal pages (`/impressum`, `/datenschutz`); Impressum auto-appends the site_settings legal facts |
| `services` | `/leistungen` list + detail |
| `products` | `/produkte` list + detail |
| `testimonials` | homepage quotes |
| `inquiries` | `/kontakt` form target (create = public) |
| `site_settings` | company name, tagline, contact, accent color, Impressum facts |
| `navigation` / `footer` | header menu / footer links |

## Shop rail (v1)

Products are documents with an optional `payment_link_url` — a **Stripe
Payment Link created in the company's Invoice Ninja gateway** (one
Stripe account, see `docs/payments.md`). Rendering rules:

- Product with `payment_link_url` → buy button (`Jetzt kaufen`),
  checkout happens on Stripe (PCI stays at Stripe).
- Product without the link → informational page, **no buy button**.
- No cart, no checkout session, no secrets in the web tier. Payment
  amounts stay authoritative in Invoice Ninja/Stripe.

## Contact form

`POST /kontakt` validates (name, plausible email, message ≤ 5000
chars), includes a hidden honeypot field (`company` — bots fill it,
silently discarded), then persists the inquiry into the `inquiries`
collection via the internal gateway (public create access). The
inquiry always persists even when mail is not configured; when
`CMS_INQUIRY_TO` is set, the CMS `process_inquiry` job additionally
emails a notification through the configured SMTP relay.

## Build & config

- Binary: `images/web` (axum + askama, no client-JS, static musl build
  on the remote build host — see `images/web/BUILD.md`). Unit tests:
  `cargo test` (contact validation).
- Env: `WEB_IMAGE` (local-build pin), `WEB_COMPANY_NAME`,
  `WEB_CMS_EMAIL`/`WEB_CMS_PASSWORD` (optional read-only CMS login;
  public collections read tokenless), `WEB_CACHE_TTL_SECS`,
  `CMS_INQUIRY_TO`.

## Generic bootstrap (website-only + tenants)

The storefront is the DEFAULT tier of every new openSME instance:

- **Website-only host:** `make up PROFILE=www` composes the lean
  entry `compose-www.yml` (traefik + pg stack — deliberately NO portal
  fragment, so no Zitadel OIDC credentials are needed) with the
  storefront fragments. ALL THREE profile flags (`standalone cms www`)
  are load-bearing: cms/cms-rest carry `profiles: [cms]`, web carries
  `profiles: [www]` — a missing flag leaves that service DORMANT
  (`config` succeeds, the site 404s). Then
  `CMS_SEED_ENV_FILE=.env bootstrap/cms-seed.sh` installs the content
  pack + CMS logins; `scripts/bootstrap.sh --company "Name"` chains it
  all.
- **Demo:** `scripts/demo.sh` boots the storefront BY DEFAULT on
  `www.opensme.local` (opt out with `--no-website`) and runs the
  content-pack seed itself. The public variant `scripts/demo-live.sh`
  does the same on its own edge with real LE certs
  (`www.<OPENSME_DOMAIN>` needs a DNS row). Repo-edge targets (demo,
  `make up PROFILE=www`, `up-all`, `up-www`, `bootstrap-all`) export
  `WEB_TLS_RESOLVER=letsencrypt` — the in-repo edge names its ACME
  resolver `letsencrypt` while the fleet edge names it `mytlschallenge`,
  and a router naming an unknown resolver is silently dropped.
- **Per-tenant instances:** `scripts/instance-factory.py --render`
  with `website: true` in the manifest (company.example.yml ships it
  enabled) merges the same fragments into `docker-compose.tenant.yml`,
  glues the shared `www.<sub>.<tenant_parent>` vhost onto the fleet
  edge and renders the www DNS row. `website: false`/absent renders
  NO storefront (selftest-negative-pinned).

## Gate

`tests/00-static/check_web.py` pins: www profile, local-build image
tag, priority split (cms 100 / web 50), stateless web tier, internal
gateway, env wiring, spec entry, tile contract, the generic bootstrap
(compose-www entry, all-three-profile activation, portal exclusion,
factory website merge, bootstrap.sh seed step), the WEB_TLS_RESOLVER
edge knob (fleet default `mytlschallenge`, repo-edge targets export
`letsencrypt`), the demo tier (demo.sh + demo-live.sh boot cms + web
by default, standalone edge profile, CMS login generation, cms-seed
step, --dry-run, `make demo*` targets) and this document.
