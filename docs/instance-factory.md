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
