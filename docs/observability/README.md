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
log files and the CI workflows), five tab-separated columns `source`, `kind`,
`current_destination`, `in_loki`, `gap`.

`in_loki` is a **measurement**, never an intention: every row was decided
against the live Loki label index (`/loki/api/v1/labels`,
`/loki/api/v1/label/<name>/values`, `/loki/api/v1/query_range` for
`host="openedusuite.org"`, windows 30 d / 24 h / 6 h) plus promtail's own
target list. Query from the fleet host — the front door
`http://contextual-intelligence.graphwiz.ai:3101` answers from neither the
workstation nor the fleet host itself; promtail pushes to
`http://contextual-intelligence.graphwiz.ai:3101 (VPN-internal twin: 42.20)`. There is no `service` label
(`/loki/api/v1/label/service/values` is empty): query `compose_service` or
`container`. Headline gaps the inventory records: the journal job ships
nothing (`promtail_journal_target_lines_total 0`, the `unit` label has no
value for this host), the 13 containers that share another container's
network namespace (`network_mode: container:<other>`) never get a docker_sd
target, the varlogs job ships with a `filename` label only, and five host log
dirs (`unattended-upgrades`, `exim4`, `apache2`, `tinyproxy`, `openvpn`) sit
outside every promtail glob. Fixing them belongs to the follow-up tasks; this
inventory changes no shipping configuration.
