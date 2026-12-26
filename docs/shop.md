# Shop / e-commerce (P4-2)

Status: adopted into the core stack (`services/store.yml`, service
`store`, enabled with the opt-in `store` profile). **Spec-level wiring**:
the compose fragment, build recipe, tile and edge contract are in the
repo and gated by Layer 0; the live deploy on the pilot is an operator
step (see *Enable it* below).

This is the **feature view**: how a customer reaches the shop — the
portal **Shop** tile and the `shop.*` vhost. The engine is RaisFast, a
Rust single binary providing a backend-as-a-service + headless CMS
(content types, admin, payments/OAuth plumbing) with **embedded SQLite**
— zero external database dependencies, the whole state lives in one
volume. **Status caveat: RaisFast ships NO public storefront** — a
brand-new instance serves only its admin/API surface, which is why the
`shop.*` vhost currently 404s at `/`. The spec-level wiring below is the
substrate; the basic customer-facing shop path (products + Stripe
payment links) is designed in
`docs/superpowers/specs/2026-12-26-basic-web-shop-design.md`. The gate
that pins the wiring offline is `tests/00-static/check_shop.py`
(Layer 0).

## What a user gets

1. **Portal tile "Shop"** — `SHOP_URL` renders the tile on the Rust
   portal (`contracts/tiles.yml`, catalog entry `shop`); the tile target
   is service `store` behind the `store` router. `SHOP_URL` is declared
   in `.env.example`; empty = tile hidden.
2. **Shop under its own vhost** — `https://shop.<OPENSME_DOMAIN>` serves
   the storefront (websecure entrypoint + TLS, backtick-quoted `Host()`
   rule on `opensme-net`).
3. **Blog/pages** — the same binary doubles as the site's blog CMS, so
   content marketing ships with the shop, not as a second stack.

## Enable it (operator)

```bash
# .env: STORE_ADMIN_PASSWORD (bootstrap admin; empty = the generated
# password is printed ONCE to the logs on first boot — change it
# immediately), STORE_ARCH (x86_64/aarch64 artifact build),
# SHOP_URL=https://shop.<OPENSME_DOMAIN>
COMPOSE_PROFILES="default,store" docker compose up -d store
```

There is **no upstream registry image**: the first `up` builds locally
from the pinned release artifact (`services/store/Dockerfile`,
`RAISFAST_VERSION=0.4.2`, sha256-verified before install — the checksum
is the only supply-chain anchor on this early-alpha upstream). Because
the image is locally built, the service opts out of watchtower
(`com.centurylinklabs.watchtower.enable=false`); a fleet-wide auto-update
must never clobber it.

## Data & upgrades

* The entire state (SQLite database + uploads) lives in the named volume
  **`store-data`**, mounted at `/data` (single-dir contract, `VOLUME`
  declared in the Dockerfile). `scripts/backup.sh` already covers it.
* RaisFast is **pre-1.0**: expect breaking changes between versions. Take
  a `store-data` volume backup before bumping `RAISFAST_VERSION`/the
  image pin, and change the bootstrap admin password right after first
  boot (it is printed once, or pinned via `STORE_ADMIN_PASSWORD`).

## Edge recap

| Concern | Contract |
|---|---|
| vhost | `shop.<OPENSME_DOMAIN>` — **backtick-quoted** `Host(\`shop.${OPENSME_DOMAIN:-…}\`)` rule (unquoted Host() = router created permanently disabled, vhost 404s) |
| entrypoint / TLS | `websecure` + `tls=true` |
| network | `opensme-net` service attach + `traefik.docker.network=opensme-net` router pin |
| backend port | `9898` (loadbalancer label = `EXPOSE` in the Dockerfile) |
| health | container healthcheck probes the app's own `/health` via `wget` |
| updates | watchtower opt-out (local build) |

## Gate

`tests/00-static/check_shop.py` (Layer 0, offline) asserts the whole
contract above: profile, image pin, labels (incl. the quoting), health,
volume, resource limits, the Dockerfile pin + sha256 verify, the
`STORE_*`/`SHOP_URL` env knobs, the tiles.yml `shop` entry, and the
docs wiring. Tooth `shop-host-rule-unquoted` in
`tests/00-static/check_mutations.py` proves the quoting assertion bites.
