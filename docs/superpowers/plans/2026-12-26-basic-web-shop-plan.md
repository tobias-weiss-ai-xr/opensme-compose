# Implementation plan — basic customer website + shop

Spec: `docs/superpowers/specs/2026-12-26-basic-web-shop-design.md`
Status: draft (starts after spec approval)
Execution: hand-built quality-critical parts; mechanical parts via an af
campaign (`sme-web-shop-1`) if desired.

## Phase 0 — decisions (blocking)

- [ ] User approves the spec (approach A, storefront service).
- [ ] Shop tile target (`www.*/produkte` vs `shop.*`) — recommendation:
      `www.*/produkte`.
- [ ] raisfast disposition — recommendation: experimental opt-in, out of
      basic bundles.

## Phase 1 — content pack (hand, offline-verifiable)

- [ ] `bootstrap/cms-basic-pack/`: collections `pages`, `services`,
      `products`, `testimonials`, `inquiries`; globals `site_settings`,
      `navigation`, `footer`; inquiry email job. Shapes follow the
      upstream example (`/tmp/crap-example/example`).
- [ ] `bootstrap/cms-seed.sh`: idempotent pack install (graceful when
      cms profile off; demo content only in demo profiles).
- [ ] `check_cms.py` extension: pack presence + seed dry-run idempotence.
- Gate: `python3 tests/00-static/check_cms.py` green.

## Phase 2 — storefront binary (hand, build host)

- [ ] `images/web/`: axum+askama binary — gRPC fetch (tonic, reflection)
      + 60s cache + stale-while-error; routes: `/`, `/produkte`,
      `/produkte/<slug>`, `/leistungen`, `/kontakt` (+POST inquiry),
      legal pages from `site_settings`, `/healthz`, `/assets/basic.css`.
- [ ] Dockerfile: build on the remote build host (never locally, per
      AGENTS.md), pinned, watchtower opt-out, wget healthcheck.
- [ ] Unit tests for fetch/cache/fallback; template render snapshot test.
- Gate: `cargo test` on build host; image builds; container serves
  scaffold page against a fresh cms.

## Phase 3 — wiring (mechanical, af-able)

- [ ] `services/web.yml`: traefik priority split on `www.*` (`/admin`
      → cms at priority 100, rest → web at 50), `security-headers@docker`,
      resource limits, opensme-net, profiles: ["web"].
- [ ] `.env.example`: `WEB_*` vars; `specs/services.yml` entry;
      `contracts/tiles.yml` Shop tile decision from Phase 0;
      `contracts/security.yml` no new mutable images.
- [ ] `instance-factory.py`: include pack + web service in tenant
      bundles; render initial cms admin password (no `admin123`).
- Gate: full static suite green (`python3 tests/run.py --static`).

## Phase 4 — docs + live

- [ ] `docs/web.md` + docs/README.md index; fix cms.md/shop.md pointers
      (mostly done in the groundwork commit).
- [ ] Pilot deploy: seed pack, deploy web, verify e2e (Home with company
      name, `/produkte` with a seeded product, `/admin` login intact),
      shop tile decision visible in the portal.

## Gotchas

- crap-cms gRPC reflection is on; codegen from the live proto via
  `crap-cms proto` (export the embedded content.proto) — do not hand-roll.
- Traefik router priority: cms router exists today without explicit
  priority; adding the web router REQUIRES setting explicit priorities on
  BOTH (defaults are rule-length based and would misroute).
- The pack must be additive-only on existing volumes (fresh installs
  scaffold via `crap-cms init`; packs must not clobber user content).
- Admin default credentials: instance-factory MUST render a real initial
  password; docs keep the `admin123` warning for manual installs only.
