# Quota & metering (P5-2)

Every customer instance is sized by **one quota sheet**, computed offline
from two inputs the operator already maintains:

1. the **company manifest** (`seats`, schema: `scripts/company.example.yml`)
   — the commercial fact the whole sheet hangs off,
2. the **tier profile** (`profiles/small.yml` | `profiles/medium.yml`) —
   its `deploy.resources.limits` ARE the per-service-class resource caps,
   and its `x-quota` block is the ONE source of tier sizing:

```yaml
x-quota:
  tier: small
  seat_max: 25          # seats above map to the next tier
  disk:
    postgres-data: 20G
    opencloud-data: 50G
```

`scripts/factory-quota.py` owns the tier→limits mapping;
`scripts/instance-factory.py` imports it at render time — the factory
render and the quota sheet can never disagree on a cap.

## Tier ladder

| Tier | Profile | seat_max | postgres | postgres-data | opencloud-data |
|------|---------|---------:|----------|--------------:|---------------:|
| small  | `profiles/small.yml`  | 25 | 2 CPUs / 1G | 20G | 50G |
| medium | `profiles/medium.yml` | 60 | 4 CPUs / 4G | 80G | 200G |

`tier_for_seats` walks the ladder ascending and picks the first tier whose
`seat_max` fits the manifest seats. A manifest **above every cap is
flagged** in the sheet (`seats_fit: false`) — re-tiering a 200-seat org is
a conversation, never a silent clip — and a manifest without `seats`
defaults to the small tier.

## What the render carries

Per-customer instances (see [instance-factory.md](instance-factory.md)) are
sized at render time — the tier caps are **rendered INTO the tenant
compose**, not left in a runbook nobody executes:

* every tier-capped service class gets the profile's
  `deploy.resources.limits` (cpus **and** memory) verbatim; suite defaults
  model the one big shared deployment, not a per-tenant slice — the
  rendered limit IS the quota,
* an `x-quota` provenance marker (tenant, tier, seats, seat_cap) rides in
  the compose so the artifact documents itself,
* `host_vars/<sub>.yaml` gets `opensme_seats` and the compact
  `opensme_quota` block (tier, seat_cap, disk sizes per TENANT volume
  name) for the `opensme_suite` role.

## Disk quota on the data volumes

A named docker volume has no built-in size cap. The enforcement on the
shared host CT is a **sized filesystem mounted AT the volume's `_data`
path** — either a loop image (works everywhere, even without LVM) or an
LVM logical volume in `vg-opensme`. The sheet renders BOTH variants as a
runbook per heavyweight volume (`postgres-data`, `opencloud-data`); the
loop shape:

```sh
docker volume create <sub>-postgres-data
truncate -s 20G /srv/opensme/tenants/<sub>/disks/postgres-data.img
losetup --find --show /srv/opensme/tenants/<sub>/disks/postgres-data.img
mkfs.ext4 -L <sub>-postgres-data <loopdev>
mount <loopdev> /var/lib/docker/volumes/<sub>-postgres-data/_data
```

LVM is the same target with `lvcreate -L 20G -n <sub>-postgres-data
vg-opensme`. This is render-only: the quota sheet and the factory never
touch the host — provisioning is the `opensme_suite` role's job, driven
by the `opensme_quota` block.

## The overlay fragment

`--overlay PATH` writes the tier limits as a `-f`-able compose overlay
(`docker-compose.quota.yml` shape) so an operator running the compose
chain by hand carries the same caps the factory rendered:

```sh
docker compose --project-directory <tenant dir> \
  --env-file .env.<sub> -f docker-compose.tenant.yml \
  -f docker-compose.quota.yml up -d
```

Services the tenant bundle does not run are harmless in an overlay —
compose merges by service name and never matches them.

## Render-always/publish-never

The quota path is **render-always/publish-never**: the sheet, its JSON form
and the overlay fragment are **review artifacts** — zero side effects, no
docker call, no network. They carry
sizing facts only (tenant, org name, seats, tier, limits, disk rows) —
never admin e-mails, IBAN, invoice footer or secrets. The tenant deploy
keeps its `${VAR:?}` secret guards unassigned (see the factory core doc);
the quota path never embeds a credential.

## Usage

```sh
scripts/factory-quota.py company.yml                 # human-readable sheet
scripts/factory-quota.py company.yml --json          # machine-readable
scripts/factory-quota.py company.yml --tier medium   # force a tier
scripts/factory-quota.py company.yml --overlay q.yml # compose overlay fragment
scripts/factory-quota.py --selftest                  # offline invariants
```

## Gate

`tests/00-static/check_quota.py` (Layer 0) re-proves the invariants
independently of the selftest: rendered limits + `x-quota` marker, seats
→ `opensme_quota` flow incl. the ladder, disk rows, secret-free
artifacts, and the wiring (this doc indexed in `docs/README.md`, the
`docs/VALIDATION.md` row + fence, `tests/run.py`, mutation tooth). The
tooth `quota-memory-limit-dropped` drops the memory cap from the
factory's rendered limits and proves the gate goes red — one tenant's
uncapped postgres must never be able to OOM its neighbours on a shared
host.
