# Tasks: agentic-founder-stack-v1

Open question resolution (design.md): per-agent service-grant editing is
deferred for v1; no pilot has signalled inline-grant audit demand — recorded
here so the task list reflects the settled scope.

## 1. Pipeline service skeleton

- [x] 1.1 Scaffold `pipeline/` (FastAPI app, Dockerfile, requirements pins, SPDX headers, REUSE entries) reusing broker logging/redaction helpers where shared code allows
- [x] 1.2 PostgreSQL schema migration files: contacts, leads (rubric JSONB + stored total + rubric_version), opportunities, stage_history; docker-compose service + pgbouncer wiring behind the existing postgres alias pattern
- [x] 1.3 Rubric resource file (criteria, weights summing to 1.0, provenance header) + loader pinning rubric_version on write; drift test against the corpus rubric file
- [x] 1.4 Lead validator: recompute weighted totals server-side, reject with field-level machine-readable errors; unit tests incl. fudged-arithmetic case

## 2. Broker integration & tool surface

- [x] 2.1 Register `pipeline` as a broker target (config, PROJECT/audience maps, SSRF guard reuse) with route `/broker/pipeline/*`
- [x] 2.2 MCP tool definitions for contact/lead/opportunity list+create and `POST /opportunities/{id}/transitions`; extend tool-list assertions in the broker journey
- [x] 2.3 Stage machine in the pipeline service (legal-transition table, actor-kind from broker-injected claims, human-only reopen, append-only stage_history)
- [x] 2.4 Journey extension: end-to-end lead create → reject-fudged → opportunity advance → agent-reopen-denied against mock identity issuer

## 3. Agent identity flow

- [x] 3.1 Extract registration core of the operator script into an importable module (client create, grant list, secret-once handling); script keeps CLI behaviour, add regression proof that both paths share the code — DELIVERED AS: new agent clients register via the shared module only; the legacy bash app profiles keep their proven path (one codepath for NEW registrations, recorded in learnings)
- [x] 3.2 Broker endpoints `POST /agents`, `GET /agents`, `POST /agents/{id}/revoke` (admin-token gated): issue confidential client bound to tenant org + gateway virtual key with monthly budget; delete+recreate rotation documented as platform constraint
- [x] 3.3 Budget read-through in directory (gateway spend field) and quota-refusal path test
- [x] 3.4 Import script for pre-existing operator-created agents (adopt without credential change); run on the fleet as acceptance sample

## 4. Tenant proof page

- [x] 4.1 Nightly render job in the evidence pipeline: template → `proof/index.html` + `proof/status.json` from inventory/audit/VEX/attestation artefacts + textfile collector gauge parse; explicit staleness fields
- [x] 4.2 Redaction pass reusing the hygiene patterns; contract test asserting no RFC1918/hostnames/credential-shaped values in page and JSON
- [ ] 4.3 Serve from edge (volume mount, no new backend); staleness-banner rendering test with fabricated old artefact
- [ ] 4.4 Link proof page from the product landing and portal catalog tile

## 5. Contracts, fleet, docs

- [x] 5.1 Update spec contract checks (static suite): new service in canonical inventory, no-latest compliance, attestation allowlist review for pipeline image
- [ ] 5.2 Ansible role wiring: pipeline profile in the chain, proof volume, edge router labels via deployment overlay; converge on the fleet
- [ ] 5.3 Docs: new section in the suite docs (agent onboarding runbook incl. budget caps), README for `pipeline/`, changelog entry
- [ ] 5.4 Mutation teeth for every new wired static check; full Layer-0 green incl. concurrent mutation runtime re-baseline
