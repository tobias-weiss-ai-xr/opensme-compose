<div align="center">

<img src="docs/assets/teaser.svg" alt="openSME — Self-hosted digital workplace" width="100%"/>

# openSME

**Self-hosted digital workplace for small &amp; medium enterprises.**

openSME is an **open-source project, not a product**: free software under
Apache-2.0, published free of charge on a public repository. The only
commercial offering is consulting — a service. Docker Compose-based, from
5 to 500 users. One stack, one login, one entry point: files, mail,
groupware, documents, chat, ticketing, store &amp; local AI, wired together
and kept that way by a contract-test pyramid.

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE.md)
[![CI](https://github.com/tobias-weiss-ai-xr/openSME-compose/actions/workflows/ci.yml/badge.svg)](https://github.com/tobias-weiss-ai-xr/openSME-compose/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/DockerCompose-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose)
[![Traefik](https://img.shields.io/badge/Reverse_Proxy-Traefik_v3-24a7c0?logo=traefikproxy&logoColor=white)](https://traefik.io/)
[![Rust](https://img.shields.io/badge/Portal-Rust_Axum-ce422b?logo=rust&logoColor=white)](https://axum.rs/)

[Quick Start](#quick-start) · [Hardware Tiers](#hardware-tiers) · [Overlays](#overlay-system) · [Performance](#performance--efficiency) · [Configuration](#configuration) · [Security](#security) · [Backup](#backup--restore) · [Documentation](#documentation) · [License](#license)

</div>

---

<details>
<summary><b>Contents</b></summary>

**Getting started** — [Why openSME?](#why-opensme) · [Integration is the point](#integration-is-the-point) · [Single Sign-On by default](#single-sign-on-by-default) · [What's inside?](#whats-inside) · [Prerequisites](#prerequisites) · [Quick Start](#quick-start) · [Hardware Tiers](#hardware-tiers) · [Overlay System](#overlay-system)

**Reference** — [Architecture](#architecture) · [Performance & Efficiency](#performance--efficiency) · [Project Structure](#project-structure) · [Configuration](#configuration) · [Makefile](#makefile) · [Scripts](#scripts) · [Security](#security) · [DNS Setup](#dns-setup)

**Running it** — [Monitoring & AI Agents](#monitoring--ai-agents) · [Troubleshooting](#troubleshooting) · [Backup & Restore](#backup--restore) · [Upgrading](#upgrading)

**Project** — [Development](#development) · [Contributing](#contributing) · [Documentation](#documentation) · [License](#license) · [Credits](#credits)

</details>

## Why openSME?

| | Cloud Suite (Google / Microsoft) | Nextcloud | openSME |
|---|---|---|---|
| **Data sovereignty** | ❌ Data on vendor servers | ✅ Self-hosted | ✅ Self-hosted |
| **Per-seat pricing** | 💰 $6–$36/user/mo | Free (self-hosted) | ✅ Free (Apache-2.0) |
| **Mail server included** | Via add-on | ❌ Plugin needed | ✅ Stalwart (Rust) |
| **Groupware (calendar/contacts)** | ✅ | ⚠️ Plugins | ✅ SOGo |
| **Online office editing** | ✅ | ⚠️ Via Collabora | ✅ Collabora built-in |
| **SSO / IAM** | ✅ | ❌ | ✅ Zitadel |
| **Single Docker Compose stack** | N/A | ❌ Manual | ✅ One `docker compose up` |
| **Open license — no vendor lock-in** | N/A | ✅ (AGPL) | ✅ (Apache-2.0) |
| **No JVM** | N/A | N/A | ✅ Zitadel is Go-native |

For 50 users on Google Workspace: **$300–$1,800/month**.
With openSME on a Hetzner CX22 (~€15/mo): **€15/month total.**
That's a **95–99% cost reduction** while keeping full data sovereignty.

## Integration is the point

Any single tool on this list is easy to install alone. The hard part —
and the reason this project exists — is that everything already works
**together**, and keeps working together:

- **One stack, one command** — every component shares one `opensme-net`
  network, one Traefik TLS edge, one PostgreSQL, one backup/restore path.
- **One login** — Zitadel OIDC wired into every service that supports it;
  proven by automated end-to-end login flows in CI, not by screenshots.
- **One entry point** — the portal: service cards, ⌘K fast-switch palette,
  company announcements (intercom), an AI assistant that works with
  the built-in llama.cpp backend out of the box, and news columns
  (startup / market / legal RSS, server-aggregated).
- **Optional, not separate** — ticketing, CMS, store and AI join the same
  identity, network, and TLS contracts via compose profiles; enable them
  and they simply fit in.
- **Contracts, not hope** — a spec-contract test pyramid (service catalog →
  compose matrix → boot contracts → e2e) fails the build when an
  integration silently breaks: image pins, healthcheck binaries, resource
  budgets, SSO routes. Upgrades can't quietly un-integrate the stack.

## Single Sign-On by default

Every service behind the portal — files, mail, groupware, invoicing, documents,
chat — authenticates through **one central identity provider**. SSO is the
architecture default, not an optional bolt-on: the identity overlay ships
first-class, and each service is wired to it where the application supports
OIDC/SAML (portal, files, office, mail, groupware, notes, invoicing and chat
ship configured out of the box).

- **One login, one user store** — no isolated accounts per service
- **Zitadel** — Go-native, self-hosted IAM: OIDC + SAML, built-in user store,
  ~100 MB idle RAM (lightweight [Casdoor](https://casdoor.org/) alternative,
  ~128 MB)
- **Modern protocols** — OIDC everywhere, machine-to-machine tokens for
  service-to-service calls
- **No separate LDAP server** — the user store is built in

```bash
# Add SSO to the core stack
COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml" docker compose up -d
```

### Wiring an app to the IdP (example: Invoice Ninja)

```bash
# 1. register the OIDC client (client_secret_post + PKCE; saves id/secret to .env)
scripts/zitadel-client.sh --app invoiceninja
# 2. set the remaining keys in .env — see .env.example
#    INVOICENINJA_OIDC_ISSUER, INVOICENINJA_OIDC_CLIENT_ID/SECRET,
#    optional INVOICENINJA_HTTPS_PROXY
# 3. start the service
COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:services/invoice-ninja.yml" docker compose --profile invoice up -d
```

Invoice Ninja's callback is fixed by the app itself: `$APP_URL/auth/oidc`
(`https://invoices.<OPENSME_DOMAIN>/auth/oidc`). SSO never auto-provisions —
an Invoice Ninja user whose email matches the IdP user's **verified** email
must exist first; the first OIDC login links the two. **Login is SSO-only:**
the nginx sidecar (`services/invoice-ninja/nginx.conf`) sends browsers
without an IN session cookie straight to `/auth/oidc` — the local
email/password form is never shown (no click, no intermediate dialog).
On deployments where container→IdP hairpin is blocked by the host firewall,
export the container's `HTTPS_PROXY` (see `services/invoice-ninja.yml`), and
on public hosts add the edge file-router from `edge/invoices-standin.yml`.

### Who is this for?

- **Small businesses** (5–500 users) who want Google Workspace functionality
  without per-seat fees or data leaving their control
- **Schools &amp; municipalities** required by law to keep data on-premises
- **Privacy-conscious teams** who need mail, files, calendar, and office in one stack
- **MSPs / IT consultants** deploying productivity suites for clients

## What's inside?

| | |
|---|---|
| **IAM / SSO** | [Zitadel](https://zitadel.com/) — Go-native, no JVM, built-in user store (or [Casdoor](https://casdoor.org/) — 128 MB lightweight alternative) |
| **Files** | [OpenCloud](https://opencloud.eu/) — sync, share, collaborate |
| **Office** | [Collabora](https://www.collaboraoffice.com/) — real-time document editing in the browser |
| **Mail** | [Stalwart](https://stalw.art/) — modern Rust SMTP/IMAP server |
| **Groupware** | [SOGo](https://www.sogo.nu/) — webmail, calendar, contacts |
| **Public calendar** | [calrs](https://github.com/olivierlambert/calrs) — self-hosted booking pages for video-consultation slots, backed by a **dedicated** Radicale CalDAV store; public page is free/busy-only |
| **Object storage** | [SeaweedFS](https://github.com/seaweedfs/seaweedfs) — S3-compatible storage for production OpenCloud (optional) |
| **Invoicing** | [Invoice Ninja](https://invoiceninja.com/) — billing & invoicing, OIDC SSO via Zitadel (optional) |
| **Documents** | [Paperless-ngx](https://docs.paperless-ngx.com/) — document management with OCR (optional) |
| **Collaboration** | [CryptPad](https://cryptpad.org/) — collaborative docs (optional) |
| **Chat** | [Synapse](https://matrix.org/) + [Element](https://element.io/) — Matrix messaging (optional) |
| **Notes** | [Impress](https://lasuite.impress/) — collaborative note-taking (optional) |
| **Ticketing** | [Nosdesk](https://nosdesk.com/) — Rust helpdesk: tickets, kanban, knowledge base (optional) |
| **Website** | [crap-cms](https://github.com/dkluhzeb/crap-cms) — lightweight Rust CMS, HTMX admin, embedded SQLite (optional) |
| **Store** | [RaisFast](https://raisfast.com/) — Rust e-commerce: products, cart, orders (optional) |
| **Surveys** | [LimeSurvey](https://www.limesurvey.org/) — multilingual surveys, invitations, CSV/SPSS export (optional) |
| **Workflow** | [Operaton](https://operaton.org/) — community successor of Camunda 7 CE; BPMN 2.0 process engine, DMN decision tables, REST API (optional) |
| **AI** | [llama.cpp](https://github.com/ggml-org/llama.cpp) — local OpenAI-compatible inference, CPU-first (optional) |
| **Database** | PostgreSQL 17 + PgBouncer connection pooling |
| **Cache** | Redis 7 + Memcached 1.6 |
| **Proxy** | Traefik v3 — automatic HTTPS via Let's Encrypt |
| **Portal** | Next.js/React frontend (`portal/web`) in front of the Rust/Axum backend (`portal/`), with server-rendered landing content and a session-walled workplace shell |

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
        Collabora["Collabora<br/>Online office"]
    end

    subgraph Mail ["Mail & Groupware"]
        Stalwart["Stalwart<br/>SMTP / IMAP"]
        SOGo["SOGo<br/>Webmail / Calendar"]
    end

    subgraph Data ["Data Layer"]
        Postgres["PostgreSQL 17<br/>+ PgBouncer"]
        Redis["Redis 7"]
        Memcached["Memcached 1.6"]
        SeaweedFS["SeaweedFS<br/>S3 (optional)"]
    end

    Client -->|"HTTPS"| Traefik
    Traefik --> Portal
    Traefik --> Zitadel
    Traefik --> OpenCloud
    Traefik --> Collabora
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
    style Collabora fill:#0c1626,stroke:#2dd4bf,color:#e3ecff
    style Stalwart fill:#0c1626,stroke:#55a3fb,color:#e3ecff
    style SOGo fill:#0c1626,stroke:#55a3fb,color:#e3ecff
    style Postgres fill:#1a4fae,stroke:#2f7ff2,color:#fff
    style Redis fill:#163d85,stroke:#55a3fb,color:#e3ecff
    style Memcached fill:#163d85,stroke:#55a3fb,color:#e3ecff
    style SeaweedFS fill:#163d85,stroke:#55a3fb,color:#e3ecff
```

### Why Zitadel instead of Keycloak?

| | Keycloak | Zitadel |
|---|---|---|
| **Language** | Java (JVM, ~512 MB base) | Go (binary, ~100 MB) |
| **Startup time** | 30–60 s | 5–10 s |
| **RAM (idle)** | 512 MB+ | 100 MB |
| **External DB** | Required (or embedded H2) | Required (Postgres) |
| **LDAP** | Separate service (OpenLDAP) | Built-in user store |
| **Machine-to-machine** | Separate client config | First-class citizen |
| **Audit logging** | Via extensions | Built-in event log |
| **Multi-tenancy** | Realms (manual) | Organisations (per-tenant) |
| **License** | Apache 2.0 | Apache 2.0 |

Zitadel replaces both Keycloak *and* OpenLDAP in a single container,
halving the service count for the IAM layer.

## Prerequisites

| Requirement | Minimum | Recommended |
|---|---|---|
| **OS** | Linux (Docker required) | Ubuntu 22.04+ / Debian 12+ |
| **Docker** | 24.0+ | 25.0+ |
| **Docker Compose** | v2.20+ | v2.29+ |
| **RAM** | 4 GB (demo) | 8 GB (SOHO) · 24 GB (Small) · 48 GB (Medium) |
| **CPU** | 2 vCPU (demo) | 4–16 vCPU |
| **Disk** | 20 GB SSD | 100 GB–1 TB NVMe |
| **Domain** | One A record | Wildcard or per-service A records |
| **Ports** | 80, 443 open | — |

## Quick Start

Same repository, two ways in:

- **Evaluate in ~2 minutes** — clone, run [`scripts/demo.sh`](#evaluate-in-2-minutes), open
  http://localhost:8080. Random passwords, Zitadel seeded, health summary printed — no config.
- **Install it properly** — clone, [`scripts/init-env.sh`](#1-clone--configure) to generate a
  secure `.env`, build the Paperless fork image + initialize Zitadel on the fresh database
  (steps 2–3 below), `make up PROFILE=…`, add overlays, provision, verify. This is the path
  for a real deployment you own.

> Requirements: Linux with Docker 24+ and Compose v2.20+; 2 vCPU / 4 GB RAM minimum.

### Evaluate in 2 minutes

```bash
git clone https://github.com/tobias-weiss-ai-xr/openSME-compose.git
cd openSME-compose
./scripts/demo.sh          # creates .env, seeds Zitadel, boots, prints credentials
```

- **Portal:** http://localhost:8080
- **Zitadel &amp; OpenCloud** over Traefik TLS (self-signed) — map their names to `127.0.0.1`
  once, then open the HTTPS URLs:
  ```bash
  echo '127.0.0.1 auth.opensme.local cloud.opensme.local' | sudo tee -a /etc/hosts
  # https://auth.opensme.local  ·  https://cloud.opensme.local
  ```

The script waits for the Portal to answer before finishing and prints a per-service
health overview. Needs **2 vCPU / 4 GB RAM**.

> **Quick evaluation login** — after `./scripts/demo.sh --with-demo-users` (or
> `make provision-demo-users`), any seeded demo user works (see
> `bootstrap/demo-users.json`, e.g. `tweiss` / `DemoPass123!`). For handed-out
> evaluations there is also the no-frills account **`testuser` / `eval2026`** —
> its lowercase+digits password is exactly why the seeded Zitadel password
> policy drops the uppercase/symbol requirement (see `idm/zitadel.yml`,
> `ZITADEL_DEFAULTINSTANCE_PASSWORDCOMPLEXITYPOLICY_*`). Production
> deployments should tighten the policy again via the Zitadel Console.
>
> Demo users sign in with their **bare login name** (`testuser`, `tweiss`) or
> their e-mail address — both resolve. (Setup-seeded accounts like
> `zitadel-admin` are org-domain-suffixed instead: use the full
> `zitadel-admin@…` form for those.)

### Manual install

> **TL;DR — the whole proper install, copy & paste** (small tier; annotated steps below):
>
> ```bash
> git clone https://github.com/tobias-weiss-ai-xr/openSME-compose.git && cd openSME-compose
> ./scripts/init-env.sh                       # secure .env — then edit your domains
> make paperless-oidc-image                   # SSO-enabled Paperless fork (skip for soho)
> export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml"
> docker compose run --rm zitadel init
> docker compose run --rm --user 0:0 zitadel setup --masterkeyFile /secrets/masterkey --steps /steps.yaml
> unset COMPOSE_FILE
> make up PROFILE=small                      # core + Zitadel + OpenCloud + Paperless
> ./scripts/provision.sh                     # OIDC clients, demo users, mail rows, seed content
> ./scripts/verify-stack.sh                  # SSO matrix + smoke suite
> ```
>
> For `PROFILE=medium` additionally add `mail/stalwart.yml:mail/sogo.yml:profiles/medium.yml`
> at `up` time (step 4 shows the file sets); for `PROFILE=soho` skip steps 2 and the
> paperless parts of provisioning.

#### 1. Clone &amp; configure

```bash
git clone https://github.com/tobias-weiss-ai-xr/openSME-compose.git
cd openSME-compose
./scripts/init-env.sh   # generate a secure .env — every CHANGEME_* becomes a random value
# Edit .env — set your domains; adjust any passwords to your own policy
```

#### 2. Build the Paperless fork image (small / medium tiers)

The `paperless` profile ships an **OIDC-enabled Paperless-ngx fork** — stock
Paperless cannot do Zitadel SSO. The image is built from this repository and
not published to Docker Hub, so build it once before starting a tier that
includes document management:

```bash
make paperless-oidc-image   # FROM ghcr.io/paperless-ngx/paperless-ngx:3.3.4
                            # + one-line INSTALLED_APPS patch (allauth OIDC)
```

Skip this step for `PROFILE=soho` (no paperless).

#### 3. Initialize Zitadel on a fresh database

`make up` starts Zitadel with `zitadel start`, which expects an **initialized
database** (`system.encryption_keys` et al.). On a fresh volume that means
running init + setup once — the same two commands `scripts/demo.sh` runs
headlessly (they are also idempotent, safe to re-run):

```bash
export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml"
docker compose run --rm zitadel init
docker compose run --rm --user 0:0 zitadel setup --masterkeyFile /secrets/masterkey --steps /steps.yaml
unset COMPOSE_FILE
```

> `--user 0:0` matters on a first-ever run: the fresh machinekey volume is
> root-owned and the distroless Zitadel image runs as uid 1000 — without it
> the PAT files cannot be written.

#### 4. Start core services

```bash
# Via the Makefile (recommended):
make up PROFILE=soho      # 4c/8G — core + Zitadel (7 containers)
make up PROFILE=small     # 8c/24G — core + office + paperless (12 containers)
make up PROFILE=medium    # 16c/48G — core + office + mail + paperless (14 containers)

# Or with plain docker compose:
docker compose up -d      # Portal + Traefik + PostgreSQL + Redis + Memcached
```

> `make up` reads your generated `.env` when present and falls back to the template
> otherwise — after `init-env.sh` nothing else is required to boot a real stack.

#### 5. Add features (overlays)

```bash
# Core + IAM + file sync + online office
export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml"
docker compose up -d

# Full stack (add mail + groupware)
export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml:mail/stalwart.yml:mail/sogo.yml"
docker compose up -d

# With optional services (profiles)
docker compose --profile invoice --profile paperless up -d   # Invoicing + document management
#   (paperless needs the fork image built once: make paperless-oidc-image)
docker compose --profile chat --profile element up -d        # Matrix chat
docker compose --profile collab up -d                       # CryptPad
docker compose --profile notes up -d                        # Collaborative notes
docker compose --profile surveys up -d                      # LimeSurvey surveys
```

> **OIDC-backed overlays need their client registered before first boot.**
> Notes, Synapse, Ticketing, SOGo, Paperless and Operaton each interpolate an
> OIDC client secret from `.env` — that secret only exists after Zitadel has
> minted it. The fail-fast contract rejects booting such an overlay before
> its client is registered:
>
> ```bash
> # boot core + IdP first, mint the client, then bring up the overlay:
> make up PROFILE=soho
> ./scripts/provision.sh --components oidc     # writes *_OIDC_CLIENT_SECRET into .env
> docker compose --profile notes up -d         # now the secret interpolates
> ```
>
> (`scripts/demo.sh` and the tier profiles wire this ordering for their
> included services automatically.)

### Bootstrap, provision &amp; deprovision (lifecycle tooling)

The suite ships three orchestration entry points that bundle the piecemeal
scripts (`init-env.sh`, `zitadel-client.sh`, `provision-demo-users.sh`,
`bpmn-deploy.sh`, `survey-deploy.sh`) into one lifecycle:

```bash
# 1) GREENFIELD — bring up EVERY service, then provision everything:
./scripts/bootstrap.sh          # env → make up-all → surveys overlay → provision.sh
#    --force-env        regenerate .env with fresh random secrets
#    --no-surveys       skip the LimeSurvey overlay
#    --no-provision     bring the stack up only
#    --verify           run scripts/verify-stack.sh after provisioning (default off)
#    --preflight        host/stack fail-fast checks first (default on; --skip-preflight)
#    --resume           skip steps already finished (.bootstrap-state checkpoints)
#    --dry-run          print the plan, change nothing
#    (or: make bootstrap-all)

# 2) PROVISION — idempotent, safe to re-run on a running stack:
./scripts/provision.sh                                   # all components
./scripts/provision.sh --components oidc,users           # subset
./scripts/provision.sh --skip-bpmn --skip-surveys        # minus some
#    OIDC clients (opencloud/portal/notes/synapse/ticketing/sogo), demo users,
#    mail rows, BPMN processes, example LimeSurvey — skips slices not running.
#    (or: make provision)

# 3) DEPROVISION — reverse the provisioning, in dependency order:
./scripts/deprovision.sh                  # state only: survey, BPMN, users,
#                                         #   OIDC clients + .env keys removed
./scripts/deprovision.sh --data           # full teardown: + docker compose down -v
#                                         #   (containers + ALL volumes destroyed,
#                                         #    guarded by a confirmation)
./scripts/deprovision.sh --dry-run        # print the plan, change nothing
#    (or: make deprovision)
```

Individual removal primitives are also exposed directly:

| Tool | Purpose |
|------|---------|
| `scripts/zitadel-client.sh --list` | enumerate every registered OIDC client |
| `scripts/zitadel-client.sh --remove --app <name>` | delete one client + scrub its `.env` keys |
| `bootstrap/bpmn-deploy.sh --undeploy all` | undeploy seed BPMN deployments (cascade) |
| `bootstrap/survey-deploy.sh --delete` | delete the seeded example survey + response table |
| `scripts/deprovision.sh --data` | everything above + `down -v` (full teardown) |

`provision.sh` / `deprovision.sh` are inverse-idempotent: re-running either is
safe, and each reports what it skipped and why (stack slice not running).

> **Teardown & verification depend on the Traefik edge.** Provisioning,
> deprovisioning and `./scripts/verify-stack.sh` all talk to the IdP (and the
> SSO vhosts) through `https://<ZITADEL_DOMAIN>` — resolved to `127.0.0.1:443`
> for `*.local` hosts, i.e. they assume **this stack's Traefik owns ports
> 80/443**. On hosts where another web server owns those ports (co-existing
> stacks, edge-less test boxes), OIDC reversal is skipped with a warning and
> the SSO checks report unreachable — the containers themselves stay healthy.
> `make down-volumes` is tier-aware: pass the `PROFILE=` the stack was started
> with (default `soho`), otherwise services of other tiers survive as orphans.

## Hardware Tiers

All tiers run the **same Compose stack** — scale vertically, no config changes.

| Tier | Users | vCPU | RAM | Storage | Services | Reference |
|---|---|---|---|---|---|---|
| **SOHO** | 1–5 | 4 | 8 GB | 120 GB SSD | Core + Zitadel | Hetzner CX22 |
| **Small** | 10–25 | 8 | 24 GB | 480 GB SSD | Core + Zitadel + OpenCloud + Paperless | Hetzner CX32 |
| **Medium** | 40–60 | 16 | 48 GB | 960 GB SSD | Core + all services | Hetzner CX42 |
| **Enterprise** | 500+ | Individual | | | Consulting for sizing available | |

Sizing help for the top end is part of the [consulting offer](#professional-services--we-help-you-help-yourself) — the software itself has no user cap.

### ARM64 / Raspberry Pi

The stack is ARM-ready at the image level: every first-party and upstream image
in the compose universe publishes `linux/arm64`, and the locally-built images
derive from multi-arch bases, so they build natively on the Pi.

**Verified against the published image manifests** (architecture lists checked
per tag):

| Image | arm64 |
|---|---|
| Zitadel `v4.20.7` + login v2 UI, OpenCloud `8.0.1`, Traefik, Postgres, Redis, Memcached, pgbouncer | ✅ |
| Operaton `2.1.5`, Casdoor, Stalwart, SOGo (`salvoxia` and mailcow), Synapse, Element, Gotenberg, Tika, CryptPad, SeaweedFS, LimeSurvey, Collabora, ofelia, Prometheus, rclone | ✅ |
| Ollama, `llama.cpp` server, `lasuite/impress*`, mailcow (dovecot / sogo / rspamd / phpfpm / …) | ✅ |
| Paperless upstream `3.3.4` (base of `images/paperless-oidc/Dockerfile`), Invoice Ninja `5` (base of `invoiceninja-pg`), portal build stages (`rust:slim` → `distroless/cc`) | ✅ |

**What runs out of the box.** `./scripts/demo.sh` on a Raspberry Pi 5 (or
Pi 4 / 8 GB) boots the default demo stack unchanged: Traefik, Postgres,
pgbouncer, Redis, Memcached, the Zitadel IdP + login UI, OpenCloud, and the
Rust portal (built natively — the first `cargo build` takes ~10–20 min on the
Pi, then it's cached). The demo serves `.local` domains behind the stack's own
Traefik (HTTP only), so it needs no public IP or TLS. `.env` generation is
arch-agnostic — `demo.sh` writes random secrets and the required-var
placeholders exactly as on x86.

**Locally-built images build natively on ARM** (nothing amd64-specific):

- `invoiceninja-pg:5` (`services/invoice-ninja`) — FROM the arm64-capable
  Invoice Ninja image, adds the pgsql driver
- `raisfast:0.4.2` (`services/store`) — pulls RaisFast's static musl `aarch64`
  release via the `${RAISFAST_ARCH}` build arg
- `opensme/paperless-ngx:3.3.4-oidc` (`images/paperless-oidc/Dockerfile`) —
  upstream + one allauth `INSTALLED_APPS` line, CA bundle concat; arch-neutral
  (build once, needs the `lab-ca` named context)
- portal (`portal/Dockerfile`), dev-agent / predictive-agent / taskfleet
  (in-repo contexts under `monitoring/`)
- **NosDesk ticketing** (`make nosdesk-image` or `scripts/build-nosdesk.sh`) —
  the published `ghcr.io/nosdesk/nosdesk` release is **amd64-only**, but
  upstream's Dockerfile is arm64-aware (pdfium case + multi-arch stage
  bases), so we build it from the pinned upstream tag; point
  `NOSDESK_IMAGE` at the result in `.env` (BSL 1.1 — self-hosting is
  permitted, review before offering ticketing as a paid service). When
  building from a host behind a forward proxy (e.g. a `docker-container`
  buildx worker whose driver env covers registry pulls only), the script
  forwards any `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY` set in your shell as
  build-args so `RUN` steps (`apt-get`, `cargo`, `npm`) can reach the network:
  `http_proxy=... https_proxy=... no_proxy=... scripts/build-nosdesk.sh`

**Hardware guidance.** Pi 5 (8–16 GB) is the comfortable baseline; Pi 4 / 8 GB
works for the demo tier. Boot from a USB3 SSD — Postgres + Zitadel churn wears
out SD cards and throttles I/O. Use 64-bit Raspberry Pi OS / Debian / Ubuntu
arm64 with Docker Engine.

**Caveats.** CI (GitHub Actions, amd64) only *boots* the demo stack — the ARM
claim above is manifest-verified per image plus native builds, so give the
first `demo.sh` pass on the Pi a manual run. Heavy optional profiles scale
down: Operaton (JVM) wants heap tuning on 8 GB, Synapse is memory-hungry, and
local LLMs are best kept to ~7B Q4 on a Pi 5 (a few tok/s).
The perf-budget gates in
`tests/run.py --static` are tier-relative, not arch-relative — no ARM-specific
configuration to change.

## Performance & Efficiency

Sized, tuned and *enforced* for each tier — reservations-first budgeting,
universal log caps and healthchecks, hardened defaults, and a live benchmark
harness. See [docs/PERFORMANCE.md](docs/PERFORMANCE.md) for tuning rationale
and [docs/perf/](docs/perf/) for numbers, the per-tier “what may run” matrix
and the benchmark protocol.

```bash
make perf-check                    # static budget + invariant gate (in CI)
make bench                         # live memory + latency benchmark → docs/perf/
make logs-size                     # per-container JSON log footprint
make prune                         # docker system prune (keeps volumes, 72h)
```

| Tier | Σ reservations (vCPU / RAM) | Budget |
|------|------------------------------|--------|
| soho  | ~1.6c / ~0.8G  | 6G  |
| small | ~4.3c / ~3.4G  | 20G |
| medium| ~8.1c / ~8.0G  | 40G |

CI fails on regressions: missing resource limits, no log rotation, no
healthcheck, or a tier over its reservation budget (`tests/run.py --static`).

## Overlay System

Each feature is a separate Docker Compose file. Combine via `COMPOSE_FILE`:

| Overlay | Services | Domain | When to add |
|---|---|---|---|
| `docker-compose.yml` | Portal, Traefik, PostgreSQL, Redis, Memcached | `portal.*` | Always (core) |
| `idm/zitadel.yml` | Zitadel (IAM/SSO) | `auth.*` | For SSO / IAM (default) |
| `idm/casdoor.yml` | Casdoor (lightweight IAM) | `auth.*` | Alternative IAM (128 MB) |
| `opencloud/opencloud.yml` | OpenCloud + Collabora | `cloud.*`, `collabora.*` | For file sync & office |
| `opencloud/minio.yml` | SeaweedFS (S3 storage) | `minio.*` | For production (not needed for `ocis` storage) |
| `mail/stalwart.yml` | Stalwart Mail Server | `mail.*` | Default mail backend (`MAIL_BACKEND=stalwart`) |
| `mail/sogo.yml` | SOGo Groupware | `webmail.*` | Default mail backend (`MAIL_BACKEND=stalwart`) |
| `mail/mailcow-dockerized` (submodule) | Full mailcow stack (mail + groupware) | `mail.*` | **Alternative** backend (`MAIL_BACKEND=mailcow`) — strict XOR, see below |
| `services/invoice-ninja.yml` | Invoice Ninja | `invoices.*` | For invoicing (`--profile invoice`); OIDC SSO via `scripts/zitadel-client.sh --app invoiceninja` |
| `services/paperless.yml` | Paperless-ngx + Gotenberg + Tika | `paperless.*` | For document management (`--profile paperless`) |
| `services/cryptpad.yml` | CryptPad | `pad.*` | For collaborative docs (`--profile collab`) |
| `services/synapse.yml` | Synapse (Matrix) | `matrix.*` | For chat (`--profile chat`) |
| `services/element.yml` | Element-Web | `element.*` | For Matrix client (`--profile element`) |
| `services/notes.yml` | Notes/Impress + Y-Provider | `notes.*` | For collaborative notes (`--profile notes`) |
| `services/intercom-broker.yml` | Internal OIDC API broker (BFF) | — | For AI/app integration (`--profile broker`) |
| `services/ticketing.yml` | Nosdesk (helpdesk) | `help.*` | For tickets & KB (`--profile ticketing`) |
| `services/cms.yml` | crap-cms (website CMS) | `www.*` | For public website (`--profile cms`) |
| `services/store.yml` | RaisFast (e-commerce) | `shop.*` | For storefront (`--profile store`) |
| `services/ai.yml` | llama.cpp server (AI backend) | `ai.*` | For local AI (`--profile ai`) |
| `services/camunda.yml` | Operaton (BPMN workflow) | `bpm.*` | For process automation (`--profile camunda`) |
| `services/limesurvey.yml` | LimeSurvey + cloud-sync sidecar | `surveys.*` | For surveys (`--profile surveys`) |
| `typesetting/typst-render.yml` | Typst PDF render sidecar | — | Manual overlay (not in any profile) — `COMPOSE_FILE=…:typesetting/typst-render.yml` |
| `profiles/soho.yml` | (resource overrides) | — | SOHO tier (4c/8G) |
| `profiles/small.yml` | (resource overrides) | — | Small tier (8c/24G) |
| `profiles/medium.yml` | (resource overrides) | — | Medium tier (16c/48G) |
| `profiles/demo.dev.yml` | (overrides) | — | For demo / dev (low resources) |
| `profiles/demo.live.yml` | (overrides) | — | Public demo with Traefik |
| `profiles/demo.coexist.yml` | (overrides) | — | Piggyback existing Traefik |
| `monitoring/dev-agent.yml` | dev-agent | — | Reactive container health (LLM) |
| `monitoring/predictive-agent.yml` | predictive-agent | — | Predictive health (Kalman/Markov) |
| `monitoring/ollama.yml` | Ollama | — | Local LLM for agents |
| `monitoring/taskfleet.yml` | taskfleet | — | Parallel LLM task orchestration |

### Mail backend switch — Stalwart ↔ mailcow (strict XOR)

The stack runs **one mail backend at a time**, selected with
`MAIL_BACKEND=stalwart|mailcow` in `.env` (default `stalwart`). The two are
**strictly exclusive** — both would fight over `mail.*` on the Traefik edge
and the SMTP/IMAP host ports — so the boot paths guard the switch:
`make up` and `scripts/mailcow.sh` refuse a conflicting combination
(pinned by `tests/00-static/check_mail_backend.py`).

| | Stalwart + SOGo (default) | mailcow (submodule) |
|---|---|---|
| **What you get** | SMTP/IMAP (Stalwart, Rust) + webmail/calendar (SOGo) | Full mailcow: Dovecot/Postfix/Rspamd/SOGo + admin UI |
| **Footprint** | ~200 MB | ~2 GB extra RAM (demo-lean: ClamAV / full-text off) |
| **License** | Apache-2.0 tree (upstreams in their own licenses) | GPL-3.0 tree (vendored submodule, nothing copied in) |
| **Admin surface** | Stalwart config + SOGo | mailcow web admin (through the edge) |
| **When to choose** | Lean default, minimal moving parts | Batteries-included admin UI, full-featured |

```bash
# Default backend (stalwart) — plain overlays, see "Add features (overlays)"
export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml:mail/stalwart.yml:mail/sogo.yml"
docker compose up -d

# mailcow — switch, then drive the submodule via the make targets
# .env:  MAIL_BACKEND=mailcow
git submodule update --init mail/mailcow-dockerized
make mailcow-up            # renders conf, boots, wires Traefik (scripts/mailcow.sh up)
make mailcow-status        # health overview
make mailcow-down          # stops + unwires — core untouched
make mailcow-purge         # ... and destroys the mail volumes (⚠ data loss)

# back to the default backend (requires MAIL_BACKEND=stalwart or unset)
export COMPOSE_FILE="docker-compose.yml:idm/zitadel.yml:opencloud/opencloud.yml:mail/stalwart.yml:mail/sogo.yml"
docker compose up -d
```

TLS stays at the openSME Traefik; mailcow's own ACME is disabled and the
UI is only reachable through the edge. Secrets live in the gitignored
`mail/mailcow.conf` (rendered from `.env`). On hosts booted with
`ipv6.disable=1` the wrapper automatically patches mailcow's dual-stack
listeners to IPv4. mailcow boots its own dedicated E2E job in CI
(`.github/workflows/mailcow.yml`) and the delivery-round-trip journey
`tests/05-e2e/mailcow_journey.py`.

**Webmail login is federated to the IdP (webmail SSO).** SOGo runs
`SOGoAuthenticationType = openid` (see `mail/sogo/sogo.conf.template`): an
unauthenticated `/SOGo/` redirects to Zitadel's authorize endpoint, the
session comes back through the OIDC callback, and mail itself authenticates
per-request with XOAUTH2 — Stalwart's default directory is the OIDC one, so
the demo password is refused on the mail ports and only an access token the
IdP validated works. Stalwart auto-provisions the principal on first login
(role `user`); the only thing provisioning writes is the `sogo.mail_users`
row for the DAV/Basic surface (plus deleting legacy principals whose bare
names would collide with the auto-provision unique index):

```bash
make provision-mail-users   # IdP accounts + sogo.mail_users rows (DAV/Basic)
```

For ≤500 users that keeps a directory daemon out of the stack (no LDAP);
Zitadel stays the IdP for the whole stack. The contract is enforced end to
end by `tests/05-e2e/webmail.py` (CI job `mail`) and `run.py`'s
`section_sogo_sso` (FAIL on a local login): the SSO redirect shape, the
Session-API login + callback (one cookie jar — SOGo binds the OIDC state to
the redirect session), the identity contract `<user>@<domain>` (Zitadel
email claim = `sogo.mail_users.c_uid` = Stalwart principal = IMAP/SMTP
login), the authenticated app shell with all its assets, then a message
submitted on 587 with an XOAUTH2 access token (STARTTLS required) that must
arrive in the INBOX over IMAP XOAUTH2 — and DAV calendar/contacts over HTTP
Basic, the one place the provisioned password still authenticates.

### Docker Compose file order

Files are merged left-to-right — **last file wins** for maps. Always order:

```
base → overlays → profile
```

Example:
```
docker compose \
  -f docker-compose.yml \
  -f idm/zitadel.yml \
  -f opencloud/opencloud.yml \
  -f opencloud/minio.yml \
  -f mail/stalwart.yml \
  -f mail/sogo.yml \
  -f monitoring/ollama.yml \
  -f monitoring/dev-agent.yml \
  up -d
```

## Project Structure

```
openSME-compose/
├── docker-compose.yml          # Core: Traefik, PostgreSQL, Redis, Memcached, Portal, Public Calendar (calrs + Radicale)
├── .env.example                # All configuration variables
├── Makefile                    # Test pyramid + tier-based deployment
├── traefik/
│   └── dynamic.yml             # Static Traefik config (middlewares, dashboard basics)
├── idm/
│   ├── zitadel.yml             # Overlay: Zitadel (IAM/SSO, replaces Keycloak + LDAP)
│   ├── casdoor.yml             # Overlay: Casdoor (lightweight IAM, 128 MB)
│   └── casdoor-config/         # Casdoor config template
├── opencloud/
│   ├── opencloud.yml           # Overlay: OpenCloud + Collabora (files & office)
│   ├── minio.yml              # Overlay: SeaweedFS S3 storage (alias `minio`)
│   └── opencloud-entrypoint.sh  # Auto-init on first run
├── mail/
│   ├── stalwart.yml            # Overlay: Stalwart mail server
│   └── sogo.yml                # Overlay: SOGo groupware (webmail/calendar)
├── services/                   # Optional service overlays
│   ├── invoice-ninja.yml       # Overlay: Invoice Ninja (--profile invoice)
│   ├── invoice-ninja/          # Invoice Ninja nginx sidecar config
│   ├── paperless.yml           # Overlay: Paperless-ngx + Gotenberg + Tika
│   ├── cryptpad.yml            # Overlay: CryptPad (--profile collab)
│   ├── synapse.yml             # Overlay: Synapse Matrix chat (--profile chat)
│   ├── element.yml             # Overlay: Element-Web (--profile element)
│   ├── notes.yml               # Overlay: Notes/Impress + Y-Provider (--profile notes)
│   ├── camunda.yml             # Overlay: Operaton BPMN engine (--profile camunda)
│   ├── ticketing.yml           # Overlay: Nosdesk helpdesk (--profile ticketing)
│   ├── cms.yml                 # Overlay: crap-cms website (--profile cms)
│   ├── store.yml               # Overlay: RaisFast e-commerce (--profile store)
│   ├── ai.yml                  # Overlay: llama.cpp AI backend (--profile ai)
│   ├── limesurvey.yml          # Overlay: LimeSurvey surveys (--profile surveys)
│   ├── calendar.yml            # [deprecated shim] adopted into docker-compose.yml — empty compat file (1 of 1)
│   ├── synapse-setup.sh        # Synapse homeserver.yaml generator (POSIX-sh)
│   └── cryptpad-config/        # CryptPad configuration
├── monitoring/
│   ├── dev-agent.yml           # Overlay: Reactive container health (LLM analysis)
│   ├── predictive-agent.yml    # Overlay: Predictive health (Kalman/Markov/Bayes)
│   ├── ollama.yml              # Overlay: Local LLM backend for agents
│   ├── taskfleet.yml           # Overlay: Parallel LLM task orchestration
│   ├── grafana/
│   │   └── opensme-dashboard.json  # Optional Grafana dashboard for your own Grafana
│   └── nix/                    # Nix image build definitions (flake.nix + 3 images)
│       ├── flake.nix            # Nix flake: `nix build .#dev-agent .#predictive-agent .#taskfleet`
│       ├── dev-agent.nix        # dev-agent image (Python 3, Docker CLI)
│       ├── predictive-agent.nix # predictive-agent image (Python 3, Docker CLI)
│       ├── taskfleet.nix        # taskfleet image (bash, jq, git, Docker, Node.js)
│       ├── dev-agent-files/     # dev-agent Python source + entrypoint/healthcheck
│       ├── predictive-agent/    # predictive_agent Python package + Docker collector
│       └── taskfleet-files/     # taskfleet orchestrator.sh, lib/, prompts/, config/
├── profiles/
│   ├── soho.yml                # Tier: SOHO (4c/8G, core only)
│   ├── small.yml               # Tier: Small (8c/24G, core + office + paperless)
│   ├── medium.yml              # Tier: Medium (16c/48G, all services)
│   ├── demo.dev.yml           # Profile: minimal resources for demo/dev
│   ├── demo.live.yml          # Profile: public demo with Traefik
│   └── demo.coexist.yml       # Profile: piggyback existing Traefik
├── portal/                     # Rust/Axum portal (service directory)
│   ├── Cargo.toml
│   ├── Dockerfile
│   └── src/
│       ├── main.rs            # Axum router, service cards, SSO wiring
│       ├── app.js             # Frontend (HTMX + hyperscript)
│       ├── feeds.rs           # RSS feed aggregator
│       ├── intercom.rs        # Internal notes with cloud attachment metadata
│       ├── polls.rs           # Polls / "Umfragen" tab
│       └── logout.rs          # OIDC logout + session teardown
├── nix/                        # Nix flake: reproducible stack images
│   ├── flake.nix               # Flake building the nix-owned images (build from nix/)
│   ├── opencloud.nix           # opencloud:9.1.0-nix-flake (upstream release binary)
│   ├── vc-room.nix             # vc-room:1.0.0 (Flask + vendored LiveKit SDK)
│   ├── portal.nix              # portal:0.1.0 (Rust opensme-portal)
│   ├── calrs.nix               # calrs:1.6.0-openSME (upstream v1.6.0 + local patches)
│   └── README.md               # Packages, build/load commands, caveats
├── scripts/
│   ├── init-env.sh           # Generate working .env (random secrets)
│   ├── start.sh               # Start stack (core + zitadel + opencloud)
│   ├── stop.sh                # Stop all opensme containers
│   ├── demo.sh                # One-command demo with random passwords
│   ├── demo-live.sh           # Deploy to server with Let's Encrypt
│   ├── backup.sh              # Backup PostgreSQL + Traefik + volumes
│   ├── restore.sh             # Restore from backup
│   ├── zitadel-client.sh      # Idempotent Zitadel OIDC provisioning (--app opencloud|notes|synapse)
│   ├── verify-backup.sh       # Verify a backup set: structure + AES-encrypted archives
│   ├── compliance.py          # Runs the static suite, emits timestamped compliance reports
│   ├── mailcow.sh             # Drive the mailcow mail backend (requires MAIL_BACKEND=mailcow)
│   ├── upgrade.sh             # Helm-free rolling upgrade with pre-flight checks (make upgrade)
│   ├── pin-images.sh          # Resolve image tags to sha256 digests → manifests/pinned-images.env
│   ├── rotate-backups.sh      # Prune old off-site backups via rclone (retention policy)
│   ├── calendar-setup.sh      # Idempotent calendar bootstrap (Radicale htpasswd, calrs admin, CalDAV source, VC event type)
│   └── provision-demo-users.sh # Provision 13 demo users across Zitadel, Operaton, Synapse, Paperless, Stalwart (--component, idempotent)
├── contracts/                  # Integration contracts (parsed by tests/02-contracts/)
│   ├── README.md               # Contract format + rule types
│   ├── tiles.yml               # Portal service tiles
│   ├── interop.yml             # Cross-service integration rules
│   ├── ports.yml               # No unintended host port exposure
│   ├── networks.yml            # Everything on opensme-net, no host network
│   ├── health.yml              # Healthchecks + log caps
│   ├── security.yml            # Secrets, TLS, Traefik rules, isolation
│   ├── env.yml                 # Every compose var exists in .env.example
│   ├── agents.yml              # Agent guardrails (read-only socket, consent)
│   └── knowledge.yml           # Runbook KB ↔ knowledge spec parity
├── specs/                      # Per-service compose specs (checked by test layer 1)
├── manifests/
│   └── pinned-images.env.example  # Digest pins emitted by scripts/pin-images.sh (the generated file is gitignored)
├── internal/                   # dev-maintenance-bot (Go): observe → match → act (with consent)
│   ├── api/                    # HTTP API + LLM budget/privacy guards
│   ├── checker/                # Container symptom checks (read-only Docker socket)
│   ├── config/                 # Env-driven configuration
│   ├── healer/                 # Consent-gated remediation actions
│   └── knowledge/              # Embedded runbook KB matcher
├── bootstrap/                  # Seed data + demo content for fresh deployments
│   ├── bpmn/                   # Deployable BPMN processes (invoice approval, vacation request)
│   ├── seed-content/           # Readable seed docs (onboarding, charter, decision records)
│   ├── bpmn-deploy.sh          # Deploy BPMN to Operaton (idempotent; docker exec or BPM_URL)
│   ├── survey-deploy.sh        # Provision the example LimeSurvey survey (idempotent)
│   └── demo-users.json         # 13 demo users used by provision-demo-users.sh
├── postgres-init/
│   ├── 00-create-databases.sql # Auto-creates the per-service databases on first start
│   └── 01-create-users.sh      # Per-service database roles + grants
├── opensme-knowledge/           # Structured knowledge for AI agents (RAG)
│   ├── CONTRIBUTING.md         # Knowledge contribution guidelines
│   ├── README.md              # Knowledge base overview
│   ├── common.json            # Common openSME terminology
│   ├── invoice-ninja.json     # Invoice Ninja knowledge
│   ├── opencloud.json         # OpenCloud/S3 knowledge
│   ├── operaton.json          # Operaton/BPMN knowledge
│   ├── paperless.json         # Paperless-ngx knowledge
│   ├── postgres.json          # PostgreSQL knowledge
│   ├── sogo.json              # SOGo groupware knowledge
│   ├── stalwart.json          # Stalwart mail server knowledge
│   ├── traefik.json           # Traefik reverse proxy knowledge
│   └── zitadel.json           # Zitadel IdP knowledge
├── openspec/                    # OpenSpec spec-driven development
│   ├── config.yaml             # OpenSpec config + project context
│   ├── specs/                  # Living capability specs (one directory per capability)
│   │   ├── bpm-engine/spec.md
│   │   ├── agent-*/spec.md      # assistant, feedback, guardrails, knowledge, saga, self-maintenance
│   │   ├── dev-agent*/spec.md   # dev-agent, compose, extensions, knowledge, privacy
│   │   ├── perf-*/spec.md       # bench, boot, budgets, ops, tuning
│   │   ├── portal-catalog/spec.md
│   │   └── sme-interoperability/spec.md
│   └── changes/                # Change proposals; completed ones under changes/archive/
├── tests/                       # Automated test pyramid (layers 0-6)
│   ├── 00-static/              # Layer 0: stack-free contract checks + secrets
│   ├── 01-specs/               # Layer 1: spec compliance (schema + image pins)
│   ├── 02-contracts/           # Layer 2: contract validation (networks, ports, security)
│   ├── 03-smoke/               # Layer 3: multi-service smoke tests
│   ├── 04-integration/         # Layer 4: integration (resilience, backup, exposure...)
│   ├── 05-e2e/                # Layer 5: end-to-end journeys + SSO flows
│   ├── 06-security/           # Layer 6: access scan + SSRF/attack surface
│   ├── 07-bench/              # (optional) live-host benchmarks
│   ├── 08-k8s/                 # (optional) Kubernetes cluster validation
│   ├── conftest.py            # Shared test fixtures + Result helper
│   ├── README.md              # Test pyramid documentation
│   ├── requirements.txt       # Test dependencies
│   └── run.py                 # layered test runner
└── docs/                       # Operator + architecture docs (index: docs/README.md)
    ├── README.md               # Documentation index — start here
    ├── ARC42.md                # Architecture (arc42 outline)
    ├── PERFORMANCE.md          # Per-tier tuning, budgets, benchmark protocol
    ├── perf/                   # Measured baselines, benchmark runs, perf README
    ├── E2E-JOURNEYS.md         # Epics, user stories and the e2e tests that prove them
    ├── AGENTIC-AI.md           # Sagas → epics → stories → specs → contracts → tests
    ├── COMPLIANCE.md           # Compliance posture + generated evidence
    ├── VALIDATION.md           # Test layers, CI gates, release checklist
    ├── ROADMAP.md              # Current scope, in-flight work, backlog
    ├── UPGRADE.md              # Helm-free upgrade procedure
    ├── backup-restore.md       # Encrypted backups, S3 upload, restore
    ├── rotate-backups.md       # Off-site retention via rclone
    ├── pin-images.md           # Digest-pinned image manifests
    ├── audits/                 # Audits of the agentic components
    ├── superpowers/            # Design notes from the pi superpowers workflow
    └── assets/teaser.svg
```

## Development

The Portal is a Rust application using [Axum](https://axum.rs/). It provides the landing page, ⌘K fast-switch, optional service cards, AI assistant, RSS feeds, and a built-in intercom for short internal notes with cloud-attachment metadata (in-memory store, capped at 50 messages). Each note carries a severity `kind` — `note` (the default, plain list entry) or `info`/`warn`, which render as INFO/WARN banners in both the SSR view and the JS client. The client shows an unread badge ("N neu") on the Notizen tab, tracked purely per browser via `localStorage` (last-read message id — no server-side read-state). Any signed-in member can moderate: `DELETE /api/intercom/{id}` removes a note (204 on success, 404 for unknown ids).

The portal also runs a **cloud-files bridge**: a server-side WebDAV/OCS client to OpenCloud (`CLOUD_WEBDAV_*` below) exposed as session-gated `/api/cloud/*` endpoints and a `/files` picker page (browse, upload, mkdir, delete, select). Because the portal holds the one cloud machine account, every app — intercom's "☝️ ☁️ aus der Cloud" attach button, polls attachments, anything future — reaches the cloud through the same signed-in session instead of each shipping its own credentials.

```bash
cd portal
cargo run
# → Portal listening on 0.0.0.0:8080
```

Environment variables for local development:

| Variable | Default | Purpose |
|---|---|---|
| `IDP_URL` | *(empty — card hidden)* | Zitadel link on landing page |
| `OPENCLOUD_URL` | `https://cloud.opensme.graphwiz.ai` | OpenCloud link |
| `MAIL_URL` | *(empty — card hidden)* | Webmail link |
| `PORTAL_HTTPS_PROXY` | *(empty — direct egress)* | HTTP CONNECT proxy for the portal's outbound feed fetches — only for egress-restricted hosts (e.g. OpenVZ without working MASQUERADE): point at a local proxy reachable from the docker bridges |
| `INTERCOM_ATTACHMENT_HOSTS` | `cloud.<OPENSME_DOMAIN>`, `webmail.<OPENSME_DOMAIN>`, host of `OPENCLOUD_URL`, host of `SOGO6_DOMAIN` | Comma-separated allowlist of hosts for intercom attachment URLs (attachment URLs outside this list are rejected with 400). When unset, **all** derived defaults above are accepted — including the SOGo6 WebDAV cloud storage hosts (`webmail.<OPENSME_DOMAIN>` plus whatever `SOGO6_DOMAIN` points at), so notes can link files like `https://webmail.<OPENSME_DOMAIN>/SOGo/dav/…`. When set, the env value replaces the derived defaults entirely |
| `SOGO6_DOMAIN` | *(empty — no extra host)* | SOGo6 webmail origin (e.g. `https://webmail.home.opensme.graphwiz.ai`, scheme optional) — its host joins the intercom attachment-allowlist defaults above so SOGo6 WebDAV cloud-storage links stay shareable; no other effect on the portal |
| `CLOUD_WEBDAV_URL` | *(empty — bridge off)* | WebDAV base collection for the cloud-files bridge (`/api/cloud/*`, `/files`) **and** polls attachment uploads. Point at the internal OpenCloud hostname, e.g. `http://opensme-opencloud:9200/remote.php/dav/files/<bot>` where `<bot>` is the basic-auth machine user (see `opencloud/opencloud.yml`). Paths/names given to the API are relative to this base — the portal's encoder builds the absolute DAV URLs, callers never write `remote.php/...` text. All three `CLOUD_WEBDAV_*` values must be set and non-blank; without them the bridge endpoints answer 503 and the `/files` page shows an empty listing with a "not configured" notice |
| `CLOUD_WEBDAV_USER` | *(empty — bridge off)* | Machine-user name for WebDAV basic auth against `CLOUD_WEBDAV_URL` (the same account polls use) |
| `CLOUD_WEBDAV_PASS` | *(empty — bridge off)* | Password / app token for the WebDAV machine user — held in memory only, redacted in `Debug` output, never logged |
| `CLOUD_SHARE_URL` | *derived from `CLOUD_WEBDAV_URL`* | Overrides the OCS shares endpoint used to mint public read-only share links (picker SELECT, polls attachments). Default derivation keeps the DAV host's `scheme://authority` and appends `/ocs/v2.php/apps/files_sharing/api/v1/shares` — set this only when the OCS API lives at a different origin than the DAV endpoint |
| `INTERCOM_ALLOW_HTTP` | `false` | Dev mode: allow http:// attachment URLs — NEVER enable in production (SSRF risk) |

Intercom API (all routes session-gated): `GET /api/intercom` lists messages,
`POST /api/intercom` creates one from JSON `{text, kind?, attachment_url?}` —
`kind` is optional and must be `note` (default when omitted), `info` or `warn`
(anything else → 400), and `DELETE /api/intercom/{id}` deletes a message
(204 on success, 404 for unknown ids).

Cloud files bridge — all routes session-gated (anonymous → 401 from the
session firewall before any handler runs; `CLOUD_WEBDAV_*` unset → 503;
relative paths/names are validated offline first, so bad input → 400 before
any network call — no `..`, absolute paths or multi-segment names):

| Route | Purpose |
|---|---|
| `GET /api/cloud/files?path=<dir>` | Depth:1 WebDAV listing, dirs first (blank `path` = the DAV base collection itself) |
| `POST /api/cloud/files?path=<dir>&name=<n>` | mkdir (409 when it already exists) |
| `PUT /api/cloud/files?path=<dir>&name=<n>` | raw-body upload — no multipart, body is the bytes, `Content-Type` is forwarded (blank `path` = root) |
| `GET /api/cloud/file?path=<file>` | binary download (content-type from the file) |
| `DELETE /api/cloud/file?path=<file>` | delete (204 on success, 404 unknown) |
| `POST /api/cloud/share?path=<file>` | mint a public read-only OCS share link → `201 {url}` |

The `/files` page is the bridge's UI (session-gated too): SSR first paint
lists the current directory server-side, so no-JS browsing and downloads
work; app.js then re-pulls the list through the bridge and adds upload,
mkdir and delete. Deep-linkable: the full state (`?path=…`, `?picker=1`)
lives in the URL, so reload/back/forward just work. In `?picker=1` mode the
SELECT button becomes a cross-tab handback: the picker mints a share link
(`POST /api/cloud/share`), writes its URL into
`localStorage['cloudPickResult']` (same origin) and closes the tab. The
opener — the intercom card's "☝️ ☁️ aus der Cloud" button — consumes the key
via the `storage`/`focus` events, fills the attachment field and removes the
key (it also clears the key before opening, so a stale pick can never leak
into a new one). If OCS share minting fails, SELECT falls back to handing
back the same-origin `/api/cloud/file?path=…` download URL.

Domain, service-card, announcement and AI variables are documented once, in
[Configuration](#configuration) — that table is the single source of truth.

### Code quality

The CI "Code quality" job enforces formatters and linters; run the same
locally:

```bash
make fmt        # apply rustfmt + gofmt
make lint-code  # rustfmt --check, clippy -D warnings, gofmt/vet/test, shellcheck
```

## Troubleshooting

<details>
<summary><b>Port 80/443 already in use</b></summary>

Traefik binds `:80` and `:443`. Stop conflicting services:

```bash
sudo lsof -i :80 -i :443
# Or on systemd hosts: sudo systemctl stop nginx caddy
```

For local development, use `profiles/demo.dev.yml` (maps portal to `localhost:8080`),
or use the `profiles/demo.coexist.yml` to piggyback an existing Traefik.
</details>

<details>
<summary><b>Stalwart reports unhealthy and serves no port</b></summary>

Stalwart's listeners bind `[::]:PORT` by default, which covers IPv4 and IPv6
on a dual-stack host. On a host with IPv6 removed (`ipv6.disable=1`, some VPS
images) every `[::]` bind fails **silently**: the container stays up, logs
nothing and serves nothing, so Traefik has no backend and SOGo never starts
(it waits for `stalwart: service_healthy`).

`mail/stalwart/stalwart-entrypoint.sh` detects that case and falls back to
`0.0.0.0`, logging the decision:

```bash
docker logs opensme-stalwart | head -1
# [stalwart-entrypoint] Listening on 0.0.0.0:25/143/587/8080 (no IPv6 in this container)
```

Force a specific address with `STALWART_BIND` (`[::]` or `0.0.0.0`) in `.env`.
</details>

<details>
<summary><b>Let's Encrypt rate limits</b></summary>

Traefik uses Let's Encrypt's HTTP-01 challenge. If you hit rate limits:

1. Use the `demo.sh` script (no TLS needed)
2. Wait 1 hour for the rate limit window to reset
3. Use DNS-01 challenge (configure in Traefik) for frequent reissues


Production: ensure `TRAEFIK_ACME_EMAIL` is set and DNS A records point to your server.
</details>

<details>
<summary><b>PostgreSQL won't start</b></summary>

```bash
# Check logs
docker compose logs postgres

# Common fix: remove stale data volume (⚠️ data loss!)
docker compose down -v
```

If `POSTGRES_PASSWORD` was changed after first start, the existing volume
keeps the old password. Remove the volume or update the password inside psql.
</details>

<details>
<summary><b>Zitadel first-start errors</b></summary>

Zitadel requires a **master key file** (`idm/secrets/masterkey`) for encryption.
On first start, create it:

```bash
head -c 32 /dev/urandom | base64 > idm/secrets/masterkey
chmod 600 idm/secrets/masterkey
```

The `demo.sh` and `demo-live.sh` scripts generate this automatically.

If Zitadel fails to connect to PostgreSQL on first start:

```bash
docker compose logs opensme-zitadel
# Look for "failed to connect" or "connection refused"
```

Ensure the `zitadel` database exists in PostgreSQL. The `postgres-init/00-create-databases.sql`
runs on first container start and creates it automatically. For existing volumes,
create it manually:

```bash
docker compose exec -T postgres psql -U opensme -c 'CREATE DATABASE zitadel;'
```
</details>

<details>
<summary><b>OpenCloud can't connect to Zitadel</b></summary>

Verify that `OC_OIDC_ISSUER` matches your Zitadel domain:

```bash
# In .env:
ZITADEL_DOMAIN=auth.opensme.graphwiz.ai
# OpenCloud should have:
OC_OIDC_ISSUER=https://auth.opensme.graphwiz.ai
```

Then register OpenCloud as an OIDC client in Zitadel's console at
`https://auth.your-domain/ui/`.
</details>

<details>
<summary><b>OpenCloud fails with "transfer_secret not set"</b></summary>

OpenCloud 6.0 requires secrets that are generated by `opencloud init`. The
included `opencloud-entrypoint.sh` handles this automatically on first run
by running `opencloud init -f --insecure=true` before starting the server.

If the config is corrupted, remove the config volume:

```bash
docker volume rm opensme_opencloud-config
EXISTING_NETWORK=traefik-web docker compose ... up -d --force-recreate
```
</details>

## Monitoring &amp; AI Agents

openSME includes optional overlays for container health monitoring
and AI-assisted operations. These are **disabled by default** — add them
via `COMPOSE_FILE` when needed.

### Architecture

```
  Docker socket (read-only)
       │
       ▼
  ┌─────────────┐   metrics   ┌─────────────────────┐
  │ dev-agent    │◄───────────│  predictive-agent    │
  │ (reactive)   │            │  (predictive)         │
  │ :8081 health │            │  :8081 health         │
  │ :8080 metrics│            │  :8080 metrics        │
  └──────┬───────┘            └──────────┬───────────┘
         │ LLM analysis                  │ LLM analysis
         ▼                               ▼
  ┌─────────────────────────────────────────┐
  │  ollama (optional, local)               │
  │  or external LLM (OLLAMA_URL env var)   │
  └─────────────────────────────────────────┘

  ┌─────────────┐
  │ taskfleet    │  (separate concern: dev orchestration)
  │ git worktrees│  Not a daemon — invoked on demand
  └─────────────┘
```

### dev-agent — Reactive health monitor

Watches containers via the Docker socket, detects unhealthy ones
(CrashLoopBackOff, OOMKilled, Error), and sends context to an LLM for
root-cause analysis and recommended actions.

```bash
export COMPOSE_FILE="docker-compose.yml:monitoring/dev-agent.yml"
docker compose up -d
```

Endpoints: `:8081/healthz`, `:8081/ready`, `:8080/metrics`,
`:8080/status`, `:8080/history`, `:8080/cache`

### dev-maintenance-bot — runbook-aware maintenance (act, with consent)

Where the `dev-agent` observes and explains, the **dev-maintenance-bot**
knows how this stack fails and can act. A small Go binary (~128 MB budget)
that runs as a **one-shot** container (`restart: "no"`): it checks containers
over a **read-only** Docker socket, matches symptoms against the embedded
[`opensme-knowledge/`](opensme-knowledge/) runbook KB (traefik, postgres,
zitadel, stalwart, sogo, opencloud, invoice-ninja, paperless), and
remediates **only with explicit consent** — without `DEV_AGENT_ALLOW_HEAL=true`
every action returns a dry-run receipt.

Everything it might ever send to an LLM passes the strip-then-review
anonymizer first (secrets → `***`, IPs → `<ip>`, hostnames → `<host>`,
user paths → `/home/<user>`); every strip and every heal is recorded in an
auditable evidence log. LLM analysis is **off by default**
(`DEV_AGENT_LLM_BACKEND=none`).

```bash
export COMPOSE_FILE="docker-compose.yml:monitoring/dev-agent.yml"
make agent-build                      # build the image (multi-stage, repo-root context)
docker compose run --rm dev-maintenance-bot       # one reconcile pass, prints triage
make agent-status                     # persisted status (history, evidence)

# serve mode (private REST API on :8082, compose-network only):
docker compose run --rm --name dev-maintenance-bot dev-maintenance-bot -serve
# endpoints: GET /status /healthz /ready /history /evidence, POST /heal
```

Heal via API (dry-run receipt without consent):
```bash
curl -X POST http://<bot>:8082/heal -d '{"action":"restart","target":"opensme-sogo-1"}'
```

> ⚠️ **The :8082 API is UNAUTHENTICATED by design.** `DEV_AGENT_ALLOW_HEAL=true`
> turns `/heal` + `/draft/{id}/approve` into remote `docker restart` for ANY
> caller that can reach the port (compose-network or host). Keep it on a trust
> boundary / loopback; never publish it to a public interface.

If you maintain this repo with pi, the bundled extension exposes the bot as
`/status`, `/heal` (with confirmation prompt) and `/diag` — see
[`.pi/extensions/opensme-dev-agent.ts`](.pi/extensions/opensme-dev-agent.ts),
registered as `com.opensme.agent`.

Runbook contributions follow the privacy policy in
[`opensme-knowledge/CONTRIBUTING.md`](opensme-knowledge/CONTRIBUTING.md).

### predictive-agent — Predictive health

Uses Kalman filters (memory/CPU trends), Markov chains (state transitions),
and Bayesian risk scoring to predict container failures **before** they
happen. Triggers LLM analysis when risk exceeds `PREDICTION_RISK_THRESHOLD`.

```bash
export COMPOSE_FILE="docker-compose.yml:monitoring/predictive-agent.yml"
docker compose up -d
```

Endpoints: `:8081/healthz`, `:8081/ready`, `:8080/metrics`,
`:8080/predictions`, `:8080/state`, `:8080/reanalyze`

### Ollama — Local LLM backend

Both agents need an LLM for analysis. Include the Ollama overlay for a
local instance (no external API calls):

```bash
export COMPOSE_FILE="docker-compose.yml:monitoring/ollama.yml:monitoring/dev-agent.yml:monitoring/predictive-agent.yml"
docker compose up -d

# Pull a model
docker compose exec ollama ollama pull qwen3-30b-a3b:latest
```

CPU-only by default. For NVIDIA GPU, uncomment the GPU section in
`monitoring/ollama.yml`.

For an external LLM, skip the Ollama overlay and set `OLLAMA_URL` to your
endpoint in `.env`.

### taskfleet — Parallel LLM task orchestration

Dispatches development tasks to LLM workers in isolated git worktrees.
Not a daemon — invoked on demand:

```bash
# One dispatch round
docker compose --profile taskfleet run --rm taskfleet --once

# Show status board
docker compose --profile taskfleet run --rm taskfleet --status

# Dispatch a specific task
docker compose --profile taskfleet run --rm taskfleet --task DA-06
```

Set `TF_REPO_DIR` to the repository you want tasks to operate on.

### Agentic AI — how the agents are governed

The agents above are not ad-hoc scripts. Every capability hangs on a saga
(business arc), is delivered as an epic, written down as a user story, fixed
as an OpenSpec capability, enforced by a contract and proven by a test —
[docs/AGENTIC-AI.md](docs/AGENTIC-AI.md) is the map; read it before adding or
changing an agent. The static layer keeps that chain honest
(`tests/00-static/check_agent.py`, `contracts/agents.yml`, `check_mutations.py`),
and `make agentic-gate` runs the opt-in self-maintenance gate.

Operators who already run Grafana can import
`monitoring/grafana/opensme-dashboard.json` — the stack does not ship a Grafana
container of its own.

### Monitoring configuration

| Variable | Default | Description |
|---|---|---|
| `DEV_AGENT_IMAGE` | `ghcr.io/tobias-weiss-ai-xr/dev-agent:latest` | dev-agent container image |
| `PREDICTIVE_AGENT_IMAGE` | `ghcr.io/tobias-weiss-ai-xr/predictive-agent:latest` | predictive-agent image |
| `OLLAMA_URL` | `http://ollama:11434` | LLM endpoint for analysis |
| `OLLAMA_MODEL` | `qwen3-30b-a3b:latest` | LLM model name |
| `PREDICTION_ENABLED` | `true` | Enable predictive analysis |
| `PREDICTION_RISK_THRESHOLD` | `0.5` | Risk score to trigger LLM analysis |
| `RECONCILE_INTERVAL` | `60` | Seconds between health checks |
| `TF_REPO_DIR` | `./` | Repo path for taskfleet workers |
| `TF_MAX_PARALLEL` | `2` | Max concurrent taskfleet workers |

### Building images with Nix

All three monitoring images can be built reproducibly with Nix — no
Dockerfile needed. The Nix definitions live in `monitoring/nix/` and use
`dockerTools.buildLayeredImage` for reproducible, layer-cached builds.

```bash
# Build all three images
cd monitoring/nix
nix build .#dev-agent .#predictive-agent .#taskfleet

# Or build individually
nix-build dev-agent.nix -o result-dev-agent
nix-build predictive-agent.nix -o result-predictive-agent
nix-build taskfleet.nix -o result-taskfleet

# Load into Docker
docker load < result-dev-agent
docker load < result-predictive-agent
docker load < result-taskfleet

# Tag for your registry
docker tag dev-agent:latest-nix ghcr.io/tobias-weiss-ai-xr/dev-agent:latest
docker tag predictive-agent:latest-nix ghcr.io/tobias-weiss-ai-xr/predictive-agent:latest
docker tag taskfleet:latest-nix ghcr.io/tobias-weiss-ai-xr/taskfleet:latest
```

The `flake.nix` provides `dev-agent`, `predictive-agent`, and `taskfleet`
packages. A `devShell` with Nix, Docker, jq, git, Python, and curl is also
available via `nix develop`.

| Image | Size | Dependencies |
|---|---|---|
| `dev-agent` | ~950 MB | Python 3, curl, Docker CLI, bash |
| `predictive-agent` | ~950 MB | Python 3, curl, Docker CLI, bash |
| `taskfleet` | ~1.2 GB | bash, jq, git, curl, Docker CLI, Node.js 22 (for `pi` agent) |

### Nix-built stack images (`nix/`)

The opencloud, vc-room, portal, and calrs images are also defined as Nix
packages in [`nix/`](nix/), re-exported by the repository-root
[`flake.nix`](flake.nix) so `nix build .#<package>` works from the checkout
root:

```sh
. "$HOME/.nix-profile/etc/profile.d/nix.sh"   # single-user install
nix build .#vc-room .#portal .#calrs
./result | docker load                             # streamLayeredImage results are scripts
```

| Package | Tag | Source |
|---|---|---|
| `opencloud` | `opencloud:9.1.0-nix-flake` | upstream stable release binary (v9.1.0) |
| `vc-room` | `vc-room:1.0.0` | `images/vc-room/` (Flask + vendored LiveKit SDK) |
| `portal` | `portal:0.1.0` | `portal/` (Rust `opensme-portal`) |
| `calrs` | `calrs:1.6.0-openSME` | upstream v1.6.0 + `images/calrs/patches/` |

The images mirror their Dockerfile counterparts (uid 1000:1000, healthcheck
binaries, CA certs, writable data dirs, no setuid binaries) so the compose
`read_only` + `cap_drop: ALL` posture holds unchanged. They are build
replacements, not deployed substitutes: the live stack keeps its current
images until each one is explicitly adopted. See
[`nix/README.md`](nix/README.md) for caveats (calrs uid-999 → uid-1000
volume chown, rustc MSRV input, flake-only-sees-tracked-files).

**CI builds both architectures.** On every push to `main` (and manual
dispatch), [`.github/workflows/nix-images.yml`](.github/workflows/nix-images.yml)
builds the flake images *natively* on hosted runners — no binfmt/qemu, no
buildx: `build-x86` (ubuntu-24.04) builds all four packages and pushes
`ghcr.io/tobias-weiss-ai-xr/<name>:<version>` for each; `build-arm64`
(ubuntu-24.04-arm) builds `.#opencloud` natively (the flake picks the arm64
release asset) and pushes the same tag with an `-arm64` suffix. Target tags
are parsed from the name:tag the flake itself produced, so version bumps
never drift into CI. Per-arch suffix tags are a documented decision — a
manifest-join job can be layered on later without touching either build job.

## Configuration

All configuration via `.env`. See [`.env.example`](.env.example) for the full list.

| Variable | Default | Description |
|---|---|---|
| `OPENSME_DOMAIN` | `opensme.graphwiz.ai` | Root domain shared by all services |
| `PORTAL_DOMAIN` | `home.opensme.graphwiz.ai` | Portal hostname |
| `ZITADEL_DOMAIN` | `auth.opensme.graphwiz.ai` | SSO hostname |
| `MAIL_BACKEND` | `stalwart` | Mail backend switch — `stalwart` (Stalwart+SOGo overlays, default) or `mailcow` (pinned submodule via `make mailcow-up`). Strict XOR. |
| `POSTGRES_PASSWORD` | `CHANGEME_*` | PostgreSQL superuser password |
| `ZITADEL_ADMIN_PASSWORD` | `CHANGEME_*` | Zitadel admin password |
| `ZITADEL_ADMIN_EMAIL` | `admin@...` | Zitadel admin email |
| `OC_ADMIN_PASSWORD` | `CHANGEME_*` | OpenCloud admin password |
| `OC_OIDC_CLIENT_SECRET` | `CHANGEME_*` | OpenCloud ↔ Zitadel OIDC client secret (Zitadel-minted; also `OC_OIDC_CLIENT_ID`) |
| `TRAEFIK_ACME_EMAIL` | `admin@...` | Let's Encrypt registration email |
| `TRAEFIK_USERS` | `admin:$$apr1$$...` | Traefik dashboard basic-auth (htpasswd) |
| `NOSDESK_DB_PASSWORD` | `CHANGEME_*` | Nosdesk ticketing DB password (required for `--profile ticketing`) |
| `NOSDESK_JWT_SECRET` | `CHANGEME_*` | Nosdesk JWT signing secret (required for `--profile ticketing`) |
| `NOSDESK_MFA_KEK` | `CHANGEME_*` | Nosdesk MFA key-encryption key — `openssl rand -hex 32` (required for `--profile ticketing`) |
| `NOSDESK_OIDC_*` | *(empty)* | Nosdesk SSO via Zitadel (issuer/client-id/client-secret) |
| `STORE_ADMIN_PASSWORD` | *(random)* | RaisFast bootstrap admin password (else printed once to logs) |
| `CMS_IMAGE` | upstream `:latest` | crap-cms image override — pin once upstream tags releases |
| `TICKETING_URL` / `CMS_URL` / `SHOP_URL` | *(empty — cards hidden)* | Portal cards for ticketing / website / store |
| `BPM_URL` | *(empty — card hidden)* | Portal card for the BPM/Workflow service (Operaton) |
| `INVOICE_URL` / `PAPERLESS_URL` / `CHAT_URL` / `NOTES_URL` / `SURVEYS_URL` | *(empty — cards hidden)* | Portal cards for invoice / archive / chat / notes / surveys (profiles `invoice` / `paperless` / `synapse` / notes / `surveys`) |
| `PORTAL_ANNOUNCEMENTS` | *(empty)* | JSON array of portal banners: `[{'level':'info\|warn','text':'…'}]` |
| `AI_API_URL` / `AI_MODEL` / `AI_API_KEY` | *(empty — card hidden)* | OpenAI-compatible endpoint for the portal AI assistant — set `AI_API_URL=http://ai:8080` with `--profile ai` |
| `AI_IMAGE` | `…llama.cpp:server-b11223` | llama.cpp image override (build-numbered tags) |
| `AI_HF_MODEL` | `Qwen/Qwen2.5-1.5B-Instruct-GGUF:Q4_K_M` | HuggingFace model auto-downloaded on first boot (~1 GB) |
| `CAMUNDA_DB_PASSWORD` | `CHANGEME_*` | Operaton BPMN DB password (required for `--profile camunda`) |
| `CAMUNDA_IMAGE` | `operaton/operaton:2.1.5` | Operaton image override (pin to a specific tag) |
| `SURVEYS_DOMAIN` | `surveys.<OPENSME_DOMAIN>` | LimeSurvey hostname (required for `--profile surveys`) |
| `SURVEYS_DB_PASSWORD` | `CHANGEME_*` | LimeSurvey DB password (required for `--profile surveys`) |
| `LIMESURVEY_TAG` | `6-apache` | LimeSurvey image tag override (data survives version bumps) |

> **Secrets:** `scripts/init-env.sh` (or `make bootstrap`) already replaces every
> `CHANGEME_*` placeholder with a random value when it generates `.env` — don't copy
> the template by hand. For existing installs, re-run it or rotate the values manually
> (`openssl rand -base64 24`).

#### Public Calendar

Adopted into the core stack (2026-11-07): the public booking calendar
(`calendar` + `calendar-radicale` services in `docker-compose.yml`) is
always included — no overlay, no `--profile calendar`. calrs provides
the public booking page + dashboard, edge-routed at `CALENDAR_DOMAIN`,
backed by a dedicated internal-only Radicale CalDAV store. **The public
booking page exposes only free/busy slots — never event titles,
attendees or staff calendars; bookings live only in the dedicated
Radicale calendar.** Booking page:
`https://<CALENDAR_DOMAIN>/u/<admin-user>/vc`. See
[`docs/calendar.md`](docs/calendar.md) for the full deploy + privacy
contract. Booking e-mails (confirmations, host notifications, cancel/
reschedule tokens) are delivered through the compose-internal Stalwart
relay (smtp_config in `calrs.db`; see `docs/calendar.md` → *Management*).
Env keys (placeholders only — set in `.env`):

| Variable | Default | Description |
|---|---|---|
| `CALENDAR_DOMAIN` | `calendar.opensme.graphwiz.ai` | Public host for the booking page + dashboard |
| `CALRS_IMAGE_TAG` | `1.6.0` | Locally-built `calrs:` tag (built from upstream `v1.6.0` via `buildx --network host`) |
| `RADICALE_IMAGE_TAG` | `3.9.0.0` | `tomsquest/docker-radicale` tag (pulled from Docker Hub) |
| `RADICALE_USER` / `RADICALE_PASSWORD` | *(empty)* | Booking CalDAV login, seeded into Radicale htpasswd by `scripts/calendar-setup.sh` |
| `RADICALE_AUTH_HTPASSWD_ENCRYPTION` | `bcrypt` | htpasswd hash type (`bcrypt` or `plain`) |
| `CALRS_ADMIN_EMAIL` / `CALRS_ADMIN_PASSWORD` | *(empty)* | Bootstrap admin (first registered user is admin) |
| `CALRS_VC_URL` | `https://` | Per-booking meeting template: with patch 0003 the location may be `{VC}/room/{uid}` — every booking resolves to its own join URL (confirmation page, e-mails, ICS `LOCATION:`) |
| `CALRS_OIDC_ISSUER` / `CALRS_OIDC_CLIENT_ID` / `CALRS_OIDC_CLIENT_SECRET` | *(empty)* | Optional Zitadel SSO (blank = local-auth only; `scripts/zitadel-client.sh --app calendar`) |

### Optional components — maturity notes

- **Nosdesk** (`--profile ticketing`): upstream license is **BSL 1.1**
  (source-available; self-hosting an internal helpdesk is permitted use).
  SSO is wired via generic OIDC — create an OIDC app in Zitadel and set
  `NOSDESK_OIDC_*` in `.env`. On **existing** PostgreSQL volumes (created
  before ticketing was enabled) the per-service roles/grants are only
  applied by the init scripts on first init — enable ticketing on a fresh
  volume, or mirror the `nosdesk` block from
  [`postgres-init/01-create-users.sh`](postgres-init/01-create-users.sh)
  manually (roles `nosdesk_app`/`nosdesk_admin`, membership grants, DB
  ownership).
- **Operaton** (`--profile camunda`): Operaton is the **community-owned
  Apache 2.0 successor** of Camunda 7 CE (same engine lineage, API/model/
  DB-schema compatible, monthly patch releases). The Spring Boot
  distribution is single-container with a PostgreSQL backend — ideal for
  SME-scale BPMN.  On **existing** PostgreSQL volumes (created before the
  profile was enabled) the `camunda_db` database and `camunda_user` role
  are only created by the init scripts on first init — enable the profile
  on a fresh volume, or create them manually:
  ```sql
  CREATE DATABASE camunda_db;
  CREATE USER camunda_user WITH PASSWORD '<your-password>';
  GRANT ALL PRIVILEGES ON DATABASE camunda_db TO camunda_user;
  ALTER DATABASE camunda_db OWNER TO camunda_user;
  ```
  Seed BPMN processes are in `bootstrap/bpmn/` — deploy with
  `make bpm-deploy` or `./bootstrap/bpmn-deploy.sh` (auto-detects the
  engine via docker exec or `BPM_URL`).
  Human-readable seed documents (onboarding, charter, decision records)
  are in `bootstrap/seed-content/` — see its README for how to load them
  into the Cloud / Paperless / Team Notes.
  
  **Demo Users:** Provision 13 pre-configured users in Zitadel for demo purposes
  (`12 person SME Company`): run `make provision-demo-users` (uses the
  machine PAT from `idm/secrets/masterkey`). Configuration in
  `bootstrap/demo-users.json`; Use `--clean` to remove existing users first,
  or `--dry-run` to print the user JSON without provisioning.
- **crap-cms** (`--profile cms`): alpha software; upstream publishes
  `:latest` only (no semver tags yet — pin via `CMS_IMAGE` once they do).
  First login: `admin@crap.studio` / `admin123` — **change immediately**.
- **RaisFast** (`--profile store`): alpha (v0.4.2); image is built locally
  from the sha256-verified upstream release artifact. The admin panel is
  at `shop.<domain>/admin`; publish the storefront from there (root 404s
  until a site is published). Take a `store-data` volume backup before
  upgrading — pre-1.0 releases may migrate the embedded SQLite schema
  without a rollback path.
- **llama.cpp** (`--profile ai`): CPU inference by design (swap in a GPU
  image via `AI_IMAGE` if you have VRAM). The default model (~1 GB GGUF)
  auto-downloads from HuggingFace on first boot — expect a slow first
  start; later boots load from the `ai-models` volume (excluded from
  backups on purpose). Docker tags are build numbers (`server-b11223`),
  not semver. Set `AI_API_KEY` in production to require a bearer token
  — the portal sends it; the web UI prompts for it in settings.

## Makefile

The `Makefile` provides tier-based deployment and a test pyramid:

```bash
# Tier-based deployment
make up PROFILE=soho      # 4c/8G — core + Zitadel (7 containers)
make up PROFILE=small     # 8c/24G — core + office + paperless (12 containers)
make up PROFILE=medium    # 16c/48G — core + office + mail + paperless (14 containers)
make up PROFILE=custom    # Use COMPOSE_FILE from env

# All optional services
make up-all               # paperless, tika, invoice, chat, element, collab, notes,
                          # ticketing, cms, store, ai, camunda

# Operations
make down                 # Stop stack
make status               # Show container status
make logs                 # Tail logs
make pull                 # Pull images
make upgrade              # Pre-flight checks + pull + rolling restart

# Testing (layered pyramid — see docs/VALIDATION.md)
make lint                 # Layer 0: YAML, env, secrets, compose matrix, perf gate, ruff
make test-static          # Layer 0 + 1 + 2: lint, specs, contracts
make container            # Layer 3: container health
make smoke                # Layer 3: HTTP/SSL/port smoke
make integration          # Layer 4: cross-service integration
make test                 # Layers 0–4 (static → integration)
make e2e                  # Layer 5: e2e SSO journeys (run.py + logout + session lifecycle)
make saga                 # Layer 5: saga journey blueprints (needs a running stack)
make e2e-mail             # Layer 5: webmail page contract (needs the mail profile)
make security             # Layer 6: security audit
make test-all             # Layers 0–6 (test + e2e + security)

# Backup / Restore
make backup               # Full backup (PG + Traefik + volumes)
make backup-db            # PostgreSQL + Traefik only
make backup-dry-run       # Preview backup
make restore              # List available backups
make restore-from BACKUP=<ts>  # Restore from backup (add PASSPHRASE=<p> for .enc sets)

# Seed data / demo
make provision-demo-users     # 13 demo users across Zitadel, Operaton, Synapse, …
make bpm-deploy               # Deploy seed BPMN processes to Operaton
make survey-deploy            # Seed the example LimeSurvey survey
```

> `make up-all` enables every profile the Makefile knows about except `surveys` —
> start that one explicitly with `docker compose --profile surveys up -d`
> (or add `services/limesurvey.yml` to `COMPOSE_FILE`).

## Scripts

| Script | Description |
|---|---|
| `scripts/start.sh` | Start the stack (core + zitadel + opencloud) |
| `scripts/stop.sh` | Stop all opensme containers |
| `scripts/init-env.sh` | Generate a working `.env` from `.env.example` (random secrets; refuses to clobber) |
| `scripts/demo.sh` | Launch minimal demo with random passwords (boots + prints health summary) |
| `scripts/demo-live.sh` | Deploy to server with Let's Encrypt |
| `scripts/backup.sh` | Backup PostgreSQL + Traefik + volumes (`--volumes`, `--dry-run`, `--no-stop`, `--services`, `--encrypt`, `--s3`) — see [docs/backup-restore.md](docs/backup-restore.md) |
| `scripts/restore.sh` | Restore from backup (`--list`, `--dry-run`, `--pg-only`, `--volumes-only`, `--passphrase` for `.enc` sets) |
| `scripts/verify-backup.sh` | Verify a backup set: artifact presence, `gzip -t`/`tar -tzf`, AES-encrypted archives decrypt cleanly |
| `scripts/rotate-backups.sh` | Prune old off-site backups via `rclone` (`--retention`, `--prefix`) — see [docs/rotate-backups.md](docs/rotate-backups.md) |
| `scripts/pin-images.sh` | Resolve image tags to sha256 digests → `manifests/pinned-images.env` — see [docs/pin-images.md](docs/pin-images.md) |
| `scripts/upgrade.sh` | Helm-free rolling upgrade with pre-flight contract checks (`make upgrade`) — see [docs/UPGRADE.md](docs/UPGRADE.md) |
| `scripts/mailcow.sh` | Drive the mailcow mail backend (pinned submodule; requires `MAIL_BACKEND=mailcow` — strict XOR with Stalwart) |
| `scripts/zitadel-client.sh` | Idempotent Zitadel OIDC app provisioning (`--app opencloud\|notes\|synapse`) — registers the client with the correct redirect URIs and persists the minted id/secret to `.env` |
| `scripts/calendar-setup.sh` | Idempotent calendar bootstrap (Radicale htpasswd, calrs admin, CalDAV source, public `Video Consultation` event type) — see [docs/calendar.md](docs/calendar.md) |
| `scripts/provision-demo-users.sh` | Provision the 13 demo users (`make provision-demo-users`; `--component`, `--clean`, `--dry-run`) |
| `scripts/compliance.py` | Run the static suite and emit timestamped compliance reports (`make compliance`) |
| `bootstrap/bpmn-deploy.sh` | Deploy sample BPMN processes to the Operaton engine |
| `bootstrap/survey-deploy.sh` | Provision the seeded example LimeSurvey survey |

## Backup &amp; Restore

### Backup

```bash
# Full backup (PostgreSQL + Traefik + Docker volumes)
./scripts/backup.sh --volumes

# PostgreSQL + Traefik only (no volumes)
./scripts/backup.sh

# Specific volumes only
./scripts/backup.sh --volumes --services opencloud-data,redis-data

# Preview (dry run)
./scripts/backup.sh --volumes --dry-run
```

Backups are stored in `./backups/` with timestamps:
- `postgres_YYYYMMDD_HHMMSS.sql.gz` — PostgreSQL dump
- `traefik_YYYYMMDD_HHMMSS.tar.gz` — Traefik ACME/SSL
- `volumes_YYYYMMDD_HHMMSS.tar.gz` — Combined volume backup

> **Never commit `./backups/`.** A volume backup carries the Zitadel machine
> key, the login-client PAT, the OpenCloud config and the full PostgreSQL data
> directory. The directory is gitignored, and `check_artifacts.py` fails CI if a
> backup is ever staged.

Retention: 7 days (automatic cleanup).

Encrypted sets and off-site copies: `./scripts/backup.sh --volumes --encrypt`
leaves only AES-256-CBC (`.enc`) artifacts, `--s3` uploads them via rclone, and
`./scripts/rotate-backups.sh` prunes the remote. Passphrase handling, S3 setup
and encrypted restores are described in
[docs/backup-restore.md](docs/backup-restore.md) and
[docs/rotate-backups.md](docs/rotate-backups.md).

For automated daily backups:
```bash
0 3 * * * cd /opt/opensme && ./scripts/backup.sh --volumes >> /var/log/opensme-backup.log 2>&1
```

### Restore

```bash
# List available backups
./scripts/restore.sh --list

# Restore everything (PostgreSQL + volumes)
./scripts/restore.sh 20250815_143022

# PostgreSQL only
./scripts/restore.sh 20250815_143022 --pg-only

# Volumes only
./scripts/restore.sh 20250815_143022 --volumes-only

# Preview (dry run)
./scripts/restore.sh 20250815_143022 --dry-run
```

## DNS Setup

Each service needs an A record pointing to your server. For a single-IP deployment:

```
opensme.graphwiz.ai.          IN A   <your-server-ip>
home.opensme.graphwiz.ai.   IN A   <your-server-ip>
auth.opensme.graphwiz.ai.     IN A   <your-server-ip>
cloud.opensme.graphwiz.ai.    IN A   <your-server-ip>
collabora.opensme.graphwiz.ai. IN A  <your-server-ip>
webmail.opensme.graphwiz.ai.  IN A  <your-server-ip>
mail.opensme.graphwiz.ai.     IN A   <your-server-ip>
```

Or use a wildcard: `*.opensme.graphwiz.ai. IN A <your-server-ip>`.

Optional services add more hostnames — `pad.*`, `notes.*`, `matrix.*`,
`element.*`, `paperless.*`, `invoices.*`, `help.*`, `www.*`, `shop.*`,
`ai.*`, `surveys.*`, `bpm.*` — all covered by the wildcard, otherwise add
per-service A records.

For the **live demo** (`home.opensme.graphwiz.ai`), you only need:

```
home.opensme.graphwiz.ai.        IN A   <your-server-ip>
auth.home.opensme.graphwiz.ai.   IN A   <your-server-ip>
cloud.home.opensme.graphwiz.ai.  IN A   <your-server-ip>
```

## Security

<details>
<summary><b>Production checklist</b></summary>

1. **Change all `CHANGEME_*` passwords** in `.env` — use `openssl rand -base64 24`
2. **Generate a Zitadel master key**: `head -c 32 /dev/urandom | base64 > idm/secrets/masterkey && chmod 600 idm/secrets/masterkey`
3. **Set a strong `TRAEFIK_USERS`** htpasswd: `htpasswd -nb admin 'YOUR_PASSWORD'`
4. **Close unnecessary ports** — only 80, 443 should be public. PostgreSQL (5432),
   Redis (6379), etc. must be on `opensme-net` only, never published.
5. **Enable firewall** (UFW or equivalent):
   ```bash
   sudo ufw allow 22/tcp && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw enable
   ```
6. **Set up automated backups** (see above) and test restores regularly
7. **Monitor resource usage** — set up alerts for disk space and memory
8. **Keep images updated** — periodically `docker compose pull && docker compose up -d`

</details>

<details>
<summary><b>OIDC / SAML configuration</b></summary>

Zitadel has a built-in project/app management UI at
`https://auth.your-domain/ui/`. To register OpenCloud as an OIDC client:

1. Log in to `https://auth.your-domain/ui/`
2. Navigate to **Projects** → **opensme** → **Applications**
3. Create a new application with redirect URI
   `https://cloud.your-domain` (no trailing slash)
4. Copy the client ID and secret into `.env` as `OC_OIDC_CLIENT_ID` / `OC_OIDC_CLIENT_SECRET`.
   `scripts/zitadel-client.sh` automates this end-to-end and is generalized per app —
   `--app opencloud|notes|synapse` registers (idempotently) the matching Zitadel app with
   the correct redirect URIs and persists the Zitadel-minted credentials into `.env`
   (legacy `OC_OIDC_SECRET` is only kept as an alias for older `.env` files).

</details>

## Upgrading

```bash
# Pull latest images
docker compose pull

# Apply updates with zero downtime (rolling restart)
docker compose up -d

# If database schema migration is needed:
docker compose exec postgres psql -U opensme -c '\dt'
```

The supported path is `make upgrade` / `scripts/upgrade.sh`: it runs the same
pre-flight contract checks as CI, pulls, and restarts rolling. Read
[docs/UPGRADE.md](docs/UPGRADE.md) before a major-version bump — it documents
image-pin policy, rollback and the per-service migration notes.

### Version pins

Core images are pinned (or explicitly allow-listed) so `docker compose up -d`
always reproduces a known-good stack:

| Component | Default image | Version |
|---|---|---|
| Traefik | `traefik:v3.7.13` | 3.7.x |
| PostgreSQL | `postgres:17` | 17.x |
| Redis | `redis:alpine` | rolling (`alpine` tag) |
| Memcached | `memcached:alpine` | rolling (`alpine` tag) |
| Zitadel | `ghcr.io/zitadel/zitadel:v4.20.7` | 4.20.x |
| OpenCloud | `opencloudeu/opencloud-rolling:8.0.1` | 8.0.x |
| Stalwart (mail) | `stalwartlabs/stalwart:v1.2.1` | v1.2.x |
| Collabora | `collabora/code:latest` | rolling (`latest`) |
| SeaweedFS | `chrislusf/seaweedfs:3.99` | 3.99.x |
| Operaton (BPMN) | `operaton/operaton:2.1.5` | 2.1.x |
| llama.cpp | `ghcr.io/ggml-org/llama.cpp:server-b11223` | build `b11223` |

Pin overrides live in `.env` (`TRAEFIK_IMAGE`, `ZITADEL_IMAGE`, `AI_IMAGE`,
`COLLABORA_IMAGE`, `CAMUNDA_IMAGE`, …). The static suite fails the build when a
core image drifts to `:latest`. The documented exceptions are Collabora
(`:latest`), the floating `redis:alpine` / `memcached:alpine` tags, and the
OpenCloud `rolling:` line (pinned at build 8.0.1).

## License

Licensed under the **Apache License 2.0** — free for personal and
commercial use, modification, and redistribution, with an explicit
patent grant. No user-count tiers, no paid edition, no strings.

See [LICENSE.md](LICENSE.md) for full terms.

### openSME is an open-source project — not a product

openSME is free and open-source software (Apache-2.0), developed and
published **as a project, not a product**: free of charge, on a public
repository, with no paid tier, no commercial distribution, no telemetry,
and no data monetization.

Directive (EU) 2024/2853 (transposed into German law by the reformed
Produkthaftungsgesetz, "ProdHaftG"; applicable to products placed on the
market or put into service after 9 Dec 2026) says this expressly:

> *"This Directive does not apply to free and open-source software that
> is developed or supplied outside the course of a commercial
> activity."* — Art. 3(2); Recital 14: such software "is by definition
> not placed on the market", and providing it on open repositories is
> not "making available on the market".

That is openSME exactly. **The new product liability regime does not
apply to this project.**

**What is offered commercially: consulting only — never the software.**
Consulting, workshops, and deployment support are professional
*services* (contract law), not a product and not a software sale. The
software stays free for everyone; nothing about the consulting changes
the status of openSME itself.

Scope of that statement, stated honestly:

- If you redistribute or sell openSME yourself, that supply is *your*
  commercial activity — and your responsibility. Same if you fork,
  modify, or embed it into your own offering: the result is your
  product, and the liability picture around it is yours (Recital 15:
  downstream integrators, not FOSS developers, are on the hook).
- Independently of product liability, the software is provided
  **"as is"** under the Apache License 2.0 (Sections 7–9: no warranty,
  limited liability).
- This is **project documentation, not legal advice** — for your
  specific deployment, consult counsel.

### Professional services — we help you help yourself

Self-hosting a full digital workplace is very doable, but the first
mile (DNS, TLS, SSO, backups, sizing) is where projects stall — and
integration is exactly the work this project lives from. Tobias Weiss
offers **freelance consulting for SMEs** — built around one principle:
**help you help yourself**. No lock-in, no black boxes:

- **Guided self-deployment** — we set up your stack together; you drive,
  I navigate. You end up owning a running system *and* the knowledge.
- **Workshops** — SSO/OIDC with Zitadel, AI integration, backup &
  recovery drills, operations handover for your admin.
- **Reviews** — security, resource sizing, and architecture sanity
  checks of your existing deployment, with a prioritized fix list.
- **Documentation & handover** — your setup written down so the next
  person (or future you) can run it without me.

Transparent, individual rates sized for SME budgets — from a single
consulting hour to a fixed-price enablement package. To be explicit:
**what you buy is time, expertise, and enablement — not a product.**
openSME itself remains 100% free open-source software; there is no paid
edition, no license fees, and no vendor lock-in. Reach me at
[opensme@graphwiz.ai](mailto:opensme@graphwiz.ai) or
[graphwiz.ai](https://graphwiz.ai).

## Credits

Built with:

- [Axum](https://github.com/tokio-rs/axum) — Rust web framework (Portal)
- [Traefik](https://traefik.io/) — Reverse proxy &amp; automatic TLS
- [Zitadel](https://zitadel.com/) — Identity &amp; access management
- [OpenCloud](https://opencloud.eu/) — File sync, share &amp; collaboration
- [Collabora](https://www.collaboraoffice.com/) — Online office editing
- [Stalwart](https://stalw.art/) — Modern mail server (Rust)
- [SOGo](https://www.sogo.nu/) — Groupware &amp; webmail
- [PostgreSQL](https://www.postgresql.org/) — Relational database
- [SeaweedFS](https://github.com/seaweedfs/seaweedfs) — S3-compatible object storage
- [llama.cpp](https://github.com/ggml-org/llama.cpp) — Local LLM inference

## Contributing

openSME is a project, and contributions are welcome — bug reports, service
overlays, runbooks, documentation fixes and test teeth alike.

1. Read [CONTRIBUTING.md](CONTRIBUTING.md) — dev setup, the test pyramid, the
   OpenSpec workflow and the documentation conventions.
2. Run `make test` (layers 0–4) before opening a PR; CI runs the same gates
   plus `make lint-code`.
3. The contract pyramid is normative: a new service or integration needs a
   spec (`specs/`), a contract rule where applicable (`contracts/`) and a test
   in the matching layer (`tests/`).
4. Never commit secrets, backups or internal hostnames — the static layer
   fails the build, and this repository is public.

## Documentation

Start at the [documentation index](docs/README.md). The deep dives:

| Document | Audience | What it covers |
|---|---|---|
| [docs/README.md](docs/README.md) | everyone | Index of all documentation, by task |
| [Architecture (arc42)](docs/ARC42.md) | architects | Full arc42: goals, constraints, context, building blocks, runtime, deployment, cross-cutting concepts, decisions, quality, risks, glossary |
| [Performance &amp; efficiency](docs/PERFORMANCE.md) | operators | Per-tier tuning, reservations-first budgets, benchmark protocol |
| [Perf baselines](docs/perf/baselines.md) | operators | Measured resource numbers per tier |
| [E2E journeys](docs/E2E-JOURNEYS.md) | contributors | Epics + user stories, and the e2e tests that prove them |
| [Agentic AI](docs/AGENTIC-AI.md) | contributors | Sagas → epics → stories → specs → contracts → tests for agents |
| [Validation](docs/VALIDATION.md) | contributors | Test layers, CI gates, release checklist |
| [Compliance](docs/COMPLIANCE.md) | operators | Compliance posture and generated evidence |
| [Upgrades](docs/UPGRADE.md) | operators | Helm-free rolling upgrade procedure |
| [Backup &amp; restore](docs/backup-restore.md) | operators | Encrypted backups, S3 upload, restore |
| [Backup rotation](docs/rotate-backups.md) | operators | Off-site retention with rclone |
| [Image pinning](docs/pin-images.md) | operators | Digest-pinned manifests for reproducible deploys |
| [Mail scope](docs/mail.md) | operators | Closed mail system by design: no MX/SPF/DKIM/DMARC, what works, how to open it later |
| [Roadmap](docs/ROADMAP.md) | everyone | Current scope, in-flight work, backlog |
| [Public Calendar](docs/calendar.md) | operators | calrs booking page + dedicated Radicale CalDAV store — deploy steps, env, privacy contract (free/busy-only public page) |
| [Test suite](tests/README.md) | contributors | The layered test pyramid, layer by layer |
| [Contracts](contracts/README.md) / [Specs](specs/README.md) | contributors | Contract + spec formats and rule types |
| [OpenSpec](openspec/) | contributors | Capability specs and change proposals |

<div align="center">

**[Quick Start](#quick-start) · [Architecture](#architecture) · [Configuration](#configuration) · [License](#license)**

</div>
