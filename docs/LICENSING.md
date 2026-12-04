# Licensing footprint of the building blocks

Status: verified 2026-12-04 against vendor comparison pages and live behaviour
(see the Zitadel grant-type and Stalwart app-password investigations below).
This document is the answer to the question every procurement conversation
asks: *what would openSME have to pay platform vendors for, at which customer
size?*

## Headline

**openSME runs entirely on community editions.** The per-customer appliance
model replaces the vendors' multi-tenant enterprise tiers with our own
orchestration layer (Ansible roles, SBOM/VEX gates, suite-monitor, journalled
live journeys). Marginal customer = marginal machine, marginal platform
license = **zero**.

## Zitadel (Identity) — Community

| Aspect | Verdict for us |
|---|---|
| OIDC code + PKCE, device, **refresh token**, token exchange, client credentials | Community, unlimited for our flows |
| Password (ROPC) grant | **Unsupported in every edition, by design** (OAuth 2.1 direction; official docs + staff statement). Not an EE upsell. Scripted user-auth uses the refresh chain instead (see below). |
| Machine users / PATs | Community |
| External IdP federation (OIDC & SAML connections) | Community self-hosted; commercial tiers matter only at extreme connection counts (vendor pricing signal: >~150 IdP connections) or when SLAs/compliance addenda (HIPAA/DORA) are contractually demanded |
| AGPL | Enterprise self-hosted mainly buys a **commercial license replacing AGPL** + support. Relevant the day a customer's legal team refuses AGPL for a *modified* component — plain unmodified runtime use is fine |

**Agent identity pattern (product-relevant):** AI agents act *as a user*
without ever touching passwords: one consented authorize →
single-use rotating `refresh_token` → fresh access tokens → XOAUTH2 against
mail, JMAP, etc. Fully community. The rotation rule (every consumer MUST
persist the refresh_token from its response) is enforced by check **C9** in
`suite-monitor`.

## Stalwart (Mail/Files/Calendar) — Community

Community includes, notably: JMAP/IMAP/SMTP full stack, third-party OIDC
providers, **app passwords & API keys (labels, IP restrictions, expiry)** —
which work even for externally-directed accounts, passkeys, self-service
portal, quotas, aliases, auto-ban.

Enterprise-only lines that could ever appear on the bill of materials:

| Feature | When a customer would hit it | Our community workaround |
|---|---|---|
| Multi-tenancy (per-tenant admins/quotas) | Shared hosting for many legal entities | one appliance per customer (our model) |
| Per-domain directory backends | One install, many domains, different user sources per domain | one instance per domain/tenant |
| SCIM 2.0 provisioning | Entra/Okta pushing accounts into the mail server | Zitadel SCIM→ or a small sync job (ai-room-bot pattern) |
| Restore of deleted items/accounts | DPA-grade "bring back last month" guarantees | restic snapshots of the data volume (already deployed) |
| Stored metrics/traces + dashboard, sharding/read replicas | Very large single tenants | Prometheus/Loki stack ships in-repo (`monitoring/`) |

## Positioning sentence (offer docs)

> „openSME betreibt die Community-Editionen seiner Bausteine; der Mandanten-
> betrieb wird über unsere Appliance-Orchestrierung abgebildet statt über
> Multi-Tenancing-Lizenzen der Plattformhersteller — Kalkulation bleibt pro
> Kunde linear und lizenzfrei."

## Related

* `docs/AGENTIC-AI.md` — autonomous log investigation (triage → Matrix)
* `docs/E2E-JOURNEYS.md` — the journey layers; the live suite lives in
  `tests/06-live/`
* `docs/security-hardening.md` — supply-chain gates
