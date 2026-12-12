# Status page feed (P4-4)

One JSON file, generated from measurements: the status page tells a customer
what the fleet can **prove**, not what the marketing page hopes. This document
describes the feed — `scripts/status_page.py` → `status.json` — and the rules
that keep it honest. The page that renders it is later work (§5); the feed and
its contract exist first so the renderer has something true to draw from.

No new exporter, no new container, no manual overrides: every number in the
feed is something Prometheus already holds.

## 1. Where the data comes from

| Query (PromQL) | Proves | Source |
|---|---|---|
| `probe_success` | the public vhost answers with 2xx/3xx/401 through the edge | blackbox exporter, one series per probed URL (`monitoring/blackbox/blueprint.yml` → `generate-scrape.py`) |
| `suite_monitor_check_status{check="C1"…"C9"}` | the cron monitor's own verdicts: containers, edge latency, OIDC token types, auth-error scans, Loki coverage … | `scripts/suite-monitor.sh` textfile export, scraped by `job="node"` |
| `max by (instance) (iptables_numiptent_held)` / `…_limit` | OpenVZ iptables-entry headroom — the `OpenVzIptablesEntriesHigh` class (CT pinned at 2000, alert line 85% = 1700; see `docs/superpowers/plans/2026-12-09-netns-reduction.md`) | host collector |
| `up{job="node"}` | the host answers its metrics scrape | node_exporter |

## 2. How the feed is generated

```bash
python3 scripts/status_page.py --out /var/www/status/status.json          # live
python3 scripts/status_page.py --fixture tests/fixtures/status-sample.json \
    --out /tmp/sme-status.json                                            # offline
```

CLI contract: `--prom URL` (default `http://contextual-intelligence.graphwiz.ai:9090`,
the fleet's central Prometheus), `--fixture FILE` (replay a recorded answer
instead of querying — see §6), `--out FILE` (default stdout), plus `--timeout`
and `--now` (ISO-8601 override, for deterministic tests). Exit 0 means the feed
was rendered; **a red component is content, not an error** — exit 1 happens only
when the inputs are unusable, and then nothing is written, so a scheduled run
leaves the last good `status.json` in place.

**Grouping.** Each `probe_success` series carries the probed URL in its
`instance` label. The component is the service sub-domain of that vhost —
`notes` in `https://notes.opensme.graphwiz.ai/`, `mail` for the bare
`mail.opensme.graphwiz.ai:993` TCP probes — so the two webmail probes
(`/en` and the deep `/api/user/v1/health`) land in one *webmail* component
with two checks. Host telemetry groups per `instance` target (`opensme-vm`),
the monitor's C1–C9 form one *suite-monitor* component.

**Status.** A component is the worst of its checks:

| status | meaning |
|---|---|
| `operational` | every check green |
| `degraded` | reachable but not healthy: a monitor check red, the iptables budget at the alert line, or telemetry missing |
| `down` | a public probe returned `probe_success=0`, the host is unreachable (`up=0`), or the iptables budget is exhausted |

Trimmed example of the output (pretty-printed, keys and components sorted, UTC
`generated` — byte-identical for identical inputs):

```json
{
  "components": [
    {
      "checks": [
        {"name": "http_avail /", "status": "down", "target": "https://notes.opensme.graphwiz.ai/", "value": 0.0,
         "detail": "probe_success=0 — the vhost did not answer with a valid status (2xx/3xx/401); router, edge or backend failure (docs/monitoring.md)"}
      ],
      "name": "notes",
      "status": "down"
    },
    {
      "checks": [
        {"detail": "1747/2000 entries — at the OpenVzIptablesEntriesHigh line (85% of the CT budget)",
         "limit": 2000.0, "name": "iptables budget (numiptent)", "status": "degraded", "target": "opensme-vm:9100", "value": 1747.0},
        {"name": "node_exporter up", "status": "operational", "target": "opensme-vm:9100", "value": 1.0}
      ],
      "name": "opensme-vm",
      "status": "degraded"
    }
  ],
  "generated": "2026-12-12T06:00:00Z"
}
```

## 3. Honesty rules

