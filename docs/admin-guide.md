# Admin guide — running a tenant (P6)

The admin guide is the in-stack half of the P6 handbooks: it is written for
the person who administers an openSME **tenant** — its manifest, its quota,
its users, its SSO apps and its secrets. The host-side half (gates, backups,
reboots, the upgrade train) is the [operator runbook](runbook-operator.md).
One page per topic, ten pages plus the file map; every procedure names the
script that performs it and the check that keeps it honest.

> **Docs are not the source of truth.** The manifest schema
> (`scripts/company.example.yml`), the factory and the contract tests are
> normative. Drift is a bug — fix the doc in the same change.

## 1. Scope: what an admin does (and does not)

An admin works *through declared state*: one company manifest per tenant,
rendered into deployment and configuration by deterministic scripts. An
admin does **not** hand-edit rendered compose files, does not click secrets
into web UIs where a script owns them, and does not run one-off SQL against
tenant databases. The distinction in one line: the **operator** owns hosts
and the fleet, the **admin** owns tenants and their configuration — and both
meet in the same gate rule: static suite green before and after.

| You want to… | Page |
|---|---|
| Create or change a tenant | §3, §4 |
| Give a tenant more room | §5 |
| Add, onboard or promote users | §6 |
| Wire an app to the login | §7 |
| Rotate a client secret | §8 |
| Answer a GDPR subject request | §9 |
| Accept a new tenant | §10 |

## 2. The company manifest — one file per tenant

Everything declarative about a tenant starts in a **company manifest**, a
small YAML whose schema is `scripts/company.example.yml`:

- identity: company name, `subdomain`, `tenant_parent` (→ the tenant's host
  names), optional `own_domain`
- people: `admins`, `users`, `seats`
- money: `invoice` block (IBAN/BIC/footer) and the optional `payments` block
  (provider, deposit share — see [payments.md](payments.md))

The same manifest drives the company bootstrap, the config-profile
generator and the instance factory — one source of truth, one tile table.
Rules that keep it true:

- **No secrets in the manifest.** Credentials enter through the operator
  environment (the bootstrap reads them from env, never from YAML) — the
  secret scan and the bootstrap's own behavior both enforce this.
- The manifest is the tenant's *declared* state; what is rendered from it
  must be reproducible (`--dry-run` everywhere).

## 3. Rendering a tenant — the instance factory

One docker-compose **project** per customer (P5-1), never a shared stack:
[`scripts/instance-factory.py`](../scripts/instance-factory.py) renders the
per-tenant bundle offline:

```sh
scripts/instance-factory.py --render company.yml --out tenants/
scripts/instance-factory.py --dns-dry-run company.yml   # DNS plan preview
scripts/instance-factory.py --selftest                  # offline proof
```

The render produces `tenants/<sub>/` with `docker-compose.tenant.yml`,
`.env.<sub>`, the ansible `host_vars/<sub>.yaml` stub and `postgres-init/`.
Isolation is structural — networks ` <sub>-*`, volumes and container names
prefixed `<sub>-`, no host port publishes, the only shared object the fleet
edge network (joined `external`). The isolation guards are
`check_factory_core.py` / `check_factory_isolation.py`; the full model is
[instance-factory.md](instance-factory.md).

Then bootstrap the tenant's company data and integrations:

```sh
scripts/bootstrap-company.py tenants/<sub>/company.yml --dry-run   # plan
scripts/bootstrap-company.py tenants/<sub>/company.yml --online    # apply
```

The bootstrap is idempotent (query-then-create everywhere), `--online`
gates every write, and it registers the tenant's OIDC clients as part of
the plan (§7). Changing a tenant = change the manifest, re-render, re-run
the bootstrap; never edit the rendered artifacts.

## 4. DNS, TLS and own domains

