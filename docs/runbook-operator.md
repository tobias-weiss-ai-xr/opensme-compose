# Operator runbook — CI gates, backups, reboot, upgrade train (P6)

The operator runbook is the day-side companion to the
[admin guide](admin-guide.md): the **admin** runs the workplace *inside*
the stack (tenants, users, SSO apps, secrets), the **operator** runs the
*host* the stack lives on (gates, backups, reboots, upgrades). This file is
the operator's page-per-topic index — every procedure names the script that
executes it and the check that keeps the procedure honest.

> **Docs are not the source of truth.** If this page and a script disagree,
> the script wins — fix this page in the same change (see
> [CONTRIBUTING.md](../CONTRIBUTING.md)). What the tests prove is catalogued
> in [VALIDATION.md](VALIDATION.md).

## 1. The gate contract: green before, green after

Every operational action on a host follows one rule:

```
static suite green  →  act  →  static suite green + suite-monitor green
```

The static suite is what CI blocks on (`tests/run.py --layer 0`, or
`make test-static`): YAML lint, env completeness, secret scan, boot
contracts, spec and contract validation, docs-as-contract. If it is red
*before* you act, stop — you would be debugging two problems at once. If it
is red *after* you act, your action drifted a contract; fix or revert before
anything else moves. The full layer catalog lives in
[VALIDATION.md](VALIDATION.md); how the pyramid builds up is in
[tests/README.md](../tests/README.md).

## 2. CI gates — what must pass before a change reaches a host

CI (`.github/workflows/ci.yml`) runs, per push:

| Gate | Command | Blocks on |
|---|---|---|
| Portal code quality | `cargo fmt --check`, `cargo clippy -D warnings`, `cargo test` | Rust portal regressions |
| Go services | `gofmt`, `go vet`, `go test` | Go service regressions |
| Shell hygiene | `shellcheck` over every tracked `.sh` | Script regressions |
| Portal web | `npm run lint`, `typecheck`, `test`, `build` | Frontend regressions |
| Static validation | `make test-static` (= layer 0) | Every contract this repo encodes |
| SBOM/VEX | `scripts/generate-sbom.sh` + the VEX delta gate | New untriaged CRITICAL/HIGH |

Run the same thing locally before touching a host:

```sh
make test-static                 # the layer CI blocks on
python3 tests/run.py --layer 0   # equivalent, explicit
```

A red static gate is a *contract dispute*, not a build hiccup: the check's
failure line names the invariant and the doc that explains it. Never
`--force` or skip a layer to get a deploy through.

## 3. The monitoring loop — know before the customer calls

[`scripts/suite-monitor.sh`](../scripts/suite-monitor.sh) is the cron-driven
live monitor; it exists because the 2026-11-18 openCloud incident went
unnoticed for days (opaque-token regression, no probe was watching token
types). Its check families:

- **C1** container health — core `opensme-*` containers Up (healthy)
- **C2** edge latency — page loads / IdP discovery under budget
- **C3** OIDC token type — access tokens must stay JWT for every monitored client
- **C4** auth-error scan — opaque-token signatures in the log window
- **C5** slow-request scan — traefik edge-log durations (never the opencloud
  access-log connection-age field — see the header of the script)
- **C6–C7** broker + chat homeserver probes
- **C8** Loki coverage — every source in
  `docs/observability/log-sources.tsv` with `in_loki=1`
- **C9** mail-journey refresh chain — the rotated token is persisted

The daily ops digest (`scripts/notify-digest.sh`, P3-5) folds suite-monitor
alerts, fail2ban bans and free-form spool into ONE mail per day; customer
communication rides the status page feed (P4-4). Planned work (the upgrade
train below) opens a **maintenance window** first — the fleet Alertmanager
inhibits the tenant's own alerts for the window and pages central on-call
only for everything else (P5-5, documented in
[monitoring.md](monitoring.md)).

Weekly minimum: run `scripts/suite-monitor.sh` output review, the digest
spool check, and one restore drill (below).

## 4. Backups — encrypted sets, off-site rotation, verification

Procedure and policy: [backup-restore.md](backup-restore.md) and
[rotate-backups.md](rotate-backups.md). The operator surface:

```sh
scripts/backup.sh --dry-run                 # preview the set
scripts/backup.sh --encrypt                 # full set, AES-256-CBC (openssl, PBKDF2)
scripts/backup.sh --pg-only --encrypt       # database only
scripts/rotate-backups.sh                   # off-site retention via rclone
scripts/verify-backup.sh                    # verify a set on disk
```

- Backup sets are timestamp-prefixed
  (`postgres_<ts>.sql.gz`, `volumes_<ts>.tar.gz`, `traefik_<ts>.tar.gz`);
  encrypted variants carry `.enc` and need `--passphrase`/`BACKUP_PASSPHRASE`
  on restore.
- Every stateful volume the compose chain ships must be in
  `scripts/backup.sh` — the drift guard is
  `tests/00-static/check_backup.py`; if it goes red, a new volume appeared
  without a backup entry. Fix the script, not the check.
- The **restic cold tier** (P6): audit streams older than 14 days are
  exported ONCE into a restic snapshot archive (`tier=audit-cold`), the hot
  Loki copy deleted, snapshots older than 180 days purged — one idempotent
  command, `scripts/audit-archive.py --dry-run` first, then `--yes`
  (retention in DPA language in [monitoring.md](monitoring.md)).

## 5. Restore — and the monthly drill that proves it

