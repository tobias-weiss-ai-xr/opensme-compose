# Agent onboarding runbook

The suite is the execution harness for AI-first businesses: agents get their
own **attributable, budgeted, revocable** identity instead of a shared bot
password. Everything below is the product surface (change
`agentic-founder-stack-v1`); operators only wire env.

## One-time wiring (deployment)

| Variable | Meaning |
|---|---|
| `INTERCOM_BROKER_ADMINS` | comma-separated emails allowed to mint/revoke agents — empty makes the surface inert (403) |
| `INTERCOM_BROKER_ZITADEL_API` | the IdP's **registered external origin**; Zitadel resolves instances by Host header, so a bare container URL answers 404 “Instance not found” |
| `INTERCOM_BROKER_ZITADEL_PAT` | machine PAT from `zitadel setup` (the same one the operator script uses) |
| `INTERCOM_BROKER_AGENT_PROJECT` | project all agent clients live in (created on first use) |
| `INTERCOM_BROKER_GATEWAY_URL` / `..._ADMIN_KEY` | model gateway (LiteLLM); when set, every agent also gets a virtual key with its monthly budget |

## Invite an agent (tenant admin, in-session)

```
POST /agents   {"name": "scout", "scopes": ["pipeline"], "monthly_budget": 5.0}
→ 201  {"agent": {...}, "client_secret": "…"}   # the secret appears exactly once
```

The secret is never stored by the broker and never listed again. The agent
authenticates with client_credentials against the IdP; opaque access tokens
are resolved through userinfo by the broker, so revocation takes effect on
the very next call.

## Budget semantics

`monthly_budget` is enforced by the model gateway, not by the broker: calls
beyond the cap fail with the gateway's quota error while the rest of the
tenant is unaffected. The directory shows spend lazily through
`spend_this_cycle` (gateway query at list time). Without gateway wiring the
field degrades to `null` — budgets are then an org convention until you
arm the gateway env.

## Rotation and revoke

Community Zitadel exposes **no** client-secret rotate route (`/secret`,
`/oidc/secret`, `/rotate/secret`, v2 — all 404). Rotation therefore equals
revoke + re-create; the UI story is “roll credential”, implemented as
`POST /agents/<id>/revoke` followed by a fresh create. Revoke issues a real
DELETE against the IdP — the journey proves the call lands and that the
revoked client can no longer authenticate.

## Attribution

Every broker MCP call carries the agent's own token; the broker resolves the
`client_id` claim and stamps `last_used_at` on the directory entry. Audit
trail = IdP event log (issuance) + broker directory (use) + pipeline
stage_history (what it did: transitions record actor *and kind*).
Agents can never reopen terminal stages — that asymmetry is contract, not
configuration.

## Adopting pre-existing machine clients

Operators who registered clients via `scripts/zitadel-client.sh` before this
flow existed keep working credentials; `scripts/agents-import.py` adopts
them into the directory (TSV `client_id<TAB>name<TAB>scopes`) without
touching the secret — forward-only migration.
