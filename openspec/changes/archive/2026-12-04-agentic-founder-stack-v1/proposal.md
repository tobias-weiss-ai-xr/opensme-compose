# Proposal: agentic-founder-stack-v1

## Why

Innovative founders running AI-first businesses need a workplace where their
agents can act — not just chat. The suite already provides the primitives
(identity, mail, files, calendar, booking, invoicing, model gateway), and an
OIDC API broker with delegated token exchange. What it lacks is the layer
that makes an AI-first business *runnable* on top of them:

1. **No pipeline object.** A founder's revenue loop (lead → meeting → quote →
   invoice → delivery) has no persistent home for leads and opportunities;
   they live in inbox threads and spreadsheets, invisible to agents and
   dashboards alike. An externally validated, evidence-scored lead rubric
   already exists as a planning artefact in the marketing corpus and should
   become the schema: leads that must cite a resolving source URL and score
   against published weights — the opposite of vibes CRM.
2. **Agents are second-class members.** Granting an agent scoped access is an
   operator task (create client, wire secrets). It must be a self-service
   product action with attributable identity and enforced cost budgets,
   mirroring the per-tenant model gateway key practice already proven
   upstream.
3. **Sovereignty proof is invisible to the customer.** The supply-chain gates
   (SBOM twins, attested digests, VEX triage) and the fleet self-monitoring
   already run nightly; tenants and their auditors see none of it. A
   read-only proof page turns operational rigour into the differentiating
   sales asset that "self-hosted" customers actually check.

Together these three make the suite the execution environment for an
AI business model rather than a cheaper office suite with an AI sidebar.

## What Changes

- New **crm-lite** data capability: `Contact`, `Lead` (rubric-scored,
  evidence-cited, validator-enforced), `Opportunity` with stage machine
  (new → qualified → meeting → quote → won/lost), surfaced through the
  broker's MCP tool surface and a minimal panel route.
- New **agent-identity** capability: "invite an agent" flow minting a
  confidential OIDC client bound to the tenant org, scoped redirect/audience
  set, per-agent model-gateway virtual key with monthly budget cap, and an
  agent directory view showing each agent's granted scopes and spend.
- Modified `supply-chain-security` — a read-only, unauthenticated-safe (opt-in)
  status & proof page per tenant deployment: component inventory with pinned
  versions, patch/CVE posture from the VEX ledger, last attestation time,
  and self-monitor check states — rendered from data the pipeline already
  produces; no new telemetry agents.
- Out of scope (documented follow-ups): Google/Microsoft importer, mobile
  story, billing/metering beyond agent budgets.

## Capabilities

### New Capabilities
- `crm-pipeline`: evidence-scored leads, contacts, opportunities and the
  revenue-loop stage machine; MCP/panel access contract.
- `agent-identity`: self-service agent clients, org scoping, token-exchange
  audience rules, gateway budget keys, agent directory.
- `tenant-proof`: published, pipeline-sourced proof/status page contract with
  freshness and redaction rules.

### Modified Capabilities
<!-- none: existing idm/mail/ai contracts unchanged; the broker gains tools
     but its existing route contract stays intact -->

## Impact

- Affected areas: `intercom-broker/` (new MCP tools + panel routes), a small
  stateful store for pipeline records (reuse the suite's PostgreSQL via a new
  service), `scripts/zitadel-client.sh`-class registration logic moved behind
  an API, `docs/sbom` consumers for the proof page data contract,
  `.github/workflows/sbom.yml` (export a machine-readable proof fragment the
  page can render), Ansible role for serving/deploying the page.
- No breaking changes to existing mail/ID/office contracts; all new surface
  is additive behind the broker's existing auth and CSRF guards.