```sh
scripts/restore.sh --list                       # what is available
scripts/restore.sh 20260115_030000 --dry-run    # preview
scripts/restore.sh 20260115_030000 \
    --passphrase "$BACKUP_PASSPHRASE"           # real restore (PG + volumes)
```

The monthly **restore drill** is not optional:
[`scripts/restore-drill.sh`](../scripts/restore-drill.sh) restores the
newest set into a throwaway compose project
(`RESTORE_DRILL_PROJECT=opensme-restore-drill`), mechanically refuses the
production project (`opensme-compose`), plants and verifies a marker
database byte-for-byte, and emits RTO/RPO JSON to
`backups/restore-drill.json`. Contract: `check_restore_drill.py` (P6); the
timer and the reading of the numbers are in
[backup-restore.md](backup-restore.md) §Restore drill. A drill that has not
run this month means the RTO claim on the status page is fiction.

## 6. Reboot recovery — the ordered come-up

Planned reboots (kernel, host maintenance) and unplanned ones follow the
same order. Boot ordering inside the stack is `depends_on: condition:
service_healthy` (stores first, consumers after — see
[PERFORMANCE.md](PERFORMANCE.md) §Boot ordering); across projects the order
is:

1. **Fleet infra first** — edge (traefik + docker proxy), central
   monitoring (Prometheus/Loki/Alertmanager/promtail), status-page timer.
   Nothing else can be reached or observed without the edge.
2. **Docker daemon sanity** — `docker info`, then
   `docker compose ps` per project; restart policies bring most containers
   back on their own, so *wait for health* instead of force-restarting.
3. **Tenant projects** — one `docker compose -p <sub> up -d` per customer
   project (the [instance factory](instance-factory.md) rendered them);
   stores (postgres/pgbouncer/redis/memcached) come healthy before the
   consumers they feed.
4. **Verify, don't assume** — run
   [`scripts/suite-monitor.sh`](../scripts/suite-monitor.sh) and require the
   same green you would demand of the upgrade gate: C1 health, C2 edge
   latency, C3 token types. A green C1 with a red C3 is exactly the failure
   class suite-monitor was built for.
5. **Post-reboot checklist** — ACME certificates present on the edge
   (`traefik` data volume intact; Let's Encrypt rate limits make repeated
   re-issuance painful, see [troubleshooting.md](troubleshooting.md)),
   fail2ban jails loaded, backup timer scheduled, restic archive timer
   scheduled, restore-drill timer scheduled.

Known reboot-class failures live in [troubleshooting.md](troubleshooting.md)
(ports in use, Stalwart unhealthy, Postgres startup order, Zitadel
first-start). The two "silent 404" classes — an unquoted traefik
`Host(...)` rule and a name-`User:` image on a runc host — are pinned by
`check_boot.py` so a compose regression cannot re-introduce them.

## 7. The upgrade train — proposed, reviewed, canaried, rolled

Full narrative: [upgrade.md](upgrade.md) (the train) and
[UPGRADE.md](UPGRADE.md) (the helm-free rolling upgrade it rides). The
operator sequence:

```sh
python3 scripts/bump-images.py                  # scan + report, no writes
python3 scripts/bump-images.py --manifest bump-manifest.json \
    --write-patch /tmp/bump.patch --write-pr-body /tmp/pr.md
# human review: digest-pinned proposals, never auto-merged
git apply /tmp/bump.patch && make test-static   # gates green on the new pins
# canary-first rollout — pilot host → suite-monitor green gate → fleet:
# the exact rollout line is pinned in bump-images.py and prescribed
# verbatim in every bump PR body (see [upgrade.md](upgrade.md))
scripts/upgrade.sh --all                        # pre-flight static suite, then pull + rolling up
scripts/upgrade.sh --service opencloud          # single service, same pre-flight
# rollback after a bad roll: tag/commit swap back + restic note,
# paired with the restore path in [backup-restore.md](backup-restore.md)
```

Non-negotiables (each pinned by a Layer-0 check):

- **The train proposes, a human applies** — `scripts/bump-images.py` has no
  auto-merge path (`check_update_train.py`).
- **Digest-pinned or it does not ship** — every proposal carries
  `repo:tag@sha256:…`; mutable tags (`latest`, `alpine`) are rejected.
- **Canary before fleet** — the suite-monitor green gate between pilot host
  and fleet is part of the prescribed rollout line; the mutation
  `update-train-green-gate-dropped` proves the pin bites.
- **Pre-flight before pull** — `scripts/upgrade.sh` runs the static suite
  and aborts without touching the stack when it is red.

## 8. Incident quick reference

| Symptom | First read | Then |
|---|---|---|
| A vhost 404s after a deploy | [troubleshooting.md](troubleshooting.md) | unquoted `Host()` class — `check_boot.py` |
| Logins fail with token errors | [SSO.md](SSO.md) | suite-monitor C3/C4, token-type pin |
| Mail bounces / not delivered | [mail.md](mail.md), [mail-deliverability.md](mail-deliverability.md) | closed-system note first |
| Restore needed | [backup-restore.md](backup-restore.md) | `scripts/restore.sh`, then drill |
| Disk filling up | [quota-metering.md](quota-metering.md) | disk-quota rows, log caps |
| Customer reports "slow" | [PERFORMANCE.md](PERFORMANCE.md), [monitoring.md](monitoring.md) | C2/C5 evidence, not vibes |
| Anything else | this page §1 | green gates before and after |
