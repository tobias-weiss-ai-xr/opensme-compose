<div align="center">

<img src="docs/assets/teaser.svg" alt="openSME — Self-hosted digital workplace" width="100%"/>

# openSME

**The self-hosted digital workplace for small & medium enterprises.**

Mail, files, calendar, online office, documents, chat, ticketing, store and
local AI — one stack on **one server, one login, your data**. Free
open-source software under Apache-2.0; the only thing sold is consulting.
Docker Compose-based, from 5 to 500 users.

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE.md)
[![CI](https://github.com/tobias-weiss-ai-xr/openSME-compose/actions/workflows/ci.yml/badge.svg)](https://github.com/tobias-weiss-ai-xr/openSME-compose/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/DockerCompose-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose)
[![Traefik](https://img.shields.io/badge/Reverse_Proxy-Traefik_v3-24a7c0?logo=traefikproxy&logoColor=white)](https://traefik.io/)
[![Rust](https://img.shields.io/badge/Portal-Rust_Axum-ce422b?logo=rust&logoColor=white)](https://axum.rs/)

[Quick Start](#quick-start) · [What's inside](#whats-inside) · [Hardware Tiers](#hardware-tiers) · [Overlay System](#overlay-system) · [Operations](#operations) · [License](#license)

</div>

---

## Why openSME?

**The problem.** Small businesses pay per-seat for a workplace that keeps
their data on someone else's server and stops working when the bill or the
link dies. Open-source pieces exist — but wiring mail, files, calendar and
office *together* is exactly where self-hosting projects stall.

**The answer.** openSME is one reproducible Docker-Compose stack that
replaces a Google-Workspace/Microsoft-365-style workplace with software you
run yourself — sized for 5 to 500 users.

- **One server, one login.** Every service — files, mail, calendar, office,
  documents, chat, ticketing, store — is behind one entry point and one
  identity provider (Zitadel, OIDC by default). No per-service accounts.
- **Your data stays yours.** Self-hosted, no telemetry, no data monetization,
  no per-seat fees, no lock-in. Apache-2.0, so there is no "free tier" to
  outgrow — the software has no user cap.
- **Integration is the point.** Each service is wired to the stack — SSO,
  shared databases, WebDAV, notification flows — and *kept* wired by a
  contract-test pyramid that CI enforces. A new service needs a spec, a
  contract rule and a test before it is accepted.
- **Open-source project, not a product.** Free and published on a public
  repository. The only commercial offering is consulting (see
  [License](#license)).

**Who it is for:** small businesses (5–500 users) that want enterprise
capabilities without per-seat fees; schools and municipalities that must keep
data on-premises; privacy-conscious teams; and MSPs deploying suites for
clients.

## Quick Start

Two ways in, same repository:

- **Evaluate in ~2 minutes** — `./scripts/demo.sh`, no config, random
  passwords, useful on a laptop or Raspberry Pi.
- **Install it properly** — `./scripts/init-env.sh`, boots a tiered stack
  with real domains and TLS.

Requirements: Linux with Docker 24+ and Compose v2.20+; 2 vCPU / 4 GB RAM
minimum.

### Evaluate in 2 minutes

```bash
git clone https://github.com/tobias-weiss-ai-xr/openSME-compose.git
cd openSME-compose
./scripts/demo.sh          # creates .env, seeds Zitadel, boots, prints credentials
```

- **Portal:** http://localhost:8080
- **Company website + shop:** https://www.opensme.local (CMS admin at
  `/admin`, credentials in the printed block; self-signed demo cert —
  map `www.opensme.local` to `127.0.0.1` alongside the other names)
- **Zitadel & OpenCloud** over Traefik TLS (self-signed) — map their names to
  `127.0.0.1` once, then open the HTTPS URLs:
  ```bash
  echo '127.0.0.1 auth.opensme.local cloud.opensme.local www.opensme.local' | sudo tee -a /etc/hosts
  # https://auth.opensme.local  ·  https://cloud.opensme.local
  ```

The script waits for the Portal to answer and prints a per-service health
overview. Add `--with-demo-users` (or `make provision-demo-users`) for seeded
demo accounts (`bootstrap/demo-users.json`, e.g. `tweiss` / `DemoPass123!`;
no-frills eval account `testuser` / `eval2026`). The website tier boots by
default (`--no-website` to skip): the demo prints the storefront URL + the
CMS admin login and waits for the storefront through the edge.

### Manual install

> **TL;DR — the whole proper install, copy & paste** (small tier; annotated
> steps below):
>
> ```bash
> git clone https://github.com/tobias-weiss-ai-xr/openSME-compose.git && cd openSME-compose
> ./scripts/init-env.sh                       # secure .env — then edit your domains
> export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml"
> docker compose run --rm zitadel init
> docker compose run --rm --user 0:0 zitadel setup --masterkeyFile /secrets/masterkey --steps /steps.yaml
> unset COMPOSE_FILE
> make up PROFILE=small                      # core + Zitadel + OpenCloud + Paperless
> ./scripts/provision.sh                     # OIDC clients, demo users, mail rows, seed content
> ./scripts/verify-stack.sh                  # SSO matrix + smoke suite
> ```

1. **Clone & configure** — `./scripts/init-env.sh` generates a secure `.env`
   (every `CHANGEME_*` becomes a random value). Set your domains in `.env`.
2. **Optional: build the Paperless fork image** (only if you enable the
   opt-in documents-archive module later) —
   `paperless` profile ships an OIDC-enabled Paperless-ngx fork: stock
   Paperless cannot do Zitadel SSO.
   `make paperless-oidc-image`.
3. **Initialize Zitadel** on the fresh database (both commands idempotent):
   ```bash
   export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml"
   docker compose run --rm zitadel init
   docker compose run --rm --user 0:0 zitadel setup --masterkeyFile /secrets/masterkey --steps /steps.yaml
   unset COMPOSE_FILE
   ```
4. **Start core services** via the Makefile:
   ```bash
   make up PROFILE=soho      # 4c/8G — core + Zitadel (7 containers)
   make up PROFILE=small     # 8c/24G — core + office: OpenCloud + World-Office (12 containers)
   make up PROFILE=medium    # 16c/48G — core + office + mail: Stalwart + SOGo (14 containers)
   ```
5. **Add features (overlays)** — each feature is a separate Compose file:
   ```bash
   # Core + IAM + file sync + online office
   export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml"
   docker compose up -d

   # Full stack (add mail + groupware)
   export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml:mail/stalwart.yml:mail/sogo.yml"
   docker compose up -d

   # Optional modules — each overlay file + its profile, on top of the chain
   # above (the tier defaults do NOT ship them):
   export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml:services/invoice-ninja.yml:services/paperless.yml"
   docker compose --profile invoice --profile paperless up -d   # invoicing + documents
   docker compose --profile chat --profile element up -d        # Matrix chat
   docker compose --profile collab up -d                        # CryptPad
   docker compose --profile notes up -d                         # collaborative notes
   docker compose --profile surveys up -d                       # LimeSurvey
   ```

> **OIDC-backed overlays need their client registered before first boot.**
> Notes, Synapse, Ticketing, SOGo, Paperless and Operaton interpolate an
> OIDC client secret from `.env` — the secret only exists after Zitadel has
> minted it. Boot core + IdP first, then:
>
> ```bash
> make up PROFILE=soho
> ./scripts/provision.sh --components oidc     # writes *_OIDC_CLIENT_SECRET into .env
> docker compose --profile notes up -d         # now the secret interpolates
> ```

**Lifecycle tooling** — bootstrap, provision and deprovision are bundled into
`./scripts/bootstrap.sh` (greenfield: env → up → provision → cms-seed →
optional verify — one command stands up the full suite INCLUDING the
company website + shop; `--company "Name GmbH"` seeds the brand into the
CMS, `--tier www` boots a website-only SME instance: traefik + cms + web,
no portal/IdP, provisioning auto-skipped), `./scripts/provision.sh`
(idempotent OIDC clients, demo users, mail rows, BPMN, surveys) and
`./scripts/deprovision.sh` (reverse, in dependency order; `--data` adds a
full volume teardown). Shorthands: `make bootstrap-all`, `make provision`,
`make deprovision`.

**Website-only instance** — the smallest useful openSME: Traefik, Postgres,
cms, cms-rest and the storefront on one host (the company website + shop,
no portal, no Zitadel OIDC credentials needed):

```bash
./scripts/init-env.sh                  # .env with random CMS/WEB_CMS logins
docker build -t opensme/web:0.1.0 images/web
make up-www                            # standalone traefik + storefront tier
./bootstrap/cms-seed.sh                # content pack + CMS logins (idempotent,
                                       # reads ./.env by default)
# website: https://www.<OPENSME_DOMAIN>/  CMS admin: https://www.<OPENSME_DOMAIN>/admin
```

## Hardware Tiers

All tiers run the **same Compose stack** — scale vertically, no config
changes.

| Tier | Users | vCPU | RAM | Storage | Services | Reference |
|---|---|---|---|---|---|---|
| **SOHO** | 1–5 | 4 | 8 GB | 120 GB SSD | Core + Zitadel | Hetzner CX22 |
| **Small** | 10–25 | 8 | 24 GB | 480 GB SSD | Core + Zitadel + OpenCloud + Paperless | Hetzner CX32 |
| **Medium** | 40–60 | 16 | 48 GB | 960 GB SSD | Core + all services | Hetzner CX42 |
| **Enterprise** | 500+ | individual | | | Consulting for sizing | [services](#license) |

ARM-ready at the image level: every first-party and upstream image publishes
`linux/arm64`, including the locally-built ones (build natively on a
Raspberry Pi 5). Sizing and the per-tier resource budgets are detailed in
[docs/PERFORMANCE.md](docs/PERFORMANCE.md).

## What's inside?

| | |
|---|---|
| **IAM / SSO** | [Zitadel](https://zitadel.com/) — Go-native, no JVM, built-in user store, ~100 MB idle (or [Casdoor](https://casdoor.org/), the 128 MB lightweight alternative) |
| Lizenz-Fußabdruck der Bausteine (CE/EE) | `docs/LICENSING.md` |
| **Portal** | Next.js frontend + Rust/Axum backend — the single entry point with service tiles, AI assistant, internal notes, polls and tasks |
| **Files** | [OpenCloud](https://opencloud.eu/) — sync, share, collaborate |
| **Office** | World-Office — in-house Rust WOPI docserver; real-time document editing in the browser |
| **Mail** | [Stalwart](https://stalw.art/) — modern Rust SMTP/IMAP server |
| **Groupware** | [SOGo](https://www.sogo.nu/) — webmail, calendar, contacts |
| **Public calendar** | [calrs](https://github.com/olivierlambert/calrs) — self-hosted booking pages for video-consultation slots, backed by a dedicated Radicale CalDAV store (public page is free/busy-only) |
| **Object storage** | [SeaweedFS](https://github.com/seaweedfs/seaweedfs) — S3-compatible storage for production OpenCloud (optional) |
| **Invoicing** | [Invoice Ninja](https://invoiceninja.com/) — billing, OIDC SSO (optional) |
| **Documents** | [Paperless-ngx](https://docs.paperless-ngx.com/) — document management with OCR (optional) |
| **Co-editing** | [CryptPad](https://cryptpad.org/) — collaborative docs (optional) |
| **Chat** | Matrix — [Synapse](https://matrix.org/) + [Element](https://element.io/) (optional) |
| **Notes** | [Impress](https://lasuite.impress/) — collaborative note-taking (optional) |
| **Ticketing** | [Nosdesk](https://nosdesk.com/) — Rust helpdesk: tickets, kanban, knowledge base (optional) |
| **Website / Store** | [crap-cms](https://github.com/dkluhzeb/crap-cms) + [RaisFast](https://raisfast.com/) (optional) |
| **Surveys** | [LimeSurvey](https://www.limesurvey.org/) — multilingual surveys, CSV/SPSS export (optional) |
| **Workflow** | [Operaton](https://operaton.org/) — Camunda-7-compatible BPMN 2.0 process engine (optional) |
| **AI** | [llama.cpp](https://github.com/ggml-org/llama.cpp) — local OpenAI-compatible inference, CPU-first (optional) |
| **Data layer** | PostgreSQL 17 + PgBouncer · Redis 7 · Memcached 1.6 |
| **Proxy** | Traefik v3 — automatic HTTPS via Let's Encrypt |

## Architecture

```mermaid
graph TB
    subgraph Internet ["🌐 Internet"]
        Client["Users"]
    end

    subgraph Proxy ["Reverse Proxy"]
        Traefik["Traefik v3<br/>:443 · Let's Encrypt"]
    end

    subgraph Core ["Core Services"]
        Portal["Portal<br/>(Rust / Axum :8080)"]
    end

    subgraph IAM ["Identity"]
        Zitadel["Zitadel<br/>Go-native IAM<br/>OIDC / SAML"]
    end

    subgraph Files ["Files & Office"]
        OpenCloud["OpenCloud<br/>File sync & share"]
        WorldOffice["World-Office<br/>Online office"]
    end

    subgraph Mail ["Mail & Groupware"]
        Stalwart["Stalwart<br/>SMTP / IMAP"]
        SOGo["SOGo<br/>Webmail / Calendar"]
    end

    subgraph Data ["Data Layer"]
        Postgres["PostgreSQL 17<br/>+ PgBouncer"]
        Redis["Redis 7"]
        Memcached["Memcached 1.6"]
    end

    Client -->|"HTTPS"| Traefik
    Traefik --> Portal
    Traefik --> Zitadel
    Traefik --> OpenCloud
    Traefik --> WorldOffice
    Traefik --> Stalwart
    Traefik --> SOGo

    Zitadel --> Postgres
    OpenCloud --> Postgres
    OpenCloud --> Redis
    SOGo --> Postgres
    SOGo --> Memcached
    Stalwart --> Postgres

    style Traefik fill:#1f63d9,stroke:#2f7ff2,color:#fff
    style Portal fill:#0c1626,stroke:#2dd4bf,color:#e3ecff
    style Zitadel fill:#0c1626,stroke:#55a3fb,color:#e3ecff
    style OpenCloud fill:#0c1626,stroke:#2dd4bf,color:#e3ecff
    style WorldOffice fill:#0c1626,stroke:#2dd4bf,color:#e3ecff
    style Stalwart fill:#0c1626,stroke:#55a3fb,color:#e3ecff
    style SOGo fill:#0c1626,stroke:#55a3fb,color:#e3ecff
    style Postgres fill:#1a4fae,stroke:#2f7ff2,color:#fff
    style Redis fill:#163d85,stroke:#55a3fb,color:#e3ecff
    style Memcached fill:#163d85,stroke:#55a3fb,color:#e3ecff
```

Every service sits on one private network (`opensme-net`) behind the Traefik
edge; nothing leaks host ports. The full arc42 architecture is in
[docs/ARC42.md](docs/ARC42.md).

**Why Zitadel instead of Keycloak?** Zitadel replaces *both* Keycloak and a
separate OpenLDAP in a single Go binary (~100 MB idle vs. >512 MB JVM), with
OIDC/SAML, a built-in user store and first-class machine-to-machine tokens —
it halves the IAM service count.

**SSO by default.** Every service authenticates through Zitadel; one login,
one user store, no isolated per-service accounts. The SSO wiring matrix, the
login/logout flows and the per-service status are in [docs/SSO.md](docs/SSO.md).
To add a new OIDC app (e.g. Invoice Ninja): `./scripts/zitadel-client.sh
--app invoiceninja`, set the `*_OIDC_*` keys, start the overlay.

## Overlay System

Each feature is a separate Docker Compose file, combined via `COMPOSE_FILE`
or `--profile`. Files merge left-to-right — **last file wins**.

| Overlay | Services | Domain | When to add |
|---|---|---|---|
| `docker-compose.yml` | Portal, Traefik, PostgreSQL, Redis, Memcached, Public Calendar | `portal.*` | Always (core) |
| `idm/zitadel.yml` | Zitadel (IAM/SSO) | `auth.*` | SSO / IAM (default) |
| `idm/casdoor.yml` | Casdoor (lightweight IAM) | `auth.*` | Alternative IAM (128 MB) |
| `opencloud/opencloud.yml` | OpenCloud + World-Office | `cloud.*`, `office.*` | Files & office |
| `opencloud/minio.yml` | SeaweedFS (S3 storage) | `minio.*` | Production storage |
| `mail/stalwart.yml` + `mail/sogo.yml` | Mail + groupware | `mail.*`, `webmail.*` | Default mail backend |
| `mail/mailcow-dockerized` (submodule) | Full mailcow stack | `mail.*` | Alternative backend — strict XOR, see below |
| `services/*.yml` | Invoice Ninja, Paperless, CryptPad, Synapse, Element, Notes, Nosdesk, crap-cms, RaisFast, llama.cpp, Operaton, LimeSurvey | per-service | Optional — each behind its `--profile` |
| `monitoring/*.yml` | dev-agent, predictive-agent, Ollama, taskfleet | — | Monitoring & AI (off by default) |
| `profiles/{soho,small,medium}.yml` | Resource overrides | — | Tier sizing |
| `profiles/demo.{dev,live,coexist}.yml` | Demo overrides | — | Demo / dev |

The canonical source for per-service settings is `.env.example` plus the
compose files themselves.

### Mail backend switch — Stalwart ↔ mailcow (strict XOR)

One mail backend at a time, selected with `MAIL_BACKEND=stalwart|mailcow`
(default `stalwart`). The two are **strictly exclusive** — both would fight
over `mail.*` and the SMTP/IMAP ports, so the boot paths refuse a conflicting
combination.

| | Stalwart + SOGo (default) | mailcow (submodule) |
|---|---|---|
| **What you get** | SMTP/IMAP (Stalwart, Rust) + webmail/calendar (SOGo) | Full mailcow: Dovecot/Postfix/Rspamd/SOGo + admin UI |
| **Footprint** | ~200 MB | ~2 GB extra RAM |
| **License** | Apache-2.0 tree | GPL-3.0 tree (vendored submodule) |
| **When to choose** | Lean default, minimal moving parts | Batteries-included admin UI |

```bash
# Default backend (stalwart) — plain overlays
export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml:mail/stalwart.yml:mail/sogo.yml"
docker compose up -d

# mailcow — switch, then drive the submodule via make
# .env: MAIL_BACKEND=mailcow
git submodule update --init mail/mailcow-dockerized
make mailcow-up            # renders conf, boots, wires Traefik
make mailcow-down          # stops + unwires — core untouched
make mailcow-purge         # ... and destroys the mail volumes (⚠ data loss)
```

**Webmail login is federated to the IdP (SSO).** SOGo runs with
`SOGoAuthenticationType = openid`; mail itself authenticates per-request with
XOAUTH2 against Stalwart's OIDC directory — the demo password is refused on
the mail ports. For ≤500 users that keeps a directory daemon out of the stack
(no LDAP). `make provision-mail-users` writes the `sogo.mail_users` rows for
the DAV/Basic surface.

## Configuration

Everything is configured through `.env` — see [`.env.example`](.env.example)
for the complete variable list (one source of truth). The core identity keys:

| Variable | Default | Purpose |
|---|---|---|
| `OPENSME_DOMAIN` | `opensme.graphwiz.ai` | Root domain shared by all services |
| `PORTAL_DOMAIN` | `home.opensme.graphwiz.ai` | Portal hostname |
| `ZITADEL_DOMAIN` | `auth.opensme.graphwiz.ai` | SSO hostname |
| `MAIL_BACKEND` | `stalwart` | Mail backend switch (`stalwart` / `mailcow`) |
| `TRAEFIK_ACME_EMAIL` | `admin@…` | Let's Encrypt registration email |
| `TRAEFIK_USERS` | htpasswd | Traefik dashboard basic-auth |

> **Secrets:** `./scripts/init-env.sh` (or `make bootstrap`) replaces every
> `CHANGEME_*` placeholder with a random value — don't copy the template by
> hand. For existing installs, re-run it or rotate manually
> (`openssl rand -base64 24`).

Optional components carry honest maturity + licensing notes: Nosdesk is
**BSL 1.1** (source-available; self-hosting permitted, review before offering
as a paid service), crap-cms and RaisFast are pre-1.0 alpha, llama.cpp is
CPU-first by design. Details are in `.env.example` and the `services/*.yml`
files.

## Operations

| Task | How |
|---|---|
| **DNS** | One A record to your server, or a wildcard `*.your.domain`. Live demo needs only `home`, `auth.home`, `cloud.home` records |
| **Backup & restore** | `make backup` / `make restore` — full guide in [docs/backup-restore.md](docs/backup-restore.md); retention + off-site in [docs/rotate-backups.md](docs/rotate-backups.md) |
| **Upgrade** | `make upgrade` (pre-flight checks + rolling restart) — see [docs/UPGRADE.md](docs/UPGRADE.md); pin policy + `:latest` exceptions in [docs/pin-images.md](docs/pin-images.md) |
| **Security** | Checklist below + [docs/security-hardening.md](docs/security-hardening.md) |
| **Monitoring & AI agents** | Optional reactive/predictive health agents + local LLM — [docs/AGENTIC-AI.md](docs/AGENTIC-AI.md); Grafana dashboard in `monitoring/grafana/` |
| **Public calendar** | calrs + Radicale in the core stack — [docs/calendar.md](docs/calendar.md) |
| **Mail scope** | Closed system by design (no MX/SPF/DKIM/DMARC published) — [docs/mail.md](docs/mail.md) |
| **Troubleshooting** | [docs/troubleshooting.md](docs/troubleshooting.md) |
| **Compliance reporting** | `make compliance` — [docs/COMPLIANCE.md](docs/COMPLIANCE.md) |

## Security

<details>
<summary><b>Production checklist</b></summary>

1. **Change all `CHANGEME_*` passwords** in `.env` — use `openssl rand -base64 24`
2. **Generate a Zitadel master key**: `head -c 32 /dev/urandom | base64 > idm/secrets/masterkey && chmod 600 idm/secrets/masterkey`
3. **Set a strong `TRAEFIK_USERS`** htpasswd
4. **Close unnecessary ports** — only 80, 443 public; PostgreSQL (5432),
   Redis (6379) etc. stay on `opensme-net`, never published
5. **Enable a firewall** —
   `sudo ufw allow 22/tcp && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw enable`
6. **Automated backups** (see above) and regular restore drills
7. **Monitor resources** — alerts for disk and memory
8. **Keep images updated** — periodically `docker compose pull && docker compose up -d`

</details>

The security posture — TLS everywhere, read-only containers with dropped
capabilities where possible, an SSRF-guarded portal — and its remaining risks
are documented in [docs/security-hardening.md](docs/security-hardening.md).

## Monitoring & AI Agents

Optional overlays for container health monitoring and AI-assisted operations
— **disabled by default**:

- **dev-agent** — reactive health monitor: watches containers via the Docker
  socket, sends context to an LLM for root-cause analysis
  (`COMPOSE_FILE="…:monitoring/dev-agent.yml"`)
- **dev-maintenance-bot** — runbook-aware maintenance: matches symptoms
  against the embedded `opensme-knowledge/` runbook KB and remediates **only
  with explicit consent** (dry-run receipt without `DEV_AGENT_ALLOW_HEAL=true`)
- **predictive-agent** — predicts failures before they happen (Kalman/
  Markov/Bayesian risk scoring, LLM analysis above a threshold)
- **Ollama / llama.cpp** — local LLM backends (external `OLLAMA_URL` also
  supported)
- **taskfleet** — parallel LLM task orchestration in git worktrees (dev
  concern, invoked on demand)

Every capability hangs on a saga → epic → story → OpenSpec capability →
contract → test chain, enforced in CI — [docs/AGENTIC-AI.md](docs/AGENTIC-AI.md)
is the map. Nix-built replacement images for agents and stack services
(opencloud, vc-room, portal, calrs) live in [`nix/`](nix/README.md) —
see [docs/nix.md](docs/nix.md).

## Development

The portal is a **Rust/Axum** backend (`portal/`) in front of a **Next.js**
frontend (`portal/web/`). The backend owns the security surface (SSO logout,
SSRF-guarded cloud bridge, metrics); the frontend renders the landing page
and proxies `/api/*` same-origin.

```bash
cd portal && cargo run            # Rust backend → 0.0.0.0:8080
cd portal/web && npm run dev      # Next.js frontend → localhost:3000
```

The frontend has its own README (`portal/web/README.md`) with dev commands
and deployment notes. Portal-specific environment variables and the intercom/
cloud-bridge API are documented there and in `.env.example`.

**Code quality** — CI enforces formatters and linters; run the same locally:
`make fmt` (rustfmt + gofmt) and `make lint-code` (rustfmt/clippy,
gofmt/vet/test, shellcheck).

**Testing** — a six-layer test pyramid (static → specs → contracts → smoke →
integration → e2e/security), enforced in CI:

```bash
make test        # layers 0–4 (static → integration)
make e2e         # layer 5: e2e SSO journeys
make security    # layer 6: security audit
make test-all    # layers 0–6
```

See [docs/VALIDATION.md](docs/VALIDATION.md) and [tests/README.md](tests/README.md).

## Project Structure

```
openSME-compose/
├── docker-compose.yml        # Core: Traefik, PostgreSQL, Redis, Memcached, Portal, Public Calendar
├── .env.example              # All configuration variables
├── Makefile                  # Tier deployment + test pyramid
├── idm/                      # Zitadel / Casdoor overlays (SSO)
├── opencloud/                # OpenCloud + World-Office overlay
├── mail/                     # Stalwart + SOGo overlays (mailcow is a submodule)
├── services/                 # Optional service overlays (invoice, paperless, chat, …)
├── monitoring/               # Agent + Ollama overlays, Grafana dashboard, Nix defs
├── profiles/                 # Tier + demo resource overrides
├── portal/                   # Rust/Axum portal (portal/web = Next.js frontend)
├── nix/                      # Reproducible stack images (Nix flake)
├── scripts/                  # init-env, demo, backup/restore, zitadel-client, provision, …
├── contracts/                # Integration contracts (tiles, interop, ports, security, env, …)
├── specs/                    # Per-service compose specs
├── manifests/                # Digest pins for reproducible deploys
├── bootstrap/                # Seed data + demo content (BPMN, surveys, demo users)
├── opensme-knowledge/        # Runbook KB for the maintenance bot (RAG)
├── openspec/                 # Living capability specs + change proposals
├── tests/                    # The layered test pyramid (layers 0–6)
└── docs/                     # Operator + architecture docs (index: docs/README.md)
```

## Makefile & Scripts

Common targets (the full inventory is in the `Makefile`):

```bash
make up PROFILE=soho|www|small|medium   # tier-based deployment
make up-all                            # every optional profile (except surveys)
make build-web                         # build the storefront image (images/web)
make down / status / logs / pull       # operations
make upgrade                           # pre-flight checks + rolling restart
make backup / restore                  # backup & restore (see docs/backup-restore.md)
make test / e2e / security / test-all  # the test pyramid
make provision-demo-users              # seed 13 demo users
make bpm-deploy / survey-deploy        # seed BPMN processes / example survey
make compliance                        # compliance report
make perf-check / bench                # static perf gate / live benchmark
```

Key scripts: `init-env.sh` (generate `.env`), `demo.sh` (2-minute demo),
`bootstrap.sh`/`provision.sh`/`deprovision.sh` (lifecycle),
`zitadel-client.sh` (idempotent OIDC provisioning, `--app opencloud|notes|
synapse|invoiceninja|calendar`), `backup.sh`/`restore.sh`/`verify-backup.sh`/
`rotate-backups.sh`, `upgrade.sh`, `pin-images.sh`, `calendar-setup.sh`,
`provision-demo-users.sh`, `compliance.py`.

## License

openSME is licensed under the **Apache License 2.0** — free for personal and
commercial use, modification and redistribution, with an explicit patent
grant. No user-count tiers, no paid edition, no strings.
See [LICENSE.md](LICENSE.md).

**An open-source project — not a product.** openSME is developed and
published as a project: free of charge, on a public repository, with no paid
tier, no telemetry and no data monetization. Directive (EU) 2024/2853
exempts FOSS developed outside a commercial activity from the new product
liability regime (Art. 3(2), Recital 14) — that is openSME exactly; the
reformed ProdHaftG does not apply here. If you redistribute, fork or embed
openSME yourself, the liability picture around your supply is yours.

### Professional services — help you help yourself

Tobias Weiss
offers freelance consulting for SMEs, always with the same principle: no
lock-in, no black boxes.

- **Guided self-deployment** — your stack, set up together; you drive, I navigate
- **Workshops** — SSO/OIDC with Zitadel, AI integration, backup & recovery drills
- **Reviews** — security, sizing, architecture sanity checks with a prioritized fix list
- **Documentation & handover** — your setup written down so anyone can run it

Individual rates sized for SME budgets; what you buy is time, expertise and
enablement — never a product. Reach out: [opensme@graphwiz.ai](mailto:opensme@graphwiz.ai)
or [graphwiz.ai](https://graphwiz.ai).

## Credits

Built with [Axum](https://github.com/tokio-rs/axum), [Traefik](https://traefik.io/),
[Zitadel](https://zitadel.com/), [OpenCloud](https://opencloud.eu/),
World-Office, [Stalwart](https://stalw.art/),
[SOGo](https://www.sogo.nu/), [PostgreSQL](https://www.postgresql.org/),
[SeaweedFS](https://github.com/seaweedfs/seaweedfs) and [llama.cpp](https://github.com/ggml-org/llama.cpp).

## Contributing

Contributions are welcome — bug reports, service overlays, runbooks,
documentation fixes and test teeth alike. The contract pyramid is normative:
a new service or integration needs a spec (`specs/`), a contract rule where
applicable (`contracts/`) and a test in the matching layer (`tests/`).

1. Read [CONTRIBUTING.md](CONTRIBUTING.md) — dev setup, the test pyramid, the
   OpenSpec workflow and the documentation conventions.
2. Run `make test` (layers 0–4) before opening a PR; CI runs the same gates
   plus `make lint-code`.
3. Never commit secrets, backups or internal hostnames — the static layer
   fails the build, and this repository is public.

## Documentation

Start at the [documentation index](docs/README.md). The deep dives:

| Document | Audience | What it covers |
|---|---|---|
| [docs/README.md](docs/README.md) | everyone | Index of all documentation, by task |
| [Architecture (arc42)](docs/ARC42.md) | architects | Full arc42: goals, constraints, context, building blocks, runtime, deployment, cross-cutting concepts, decisions, quality, risks, glossary |
| [SSO](docs/SSO.md) | operators | SSO architecture & login flows, per-service status matrix, logout, ops runbook |
| [Performance & efficiency](docs/PERFORMANCE.md) | operators | Per-tier tuning, reservations-first budgets, benchmark protocol |
| [Upgrade](docs/UPGRADE.md) | operators | Helm-free rolling upgrade procedure |
| [Backup & restore](docs/backup-restore.md) | operators | Encrypted backups, S3 upload, restore |
| [Security hardening](docs/security-hardening.md) | operators | Implemented hardening, checks and remaining risks |
| [Troubleshooting](docs/troubleshooting.md) | operators | Common failure modes and fixes |
| [Public calendar](docs/calendar.md) | operators | calrs booking page + dedicated Radicale CalDAV store — deploy steps, privacy contract (free/busy-only public page) |
| [Monitoring & AI agents](docs/AGENTIC-AI.md) | contributors | Agent governance: sagas → epics → stories → specs → contracts → tests |
| [Validation](docs/VALIDATION.md) | contributors | Test layers, CI gates, release checklist |
| [E2E journeys](docs/E2E-JOURNEYS.md) | contributors | Epics + user stories, and the e2e tests that prove them |
| [Compliance](docs/COMPLIANCE.md) | operators | Compliance posture and generated evidence |
| [Roadmap](docs/ROADMAP.md) | everyone | Current scope, in-flight work, backlog |

<div align="center">

**[Quick Start](#quick-start) · [What's inside](#whats-inside) · [Architecture](#architecture) · [Configuration](#configuration) · [License](#license)**

</div>
