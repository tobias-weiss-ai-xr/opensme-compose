# Design: agentic-founder-stack-v1

## Context

See proposal.md — Why. Current-state constraints that shape the approach:

- The API broker (Flask, single container, optional compose profile) already
  owns browser session handling, per-service token exchange against the
  identity provider, the MCP tool endpoint, CSRF/origin guards and a redis
  dependency with an in-memory fallback. It deliberately declares no host
  ports; edge exposure is a deployment concern (contract-pinned).
- Pipeline state needs persistence that survives broker restarts; the fleet
  standard is the suite's shared PostgreSQL behind pgbouncer, and the broker
  already tolerates redis absence — the same graceful-degradation discipline
  must not regress into data loss.
- The supply-chain pipeline commits machine-readable evidence
  (inventory TSVs, audit JSON, VEX report, attestation ledger) into the
  artefact store on every scheduled run; the self-monitor exports Prometheus
  gauges. Nothing new needs to be instrumented for the proof page — only
  projected, aggregated and redacted.
- Identity issuance today happens via an idempotent registration script run
  by operators; promoting it to a panel flow means calling the same
  management APIs with a tightly scoped admin credential, not new server
  functionality.

## Decisions

**D1 — Pipeline store: new minimal service (`pipeline/`), not broker tables.**
A small FastAPI + PostgreSQL service alongside the broker, schema: contacts,
leads (rubric JSONB + recomputed total column), opportunities, stage_history.
Chosen over (a) storing in the broker's redis (wrong durability class),
(b) bolt-on tables in InvoiceNinja (foreign domain, migration coupling),
(c) SQLite in the broker (breaks with multiple workers). The broker proxies
`/broker/pipeline/*` like any other target, so auth/CSRF/audit come free and
the store stays swappable.

**D2 — Rubric as data, not code.** Criteria/weights live in a versioned YAML
shipped with the service (derived from the marketing corpus rubric file);
validator recomputes totals server-side and pins the rubric version on each
lead so historical records keep their semantics across rubric revisions.

**D3 — Agent issuance: extend the broker, reuse registration semantics.**
New `POST /agents` (admin-scoped access token required) performs the same
create-client sequence the operator script uses (project binding, confidential
client, grant list from declared scopes, gateway virtual-key issuance via the
model gateway's admin API) and returns the secret once. Rationale: one
codepath for registration keeps script and product honest; both call the
identity provider's documented v1 API. Fallback decision retained: rotation
stays delete+recreate because the platform's community build exposes no
rotate route (documented trap).

**D4 — Proof page: static generator, no runtime backend.** A job in the
existing nightly pipeline renders `proof/index.html` + `proof/status.json`
from committed artefacts through a template with the redaction patterns the
hygiene gate already implements; served by the web edge from a volume mount.
Rationale: zero new attack surface (static files), the page can never lie
beyond its own staleness metadata, and the JSON twin is the same render pass.
The self-monitor check states enter via the Prometheus textfile (parsed at
render time), avoiding any live dependency.

**D5 — Stage machine enforced in the pipeline service**, transitions are an
explicit endpoint (PATCH semantics avoided: POST `/opportunities/{id}/transitions`),
actor kind (human|agent) taken from the broker-injected token claims; reopen
restricted to human.

## Risks / Trade-offs

- Broker grows admin-facing writes (D3): mitigated by keeping the surface at
  three routes and reusing its CSRF/origin guards; the alternative (portal
  writes directly to identity) duplicates auth logic.
- New service = new SBOM/attestation surface: accepted — it inherits the
  whole gate chain by design and the proof page will show it first-hand.
- Rubric fork vs marketing corpus: single-owner file with provenance header;
  corpus remains upstream of record, drift check is a test.
- Static proof page staleness window equals the nightly cadence (≤24h):
  acceptable; explicit staleness banner satisfies the contract test either
  way.

## Migration Plan

Forward-only: empty pipeline schema; agents created by operators before the
change are adopted by an import script that registers them into the directory
without altering their credentials. Rollback = drop the profile; nothing else
consumes the new tables.

## Open Questions

- Panel surfacing depth: v1 ships directory + create/revoke + spend table;
  per-agent service-grant editing deferred — confirm no compliance demand for
  inline grant audit in v1 pilots.
