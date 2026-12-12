# Monitoring & Probes

Health checking on this fleet runs in **three layers**, each watched by the one
above it (adopted from the openEduSuite observability stack, 2026-12-12):

| Layer | Where | Cadence | Catches |
|:------|:------|:--------|:--------|
| Container `healthcheck:` | every compose service (gate: `check_perf.py`; documented opt-outs live in `contracts/health.yml` → exempt) | 30s | a process that is up but not serving |
| Smoke suite `suite-monitor.sh` (C1–C9) | systemd timer on the fleet VM, mail on state change | 15min | cross-service journeys: edge routes, OIDC token types, auth errors, broker login, matrix versions, Loki stream inventory, refresh chain |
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