Per-customer DNS is rendered by
[`scripts/factory-dns.py`](../scripts/factory-dns.py): the idempotent
4-row record set (CNAME to the fleet edge, or an A record to
`FLEET_EDGE_IP` for customer own-domains, plus SPF/DKIM/DMARC), published
only behind `--push-dns`. TLS is automatic: the rendered tenant routers pin
`tls.certresolver=mytlschallenge`, so the fleet edge issues the certificate
once DNS resolves. The optional `own_domain` manifest key serves a tenant
from its own registered domain (per-org DKIM selector included, P5-3);
`check_factory_dns.py` and `check_owndomains.py` keep the glue honest. The
record sheet itself: [mail-deliverability.md](mail-deliverability.md).

## 5. Quota and metering — seats become caps

The `seats` value in the manifest selects a **tier ladder** entry
(`profiles/small.yml` / `profiles/medium.yml`, the `x-quota` block:
`seat_max` plus disk sizes), and
[`scripts/factory-quota.py`](../scripts/factory-quota.py) renders
per-service-class `deploy.resources.limits` **into** every tenant compose
with an `x-quota` provenance marker — render-always, publish-never:

```sh
scripts/factory-quota.py company.yml --tier small   # inspect the sheet
scripts/factory-quota.py --selftest                 # offline proof
```

Disk quotas (the `postgres-data` / `opencloud-data` loop + LVM rows) and
the metering story: [quota-metering.md](quota-metering.md). The gate is
`check_quota.py`; its tooth proves a dropped memory cap goes red — one
customer's OOM must never evict another tenant on a shared host. When a
tenant grows past its tier, raise `seats`, re-render, re-apply: the caps
follow the manifest, not a hand-edit.

## 6. Users, roles and onboarding

- **Source of people**: the manifest's `users`/`admins` lists; the demo
  scaffold reads the same shape (`bootstrap/demo-users.json`).
- **Seeding**: `scripts/provision-demo-users.sh` creates the users across
  the suite; `scripts/provision-admin.sh` guarantees the admin flag
  everywhere (Zitadel org role, paperless superuser, operaton group,
  synapse admin) — idempotent, with `--dry-run` and `--check` modes.
- **Onboarding material**: `scripts/config_profiles.py` renders per-user
  IMAP/SMTP/CalDAV/CardDAV/EAS profiles (+ QR codes) from the manifest
  (P1-3) — the one-day onboarding path; see
  [config-profiles.md](config-profiles.md) and the mobile rollout sheet
  ([mobile rollout](../tests/00-static/check_mobile_profiles.py) pin).
- **Identity**: every login is Zitadel (OIDC). Passwords, passkeys and
  self-service live in the IdP; apps never hold credentials (the SSO
  architecture and the per-service login matrix: [SSO.md](SSO.md)).

Promotion path: add the user to `admins` in the manifest, re-run the
bootstrap/provision steps — the admin flag is *declared*, not clicked.

## 7. SSO apps — how an app gets a login

Every app is an OIDC client on the tenant's Zitadel org. The bootstrap
registers the standard set (portal, paperless, chat, calendar, notes,
ticketing, store, surveys, …) idempotently; the token-type pin
(`accessTokenType = JWT`) and the atomic `oidc_config` rule are what the
2026-11-18 incident taught (R15 in [SSO.md](SSO.md), enforced by
suite-monitor C3). Adding a further app:

1. declare it in the manifest/tile table (one tile table,
   `contracts/tiles.yml`),
2. let the bootstrap register the client (`--dry-run` first),
3. verify the login journey — the e2e layer proves the flows, and
   `scripts/journeys-login.sh` re-taps a journey identity.

App-specific wiring that already exists: webmail backchannel
([webmail SSO](SSO.md)), operaton ([operaton-sso.md](operaton-sso.md)),
AI chat ([openwebui.md](openwebui.md)), API brokers
([intercom-broker.md](intercom-broker.md)).

## 8. Secrets and their rotation

Two rules, both enforced:

- **Secret-once, rotation = delete + recreate** for machine principals
  ([AGENT_ONBOARDING.md](AGENT_ONBOARDING.md)): scoped, budgeted, revocable.
- **Client secrets rotate on a 90-day cadence** via
  [`scripts/rotate-client-secret.py`](../scripts/rotate-client-secret.py):
  `--dry-run` prints a byte-identical plan, the new material is handed over
  only via `--out-file` (vault sink, mode 0600 — never stdout, never the
  repo), and `--retire-old` closes the dual-secret grace window explicitly.

