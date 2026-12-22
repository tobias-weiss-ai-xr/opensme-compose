# Support ticketing (P4-1)

Status: adopted into the core stack (`services/ticketing.yml`, service
`nosdesk`, enabled with the opt-in `ticketing` profile).

This is the **feature view**: how a customer actually reaches support — the
portal **Support** tile, the `help.*` vhost, and the DB/SSO wiring that
makes the helpdesk a first-class suite member. The gate that pins all of it
is `tests/00-static/check_ticketing.py` (Layer 0, offline).

## What a user gets

1. **Portal tile "Support"** — `TICKETING_URL` renders the tile on the Rust
   portal (`contracts/tiles.yml`, catalog entry `support`); the tile target
   is service `nosdesk` behind the `ticketing` router. `TICKETING_URL` is
   declared in `.env.example` and passed to `portal` and `portal-web`.
2. **Helpdesk under its own vhost** — `https://help.<OPENSME_DOMAIN>`
   serves the Nosdesk UI (tickets, kanban projects, knowledge base).
3. **Optional SSO** — Nosdesk's OIDC block wires to Zitadel; agents log in
   with their suite identity instead of a second password.

## Enable it

```bash
# .env (all guarded in .env.example):
#   NOSDESK_DB_PASSWORD, NOSDESK_JWT_SECRET, NOSDESK_MFA_KEK
#   NOSDESK_OIDC_ISSUER, NOSDESK_OIDC_CLIENT_ID, NOSDESK_OIDC_CLIENT_SECRET
#   TICKETING_URL=https://help.<OPENSME_DOMAIN>
COMPOSE_PROFILES="default,ticketing" docker compose up -d nosdesk
```

The published `ghcr.io/nosdesk/nosdesk` release is amd64-only; ARM (Pi)
hosts build from source first (`make nosdesk-image`, then set
`NOSDESK_IMAGE=nosdesk:1.0.12` — see `scripts/build-nosdesk.sh`).

## Database provisioning (the one password rule)

Nosdesk owns `nosdesk_db`, provisioned by the postgres-init pair:

* `postgres-init/00-create-databases.sql` — `CREATE DATABASE nosdesk_db;`
* `postgres-init/01-create-users.sh` — creates `nosdesk_user` with the
  password from `NOSDESK_DB_PASSWORD` (idempotent re-create + `ALTER
  USER`), grants it the database and makes it the database **owner**
  (PG15: Nosdesk runs its own migrations against the public schema), and
  pre-creates the RLS roles `nosdesk_app` (tenant-isolated DML) and
  `nosdesk_admin` (BYPASSRLS ops) with the membership grants the
  migrations `SET ROLE` into.

The service env splits the two upstream connection roles:

* `DATABASE_URL` — runtime pool, `postgres://nosdesk_user:
  ${NOSDESK_DB_PASSWORD:?…}@postgres:5432/nosdesk_db`
* `MIGRATION_DATABASE_URL` — migrations run as the instance admin
  (`opensme` + `${POSTGRES_PASSWORD:?…}`), because `CREATE ROLE` and
  extension DDL need privileges the restricted runtime user must not have.

Both sides read the **same** guarded `NOSDESK_DB_PASSWORD`: the variable is
declared fail-closed (`${NOSDESK_DB_PASSWORD:?NOSDESK_DB_PASSWORD must be
set in .env}`) on the `nosdesk` service AND on the `postgres` service, so a
missing password aborts `docker compose up` and init script and app can
never disagree. `scripts/init-env.sh` regenerates the `CHANGEME_nosdesk_*`
placeholders, so even a demo `.env` never ships a known secret.

## SSO (Zitadel OIDC)

The OIDC block in `services/ticketing.yml` is wired but dormant until the
`.env` carries the client pair:

* nosdesk receives `OIDC_ISSUER_URL` / `OIDC_CLIENT_ID` /
  `OIDC_CLIENT_SECRET` from `NOSDESK_OIDC_ISSUER` /
  `NOSDESK_OIDC_CLIENT_ID` / `NOSDESK_OIDC_CLIENT_SECRET`, with
  `OIDC_REDIRECT_URI` pinned to
  `https://help.<OPENSME_DOMAIN>/auth/oidc/callback`.
* Register the app once (idempotent; persists the minted pair into `.env`):

```bash
./scripts/zitadel-client.sh --app ticketing
```

Zitadel stays the single source of truth for the deployed secret; the
redirect allowlist is registered for the `help.*` host so the callback
cannot be redirected elsewhere.

## Edge contract (what the gate pins)

* `nosdesk` joins the existing `opensme-net` (no new docker networks) and
  carries the docker-provider labels **pinned with
  `traefik.docker.network=opensme-net`** — the edge is attached to several
  networks and would otherwise resolve the backend IP on the wrong one.
* The `Host()` rule **must stay backtick-quoted** —
  ``Host(`help.${OPENSME_DOMAIN:-…}`)``. An unquoted
  `Host(${OPENSME_DOMAIN:-…})` is parsed by traefik v2 as "not defined":
  the router is created but permanently disabled and the vhost 404s (same
  failure class as the sogo6 / vc-room / status incidents).
* TLS on `websecure`, loadbalancer port 8080, healthcheck probing
  `/health` — the image is version-pinned (`1.0.12`), never `:latest`.

## License note (BSL 1.1)

Upstream Nosdesk is **BSL 1.1** (source-available): self-hosting an
internal helpdesk is permitted use, but read the license before offering
ticketing as a paid hosted service (the grant narrows commercial
exploitation until the change date). The compose fragment carries the same
note where the image is declared.

## The gate

`tests/00-static/check_ticketing.py` (Layer 0, offline) pins the contract
above: `nosdesk` under the `ticketing` profile on `opensme-net` with the
backtick-quoted router labels, the fail-closed `DATABASE_URL` /
`NOSDESK_DB_PASSWORD` shape, the postgres-init provisioning of
`nosdesk_db`/`nosdesk_user` (+ RLS roles), the OIDC env wiring incl. the
`--app ticketing` registration, the Support tile resolving `TICKETING_URL`
via `nosdesk`/`ticketing`, and this document indexed in
[docs/README.md](README.md). The mutation tooth
`ticketing-host-rule-unquoted` proves the Host-quoting assertion bites
(unquoting the rule must fail Layer 0).

```bash
python3 tests/00-static/check_ticketing.py
```

## Out of scope (deliberate)

* **Mail-to-ticket ingestion**: the stack is a closed mail system by
  design (see [mail.md](mail.md)); an inbound ticket pipeline needs a
  deliberate MX decision first.
* **Multi-instance / SaaS resale**: BSL 1.1 narrows offering Nosdesk
  itself as a paid service — keep it internal until the license change
  date.
* **SLA automation / business-hours routing**: upstream has the hooks,
  but no openSME-specific policy layer is wired yet.
