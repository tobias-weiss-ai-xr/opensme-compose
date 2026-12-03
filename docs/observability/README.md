# Observability

## Centralized logging (loki-central-logging campaign)

An agentflow campaign (`~/git/agentflow/config/loki-central-logging`) is
closing the last logging gaps fleet-wide: source inventory (this folder's
`log-sources.tsv`, produced by T1) → shipping fixes in the promtail role →
a **C8** check in suite-monitor asserting every inventoried service has
recent streams in the central Loki → Grafana coverage panels. Until T1
lands, `log-sources.tsv` is intentionally absent.
