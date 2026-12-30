# Roadmap

Status and direction of the openSME Compose distribution.

## Current scope (done)

- **MVP runs on Docker Compose v2** on public images (Zitadel SSO,
  OpenCloud, SOGo+Stalwart, Traefik, PostgreSQL, Redis) plus SME staples:
  Invoice Ninja, Paperless-ngx, CryptPad, Matrix chat, Notes.
- **3 vertical tiers** (soho / small / medium) + demo profiles; overlay
  system with `COMPOSE_FILE` composition.
- **Layered test pyramid** (static → e2e → security) wired into CI,
  including secret scanning, boot contracts, a compose-matrix gate and a
  **perf-efficiency gate** (`tests/00-static/check_perf.py`); the portal
  ships its own unit suite (HTTP contract tests + proptest fuzzing).
- **Performance pass**: universal log caps, hardening defaults (`init`,
  `no-new-privileges`, `cap_drop`), per-tier Postgres/Redis/PgBouncer
  tuning, boot-ordering `depends_on`, live benchmark harness.
- **Optional business services**: Nosdesk ticketing (`--profile ticketing`),
  Operaton BPMN workflow (`--profile camunda`),
  crap-cms website (`--profile cms`), RaisFast store (`--profile store`),
  LimeSurvey surveys (`--profile surveys`), local AI via llama.cpp
  (`--profile ai`) with a portal AI assistant.
- **Seed data** for fresh deployments: BPMN processes (`make bpm-deploy`),
  human-readable seed documents, an example survey (`make survey-deploy`)
  and 13 demo users (`make provision-demo-users`).
- **Browser login page at the IdP**: the Zitadel Login v2 UI
  (`zitadel-login`, `ghcr.io/zitadel/zitadel-login`) is deployed and
  path-routed at `https://auth.<domain>/ui/v2/login`, so humans can click
  through OIDC logins; `authorize` hands off to it and the smoke layer
  probes the page. Authentication to the Zitadel API rides the seeded
  `IAM_LOGIN_CLIENT` service user's PAT (shared machinekey volume) — no
  extra provisioning step.
- **Monitoring agents**: dev-agent (reactive, LLM root-cause),
  dev-maintenance-bot (consent-gated healing with embedded runbook KB),
  predictive-agent (Kalman/Markov risk scoring), taskfleet orchestration.
- **SeaweedFS** replaces the dead MinIO community edition behind the same
  S3 API (`--profile`-less production overlay).
- **Operator tooling**: digest-pinned image manifests (`scripts/pin-images.sh`),
  off-site backup rotation via rclone (`scripts/rotate-backups.sh`) and
  helm-free upgrades with pre-flight checks (`scripts/upgrade.sh`).
- **Agentic governance**: sagas, epics, specs and contracts for the agent
  components — see `docs/AGENTIC-AI.md`; `contracts/agents.yml` is enforced
  by Layer-0.

## In flight

- **DSGVO Datenportabilität / personal data export (Art. 15 / Art. 20)** —
  self-service export of a user's personal data (identity profile, SOGo6
  calendar + contacts + mail, OpenCloud files, Tuwunel/Matrix account data,
  Paperless documents), authenticated, with a documented structure, expiry +
  access control on the download, and a documented retention/deletion
  policy. **Design landed (clean-room adaptation of the openEduSuite
  reference, re-derived for this Zitadel + single-node Compose stack):
  [docs/superpowers/specs/2026-12-29-self-service-data-export-design.md](superpowers/specs/2026-12-29-self-service-data-export-design.md).**
  **The offline core and a deliberately inert HTTP shell are
  implemented, and the compose overlay `services/export-service.yml` ships
  the pinned image (internal-only, profile-gated, every API route answers
  503 not-activated until the OIDC login wiring lands):
  [docs/data-export.md](data-export.md) documents the manifest
  schemaVersion 1 contract, redaction, step-up `prompt=login`/`max_age=0`,
  the single-use one-time download token, the 72 h retention/deletion
  sweeper, the 24 h rate limit, the 10 GiB cap, the offline source registry
  and the Radicale exclusion; the code is `export-service/app.py` (pure
  stdlib, offline, no port bound) with the Layer-0 gate
  `tests/00-static/check_export_service.py` and two mutation teeth.** The
  compose/HTTP rollout (dedicated `export-service` overlay, live
  act-as-user collectors, step-up download page) stays PENDING until the
  image is built, published and scanned, so the SBOM fleet inventory is
  untouched; the operator tools `scripts/gdpr-export.py` +
  `scripts/gdpr-erase.py` stay as the manual fallback.

- **Cloud bridge tenant isolation** — the portal cloud bridge talks to
  OpenCloud with one Basic-auth service account, so the account's ACLs could
  not separate portal users. Fixed at the bridge: every request is scoped to
  `portal-users/<hash-of-session-sub>` (opaque, lazily created, shared root
  only behind the loud `CLOUD_BRIDGE_SHARED_ROOT` migration flag), which is
  pinned by `tests/00-static/check_cloud_bridge.py` plus mutation teeth.
  **Account-level follow-up, designed:** act-as-user access via Zitadel
  token exchange (the intercom-broker pattern) removes the shared service
  account from the portal cloud bridge entirely. Design:
  [docs/superpowers/specs/2026-12-30-act-as-user-cloud-access-design.md](superpowers/specs/2026-12-30-act-as-user-cloud-access-design.md):
  a server-side, sealed session store in Redis, per-request bearer tokens
  minted by RFC 8693 token exchange for the OpenCloud project audience,
  user-owned OCS shares, a documented namespace-to-drive backfill, and the
  shared account kept as a loudly-warned fallback behind
  `CLOUD_BRIDGE_AUTH_MODE` (see also `docs/opencloud.md` §2.1a).

## Backlog / ideas

- **Agentic AI integration** — remaining sagas/epics (AS1–AS6, AD–AH); the
  blueprint lives in `docs/AGENTIC-AI.md`, the opt-in self-maintenance gate is
  `make agentic-gate` (`AGENTIC_STRICT=1`).
- **Cluster mode** (out of scope by design — SME single-node focus).
- **Permanent live benchmark evidence** on a reference host per tier
  (`make bench`, recorded in `docs/perf/benchmark-run.md`).
- **Docs-as-contract** — enforced by `tests/00-static/check_docs_index.py`
  (Layer 0): every top-level doc is indexed and every index link resolves.

## Perf budgets (target, enforced in CI)

| Tier | Σ reservations | Budget |
|------|---------------|--------|
| soho  | ~0.9G | 6G  |
| small | ~3.5G | 20G |
| medium| ~8.2G | 40G |

Numbers: [perf/baselines.md](perf/baselines.md).