1. **Measured state only.** The feed has no override, no admin flag, no hand-edited
   component. If a customer reads `down`, a check behind it failed — always.
2. **Maintenance ≠ down.** A planned maintenance window must never be expressed
   by flipping components to `down` (or by pausing the feed). Maintenance is
   announced *next to* the feed — a banner on the page that renders it, with a
   window and a reason — while the feed keeps reporting what is measured. A
   silently missing section is not "maintenance", it is a gap and is reported
   as `degraded` (rule 3).
3. **No data is never green.** A silent suite-monitor renders as a `degraded`
   heartbeat ("the cron monitor has not reported"), a missing host scrape as a
   `degraded` sentinel, a probe without a sample as `degraded` — and an *empty*
   probe result aborts the run with exit 1 rather than rendering an empty page
   that reads as "everything fine".
4. **Freshness is part of the payload.** `generated` is UTC and must be
   displayed; a renderer must mark the page stale when the feed is older than
   ~15 min (3 × the render interval) instead of showing old data as current.
5. **The raw Prometheus API is never customer-facing.** Its responses leak
   infrastructure labels (instances, jobs, hosts). `status.json` is the curated
   surface; only it gets published.

## 4. Scheduling (example — **not installed by this task**)

The feed belongs on the same cadence as the monitor it mirrors: every 5
minutes, on the fleet VM, writing into the web root the site serves. Today the
suite-monitor runs from cron; the intended shape for the feed is a systemd
timer, and it is recorded here as the example to converge on — **nothing is
installed by this task** (the host is ansible-managed; wiring is a follow-up,
and until it lands the cron line below is the equivalent):

```ini
# EXAMPLE — not installed by this task.
# /etc/systemd/system/opensme-status-page.service + .timer
[Unit]
Description=openSME status page feed (status.json from Prometheus)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/opensme-compose/compose/scripts/status_page.py --prom http://contextual-intelligence.graphwiz.ai:9090 --out /var/www/status/status.json

[Timer]
OnCalendar=*:0/5
RandomizedDelaySec=30
Persistent=true

[Install]
WantedBy=timers.target
```

(Equivalent cron, as used by `scripts/suite-monitor.sh` today:
`*/5 * * * * /usr/bin/python3 /opt/opensme-compose/compose/scripts/status_page.py --out /var/www/status/status.json >> /var/log/opensme-status-page.log 2>&1`.)

On failure the script exits 1 and writes nothing — the previous `status.json`
stays in place and the journal (or cron log) carries the reason.

## 5. How the portal / website will embed it (later work)

The feed is a static artefact, so the renderer stays dumb:

* **Publishing.** Put `status.json` at one stable, same-origin path (web root of
  the marketing site, e.g. `https://<OPENSME_DOMAIN>/status.json`, or copied
  into the portal's static assets at build/deploy time). Never proxy the
  Prometheus API itself (rule 5).
* **Rendering.** A `fetch()` of the JSON and a flat render of
  `components[]` — status pill, check list on demand. No framework needed; the
  schema (`name` / `status` / `checks`) is the contract, and the component
  names are customer-facing, so they change only deliberately.
* **Staleness.** The renderer shows `generated` and switches to a stale banner
  when the file is older than ~15 min (rule 4); a `<noscript>` summary and the
  last-known `generated` keep the page readable without JS.
* **Caching.** The file changes every render interval: short `Cache-Control`
  (≤ 60 s at any CDN) so a customer never sees a fresher cache than the truth.

## 6. Testing offline

`tests/fixtures/status-sample.json` holds recorded-shape
`/api/v1/query` responses (one per feed query) with deliberately mixed health:
one failing public probe (`notes`, `probe_success=0`), one red monitor check
(C8), the iptables budget at 87.4% of the CT limit, everything else green — so
all three statuses and the grouping are exercised in one replay:

```bash
python3 scripts/status_page.py --fixture tests/fixtures/status-sample.json --out /tmp/sme-status.json
```

The fixture keys are the `QUERIES` map of the script; the bodies are verbatim
Prometheus response payloads, so a fixture recorded from the live fleet (or a
new query added there) needs no code change to replay.
