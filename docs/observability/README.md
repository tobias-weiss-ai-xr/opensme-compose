# Observability

## Centralized logging (loki-central-logging campaign)

An agentflow campaign (`~/git/agentflow/config/loki-central-logging`) is
closing the last logging gaps fleet-wide: source inventory (this folder's
`log-sources.tsv`, produced by T1) → shipping fixes in the promtail role →
a **C8** check in suite-monitor asserting every inventoried service has
recent streams in the central Loki → Grafana coverage panels. T1 landed:
`log-sources.tsv` is that inventory — one row per loggable source (the 38
services of the compose chain, the containers outside it, the host-infra
images of `docs/sbom/host-images.tsv`, the systemd units, the host-written
log files and the CI workflows), seven tab-separated columns `source`, `kind`,
`current_destination`, `in_loki`, `gap`, `idle_ok`, `loki_service` (the last
two were added by T3 for the C8 check — see below).

`in_loki` is a **measurement**, never an intention: every row was decided
against the live Loki label index (`/loki/api/v1/labels`,
`/loki/api/v1/label/<name>/values`, `/loki/api/v1/query_range` for
`host="openedusuite.org"`, windows 30 d / 24 h / 6 h) plus promtail's own
target list. Query from the fleet host — the front door
`http://contextual-intelligence.graphwiz.ai:3101` answers from neither the
workstation nor the fleet host itself; promtail pushes to
`http://contextual-intelligence.graphwiz.ai:3101 (VPN-internal twin: 42.20)`. At T1's measurement
there was no `service` label (`/loki/api/v1/label/service/values` is empty):
query `compose_service` or `container` — T2's promtail role introduces the
`service` label that C8 asserts against (see below). Headline gaps the
inventory records (T1's pre-Alloy promtail reading): the journal job shipped
nothing (`promtail_journal_target_lines_total 0`, the `unit` label had no
value for this host) - a claim gone stale with the switch to Grafana Alloy,
see [Post-Alloy measurement (2026-12-29)](#post-alloy-measurement-2026-12-29);
the 13 containers that share another container's
network namespace (`network_mode: container:<other>`) never get a docker_sd
target, the varlogs job ships with a `filename` label only, and five host log
dirs (`unattended-upgrades`, `exim4`, `apache2`, `tinyproxy`, `openvpn`) sit
outside every promtail glob. Fixing them belongs to the follow-up tasks; this
inventory changes no shipping configuration.

## Post-Alloy measurement (2026-12-29)

The shipping agent on openedusuite.org changed: the host now runs Grafana
Alloy 1.22 in promtail-compat mode (no longer promtail), and the first
verified reading against the central Loki (its VPN-internal twin, the
`42.20` host on port 3101, queried from the fleet host) shows the journal
pipeline shipping for real.
`sum by(job)(count_over_time({host="openedusuite.org"}[6h]))` returned:

| job | lines / 6 h |
|---|---|
| docker | 331770 |
| systemd | 16486 |
| varlogs | 17749 |
| apt | 28 |

The job=systemd stream is live: 16,486 lines/6 h.
`sum by(unit)(count_over_time({host="openedusuite.org",job="systemd"}[6h]))`
answered with live unit streams (the 6 h counts are summed over label sets
that include priority, so they are line volumes, not a stream inventory):
init.scope=3841, cron.service=7064, containerd.service=1655, ssh.service=951,
docker.service=445, opensme-status-page.service=72,
registry-badges-sync.service=228, paperless-intake.service=332,
tinyproxy.service=79, openvpn-client@client.service=49,
docker-rootfs-overlayfs-reaper.service=18, opensme-standin-refresh.service=29.
Those streams carry `service` and `unit` labels derived from the unit names
(for example `service="docker"`); they are not labelled
`service="systemd-journald"`.

What this measurement changes in the register, and what it deliberately
does not:

- The pre-Alloy claim "the journal job ships nothing" (T1's promtail
  reading: `promtail_journal_target_lines_total 0`, no `unit` label for this
  host) was stale. The journald and systemd-unit rows in `log-sources.tsv`
  now say so and point at this measurement.
- C8 asserts one row at a time via `{service="<loki_service>"}`, and the
  job=systemd `service` labels are derived from unit names. The job-level
  totals prove the transport, not any single row's selector, so the unit
  rows stay `in_loki=no` and must be remeasured against the actual
  `service`/`unit` label contract before anything flips: no `in_loki` value
  was flipped by this measurement.
- The numbers above are the verified job totals and the observed units;
  this section invents no per-unit truth beyond them.

## C8 — every inventoried service must have a recent stream in Loki

`scripts/suite-monitor.sh` check **C8** turns the inventory into a live
assertion: for every row with `in_loki = yes` it asks the central Loki
(`GET /loki/api/v1/query_range`, window `C8_WINDOW_MIN`, default 15 minutes)
for the selector `{service="<loki_service>"}` and requires at least one
stream hit. A miss fails `C8-lokistream-<source>` (alert + cooldown like
every other check) and exports `suite_monitor_check_status{check="C8"}` next
to C1–C7. Three single-failure modes keep a broken transport from becoming a
mail storm: `C8-lokistream-inventory` (the TSV is not on the host),
`C8-loki-unreachable` (Loki does not answer — remaining rows are not probed)
and `C8-lokistream-service-label` (Loki has no `{service=...}` stream at all:
the T2 label contract is not live yet).

Column contract (`tests/00-static/check_monitoring.py` M13 pins it):

| column | meaning |
|---|---|
| `in_loki` | the **measurement** (unchanged, T1). Only `yes` rows are under C8. A row at `no` is an open shipping gap (T2); flipping it to `yes` after a re-measurement is the act that puts it under C8. |
| `idle_ok` | `yes` = zero lines in a 15-minute window is **not** evidence of a shipping failure (low-traffic source, periodic unit, retired source). C8 skips exactly these rows — the marker excludes one row, it never widens the window, softens the alert or turns the check into a warning. `no` = strictly asserted. `n/a` only on `kind=ci` rows, which never reach Loki by design. |
| `loki_service` | the exact `service` label value C8 queries (T2's label contract: compose service for compose containers, bare container name for plain `docker run`, unit name without its suffix for journald, file basename or static label for host files). `-` = identical to `source`; `a\|b` = regex alternation (`{service=~"a|b"}`) for the few rows that bundle several files; `n/a` on `kind=ci` rows. |

**Why the marker is measured, not guessed (2026-12-03).** Every
`in_loki = yes` row was probed in four 15-minute windows (03:00Z, 04:00Z,
11:00Z, 14:40Z) against the pre-T2 label equivalents
(`compose_service` / `container` / `filename`, `host="openedusuite.org"`) —
23 sources answered in every window and are strictly asserted (opencloud,
zitadel, the sogo6 frontends, notes-backend, litellm, ollama, postgres, the
edge traefik, promtail, zot, …); 28 did not (ai-bot, calendar, camunda,
collabora, portal, stalwart, the sogo6 databases, the retired vc-*/badges
containers, the host watchdog files, …) and carry `idle_ok = yes`. A strict
15-minute window over *all* rows would have been red every night for a
healthy fleet. Rows still at `in_loki = no` carry a derived marker (T1's
24 h line count below ~1000 lines, or a timer/oneshot unit) and **must be
re-measured before they flip to `yes`**: pre-Alloy, the journal and netns
rows had no stream to measure until the promtail role (T2) was deployed;
since the Alloy switch the journal rows do (see
[Post-Alloy measurement (2026-12-29)](#post-alloy-measurement-2026-12-29)),
while the netns rows are untouched by that measurement.

Re-measure one row (read-only, from the fleet host or over the VPN):

```sh
LOKI=http://contextual-intelligence.graphwiz.ai:3101   # fleet host: the VPN-internal twin (42.20)
curl -sG "$LOKI/loki/api/v1/query_range" \
  --data-urlencode 'query={service="opencloud"}' \
  --data-urlencode "start=$(( ($(date +%s) - 900) * 1000000000 ))" \
  --data-urlencode "end=$(( $(date +%s) * 1000000000 ))" \
  --data-urlencode limit=1 | jq '.data.result | length'   # 0 = no stream in 15 min
```

Knobs of the check: `LOKI_URL` (central Loki base URL; the committed default
is the front door above, the fleet host sets the VPN-internal twin in
`.env`), `C8_WINDOW_MIN` (15) and `LOG_SOURCES_TSV` (the inventory of the
checkout the cron job runs from).
