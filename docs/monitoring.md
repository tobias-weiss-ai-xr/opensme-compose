# Monitoring & Probes

Health checking on this fleet runs in **three layers**, each watched by the one
above it (adopted from the openEduSuite observability stack, 2026-12-12):

| Layer | Where | Cadence | Catches |
|:------|:------|:--------|:--------|
| Container `healthcheck:` | every compose service (gate: `check_perf.py`; documented opt-outs live in `contracts/health.yml` → exempt) | 30s | a process that is up but not serving |
| Smoke suite `suite-monitor.sh` (C1–C9) | systemd timer on the fleet VM, mail on state change — or `DIGEST_MODE=1` spools alerts for the [daily digest](#the-daily-digest-p3-5) instead | 15min | cross-service journeys: edge routes, OIDC token types, auth errors, broker login, matrix versions, Loki stream inventory, refresh chain |
| Probe layer (blackbox + rules) | containerized exporter scraped by the host Prometheus | 15s | vhost liveness/content, **mail endpoint reachability**, TLS horizon |

## The probe layer

Config lives in ansible-private `roles/monitoring/` (git is the source of
truth — never edit `/home/weiss/monitoring/*` by hand; converge instead):

* **Modules** (`files/blackbox.yml`) — blackbox v0.30 has *no `tls` prober* and
  removed the module-level `starttls` knob: implicit TLS is `tcp: {tls: true}`,
  STARTTLS is a `query_response` step (the mail probes follow the official
  example.yml flows, tuned to Stalwart's real grammar). `http_fleet` deliberately
  does **not** follow redirects — SOGo's SPA chain lands on a cookie-dependent
  404, and the first response already proves the edge+app.
* **Targets** (`inventory/host_vars/openedusuite.org.yaml`:
  `monitoring_http_probes`, `monitoring_mail_probes`) — 7 vhosts incl. OIDC
  discovery, matrix `/versions` and the mta-sts policy, plus SMTP 25/587 and
  IMAP 143/993/465 through their real protocol handshakes. A bare TCP connect
  would pass on a port owned by the wrong process — the banner regexes don't
  lie.
* **Alerts** (`files/prometheus-rules.yml`, group `suite-probes`) —
  `SuiteProbeDown`, `SuiteProbeHTTP5xx`, `SuiteMailProbeDown` (critical),
  `SuiteSSLCertExpiringSoon`/`Critical`. These ended the two quiet failure
  classes of 2026: mail ports absent from ufw for months (nothing dialed them)
  and the LE renewal rate-limit surprise (first run already measured
  **24 days** left on the mail cert — renew the `*.home.openedusuite.org`
  zone cert, task open).
* **Heartbeat** — suite-monitor writes `suite_monitor_check_status` + last-run
  timestamp to the node_exporter textfile collector; `SuiteMonitorStale`
  (>30 min) pages when the *watcher itself* dies (openEduSuite's
  `SmokeTestNoRecentRun` pattern).
* **Dashboard** — `dashboard-suite-probes.json` file-provisions into Grafana as
  *openSME Suite Probes* (vhost grid, mail row, cert horizon, heartbeat age).

## Alert delivery

The fleet VM evaluates rules locally but does not run an Alertmanager (each
additional container costs ~55 iptables entries on a Virtuozzo box pinned at
2000). It hands alerts to the **central** Alertmanager on
contextual-intelligence over the LAN fabric (`monitoring_alertmanager_upstream`
in host_vars). Routing there follows the openEduSuite table:

| severity | goes to |
|:---------|:--------|
| critical | Matrix room **and** email (single fanout receiver, one group) |
| warning | email (12h repeat) — Matrix keeps the unlabelled chatter |
| (default) | Matrix, 4h repeat |

Synthetic probes `FleetRoutingCritical`/`FleetRoutingWarning` verified both
legs on 2026-12-12; the critical leg is visible in the incident-bridge log.

## The daily digest (P3-5)

Before P3-5 every alert source notified on its own: the suite monitor
mailed **per failing check per run** (a mail storm exactly when the fleet
is unhealthy) and fail2ban only wrote its log, so ban events surfaced
nowhere. Since P3-5 there is ONE daily ops digest, grouped by source:

```bash
scripts/notify-digest.sh             # one mail: suite-monitor + fail2ban + spool
scripts/notify-digest.sh --dry-run   # render to stdout (no mail, no state)
scripts/notify-digest.sh --force     # send even when everything is quiet
```

| Source | Read from |
|:-------|:----------|
| suite-monitor events (`ALERT`/`RECOVERED`) | the digest spool `suite-monitor.sh` appends to in `DIGEST_MODE=1` (`$STATE_DIR/digest-spool/alerts.log`, default `/var/lib/opensme-monitor/digest-spool/alerts.log`); an empty spool falls back to the `ALERT:`/`RECOVERED:` lines of the monitor log, so the digest works before the monitor is flipped to digest mode |
| fail2ban bans | `NOTICE [jail] Ban <ip>` lines of `/var/log/fail2ban.log` (+ its `.1` neighbour), grouped per jail with the banned IPs — `Unban`/`Restore Ban`/`Found` lines stay out |
| free-form stanzas | every file dropped into `/var/lib/opensme-notify/incoming/`, archived under `processed/` after the send (never re-sent) |

The body also reports the monitor's current state from the exported
gauges (`suite_monitor_*` node_exporter textfile), so a check that is
STILL failing surfaces in every digest even when its alert line is older
than the window.

**Switching the per-alert mail off** is a monitor flag, not a code change:

```bash
DIGEST_MODE=1 suite-monitor.sh      # spool alerts instead of mailing per run
```

In digest mode `maybe_alert` writes the stanza and returns BEFORE the
`mail` pipe; recovery notices are spooled the same way. The append and
the digest's consume both take a flock on `<spool>.lock`, so a stanza
written while the digest reads waits and lands in the fresh spool —
nothing lost, nothing doubled. `DIGEST_MODE=0` (the default) keeps the
legacy per-alert mail, e.g. while the timer below is not installed yet.

The digest is idempotent, so a timer that fires twice cannot double-send:

* a cursor file (`/var/lib/opensme-notify/last-digest.epoch`) records what
  was already sent — a re-run with nothing new sends NOTHING (no "all
  quiet" spam);
* a failed send exits non-zero and leaves cursor, spool and incoming dir
  untouched — the next run retries the same content instead of dropping
  the day;
* `--dry-run` renders without touching any state (repeatable).

Wire it on the fleet VM as a systemd timer (operator install — the repo
ships no units; a cron `0 18 * * *` line is equivalent):

```ini
# /etc/systemd/system/opensme-notify-digest.service
[Unit]
Description=openSME daily ops digest (suite-monitor + fail2ban, P3-5)

[Service]
Type=oneshot
ExecStart=/opt/opensme-compose/compose/scripts/notify-digest.sh

# /etc/systemd/system/opensme-notify-digest.timer
[Unit]
Description=Daily openSME ops digest

[Timer]
OnCalendar=*-*-* 18:00:00
Persistent=true

[Install]
WantedBy=timers.target
```

`systemctl enable --now opensme-notify-digest.timer`, then prove the leg
with `scripts/notify-digest.sh --dry-run`. The contract is pinned
statically by `tests/00-static/check_notify_digest.py` (wired into
`tests/run.py --layer 0`): the digest exists/executable, renders from a
fixture, sends exactly one mail and stays silent on re-runs, and
`DIGEST_MODE=1` really suppresses the individual per-alert mails (the
`notify-digest-per-alert-mail-restored` mutation proves that assertion
bites — see docs/VALIDATION.md).

## Netns groups (numiptent discipline)

Passengers (`network_mode: service:<owner>`) share the owner's namespace;
Docker gives them NO DNS names, so the OWNER endpoint must carry their
`aliases:`, and per-service `extra_hosts:` moves to the owner too (illegal on
passengers — compose schema). `ports:` likewise belong to the owner (docker
rejects publishing from container-mode services); the shared netns delivers
them to the passenger's listener unchanged. Two runtime truths here:
**static gate** — `tests/00-static/check_netns_discipline.py` (R1–R4, with
mutation teeth); **runtime proof** — compare `nsenter -t <pid> -n ip -4 addr`
for owner and passenger (identical interfaces = shared). Do NOT trust
`stat /proc/<pid>/ns/net` inode numbers: Virtuozzo virtualizes nsfs and shows
init_net for everything.

## Verifying

```bash
RUN_LIVE=1 python3 tests/run.py --live-mail   # layer 9: mail_dns + fleet_probes
```

`tests/06-live/fleet_probes.py` asserts: exporter healthy, every configured
probe green, all five alert rules loaded, heartbeat < 40 min old with its
staleness rule present, dashboard provisioned. It replaces hope with a gate.

## Gotchas learned during adoption

* blackbox does not hot-reload reliably on this kernel — after module changes
  `docker restart monitoring-blackbox_exporter-1`, don't trust the fsnotify path.
* The container's `/etc/hosts` is baked at create time; after adding a DNS
  record, `compose up -d --force-recreate` (a restart keeps the old copy).
* Newly added DNS labels answer NXDOMAIN from the upstream recursor for its
  negative-TTL (a dated bridge line in `/etc/hosts` covered the window; it was
  removed 2026-12-12 after the recursor caught up — probes stayed green).
* Prometheus scrapes blackbox at `127.0.0.1:$monitoring_blackbox_port` because
  both run host-network; do not "tidy" that into a service name.

## Status page feed (P4-4 — LIVE)

The customer-facing feed (`scripts/status_page.py` → `status.json`,
honesty rules in [status-page.md](status-page.md)) re-renders every
**5 minutes** on the fleet VM and is served at
`https://status.${OPENSME_DOMAIN}/status.json`. Both halves of the wiring
— the schedule AND the vhost that serves the rendered file — live in one
file, [`services/status-page.yml`](../services/status-page.yml):

* **Schedule (systemd, replaces status-page.md §4's "not installed"
  example).** The `x-status-page-systemd` block in that file declares the
  pair; the ansible role converges the same two units onto the VM:

  ```sh
  sudo cp opensme-status-page.service opensme-status-page.timer /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable --now opensme-status-page.timer
  ```

  `opensme-status-page.timer` runs `OnCalendar=*:0/5` (the same cadence as
  the cron monitor the feed mirrors), `Persistent=true` (catch-up after
  downtime), into `opensme-status-page.service` — a `Type=oneshot` run of
  `status_page.py` that publishes `/var/www/status/status.json`. The
  script's exit contract keeps the page honest on failure: unusable
  inputs → exit 1, nothing written, the **last good feed stays served**
  and the journal carries the reason. Equivalent cron (the suite-monitor
  shape): `*/5 * * * * /usr/bin/python3 /opt/opensme-compose/compose/scripts/status_page.py --out /var/www/status/status.json >> /var/log/opensme-status-page.log 2>&1`.

* **Serve.** The `status-page` compose service mounts the publish dir
  READ-ONLY into the nginx docroot (`STATUS_PUBLISH_DIR`, default
  `/var/www/status` — the web tier never writes the feed) and carries the
  edge router: **backtick-quoted** ``Host(`status.${OPENSME_DOMAIN:-…}`)``
  (unquoted `Host()` = permanently disabled router — the sogo6/vc-room
  incident class), `websecure` + letsencrypt, a 60 s `Cache-Control`
  (freshness is part of the payload), and
  `traefik.docker.network=opensme-net`. Its healthcheck probes
  `/status.json` itself — an up nginx serving an empty directory is still
  a broken status host. The raw Prometheus API is never proxied here
  (status-page.md honesty rule 5).

* **Gate.** `tests/00-static/check_status_page.py` (layer 0,
  `tests/run.py`) pins all of it offline: `status_page.py --selftest`
  replays an embedded sample through the real pipeline and asserts the
  feed contract (sorted components, the full
  operational/degraded/down vocabulary, worst-of-checks, UTC
  `generated`); `--fixture` renders the recorded fleet shape; the timer
  pair, the quoted vhost rule, the opensme-net pin, the docs/README.md
  Status Page tile link and the catalog exclusion are checked on the
  files. Tooth `status-vhost-host-rule-unquoted` proves the quoting
  assertion bites. The renderer contract (what the page behind
  `status.json` must obey) stays in status-page.md §5.

## Audit-log tier (P6 — 14 d hot in Loki → 6 months cold in restic)

Audit-relevant streams — identity, authorization, admin actions — are
**personal data**, not just telemetry. Two DSGVO articles shape their
retention, and this is written into the data-processing agreement (DPA)
language we operate under:

* **Art. 28(3) DSGVO** — the processor erases personal data once the
  processing purpose ends; keeping audit trails "just in case" forever is
  not covered by the processing purpose.
* **Art. 5(1)(e) DSGVO** (storage limitation) — personal data is kept in a
  form permitting identification no longer than necessary.

The agreed tier, enforced by
[`scripts/audit-archive.py`](../scripts/audit-archive.py) as ONE idempotent
command (not a runbook nobody executes):

| Tier | System | Retention | What happens |
|:-----|:-------|:----------|:-------------|
| hot | **Loki** | **14 days** | audit streams (`audit: true` selectors: zitadel, portal, traefik, opencloud, paperless) older than 14 d are exported ONCE, then the hot copy is deleted from Loki |
| cold | **restic snapshot archive** | **6 months (180 d)** | the export lands as a `tier=audit-cold` snapshot labelled `selector` + `through` (+ the policy in every label) |
| gone | — | after 180 d | the snapshot is `restic forget --prune`d — the data is gone for good |

Total exposure is therefore ≤ 14 d hot + ≤ 180 d cold, and the purge is
part of the same command — an archive without a purge is just a second
copy. The tool only ever deletes snapshots **it** labelled `tier=audit-cold`;
foreign snapshots in the repository are never purge candidates. Ordinary
(non-audit) logs follow Loki's own retention and are never moved by this
tool.

### Operating it

```sh
# plan only — lists what WOULD be archived/purged, touches nothing
scripts/audit-archive.py --state fixture.json --dry-run

# real run against the fixture (offline proof of the whole tier)
scripts/audit-archive.py --state fixture.json --yes --out-state after.json

# live: LOKI_URL + RESTIC_REPOSITORY/RESTIC_PASSWORD from the environment
scripts/audit-archive.py --yes
```

A real run **refuses to start without `--yes`** (it deletes hot copies in
Loki and prunes the cold repository). It is idempotent: a stream the
snapshot ledger already covers (same `selector`, `through` ≥ the stream's
newest entry) is reported `already_archived`, never snapshotted twice, and
its leftover hot copy is purged — so the ≤ 14 d hot window holds even after
a half-finished run. Every emitted JSON (plan and log) carries the `policy`
block it ran under, so an auditor can diff the DPA wording against what
actually happened.

The offline `--state` fixture (schema pinned by
`tests/00-static/check_audit_tier.py`) looks like:

```json
{
  "now": "2026-12-22T00:00:00Z",
  "loki": {"streams": [
    {"selector": "{service=\"zitadel\"}", "audit": true,
     "newest_entry": "2026-12-07T00:00:00Z", "entries": 120, "bytes": 45000}
  ]},
  "restic": {"snapshots": [
    {"id": "audit-00-service--zitadel-20261221T000000Z",
     "created": "2026-12-21T00:00:00Z",
     "labels": {"tier": "audit-cold", "selector": "{service=\"zitadel\"}",
                "through": "2026-12-08T00:00:00Z"}}
  ]}
}
```

* **Gate.** `tests/00-static/check_audit_tier.py` (layer 0, `tests/run.py`)
  proves the boundaries offline: a 15 d-old stream is archived, a 13 d-old
  one is not (exactly 14 d stays hot), the 7-month-old cold snapshot is
  purged while the 90 d-old one survives, `--dry-run` leaves the state
  byte-identical, and the retention is documented in DPA language in
  [backup-restore.md](backup-restore.md) too. Tooth
  `audit-cold-purge-boundary-1d` proves the purge-boundary assertion bites.

## Fleet ops (P5-5 — per-customer logs + maintenance windows)

The fleet is a growing set of per-customer compose projects (P5-1) whose
logs all land in ONE central Loki and whose alerts all converge on ONE
central Alertmanager. Two contracts keep that survivable:

### The per-customer `org=` log label

Every customer container in the central Loki carries **`org=<subdomain>`**
— the SAME `<sub>` the instance factory uses for the compose project
(`COMPOSE_PROJECT_NAME`), the `<sub>-` volume/network prefixes and the
`<sub>-` container names. Fleet-owned infra (the suite stack, host
daemons) carries NO org label — **absent means fleet**. A per-customer
query is `{service="postgres", org="anequado"}`; without the label,
triage means guessing by container name.

```sh
# render the promtail relabel rules from the instance-factory manifests
scripts/fleet-labels.py                                   # renders monitoring/promtail-config.yml
scripts/fleet-labels.py --manifest company-b.yml          # render for ONE tenant set
scripts/fleet-labels.py --check                           # drift gate (exit 1 on drift)
scripts/fleet-labels.py --selftest                        # offline proof, writes nothing
```

The rules are **generated** (BEGIN/END-marked region in
`monitoring/promtail-config.yml`) from the same manifest loader
`factory-dns.py` uses — a manifest the factory rejects can never render an
org rule. Two relabel rules per tenant, because a tenant container is
reachable by BOTH stable identities: the compose project label
(`com.docker.compose.project = <sub>`) and the container-name prefix
(`/anequado-postgres-1`). The promtail role **appends** the rules to its
docker_sd job's `relabel_configs`; the snippet is deliberately never a
second scrape job (every container would ship its logs twice).

* **Gate.** `tests/00-static/check_fleetops.py` (layer 0, `tests/run.py`)
  applies the committed rules to docker_sd fixture targets: a tenant
  container is labelled via project label AND via name prefix, fleet
  infra stays unlabelled, a second tenant renders its OWN org rules, and
  `--check` proves the committed snippet is exactly what the manifests
  render (drift gate).

### Maintenance-window inhibition + central escalation

`monitoring/alertmanager.yml` is the CENTRAL Alertmanager the fleet VMs
escalate to. It pins two rules:

* **One on-call destination.** The root route and every severity sub-route
  land on the single `fleet-oncall` receiver (severity tunes the repeat
  cadence only). A fleet with per-team fanout routes pages nobody — every
  extra route is one more integration that can silently rot.
* **Maintenance windows inhibit.** A firing window alert —
  `maintenance_window: <id>` set, scoped to the same `org: <sub>` label as
  the log pipeline — inhibits `warning`/`critical` alerts of that org
  while it fires (`equal: [org]`). A customer's planned upgrade must not
  page on-call with the tenant's own alert storm, and it must not silence
  OTHER customers: alerts without an org label are fleet-infra and only
  match other fleet alerts (missing label == empty string on both sides).

```yaml
# the window alert maintenance tooling opens (and resolves) around a plan
- alert: MaintenanceWindowOpen
  labels:
    maintenance_window: "2026-12-24-quartalspflege"   # its PRESENCE opens the window
    org: "anequado"                                   # scopes the silencing
    severity: "none"
```

* **Gate.** `check_fleetops.py` evaluates alertmanager's inhibit semantics
  over a fixture alert set — window open (inhibited), window closed
  (pages again), another org (still pages), fleet window (silences fleet
  alerts) — and the mutation tooth
  `fleet-maintenance-inhibit-rule-dropped` proves the rule assertion
  bites.
