# Sandbox seed data — coverage matrix (docs-as-contract)

Every essential live aspect of the suite must have a sandbox seed path so a
fresh `scripts/demo.sh` deployment shows meaningful content, not empty
surfaces. This file is the contract; `tests/00-static/check_bootstrap.py`
pins it.

## Seeded surfaces (automated)

| Aspect / tile | Service | Seed transport | Runner |
|---|---|---|---|
| Identity / SSO | zitadel | 13 demo users (OpenSME Muster GmbH) + `testuser` eval account | `scripts/provision-demo-users.sh` (demo.sh `--with-demo-users`) |
| Workflow | camunda/operaton | sample BPMN (invoice-approval, vacation-request) | `bootstrap/bpmn-deploy.sh` (demo.sh `--with-bpmn`) |
| Archive (paperless) | paperless-ngx | 4 seed markdown docs via the real consume pipeline | `bootstrap/seed-deploy.sh` (demo.sh `--with-seed-content` / `make seed`) |
| Surveys | limesurvey | example survey "Beispiel: Datei-Upload" (short-text + file-upload), activated | `bootstrap/survey-deploy.sh` |
| Calendar / booking | calendar + radicale | radicale htpasswd user, calrs event types + booking links, room/org calendars | `scripts/calendar-setup.sh` |
| Mail identities | sogo6 + stalwart | SOGo user rows | `mail/sogo6-users-init.sql` (provisioning) |
| Files (opencloud) | opencloud | seed docs dropped into `opensme-seed/` (marker-gated, idempotent) | `bootstrap/app-seed.sh` (demo.sh `--with-app-seeds`) |
| Invoice | invoice-ninja (invoiceninja image) | vendor `DemoSeeder` (demo customer, quote, invoice) — guarded on class existence | `bootstrap/app-seed.sh` |
| Notes | notes (impress-backend) | demo doc "Willkommen bei openSME" via ORM shell (graceful on schema drift) | `bootstrap/app-seed.sh` |

## Onboarding-created surfaces (by design, no bulk seed)

| Aspect / tile | Service | Why no bulk seed |
|---|---|---|
| Chat | tuwunel + element | rooms are user-created on first login (OIDC provisioning); no admin API token exists by design (least privilege) |
| Support / ticketing | nosdesk | ticket objects carry PII-shaped demo data; operators create the first ticket during handover walkthrough |
| Website / CMS | crap-cms | init-on-boot scaffolds content collections; editorial content is operator-owned from day one (admin UI) |
| Shop | store (raisfast) | first-boot admin via `STORE_ADMIN_PASSWORD` then products via admin UI; catalog is tenant-specific |
| VC meetings | vc-livekit + vc-room | stateless per-booking rooms created by calrs on booking |
| AI | litellm + openwebui | stateless gateway + per-user chat history |

## Rules

1. Every automated seed must be **idempotent** (safe to re-run).
2. Every seeder must **degrade gracefully** when its service is not running —
   a partial sandbox is a supported shape, not an error.
3. Seeds carry **no real credentials** and no RFC1918 literals; demo
   namespaces only (`opensme.local`, `Muster` fixtures).
4. New data-bearing surfaces must extend this table and
   `bootstrap/app-seed.sh` (or a dedicated `bootstrap/*-deploy.sh`) in the
   same change — the checker fails otherwise.
