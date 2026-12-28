# Instance factory — one compose project per customer (P5-1)

Status: core adopted (`scripts/instance-factory.py`) — the factory
renders per-customer deployment bundles offline — and, as of the P5-1
cert+DNS glue, so is the edge half: `scripts/factory-dns.py` renders
(and, gated, publishes) the per-customer DNS record set, and the
rendered tenant compose pins `tls.certresolver=mytlschallenge` on the
tenant routers, so the fleet edge issues the TLS certificate
automatically. The gates pinning this offline are
`tests/00-static/check_factory_core.py`,
`tests/00-static/check_factory_isolation.py` and
`tests/00-static/check_factory_dns.py` (all Layer 0).

## The model: project-level isolation, not one CT per customer

One **docker-compose deployment per customer**, not one LXC CT per
customer. Customers may share a host CT; isolation lives at the
compose-project level:

| Isolation knob | Per-customer value |
|---|---|
| compose project | `COMPOSE_PROJECT_NAME=<sub>` (and the compose `name:`) |
| networks | tenant-owned networks named `<sub>-*` (the internal net becomes `<sub>-net`, no pinned subnet — docker allocates a free range per tenant) |
| named volumes | every named volume renamed `<sub>-<volume>` (no storage crosstalk) |
| container names | every `container_name` prefixed `<sub>-` (unique on a shared host) |

Two consequences are deliberate:

- **No unprefixed shared names.** A tenant project never references a
  bare `postgres-data`-style volume or a fleet-default network name —
  the only shared object is the fleet edge network `traefik-web`, joined
  `external: true` because it is owned by the fleet traefik.
- **No host port publishes.** The fleet edge owns ports 80/443 on the
  shared host; tenant services are reachable only through it (the
  built-in `traefik` / `traefik-docker-proxy` pair is dropped from the
  rendered project).

## What `--render` produces

```bash
scripts/instance-factory.py --render company.yml --out tenants/
# → tenants/<sub>/
#      docker-compose.tenant.yml   derived from the suite compose (PULL-ONLY:
#                                  no build:, pinned ghcr.io image refs)
#      .env.<sub>                  tenant env (domains, tiles)
#      host_vars/<sub>.yaml        ansible stub for the opensme_suite role
#      postgres-init/              copied so the dir boots standalone
#      scripts/broadcast-fanout.sh copied in (portal-web bind mount)
```

The manifest schema is `scripts/company.example.yml` (the SAME manifest
drives the P1-1 company bootstrap and the P1-3 config profiles — the
factory loads it through `bootstrap-company.load()` and takes the tile
hosts from `bootstrap-company.tile_overlay()`, so there is exactly one
tile table).