```sh
scripts/rotate-client-secret.py 221871599@opensme --dry-run
scripts/rotate-client-secret.py 221871599@opensme --yes \
    --out-file /run/vault/portal.secret --retire-old --old-secret-id <id>
```

Policy (managed clients, cadence, vault-only hand-over):
[COMPLIANCE.md](COMPLIANCE.md) §Secret rotation; gate
`check_secret_rotation.py`. A secret that cannot be rotated without a
browser session is a defect — report it, do not work around it.

## 9. GDPR subject requests — export and erase

One subject, two commands (P6, both offline-testable with `--state`
fixtures):

- **Art. 15 export** — `scripts/gdpr-export.py <user>` bundles the Zitadel
  identity, postgres rows, paperless docs and the openCloud drive into a
  redacted JSON/zip with provenance counts.
- **Art. 17 erase** — `scripts/gdpr-erase.py <user> --yes` runs the FIXED
  fail-closed cascade zitadel → postgres row-check → paperless → opencloud;
  any remaining fleet row aborts before a content system is touched,
  `--dry-run` touches nothing.

The cascade order is deliberate and pinned (`check_gdpr_erase.py`); the
policy framing is in [COMPLIANCE.md](COMPLIANCE.md) §GDPR. Never fulfill a
subject request by hand — the cascade exists so a half-erased subject
cannot happen.

## 10. Accepting a new tenant — the checklist

The acceptance bar for a second company is **under one day, with no step
outside the factory** (`check_factory_e2e.py`):

1. manifest written (§2), `seats` chosen (§5)
2. `instance-factory.py --render` → tenant bundle (§3); a `website: true`
   manifest merges the storefront + the www.<sub>.* vhost — after up,
   install content + CMS logins ONCE via the rendered
   `CMS_SEED_ENV_FILE=… bootstrap/cms-seed.sh` one-liner
3. `factory-dns.py` plan reviewed, published with `--push-dns` (§4)
4. `bootstrap-company.py --dry-run` → `--online` (§3, §7); the website
   block in the plan names the vhost + the cms-seed follow-up
5. users provisioned, profiles + QR handed out (§6)
6. first login journey green; backup volume list includes the tenant
   (operator runbook §4)
7. maintenance window + status page entry if the tenant goes live during
   fleet work

## 11. Anti-patterns — what an admin never does

- Hand-edit a rendered `tenants/<sub>/docker-compose.tenant.yml` — the
  render is deterministic; your edit is not.
- Put a secret into the manifest or a rendered `.env.<sub>` — env-in at
  bootstrap time, vault hand-over at rotation time.
- Click a client secret, app registration or admin flag in a UI that a
  script owns — the drift will not be declared, and the next render undoes
  it silently.
- Skip `--dry-run`: every write-bearing script here has one, and the plan
  is the review artifact.
- Treat a tenant's downtime as the operator's problem only — open the
  maintenance window (§10) so fleet alerting scopes it correctly.

## 12. Where things live (file map)

| Thing | Place |
|---|---|
| Manifest schema | `scripts/company.example.yml` |
| Tenant renderer | `scripts/instance-factory.py` (+ [instance-factory.md](instance-factory.md)) |
| DNS rows | `scripts/factory-dns.py` |
| Quota sheet | `scripts/factory-quota.py`, `profiles/*.yml` |
| Bootstrap | `scripts/bootstrap-company.py` (+ the host-level `scripts/bootstrap.sh --tier www` for a standalone instance) |
| Tenant website | `bootstrap/cms-seed.sh` — content pack + CMS logins (runs once per bundle) |
| Users / admins | `scripts/provision-demo-users.sh`, `scripts/provision-admin.sh` |
| Onboarding profiles | `scripts/config_profiles.py` |
| Secret rotation | `scripts/rotate-client-secret.py`, [COMPLIANCE.md](COMPLIANCE.md) |
| GDPR | `scripts/gdpr-export.py`, `scripts/gdpr-erase.py` |
| Host-side ops | [runbook-operator.md](runbook-operator.md) |
