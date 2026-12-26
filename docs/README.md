<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# openSME documentation

Index of all documentation in this repository. The front page and quick
start live in the [README](../README.md); this folder holds the deep dives.

> **Docs are not the source of truth.** Where prose and executable artifacts
> disagree, the executable artifact wins: compose files + [`specs/`](../specs/)
> + [`contracts/`](../contracts/) + [`tests/`](../tests/) are normative, this
> prose is explanatory. Found a drift? That is a bug — fix it in the same PR
> (see [CONTRIBUTING.md](../CONTRIBUTING.md)).

## Start here, by task

| I want to… | Read |
|---|---|
| Install the stack on my own server | [README → Quick Start](../README.md#quick-start) |
| Try it in two minutes | [README → Evaluate in 2 minutes](../README.md#evaluate-in-2-minutes) |
| Understand how the pieces fit | [ARC42.md](ARC42.md) |
| Size a host / understand the memory budget | [PERFORMANCE.md](PERFORMANCE.md), [perf/baselines.md](perf/baselines.md) |
| Update an existing deployment | [UPGRADE.md](UPGRADE.md) |
| Ride the automated update train (bump proposals → canary → fleet) | [upgrade.md](upgrade.md) |
| Run the host day to day (gates, backups, reboots, upgrades) | [runbook-operator.md](runbook-operator.md) |
| Administer a tenant (manifest, quota, users, SSO apps, secrets) | [admin-guide.md](admin-guide.md) |
| Know what is sold (consulting only — the software is free) | [pricing.md](pricing.md) |
| Diagnose a failing service | [troubleshooting.md](troubleshooting.md) |
| Back up, restore, encrypt, ship off-site | [backup-restore.md](backup-restore.md), [rotate-backups.md](rotate-backups.md) |
| Make deploys byte-for-byte reproducible | [pin-images.md](pin-images.md) |
| Inventory images, SBOMs, and vulnerability/VEX evidence | [sbom.md](sbom.md) |
| Know what the tests actually prove | [VALIDATION.md](VALIDATION.md), [E2E-JOURNEYS.md](E2E-JOURNEYS.md) |
| Extend the agents without breaking governance | [AGENTIC-AI.md](AGENTIC-AI.md), [audits/](audits/) |
| Connect apps to AI through an API broker | [intercom-broker.md](intercom-broker.md) |
| Configure the AI chat overlay and MCP adapter | [openwebui.md](openwebui.md) |
| Contribute code, specs or docs | [CONTRIBUTING.md](../CONTRIBUTING.md), [tests/README.md](../tests/README.md) |
| See what is planned | [ROADMAP.md](ROADMAP.md) |
| Review security hardening and remaining risks | [security-hardening.md](security-hardening.md) |

## Documents

### Architecture & design

| Document | What it covers |
|---|---|
| [ARC42.md](ARC42.md) | Full arc42 architecture: goals, constraints, context, building blocks, runtime, deployment, cross-cutting concepts, decisions, quality goals, risks, glossary |
| [AGENTIC-AI.md](AGENTIC-AI.md) | How agentic capabilities are governed: saga → epic → user story → OpenSpec capability → contract → test |
| [intercom-broker.md](intercom-broker.md) | openSME-tailored OIDC API broker: Zitadel token exchange, internal app routes, OpenWebUI/MCP boundary |
| [openwebui.md](openwebui.md) | OpenWebUI overlay: pinned images, `WEBUI_SECRET_KEY`, MCP OAuth 2.1 (Static), broker adapter |
| [audits/](audits/) | Audits of the agentic components (e.g. `dev-agent-watch.md`) |
| [superpowers/](superpowers/) | Design notes produced while working with the pi workflows |
| [OPENCLOUD-CAMPAIGNS-SUMMARY.md](OPENCLOUD-CAMPAIGNS-SUMMARY.md) | OpenCloud integration campaigns: results, lessons learned and remaining future work |
| [portal-migration.md](portal-migration.md) | Portal migration notes: Next.js frontend ahead of the Rust catalog |

The normative architecture is in the compose files and the contract/spec
directories:

- [`specs/`](../specs/) — expected state per service (image, ports, healthcheck, resources)
- [`contracts/`](../contracts/) — cross-cutting rules (tiles, interop, ports, networks, security, env, agents, knowledge)
- [`openspec/`](../openspec/) — living capability specs and change proposals

### Operations

| Document | What it covers |
|---|---|
| [PERFORMANCE.md](PERFORMANCE.md) | Reservations-first sizing, per-tier parameters (PostgreSQL, PgBouncer, Redis/Memcached, Traefik), boot ordering, hardening defaults, edge-first latency measurement |
| [SSO.md](SSO.md) | SSO-Architektur & Login-Durchgänge — Zitadel/OIDC-Flow, Status-Matrix aller Dienste, Login-UI, Token-Typen, atomare oidc_config (R15), Logout/Single Sign-Out (R17), Backchannel-Pin, Ops-Runbook |
| [`LICENSING.md`](LICENSING.md) | Lizenz-Fußabdruck (CE/EE) der Plattform-Bausteine |
| [AGENT_ONBOARDING.md](AGENT_ONBOARDING.md) | Agent-Onboarding-Runbook: maschinenprincipalen über den API-Broker (scoped, budgeted, revocable), Secret-once, Rotation = delete+recreate, Budget-Semantik, Import bereits existierender Clients |
| [perf/README.md](perf/README.md) | Per-tier “what may run” matrix + benchmark protocol |
| [perf/baselines.md](perf/baselines.md) | Measured resource numbers per tier |
| [perf/benchmark-run.md](perf/benchmark-run.md) | How a benchmark run is recorded (`make bench`) |
| [UPGRADE.md](UPGRADE.md) | Helm-free upgrade: pre-flight checks, modes, rolling restart, single-service upgrades, rollback |
| [upgrade.md](upgrade.md) | The update train (P5-4): `scripts/bump-images.py` digest-pinned bump proposals (never auto-merges), review/apply recipe, canary-first rollout (pilot host → suite-monitor green gate → fleet), roll-forward rollback via `scripts/canary-deploy.sh --rollback` + restic note |
| [troubleshooting.md](troubleshooting.md) | Common failure modes and fixes: ports in use, Stalwart IPv6, Let's Encrypt limits, Zitadel/Postgres/OpenCloud startup |
| [backup-restore.md](backup-restore.md) | Encrypted (AES-256-CBC) backup sets, S3/rclone upload, restore incl. `--passphrase`; the P6 audit-log cold tier: audit streams → 6-month restic snapshot archive → purge |
| [rotate-backups.md](rotate-backups.md) | Off-site retention policy via `rclone` |
| [pin-images.md](pin-images.md) | Resolving image tags to sha256 digests → `manifests/pinned-images.env` |
| [sbom.md](sbom.md) | SBOM/VEX supply-chain gate: canonical inventory, pin allowlist, Syft/Trivy evidence, freshness, VEX delta/regression gate + history ledger, gate-trip issue reaction, and rollback |
| [security-hardening.md](security-hardening.md) | Implemented security fixes: portal RBAC, loopback monitoring, broker origin/body/session hardening, OpenWebUI bootstrap, AI bot allowlist, remaining risks |
| [mail.md](mail.md) | Mail scope: closed system by design — why no MX/SPF/DKIM/DMARC are published, what still works, and the checklist for opening it later |
| [calendar.md](calendar.md) | Public calendar (calrs + Radicale): booking pages, free/busy-only privacy contract, resource rooms + per-org group calendars via the radicale rights file (P3-3), deploy steps |
| [seed-data.md](seed-data.md) | Sandbox seed-data coverage matrix: every essential live aspect → its seed transport (identity, BPMN, paperless, survey, calendar, opencloud files, invoice demo data, notes doc) + onboarding-created surfaces |
| [COMPLIANCE.md](COMPLIANCE.md) | Compliance reporting (`make compliance`), report formats, scheduling, and the Zitadel OIDC client-secret rotation policy (90d cadence, vault-only hand-over) |
| [ROADMAP.md](ROADMAP.md) | Current scope, in-flight work, backlog, perf-budget targets |
| [opencloud.md](opencloud.md) | OpenCloud deployment: OIDC, DAV, Office integration and the production S3 overlay |
| [opencloud-integration-matrix.md](opencloud-integration-matrix.md) | OpenCloud integration campaign matrix (tasks, results, skipped items) |
| [opencloud-testing.md](opencloud-testing.md) | OpenCloud integration test protocol and observed results |
| [operaton-sso.md](operaton-sso.md) | Operaton BPMN login via Zitadel OIDC |
| [registry-mirror.md](registry-mirror.md) | Local registry mirror / pull-through cache setup |
| [nix.md](nix.md) | Nix-built replacement images, local tags and CI publication to ghcr.io |

- [Config Profiles](config-profiles.md) — generated IMAP/SMTP/CalDAV/CardDAV/EAS profiles for one-day onboarding (P1-3)
- [E-Rechnung](e-invoice.md) — ZUGFeRD/XRechnung (EN16931) via the InvoiceNinja fork (P2-1)
- [Paperless intake](paperless-intake.md) — incoming-invoice GoBD loop: mailbox → classify → consume → archive → retention label (P2-2)
- [Payments](payments.md) — Stripe credentials in the company manifest → InvoiceNinja, reused by the calrs deposit flow (P2-3)
- [Quote→invoice→booking chain](quote-invoice-chain.md) — Angebot numbering aligned with InvoiceNinja (`$year-$counter`, padding 4, yearly reset), calrs bookings reference the customer org, deposit → paid → reminder ladder via Stalwart (P2-5)
- [DATEV export](datev-export.md) — bookkeeping exit: InvoiceNinja → DATEV Buchungsstapel CSV + paperless journal stub, manual Kanzlei import (P2-4)
- [Video meetings](meetings.md) — vc profile (LiveKit SFU + vc-room): portal "Meet" tile, one room per CalRS booking via the `{uid}` template (patch 0003), backtick-quoted edge contract on opensme-net (P3-4)
- [Support ticketing](ticketing.md) — ticketing profile (nosdesk helpdesk): portal "Support" tile via TICKETING_URL, help.* vhost with the backtick-quoted edge contract, Postgres nosdesk_db/nosdesk_user provisioning and Zitadel OIDC SSO (`--app ticketing`), BSL 1.1 license note (P4-1)
- [Website storefront](web.md) — www profile (opensme-web: basic customer website + shop rendered from cms content via the internal cms-rest JSON gateway): www.* vhost priority split (cms admin 100 / storefront 50), stale-while-error, Stripe Payment Link shop rail, /kontakt inquiries; design → [design spec](superpowers/specs/2026-12-26-basic-web-shop-design.md)
- [Shop](shop.md) — store profile (RaisFast BaaS/headless toolkit, embedded SQLite, NO public storefront — see the caveat): portal "Shop" tile via SHOP_URL, shop.* vhost with the backtick-quoted edge contract, local build from the sha256-verified pinned artifact (v0.4.2, watchtower opt-out), store-data volume + upgrade note, admin bootstrap (P4-2, spec-level); basic customer-facing shop path → [design spec](superpowers/specs/2026-12-26-basic-web-shop-design.md)
- [Website CMS](cms.md) — cms profile (crap-cms single binary + embedded SQLite, HEADLESS — authoring only, no public renderer): portal "Website" tile via CMS_URL, www.* vhost with the backtick-quoted edge contract, named cms-data volume with init-on-boot scaffold, image pinned to 0.1.0-alpha.9; public-site storefront design → [design spec](superpowers/specs/2026-12-26-basic-web-shop-design.md)
- [Surveys](surveys.md) — surveys profile (LimeSurvey CE): portal "Umfragen" tile via SURVEYS_URL, surveys.* vhost with the backtick-quoted edge contract, the PUBLIC respondent link (anonymous and IP-free — no login, no SSO, no tokens, `anonymized=Y`) vs the INTERNAL admin/RemoteControl surface, and the idempotent public feedback template `scripts/surveys-template.sh` (customer-feedback-v1, offline-provable) (P4-3)
- [Instance factory](instance-factory.md) — one docker-compose project per customer (P5-1): `COMPOSE_PROJECT_NAME=<sub>` with `<sub>-` networks/volumes/container names (no unprefixed shared names), `.env.<sub>` referencing operator-only secrets, ansible `host_vars/<sub>.yaml` stub, deterministic offline render + `--selftest`; plus the per-customer cert + DNS glue: `scripts/factory-dns.py` renders the idempotent 4-row record set (CNAME to the fleet edge — customer own-domains get an A record to `FLEET_EDGE_IP` — + SPF/DKIM/DMARC reusing the P3-1 builders), publish gated behind `--push-dns` + IONOS hosting-DNS credentials, and the tenant-router label contract (`tls.certresolver=mytlschallenge` — the ACME certificate is automatic once DNS resolves)
- [Quota & metering](quota-metering.md) — one quota sheet per customer instance (P5-2): manifest `seats` → tier ladder (`profiles/small.yml`/`medium.yml` `x-quota`: `seat_max` + disk sizes), per-service-class `deploy.resources.limits` rendered INTO every tenant compose + `x-quota` provenance marker, `opensme_quota` host_vars block, disk-quota runbook rows (loop + LVM) for `postgres-data`/`opencloud-data`, and the `docker-compose.quota.yml` overlay fragment — render-always/publish-never via `scripts/factory-quota.py` (gate: `check_quota.py`, tooth `quota-memory-limit-dropped`)
- [Instance factory](instance-factory.md) — one docker-compose project per customer (P5-1): `COMPOSE_PROJECT_NAME=<sub>` with `<sub>-` networks/volumes/container names (no unprefixed shared names), `.env.<sub>` referencing operator-only secrets, ansible `host_vars/<sub>.yaml` stub, deterministic offline render + `--selftest`; plus the per-customer cert + DNS glue: `scripts/factory-dns.py` renders the idempotent 4-row record set (CNAME to the fleet edge — customer own-domains get an A record to `FLEET_EDGE_IP` — + SPF/DKIM/DMARC reusing the P3-1 builders), publish gated behind `--push-dns` + IONOS hosting-DNS credentials, and the tenant-router label contract (`tls.certresolver=mytlschallenge` — the ACME certificate is automatic once DNS resolves); P5-3 own domains: the optional `own_domain` manifest key serves the tenant from the customer's own registered domain (A record to `FLEET_EDGE_IP`, SPF/DKIM/DMARC incl. the per-org `<sub>._domainkey.<own-domain>` selector, the own domain appended to the backtick-quoted portal Host rule) — pinned by `tests/00-static/check_owndomains.py`
- [Status Page](status-page.md) — customer-facing honesty: probes → status.json (P4-4), timer + status vhost LIVE (services/status-page.yml)
- [Monitoring & Probes](monitoring.md) — three-layer health checking: container probes, smoke suite heartbeat, blackbox vhost/mail/TLS rules; the daily ops digest (P3-5) folding suite-monitor + fail2ban alerts into ONE mail; the P6 audit-log tier (14 d hot Loki → 6 months cold restic → purge, DPA retention via `scripts/audit-archive.py`); the P5-5 fleet ops (per-customer `org=` Loki label pipeline via `scripts/fleet-labels.py` + maintenance-window inhibit + central escalation)
- [Mail deliverability](mail-deliverability.md) — SPF/DKIM/DMARC/MTA-STS record sheet, Stalwart auth model, IONOS hosting-API publishing
- [Events gateway](EVENTS-GATEWAY.md) — opt-in read-only SSE gateway runbook

| [vc.md](vc.md) | LiveKit video-meeting service, room creation and edge routing |

### Handbooks (P6)

| Document | What it covers |
|---|---|
| [runbook-operator.md](runbook-operator.md) | The operator runbook: the gate contract (static suite green before and after every action), what CI blocks on, the suite-monitor probe loop (C1–C9) + daily digest + maintenance windows, encrypted backup sets + restore + the monthly restore-to-scratch drill (RTO/RPO), the restic audit-log cold tier, ordered reboot recovery, and the upgrade train (digest-pinned bump proposals → canary → suite-monitor green gate → fleet → roll-forward rollback) |
| [admin-guide.md](admin-guide.md) | The admin guide, one page per topic: the company manifest as declared tenant state, the instance-factory tenant render, DNS/TLS glue, quota & metering, users/roles/onboarding, SSO apps on Zitadel, client-secret rotation, GDPR export/erase, the new-tenant acceptance checklist, anti-patterns and the file map |
| [pricing.md](pricing.md) | The pricing & service-model note: the software is free Apache-2.0 FOSS with no paid variant, the only thing sold is consulting (guided self-deployment, workshops, reviews, documentation & handover), contact opensme@graphwiz.ai |

### Quality & verification

| Document | What it covers |
|---|---|
| [VALIDATION.md](VALIDATION.md) | Test layers, layer-0 check inventory, the static gate CI blocks on, the cron suite monitor (C1–C5), release checklist |
| [E2E-JOURNEYS.md](E2E-JOURNEYS.md) | Epics and user stories, and the exact e2e tests that prove them |
| [tests/README.md](../tests/README.md) | The pyramid layer by layer, how to run and extend it |

## Conventions for docs in this repo

1. **One job per file.** Operator procedures live in their own file, not as a
   growing section of the README. The README links; the doc explains.
2. **Relative links only.** No absolute `https://github.com/...` links to files
   in this repo — they rot on forks and branches.
3. **State the executable counterpart.** Every operational claim should name the
   script, make target, contract or test that enforces it.
4. **No environment-specific data.** No internal hostnames, private IPs or
   registry URLs — the repo is public and the static layer scans for it.
5. **Keep the index current.** Adding or renaming a doc means updating this
   file and the [README documentation section](../README.md#documentation).
6. **English**, except where a document is deliberately German (currently
   `ARC42.md`); keep new content in the language of the file it extends.
