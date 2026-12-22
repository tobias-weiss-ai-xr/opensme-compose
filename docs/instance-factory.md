# Instance factory — one compose project per customer (P5-1)

Status: core adopted (`scripts/instance-factory.py`). The factory renders
per-customer deployment bundles offline; the routing/cert glue on the
fleet edge and the tenant deploy automation are later P5 tasks. The gate
that pins the core offline is `tests/00-static/check_factory_core.py`
(Layer 0).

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
#      docker-compose.tenant.yml   derived from the suite compose
#      .env.<sub>                  tenant env (domains, tiles)
#      host_vars/<sub>.yaml        ansible stub for the opensme_suite role
#      postgres-init/              copied so the dir boots standalone
```

The manifest schema is `scripts/company.example.yml` (the SAME manifest
drives the P1-1 company bootstrap and the P1-3 config profiles — the
factory loads it through `bootstrap-company.load()` and takes the tile
hosts from `bootstrap-company.tile_overlay()`, so there is exactly one
tile table).

- `docker-compose.tenant.yml` — the suite `docker-compose.yml` with the
  fleet edge services removed, everything prefixed `<sub>-`, static
  per-tenant IPs dropped (subnets must not overlap between tenants on
  one host), repo-relative bind mounts rewritten to
  `${OPENSME_SOURCE_DIR:-.}/…` (point it at the openSME checkout, or
  leave the default to use the copies inside the tenant dir).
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

## Gate + teeth

`check_factory_core.py` flips red if a regression drops the prefix
discipline or leaks a secret into the bundle. The mutation tooth
`factory-volume-prefix-dropped` (in
`tests/00-static/check_mutations.py`) proves the volume-prefix
assertion bites: it removes the `<sub>-` prefix from the rendered
volume names and requires the gate to fail.
