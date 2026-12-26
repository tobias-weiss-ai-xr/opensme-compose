# Website CMS (P4-2)

Status: adopted into the core stack (`services/cms.yml`, service `cms`,
enabled with the opt-in `cms` profile).

This is the **feature view**: how a customer actually publishes a website —
the portal **Website** tile, the `www.*` vhost, and the volume/init wiring
that makes the CMS a first-class suite member. The gate that pins all of it
is `tests/00-static/check_cms.py` (Layer 0, offline).

## What a user gets

1. **Portal tile "Website"** — `CMS_URL` renders the tile on the Rust
   portal (`contracts/tiles.yml`, catalog entry `website`); the tile target
   is service `cms` behind the `cms` router. `CMS_URL` is declared in
   `.env.example` (default-off: the tile stays hidden until the operator
   sets it) and passed to `portal` and `portal-web`.
2. **Authoring backend under its own vhost** — crap-cms is a HEADLESS
   CMS: it provides the content model, uploads and the HTMX admin UI,
   but NO public-site renderer. `https://www.<OPENSME_DOMAIN>` and
   everything else it serves except `/admin` is the admin login, not a
   published site. Rendering a public site (and the shop) is the
   storefront layer's job.
   `https://www.<OPENSME_DOMAIN>/admin` is the
   HTMX admin UI. **First login (until changed): `admin@crap.studio` /
   `admin123` — change the password immediately.**
3. **Zero-dependency content** — crap-cms is a Rust single binary with
   schema-in-Lua content collections, an HTMX admin UI and an embedded
   SQLite database (WAL + FTS). No Postgres, no Redis, no sidecars: the
   entire state lives under `/config`.

## Enable it

```bash
# .env (both declared in .env.example):
#   CMS_URL=https://www.<OPENSME_DOMAIN>
#   CMS_IMAGE=            # empty = upstream default, see pin note below
COMPOSE_PROFILES="default,cms" docker compose up -d cms
```

## Content volume + init-on-boot (the one durability rule)

Everything crap-cms writes lives in the **named volume `cms-data`** mounted
at `/config` — the `crap.toml` config, the embedded SQLite database and the
uploads. The top-level `volumes:` block declares it and
`scripts/backup.sh` carries it, so re-creating the container never loses
the site and the nightly backup set includes it.

The container is a two-step boot in one command:

```sh
test -f /config/crap.toml || crap-cms init --no-input /config; exec crap-cms -C /config serve
```

* **init-on-boot** — the scaffold runs only when `/config/crap.toml` is
  absent (idempotent: a reboot must never re-scaffold over existing
  content) and always **before** the server starts.
* **serve from the same directory** — `crap-cms -C /config serve` reads the
  scaffolded config, so config, database and uploads can never drift
  apart.

## Image pin note

Upstream `ghcr.io/dkluhzeb/crap-cms` publishes semver tags since 2026-05
(current pin: `0.1.0-alpha.9`), so the image is version-pinned in
`services/cms.yml` and **no longer** allowlisted as mutable in
`scripts/no-latest-allowlist.txt`, `contracts/security.yml` or the boot
gate's mutable set. The pin is bumped deliberately, with a release note;
operators can still override via `CMS_IMAGE` in `.env`.

* watchtower auto-updates stay disabled for this container
  (`com.centurylinklabs.watchtower.enable=false`) — no silent replacements.

## Edge contract (what the gate pins)

* `cms` joins the existing `opensme-net` (no new docker networks).
* The `Host()` rule **must stay backtick-quoted** —
  ``Host(`www.${OPENSME_DOMAIN:-…}`)``. An unquoted
  `Host(${OPENSME_DOMAIN:-…})` is parsed by traefik v2 as "not defined":
  the router is created but permanently disabled and the vhost 404s (same
  failure class as the sogo6 / vc-room / status / ticketing incidents).
* TLS on `websecure`, loadbalancer port 3000, healthcheck probing its own
  `http://127.0.0.1:3000/` (busybox `wget` inside the image).
* Resource-limited like every service (0.5 CPU / 512M limit) — the CMS is
  the public face but a small binary; don't let a runaway import eat the
  tier budget.

## The gate

`tests/00-static/check_cms.py` (Layer 0, offline) pins the contract above:
`cms` under the `cms` profile on `opensme-net` with the backtick-quoted
router labels, the named `cms-data` content volume (declared + backed up),
the init-before-serve boot command, the declared `CMS_URL`/`CMS_IMAGE` env
with the default-off tile wiring, the Website tile resolving `CMS_URL` via
`cms`/`cms`, the `:latest` allowlist entries, and this document indexed in
[docs/README.md](README.md). The mutation tooth `cms-host-rule-unquoted`
proves the Host-quoting assertion bites (unquoting the rule must fail
Layer 0).

```bash
python3 tests/00-static/check_cms.py
```

## Out of scope (deliberate)

* **Multi-site / multi-tenant hosting**: one `cms` service, one site. A
  second site means a second profile + volume decision, not a config flag.
* **SSO for the admin UI**: the HTMX admin UI has its own bootstrap login;
  wiring it behind Zitadel is a follow-up, not part of P4-2.
* **Headless API exposure**: the public site renderer (storefront) is the
  consumer of the gRPC API; exposing the API beyond the compose network
  is a storefront-design decision, not part of P4-2; no extra API router
  is published.