- `docker-compose.tenant.yml` — the suite `docker-compose.yml` with the
  fleet edge services removed, everything prefixed `<sub>-`, static
  per-tenant IPs dropped (subnets must not overlap between tenants on
  one host) and repo-relative bind mounts rewritten to
  `${OPENSME_SOURCE_DIR:-.}/…` (point it at the openSME checkout, or
  leave the default to use the copies inside the tenant dir).
  **Pull-only (roadmap #1):** the bundle carries NO `build:` contexts —
  a tenant host has no openSME checkout and often no builder at all.
  Every service pins a published image instead: the factory strips
  `build:` and forces the `ghcr.io/tobias-weiss-ai-xr/opensme-compose/
  {portal,portal-web,web}` refs CI builds and pushes (portal via the
  nix flake, portal-web/web from the repo Dockerfiles — versions pinned
  coherently by `check_factory_core.py`, check 4b). The optional
  `events-gateway` fleet feature is excluded entirely (it is opt-in
  fleet material, not tenant material). `events-gateway` excluded, and
  the bundle is self-contained: `postgres-init/` AND
  `scripts/broadcast-fanout.sh` are copied in, so the default
  `OPENSME_SOURCE_DIR=.` resolves inside the tenant dir.
  Note: `portal:0.1.0` is published for linux/amd64 only (the nix
  aarch64 job builds opencloud only).
- `.env.<sub>` — `COMPOSE_PROJECT_NAME`, the tenant base
  `<sub>.<tenant_parent>`, the per-service domains in the
  `.env.example` scheme (`home.`/`cloud.`/`webmail.`/… + tenant base)
  and the tile URLs. **Secrets are NEVER embedded** — every
  `${VAR:?}`-guarded secret stays unassigned and appears only as a
  `#   VAR` hint comment, so `docker compose up` fails loudly until the
  operator provides each one in the environment of that command.
- `host_vars/<sub>.yaml` — ansible stub for the opensme_suite role:
  company, tenant base, tile hosts, seats, admin e-mails, branding —
  and `opensme_secrets_required` (names only, never values).

Determinism: rendering one manifest twice yields **byte-identical**
files, so re-runs are diffable and CI can pin artifacts.

## Bring a tenant up (operator)

```bash
docker compose --project-directory tenants/<sub> \
  --env-file .env.<sub> -f docker-compose.tenant.yml up -d
# secrets come from THIS shell / the secret store, never from the bundle:
#   POSTGRES_PASSWORD=… PORTAL_OIDC_CLIENT_SECRET=… …
```

## Website tier (manifest `website: true`)

Every SME instance starts with its own website + shop. The opt-in
`website: true` manifest key (company.example.yml ships it enabled) merges
the storefront fragments (`services/cms.yml` + `services/web.yml`) into the
tenant bundle and glues the shared **www.\<sub\>.\<tenant_parent\>** vhost
onto the fleet edge:

* the CMS keeps the `/admin` + `/api` slice (router priority 100), the
  storefront is the catch-all (priority 50) — both pin
  `tls.certresolver=mytlschallenge` on the fleet edge,
* the brand (manifest `company`) rides into the tenant env as
  `WEB_COMPANY_NAME` and seeds the CMS site settings ONCE (the pack's
  `site_settings.lua` adopts it while the scaffold placeholder stands),
* the CMS logins (`CMS_ADMIN_EMAIL/PASSWORD`, `WEB_CMS_EMAIL/PASSWORD`)
  are operator secrets — the bundle only names them (`.env.<sub>` hints),
* `scripts/factory-dns.py` adds the `www.<sub>` CNAME row to the record
  set (same fleet-edge shape as the portal row).

After the stack is healthy, install the content pack + users once:

```bash
CMS_SEED_ENV_FILE=tenants/<sub>/.env.<sub> bootstrap/cms-seed.sh
```

## e2e acceptance: the second company in <1 day

The P5-1 product claim: standing up the NEXT company is a factory job, not
a project. The offline dry-run pipeline stands a demo tenant END-TO-END
from ONE manifest — no step outside the factory, no hand-edited file, no
credential:

```bash
scripts/instance-factory.py --render company-zweitfirma.yml --out tenants/
scripts/bootstrap-company.py company-zweitfirma.yml --dry-run    # NO --online
scripts/instance-factory.py --dns-dry-run company-zweitfirma.yml
```

| Step | Output (offline) |
|---|---|
| `--render` | the self-contained bundle: `docker-compose.tenant.yml`, `.env.<sub>`, `host_vars/<sub>.yaml`, `postgres-init/` — zero `@@` placeholders left to fill in, secrets names-only |
| `--dry-run` (bootstrap-company) | the review-ready plan: Zitadel org + user invite payloads, tile overlay, mail TXT record set (SPF/DMARC/DKIM) — green with an EMPTY credential environment |
| `--dns-dry-run` | the tenant DNS record set as JSON: the zone apex, every tenant vhost as an explicit A record on the shared fleet edge host, plus a `*.<base>` catch-all for overlays added later |

**Cert glue**: the tenant runs no edge of its own, so every rendered A row
terminates TLS on the FLEET edge — entrypoint `websecure`, certresolver
`mytlschallenge` (the fleet traefik's ACME HTTP-01, the same resolver
`mail/sogo6.yml` and `mail/stalwart.yml` pin). DNS points the name at the
edge host, the challenge is answered there once the record resolves, and
the edge forwards into the tenant project over the external `traefik-web`
network (`OPENSME_EDGE_NETWORK` in `.env.<sub>`). No manual certificate
step exists — a second company gets working HTTPS purely by rendering.
The mail TXT set is deliberately NOT duplicated into the factory's record
table: `bootstrap-company --dry-run` owns it (one DNS table per
discipline, the same single-seam rule as the tiles).

Publishing the record set into the live zone stays an operator action
(render-always/publish-never — the same gated discipline as the
bootstrap-company P3-1 DNS push; `--edge-ip` or `FACTORY_EDGE_IPV4`
overrides the RFC 5737 placeholder edge address, keeping the offline
render deterministic).

The Layer-0 gate `tests/00-static/check_factory_e2e.py` runs this exact
pipeline for a fixture manifest (`zweitfirma`) and asserts the acceptance:
bundle complete and placeholder-free, plan offline, every vhost recorded,
`mytlschallenge` on every row, and a second full run byte-identical
(nothing hand-edited can hide in the flow).

## Validate offline

```bash
scripts/instance-factory.py --selftest
```

`--selftest` renders the fixture manifest fully offline and checks every
isolation invariant (project identity, `<sub>-` prefixing, secretless
env, tile zone, host_vars shape, and a second tenant to prove name
disjointness). The Layer-0 gate `tests/00-static/check_factory_core.py`
runs the selftest **and** re-proves the core invariants from an
independent render.

## Isolation guard: two tenants, zero shared mutable state

`check_factory_core.py` proves one render is well-formed; the pairwise
property — two customers on one host CT sharing NOTHING mutable — is
pinned by `tests/00-static/check_factory_isolation.py` (Layer 0). It
renders TWO fixture tenants (`alpha`, `beta`) through `--render` and
asserts:

| Mutable state | Assertion (alpha vs beta) |
|---|---|
| compose project | `COMPOSE_PROJECT_NAME` and the compose `name:` are disjoint — each tenant gets exactly its own `<sub>`, never the other's project |
| networks | zero shared tenant-owned network names; a name present in BOTH projects must be declared `external: true` in both (only the fleet-owned `traefik-web` edge net may be shared) |
| named volumes | zero shared volume names (no storage crosstalk) |
| container names | zero shared `container_name` values (unique on a shared host CT) |
| host ports | zero host port bindings: no `ports:`, no long-syntax `published:`, no `network_mode: host` — the fleet host-netns SFU `vc-livekit` is fleet-owned and excluded from tenant renders |
| references | no tenant can reach the other's state: every service volume/network reference resolves inside its OWN project and no volume/network name carries the other tenant's `<sub>-` prefix |

Two of these are real product guarantees, not formatting: an unprefixed
internal network name would silently merge two tenants onto one docker
network (cross-tenant container reachability), and a host-netns service
rendered into every tenant project would make the second `up -d` on the
shared host impossible.

## Gate + teeth

`check_factory_core.py` flips red if a regression drops the prefix
discipline or leaks a secret into the bundle. The mutation tooth
`factory-volume-prefix-dropped` (in
`tests/00-static/check_mutations.py`) proves the volume-prefix
assertion bites: it removes the `<sub>-` prefix from the rendered
volume names and requires the gate to fail.

`check_factory_isolation.py` flips red when two renders stop being
pairwise disjoint. Its teeth: `factory-tenant-net-name-unprefixed`
(drops the `<sub>-` prefix from the tenant internal network name — both
tenants would own `opensme-net`, one shared L2 segment) and
`factory-host-netns-sfu-included` (re-includes the fleet host-netns SFU
in tenant renders — an implicit host port binding) each force the guard
to fail.

`check_factory_e2e.py` flips red when the pipeline stops being
hand-edit-free or the cert glue breaks. Its teeth:
`factory-env-file-dropped` (skips the `.env.<sub>` render — the operator
would have to hand-write the tenant env, i.e. a manual file the factory
was supposed to produce) and `factory-dns-cert-glue-dropped` (points the
rendered DNS rows at any resolver but `mytlschallenge` — every new vhost
would ship without a certificate) each force the e2e acceptance to fail.

Campaign P5-1 ("one small CT per customer, stand-up in < 1 working day,
no steps outside the playbooks") has exactly two glue steps that are not
already playbooked: **DNS** for the customer domain and **TLS** for the
customer vhost. Both are covered below — `scripts/factory-dns.py` is the
executable counterpart of the DNS half, the rendered
`docker-compose.tenant.yml` carries the TLS half.

The good news first: **the TLS half is already automatic.** The fleet
edge traefik runs ACME HTTP-01 via
`--certificatesresolvers.mytlschallenge` (roles/traefik template; the
in-repo counterpart is `profiles/system-traefik.yml`, which pins
`certresolver=mytlschallenge` on every host-traefik router). Once the
customer's DNS record points at the fleet edge, traefik obtains and
renews the certificate for the tenant vhost on its own — no cert CSV,
no manual `acme.sh`, no secrets in the factory. What remains is the DNS
record set below and the resolver pin on the tenant router.

> Tenant routers must **never** carry the in-repo `letsencrypt` resolver:
> that resolver exists only under the built-in traefik profile, not on
> the fleet edge. A router referencing a nonexistent resolver is created
> but never serves (permanent 404) — the failure class documented in
> `profiles/system-traefik.yml` and enforced by
> `tests/00-static/check_factory_dns.py`.
## The record set per customer

`scripts/factory-dns.py company.yml` reads the same manifest schema as
`scripts/bootstrap-company.py` (`scripts/company.example.yml`) and
renders exactly four rows for the customer:

| # | Type | Name | Value | Purpose |
|---|------|------|-------|---------|
| 1 | CNAME | `<sub>.<tenant_parent>` | fleet edge host | routing glue — the ACME HTTP-01 challenge is answered on the edge and the certificate is issued automatically |
| 2 | TXT | `<mail_domain>` | `v=spf1 ip4:<fleet-relay> ~all` | SPF — authorizes the fleet relay egress, soft-fails the rest (never `+all`) |
| 3 | TXT | `_dmarc.<mail_domain>` | `v=DMARC1; p=none; …` | DMARC — `p=none` ramp start (see [mail deliverability](mail-deliverability.md)) |
| 4 | TXT | `<selector>._domainkey.<mail_domain>` | DKIM public half | stays **pending** until `MAIL_DKIM_TXT` + `MAIL_DKIM_SELECTOR` are set — a placeholder is never rendered |

A customer **own-domain** (not under `tenant_parent` — the P5-3 shape)
gets an **A record to `FLEET_EDGE_IP`** instead of the CNAME: a CNAME
into a zone we do not control is exactly the drift the factory exists to
prevent. Without `FLEET_EDGE_IP` the script dies loudly rather than
inventing an address. The mail rows land on the own domain the same way
(`mail_domain` defaults to `company_domain`).

The SPF/DMARC/DKIM **values** are imported from the P3-1 builders in
`scripts/bootstrap-company.py` (`spf_value()` / `dmarc_value()` /
`dkim_record()`) — one source of truth, so a factory tenant can never
drift from a bootstrap tenant. The same ramp semantics apply
(`MAIL_DMARC_POLICY`, `MAIL_DMARC_RUA`, …).

## Customer own-domains (P5-3)

Some customers arrive with their own registered domain and want the
tenant served from it — `own_domain: kanzlei-beispiel.de` in the
manifest (optional key, documented in `scripts/company.example.yml`).
The default `<sub>.<tenant_parent>` shape needs nothing extra and keeps
working unchanged alongside it.

What the key flips:

| Half | own_domain set | own_domain absent (P5-1 default) |
|---|---|---|
| manifest defaults | `mail_domain`/`company_domain` default to the own domain (explicit keys still win); the per-service vhosts stay on `<role>.<sub>.<tenant_parent>` | both default to `<sub>.<tenant_parent>` |
| edge record | **A `<own-domain>` → `FLEET_EDGE_IP`** — a CNAME into a zone we do not control is exactly the drift the factory exists to prevent, and a CNAME at a foreign zone apex is not allowed; without `FLEET_EDGE_IP` the render **dies loudly** instead of inventing an address | CNAME `<sub>.<tenant_parent>` → fleet edge host |
| TXT rows | SPF + `_dmarc.` land on the own domain; the DKIM row names the **per-org selector** `<sub>._domainkey.<own-domain>` so the instruction sheet shows the concrete row the operator creates in the customer's zone (an explicit `MAIL_DKIM_SELECTOR` still wins; the row stays pending — never published as a placeholder) | DKIM row keeps the literal `<selector>._domainkey.<mail_domain>` name |
| tenant router | the portal router serves the own domain on the SAME **backtick-quoted** rule — `Host(\`portal.<sub>.<tenant_parent>\`) || Host(\`<own-domain>\`)` — with `tls.certresolver=mytlschallenge`; unquoted `Host(...)` is parsed as *not defined* → router permanently disabled → 404 | the rule serves the customer domain only |

The DNS half is `scripts/factory-dns.py` (same render-always /
publish-gated discipline as above — the dry run never touches the zone,
publishing needs `--push-dns` AND the IONOS hosting-DNS credentials),
the compose half is the rendered `docker-compose.tenant.yml`. Both are
pinned by `tests/00-static/check_owndomains.py` (Layer 0): the record
set, the backtick-quoted own-domain Host rule + certresolver glue, the
loud `FLEET_EDGE_IP` refusal, the gating journeys, and the unchanged
base shape when `own_domain` is absent. The mutation tooth
`own-domain-host-rule-unquoted` proves the Host-quoting assertion bites.

## Render-always, publish-gated

The P3-1 discipline, unchanged:

- **Default invocation is render-only.**
  `scripts/factory-dns.py company.yml` prints the review-ready record
  sheet; `--json` emits it machine-readable (plus the cert-glue labels
  below); `--dry-run` says the same thing explicitly. Zero side effects,
  no credentials read, no network touched — proven offline by
  `tests/00-static/check_factory_dns.py` against an exploding transport
  stub.
- **Publishing needs BOTH the flag and the credentials:**
  `scripts/factory-dns.py company.yml --push-dns` with
  `IONOS_DNS_API_PREFIX`/`IONOS_DNS_API_SECRET` set (IONOS hosting-DNS
  API, `X-API-Key` — see [mail deliverability](mail-deliverability.md)
  for the endpoint contract). Without the credentials it **dies loudly
  naming the variables** — a silent skip would leave the tenant
  believing it is reachable.
- **The publish is idempotent (query-then-create):** zone records are
  read first; equal records are skipped, drifted ones converged (PUT),
  missing ones created (POST). A rerun is a no-op; a DMARC ramp
  (`p=none` → `quarantine` → `reject` via `MAIL_DMARC_POLICY`) converges
  the `_dmarc` record in place. A pending DKIM row is **never**
  published.

## The cert glue: tenant-router labels

The compose labels the factory renders onto **every** tenant vhost
router (the DNS rows above are the other half of the same glue):

```yaml
labels:
  - "traefik.enable=true"
  - "traefik.http.routers.tenant-<sub>.rule=Host(`<customer-domain>`)"
  - "traefik.http.routers.tenant-<sub>.entrypoints=websecure"
  - "traefik.http.routers.tenant-<sub>.tls=true"
  - "traefik.http.routers.tenant-<sub>.tls.certresolver=mytlschallenge"
  - "traefik.docker.network=traefik-web"
```

Two details are load-bearing and asserted by the gate:

1. The `Host(...)` rule is **backtick-quoted** — an unquoted rule is
   parsed by traefik v2 as "not defined", the router is created but
   permanently disabled and the vhost 404s (the same failure class as
   sogo6/vc/surveys).
2. The resolver is `mytlschallenge` — the fleet edge's ACME HTTP-01
   resolver. With it, the certificate for `<customer-domain>` is issued
   automatically as soon as row 1 of the record set resolves.

`scripts/factory-dns.py company.yml --labels` prints the customer-domain
router block for a manifest, so the factory pipeline and an operator
always agree on the exact router shape.

The same contract is rendered by the FACTORY itself:
`scripts/instance-factory.py` attaches the fleet-edge label set to every
tenant service the edge fronts (`portal` — `EDGE_SERVICES`), with the
tenant's own router names (`<sub>-portal`, `<sub>-portal-http`), the
tenant's portal vhost `home.<sub>.<tenant_parent>` AND the customer
domain `<sub>.<tenant_parent>` (the name the CNAME row routes) as the
Host rule:

```yaml
labels:
  - "traefik.enable=true"
  - "traefik.docker.network=traefik-web"
  - "traefik.http.routers.<sub>-portal-http.rule=Host(`home.<sub>.<tenant_parent>`) || Host(`<sub>.<tenant_parent>`)"
  - "traefik.http.routers.<sub>-portal-http.entrypoints=web"
  - "traefik.http.routers.<sub>-portal-http.middlewares=https-redirect@file"
  - "traefik.http.routers.<sub>-portal-http.service=<sub>-portal"
  - "traefik.http.routers.<sub>-portal.rule=Host(`home.<sub>.<tenant_parent>`) || Host(`<sub>.<tenant_parent>`)"
  - "traefik.http.routers.<sub>-portal.entrypoints=websecure"
  - "traefik.http.routers.<sub>-portal.tls.certresolver=mytlschallenge"
  - "traefik.http.routers.<sub>-portal.service=<sub>-portal"
  - "traefik.http.services.<sub>-portal.loadbalancer.server.port=8080"
```

The `<sub>-` router prefix is load-bearing like every other factory
prefix: two tenants on one fleet edge MUST NOT define the same router
name (two containers defining router `portal` would fight over one
route). `check_factory_dns.py` asserts the rendered tenant compose
carries `tls.certresolver=mytlschallenge` on the tenant router.



## Operator one-liners

```sh
# review what WOULD be published (default; no credentials needed)
scripts/factory-dns.py company-musterfirma.yml

# machine-readable plan + cert-glue labels (factory pipeline)
scripts/factory-dns.py company-musterfirma.yml --json
scripts/factory-dns.py company-musterfirma.yml --labels

# publish into the live zone — idempotent, gated, rerun-safe
IONOS_DNS_API_PREFIX=… IONOS_DNS_API_SECRET=… \
  scripts/factory-dns.py company-musterfirma.yml --push-dns
```

## What enforces this

- `tests/00-static/check_factory_dns.py` — Layer 0 gate: the 4-row record
  set for a fixture tenant, own-domain A-record handling, the
  `certresolver=mytlschallenge` label contract (on the factory-dns
  router block AND on the RENDERED tenant compose from
  `scripts/instance-factory.py` — resolver name imported from ONE
  source, router names `<sub>-`-prefixed, no `letsencrypt`), render-only
  dry run (zero transport calls), fail-fast publish gating, and publish
  idempotence against an in-memory zone stub (create → no-op rerun →
  one-PUT drift convergence, pending DKIM never written). No stack, no
  network.
- The mutation tooth `factory-dns-dmarc-dropped`
  (`tests/00-static/check_mutations.py`) drops the DMARC row from
  `plan()` and requires the gate to go red — the record set cannot
  silently lose a deliverability row.
- `tests/00-static/check_mail_auth.py` — pins the same SPF/DKIM/DMARC
  values at the bootstrap source; the factory reuses those builders.

Scope note: `scripts/factory-dns.py` is intentionally standalone (one
manifest in, one record sheet out) so it runs before and after any
provisioner — the surrounding factory core (project isolation, env,
host_vars) is documented above.
