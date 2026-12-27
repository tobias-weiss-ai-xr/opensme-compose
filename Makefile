# ═══════════════════════════════════════════════════════════════
# openSME — Makefile
# ═══════════════════════════════════════════════════════════════
# Test pyramid + tier-based deployment for openSME Compose.
#
# Architecture: core services + optional profiles
# Tiers: soho (4c/8G) | small (8c/24G) | medium (16c/48G)
#
# Profile mapping:
#   soho:   core (Portal, Traefik, PG, PgBouncer, Redis, Memcached, Zitadel)
#   small:  core + office (OpenCloud + worldoffice trio) — matches the
#           features grid on opensme.graphwiz.ai/#funktionen
#   medium: core + office + mail (Stalwart + SOGo)
#   Optional modules (documents archive, invoicing, chat, notes, ticketing,
#   surveys, workflow, AI, calendar booking, VC) are opt-in profiles —
#   never part of a tier's default boot.
#   surveys: opt-in overlay, not in any tier and not in up-all —
#            docker compose --profile surveys up -d
#
# Quick start:
#   make bootstrap        # install deps
#   make test             # layers 0-3
#   make test-all         # layers 0-6
#   make lint             # static checks only
#   make up               # starts soho by default
#   make up PROFILE=small
#   make up PROFILE=medium
#   make down

.PHONY: test test-all test-static lint compose-check env-check secret-scan \
        specs contracts yaml-lint \
        container smoke integration e2e saga security \
        bootstrap bootstrap-all provision deprovision \
        demo demo-dry demo-live \
        preflight verify seed seed-delete \
        bpm-deploy bpm-undeploy survey-deploy survey-delete survey-up clean help \
        up down status logs pull upgrade \
        mailcow-up mailcow-down mailcow-purge mailcow-status mailcow-logs \
        up-soho up-www up-small up-medium up-all up-login build-web \
        nix-build nix-load nix-images \
        agent-build agent-status
.PHONY: agentic-gate backup backup-db backup-dry-run bench compliance \
        down-volumes fmt lint-code logs-size perf-check \
        provision-demo-users provision-demo-users-clean provision-demo-users-dry \
        provision-mail-users \
        provision-invoice-demo provision-invoice-demo-clean provision-invoice-demo-force \
        prune restore restore-from survey-deploy test-run

.DEFAULT_GOAL := help

# ---------------------------------------------------------------------------
# Colors
# ---------------------------------------------------------------------------
GREEN  := \033[0;32m
RED    := \033[0;31m
YELLOW := \033[1;33m
BLUE   := \033[0;34m
CYAN   := \033[0;36m
NC     := \033[0m

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
PROFILE    ?= soho
# DOMAIN: .env wins over the ambient environment (an exported $DOMAIN from
# an unrelated shell would otherwise silently point tests at a foreign
# host); a make-command-line override (make e2e DOMAIN=x) still wins.
DOMAIN     := $(shell grep -m1 '^OPENSME_DOMAIN=' .env 2>/dev/null | cut -d= -f2 || echo 'opensme.local')
COMPOSE    ?= docker compose
# Use the generated .env when present (manual installs via init-env.sh /
# demo.sh); fall back to the template so CI/static runs stay hermetic (they
# have no .env). An explicit TEST_ENV=… always overrides.
TEST_ENV   := $(if $(wildcard .env),.env,.env.example)
PYTHON     ?= python3
# Go toolchain for lint-code. Override when an old system Go shadows a newer
# one: `GO=/usr/local/go/bin/go make lint-code`.
GO         ?= go
TEST_RUNNER := $(PYTHON) tests/run.py

# ---------------------------------------------------------------------------
# Compose file selection by tier
# ---------------------------------------------------------------------------
# Core: Traefik, PostgreSQL, PgBouncer, Redis, Memcached, Portal
# IDM: Zitadel (default) or Casdoor (lightweight)
# Overlays: opencloud, stalwart, sogo, paperless, monitoring

CORE_FILES := -f docker-compose.yml
IDM_FILES  := -f idm/zitadel.yml
# Storefront tier (website + shop): crap-cms (content), cms-rest (internal
# JSON gateway) and the opensme-web storefront. Opt-in via --profile www;
# `www` implies cms (depends_on health gates). The web image is LOCALLY
# BUILT on the runtime host (images/web, BUILD.md) — first boot needs
# `make build-web` or the image must exist already.
WWW_FILES := -f services/cms.yml -f services/web.yml
# Website-ONLY composition (PROFILE=www): the lean include entry (traefik
# + pg stack, NO portal fragment — its OIDC :? guards would force every
# website-only SME to mint Zitadel credentials). NOT merged into up-all:
# the full suite already includes edge+core via docker-compose.yml.
WWW_ENTRY := -f compose-www.yml

ifeq ($(PROFILE),soho)
COMPOSE_FILES := $(CORE_FILES) $(IDM_FILES) -f profiles/soho.yml
# "standalone" = the stack brings its OWN Traefik edge (ports 80/443).
# Without this flag the gate in docker-compose.yml (profiles: ["standalone"])
# silently skips traefik — found via an external tester's report (2026-10-29):
# make up produced a headless stack, "no port open". Hosts running their own
# system-Traefik can still opt out with COMPOSE_PROFILES="" on the CLI.
COMPOSE_PROFILES := --profile standalone
TIER_SERVICES := core (7 containers: Traefik, Traefik proxy, PG, Redis, Memcached, Portal, Zitadel; + calendar via CALENDAR=1)
else ifeq ($(PROFILE),small)
COMPOSE_FILES := $(CORE_FILES) $(IDM_FILES) -f opencloud/opencloud.yml -f profiles/small.yml
COMPOSE_PROFILES := --profile standalone
TIER_SERVICES := core + office (12 containers; + calendar via CALENDAR=1)
else ifeq ($(PROFILE),medium)
COMPOSE_FILES := $(CORE_FILES) $(IDM_FILES) -f opencloud/opencloud.yml -f mail/stalwart.yml -f mail/sogo.yml -f profiles/medium.yml
COMPOSE_PROFILES := --profile standalone
TIER_SERVICES := core + office + mail (14 containers; + calendar via CALENDAR=1)
else ifeq ($(PROFILE),www)
COMPOSE_FILES := $(WWW_ENTRY) $(WWW_FILES)
# ALL THREE profile flags are load-bearing: cms/cms-rest carry
# profiles: [cms], web carries profiles: [www] — missing `--profile cms`
# or `--profile www` leaves that service DORMANT (config succeeds, the
# site 404s); `standalone` activates the in-stack traefik.
COMPOSE_PROFILES := --profile standalone --profile cms --profile www
TIER_SERVICES := website + shop (Traefik, PG, cms, cms-rest, web — no portal)
else ifeq ($(PROFILE),custom)
COMPOSE_FILES := $(COMPOSE_FILE)
COMPOSE_PROFILES :=
TIER_SERVICES := custom (COMPOSE_FILE from env)
else
$(error Unknown PROFILE "$(PROFILE)". Use: soho, www, small, medium, or custom)
endif

# calrs publishes no registry image and its source tree is not vendored in
# this repo (images/calrs/README.md). Enable the opt-in `calendar` profile
# only after building calrs:1.6.0 from the pinned upstream checkout, otherwise
# `make up` on a fresh clone would fail trying to pull/build a missing image.
CALENDAR ?= 0
CALENDAR_PROFILE := $(if $(filter 1,$(CALENDAR)),--profile calendar)
COMPOSE_PROFILES += $(CALENDAR_PROFILE)

FULL_COMPOSE := $(COMPOSE) $(COMPOSE_FILES) $(COMPOSE_PROFILES)

# ACME resolver NAME for the cms/web www vhost labels: the in-repo edge
# (compose-edge.yml) names its resolver `letsencrypt`, the fleet edge
# (ansible roles/traefik) `mytlschallenge` — the label default. A router
# naming an unknown resolver is DROPPED by Traefik (www.* 404s), so every
# target that boots the repo edge must export WEB_TLS_RESOLVER=letsencrypt.
ifeq ($(PROFILE),www)
export WEB_TLS_RESOLVER := letsencrypt
endif
ifneq (,$(filter up-all up-www bootstrap-all,$(MAKECMDGOALS)))
export WEB_TLS_RESOLVER := letsencrypt
endif

# ---------------------------------------------------------------------------
# Docker Compose Operations
# ---------------------------------------------------------------------------
up:
	@if [ "$${MAIL_BACKEND:-$$(grep -E '^MAIL_BACKEND=' .env 2>/dev/null | head -1 | cut -d= -f2 || true)}" = "mailcow" ] \
	   && case "$${COMPOSE_FILE:-}" in *"mail/stalwart.yml"*) true;; *) false;; esac; then \
	  echo -e "$(RED)✗ MAIL_BACKEND=mailcow but mail/stalwart.yml is in COMPOSE_FILE — mail backends are strictly exclusive (XOR); remove the stalwart overlay or switch back to MAIL_BACKEND=stalwart$(NC)"; \
	  exit 1; \
	fi
	@echo -e "$(BLUE)── starting openSME (profile: $(PROFILE), $(TIER_SERVICES)) ──$(NC)"
	@$(FULL_COMPOSE) --env-file $(TEST_ENV) up -d
	@echo -e "$(GREEN)✓ Stack started ($(TIER_SERVICES))$(NC)"

up-soho:
	@$(MAKE) up PROFILE=soho

up-small:
	@$(MAKE) up PROFILE=small

up-medium:
	@$(MAKE) up PROFILE=medium

# Start the IdP's login UI v2 (the page `authorize` redirects humans to).
# Rides the login-client PAT that `zitadel setup` seeds into the machinekey
# volume — only available AFTER the first init, which is why its
# `donotstart` profile keeps it out of every generic `up -d` (idm/zitadel.yml).
# Without it every browser login dead-ends in Zitadel's 404 (headless
# journeys via the Session API are unaffected).
up-login:
	@echo -e "$(BLUE)── starting the IdP login UI (zitadel-login) ──$(NC)"
	@$(FULL_COMPOSE) --env-file $(TEST_ENV) --profile donotstart up -d zitadel-login
	@echo -e "$(GREEN)✓ login UI started: https://$$(grep -E '^ZITADEL_DOMAIN=' .env 2>/dev/null | head -1 | cut -d= -f2 || echo auth.opensme.local)/ui/v2/login/ready$(NC)"

up-www:
	@$(MAKE) up PROFILE=www

build-web:
	@echo -e "$(BLUE)── building the storefront image (images/web) ──$(NC)"
	docker build -t opensme/web:0.1.0 images/web
	@echo -e "$(GREEN)✓ opensme/web:0.1.0 built$(NC)"

up-all:
	@echo -e "$(BLUE)── starting openSME (ALL services) ──$(NC)"
	@$(FULL_COMPOSE) $(WWW_FILES) --env-file $(TEST_ENV) \
		--profile paperless --profile tika --profile invoice --profile chat --profile element --profile collab --profile notes --profile ticketing --profile cms --profile store --profile www --profile ai --profile camunda $(CALENDAR_PROFILE) \
		up -d
	@echo -e "$(GREEN)✓ Stack started with all optional services$(NC)"

down:
	@$(FULL_COMPOSE) down --remove-orphans
	@echo -e "$(GREEN)✓ Stack stopped$(NC)"

down-volumes:
	@$(FULL_COMPOSE) down -v --remove-orphans
	@echo -e "$(RED)⚠ Volumes removed — data is gone!$(NC)"

status:
	@$(FULL_COMPOSE) ps

logs:
	@$(FULL_COMPOSE) logs -f --tail=100

pull:
	@$(FULL_COMPOSE) pull
	@echo -e "$(GREEN)✓ Images pulled$(NC)"

upgrade:
	@echo -e "$(BLUE)── safe upgrade: pre-flight + pull + rolling up ──$(NC)"
	@./scripts/upgrade.sh --all

# ---------------------------------------------------------------------------
# Mail backend — switch MAIL_BACKEND=stalwart|mailcow (strict XOR)
# ---------------------------------------------------------------------------
mailcow-up:      ## Boot the mailcow mail stack (requires MAIL_BACKEND=mailcow in .env)
	@bash scripts/mailcow.sh up

mailcow-down:    ## Stop + unwire mailcow (keeps volumes)
	@bash scripts/mailcow.sh down

mailcow-purge:   ## Stop + unwire mailcow AND destroy its data volumes
	@bash scripts/mailcow.sh down --purge

mailcow-status:  ## mailcow health overview
	@bash scripts/mailcow.sh status

mailcow-logs:    ## Follow mailcow logs
	@bash scripts/mailcow.sh logs

# ---------------------------------------------------------------------------
# Disk hygiene
# ---------------------------------------------------------------------------
prune:
	@echo -e "$(BLUE)── pruning stale images/volumes/networks (age filter, keep 72h) ──$(NC)"
	docker system prune --filter "until=72h" -f
	@echo -e "$(GREEN)✓ Pruned images/build cache/networks older than 72h (volumes kept)$(NC)"

logs-size:
	@echo -e "$(BLUE)── per-container JSON log footprint ──$(NC)"
	@docker ps -aq | while read c; do \
		name=$$(docker inspect --format '{{.Name}}' "$$c" | tr -d /); \
		size=$$(du -sh "/var/lib/docker/containers/$$c/$$c-json.log" 2>/dev/null | cut -f1); \
		printf "%-32s %s\n" "$$name" "$${size:-0B}"; \
	done
	@echo -e "$(GREEN)✓ See docs/PERFORMANCE.md for log retention settings$(NC)"

# ---------------------------------------------------------------------------
# Monitoring blueprint (monitoring/blackbox) — render blackbox scrape configs
# ---------------------------------------------------------------------------
monitoring-render:    ## Render blackbox scrape config from .env (standalone mode)
	@echo -e "$(BLUE)── blackbox blueprint: resolved probes ──$(NC)"
	@$(PYTHON) monitoring/blackbox/generate-scrape.py --env-file .env --print 2>&1
	@echo -e "$(BLUE)── writing monitoring/blackbox/standalone-prometheus.yml ──$(NC)"
	@$(PYTHON) monitoring/blackbox/generate-scrape.py --env-file .env --mode full \
		-o monitoring/blackbox/standalone-prometheus.yml
	@echo -e "$(GREEN)✓ rendered. See monitoring/blackbox/README.md (BLACKBOX_ADDR for central mode)$(NC)"

# ---------------------------------------------------------------------------
# Benchmark (tests/07-bench) — optional live-host measurements
# ---------------------------------------------------------------------------
bench:
	@echo -e "$(BLUE)── running benchmarks (docker stats sampling + HTTP latency) ──$(NC)"
	@$(PYTHON) tests/07-bench/run_bench.py --out docs/perf/benchmark-run.md 2>&1
	@echo -e "$(GREEN)✓ Benchmarks written to docs/perf/benchmark-run.md$(NC)"

# ---------------------------------------------------------------------------
# Layer 0 — Static Validation (no containers needed)
# ---------------------------------------------------------------------------
lint: compose-check yaml-lint env-check secret-scan perf-check py-lint
	@echo -e "$(GREEN)✅ All linting passed$(NC)"

# ────────────────────────────────────────────────────────────────
# Code quality (mirrors the CI "Code quality" job)
# ────────────────────────────────────────────────────────────────
fmt: ## Apply all formatters (rustfmt, gofmt)
	cd portal && cargo fmt
	gofmt -w internal/ .
	@echo -e "$(GREEN)✅ formats applied$(NC)"

lint-code: ## Format checks + linters + unit tests (no fixes) — what CI enforces
	@$(GO) version | awk '{ v=substr($$3,3)+0; if (v < 1.22) { \
		printf "❌ Go >= 1.22 required, found %s\n", $$3; \
		print "   hint: GO=/usr/local/go/bin/go make lint-code"; exit 1 } }'
	cd portal && cargo fmt --check
	cd portal && cargo clippy --all-targets -- -D warnings
	cd portal && cargo test
	@if [ -n "$$(gofmt -l . | grep -v node_modules)" ]; then \
		echo "unformatted Go files: $$(gofmt -l . | grep -v node_modules)"; exit 1; fi
	$(GO) vet ./...
	$(GO) test ./...
	shellcheck scripts/*.sh
	@echo -e "$(GREEN)✅ code quality gates passed$(NC)"

compose-check:
	@echo -e "$(BLUE)── docker compose config (profile: $(PROFILE)) ──$(NC)"
	@$(FULL_COMPOSE) --env-file $(TEST_ENV) config --quiet 2>&1
	@echo -e "$(GREEN)✓ compose config valid ($(PROFILE) profile)$(NC)"

yaml-lint:
	@echo -e "$(BLUE)── YAML syntax validation ──$(NC)"
	@$(PYTHON) tests/00-static/yaml_lint.py 2>&1

env-check:
	@echo -e "$(BLUE)── env completeness ──$(NC)"
	@$(PYTHON) tests/00-static/check_env.py 2>&1

py-lint:
	@echo -e "$(BLUE)── Python lint (ruff, config: ruff.toml) ──$(NC)"
	@command -v ruff >/dev/null || { echo "ruff not found — pip install 'ruff>=0.16'"; exit 1; }
	@ruff check tests/

secret-scan:
	@echo -e "$(BLUE)── secret scanning ──$(NC)"
	@$(PYTHON) tests/00-static/scan_secrets.py 2>&1

perf-check:
	@echo -e "$(BLUE)── performance & budget invariants ──$(NC)"
	@$(PYTHON) tests/00-static/check_perf.py 2>&1

# ---------------------------------------------------------------------------
# Layer 1 — Spec compliance (no containers needed)
# ---------------------------------------------------------------------------
specs:
	@echo -e "$(BLUE)── spec compliance ──$(NC)"
	@$(PYTHON) tests/01-specs/validate_specs.py 2>&1

# ---------------------------------------------------------------------------
# Layer 2 — Contract validation (no containers needed)
# ---------------------------------------------------------------------------
contracts:
	@echo -e "$(BLUE)── contract validation ──$(NC)"
	@$(PYTHON) tests/02-contracts/validate_contracts.py 2>&1

# AS6 agent self-maintenance gate — OPT-IN, NOT part of test-static/lint.
# Default is informational (never fails); enforce with AGENTIC_STRICT=1.
agentic-gate:
	@echo -e "$(BLUE)── AS6 agent self-maintenance gate (opt-in) ──$(NC)"
	@$(PYTHON) tests/00-static/check_agentic.py 2>&1

test-static:
	@echo "$(BLUE)── static layers 0-2 (single entry point) ──$(NC)"
	@$(PYTHON) tests/run.py --static 2>&1
	@echo "$(GREEN)✅ Static layers (0-2) complete$(NC)"

# ---------------------------------------------------------------------------
# Layer 3+ — Require running stack
# ---------------------------------------------------------------------------
container:
	@echo -e "$(BLUE)── layer 3: container health ──$(NC)"
	@$(FULL_COMPOSE) ps --format 'table {{.Name}}\t{{.Status}}' 2>&1

smoke:
	@echo -e "$(BLUE)── layer 3: smoke tests ──$(NC)"
	@$(PYTHON) tests/03-smoke/run.py $(DOMAIN) 2>&1

integration:
	@echo -e "$(BLUE)── layer 4: cross-service integration ──$(NC)"
	@$(PYTHON) tests/04-integration/run.py 2>&1

e2e:
	@echo -e "$(BLUE)── layer 5: e2e — SSO flows (requires running stack) ──$(NC)"
	@$(PYTHON) tests/05-e2e/run.py $(DOMAIN) 2>&1
	@$(PYTHON) tests/05-e2e/logout.py $(DOMAIN) 2>&1
	@$(PYTHON) tests/05-e2e/session_lifecycle.py $(DOMAIN) 2>&1
	@$(PYTHON) tests/05-e2e/stories.py $(DOMAIN) 2>&1
	@$(MAKE) saga

stories:
	@echo -e "$(BLUE)── layer 5: user-story journeys across epics (requires running stack) ──$(NC)"
	@$(PYTHON) tests/05-e2e/stories.py $(DOMAIN) 2>&1

saga:
	@echo -e "$(BLUE)── layer 5: saga journey blueprints (requires running stack) ──$(NC)"
	@for script in saga_onboarding saga_quote_to_cash saga_leave_request \
	            saga_support_ticket saga_publishing saga_team_knowledge \
	            saga_smoke; do \
		$(PYTHON) tests/05-e2e/$$script.py $(DOMAIN) 2>&1 || exit 1; \
	done

e2e-mail:
	@echo -e "$(BLUE)── layer 5: webmail + mail server (needs the mail profile) ──$(NC)"
	@echo -e "   requires Stalwart + SOGo from mail/stalwart.yml + mail/sogo.yml (skips when absent)"
	@echo -e "   checks the page, a real login, submission on 587 and delivery into the INBOX"
	@echo -e "   the SSO legs need provisioned users: make provision-mail-users"
	@$(PYTHON) tests/05-e2e/webmail.py $(DOMAIN) 2>&1

security:
	@echo -e "$(BLUE)── layer 6: security audit ──$(NC)"
	@$(PYTHON) tests/06-security/audit.py 2>&1

# ---------------------------------------------------------------------------
# Combined test targets
# ---------------------------------------------------------------------------
test: test-static container smoke integration
	@echo -e "$(GREEN)═══════════════════════════════════$(NC)"
	@echo -e "$(GREEN) Layers 0-4 complete (integration self-skips per service).$(NC)"
	@echo -e "$(GREEN)═══════════════════════════════════$(NC)"

test-all: test e2e security
	@echo -e "$(GREEN)═══════════════════════════════════$(NC)"
	@echo -e "$(GREEN) All test layers complete.$(NC)"
	@echo -e "$(GREEN)═══════════════════════════════════$(NC)"

# Full test runner (all layers via tests/run.py)
test-run:
	@$(TEST_RUNNER) --static --domain $(DOMAIN)

# ---------------------------------------------------------------------------
# Nix image builds (monitoring/nix/)
# ---------------------------------------------------------------------------
nix-build: nix-images

nix-images:
	@echo -e "$(BLUE)── building Nix monitoring images ──$(NC)"
	cd monitoring/nix && nix build .#dev-agent .#predictive-agent .#taskfleet
	@echo -e "$(GREEN)✅ Images built in monitoring/nix/result*$(NC)"

nix-load: nix-images
	@echo -e "$(BLUE)── loading Nix images into Docker ──$(NC)"
	docker load < monitoring/nix/result-dev-agent
	docker load < monitoring/nix/result-predictive-agent
	docker load < monitoring/nix/result-taskfleet
	docker tag dev-agent:latest-nix ghcr.io/tobias-weiss-ai-xr/dev-agent:latest
	docker tag predictive-agent:latest-nix ghcr.io/tobias-weiss-ai-xr/predictive-agent:latest
	docker tag taskfleet:latest-nix ghcr.io/tobias-weiss-ai-xr/taskfleet:latest
	@echo -e "$(GREEN)✅ Images loaded and tagged$(NC)"

# ---------------------------------------------------------------------------
# Dev maintenance bot (opensme-dev-agent)
# ---------------------------------------------------------------------------
agent-build:
	@echo -e "$(BLUE)── building dev-maintenance-bot image ──$(NC)"
	docker build -f opensme-dev-agent/Dockerfile -t ${DEV_MAINTENANCE_BOT_IMAGE:-opensme-dev-maintenance-bot:latest} .
	@echo -e "$(GREEN)✅ dev-maintenance-bot image built$(NC)"

agent-status:
	@docker run --rm -v opensme_dev-maintenance-bot-state:/var/lib/opensme:ro \
		--entrypoint /usr/local/bin/agent \
		${DEV_MAINTENANCE_BOT_IMAGE:-opensme-dev-maintenance-bot:latest} -status

# ---------------------------------------------------------------------------
# Backup / Restore
# ---------------------------------------------------------------------------
backup:
	@bash scripts/backup.sh --volumes

backup-db:
	@bash scripts/backup.sh

backup-dry-run:
	@bash scripts/backup.sh --volumes --dry-run

restore:
	@bash scripts/restore.sh --list
	@echo ""
	@echo "Run: make restore-from BACKUP=<timestamp> [PASSPHRASE=<p>]"
	@echo "Or:  ./scripts/restore.sh <timestamp>"

restore-from:
	@bash scripts/restore.sh $(BACKUP) $$([ -n "$$PASSPHRASE" ] && echo "--passphrase $(PASSPHRASE)")

# ---------------------------------------------------------------------------
# Demo User Provisioning
# ---------------------------------------------------------------------------
provision-demo-users:
	@bash scripts/provision-demo-users.sh --wait

provision-demo-users-clean:
	@bash scripts/provision-demo-users.sh --wait --clean

provision-demo-users-dry:
	@bash scripts/provision-demo-users.sh --dry-run

# Webmail SSO: users live in the IdP (Zitadel) and Postgres (sogo.mail_users
# for DAV/Basic); Stalwart auto-provisions its principal on first login, so
# provisioning writes the two rows that DON'T auto-appear.
provision-mail-users:
	@bash scripts/provision-demo-users.sh --component zitadel
	@bash scripts/provision-demo-users.sh --component stalwart

# ---------------------------------------------------------------------------
# Invoice Ninja Demo Provisioning
# ---------------------------------------------------------------------------
provision-invoice-demo:
	@bash scripts/provision-invoice-demo.sh

provision-invoice-demo-clean:
	@bash scripts/provision-invoice-demo.sh --clean

provision-invoice-demo-force:
	@bash scripts/provision-invoice-demo.sh --force

compliance:
	@python3 scripts/compliance.py

# ---------------------------------------------------------------------------
# Bootstrap / Cleanup
# ---------------------------------------------------------------------------
bootstrap:
	@echo -e "$(BLUE)── bootstrapping ──$(NC)"
	@./scripts/init-env.sh
	@pip install -r tests/requirements.txt 2>/dev/null || \
		echo -e "$(YELLOW)⚠ pip install skipped (install pyyaml manually: pip install pyyaml)$(NC)"
	@echo -e "$(GREEN)✅ Bootstrap complete — configure .env if needed, then: make up PROFILE=soho"

bpm-deploy:
	@echo -e "$(BLUE)── deploying BPMN seed processes ──$(NC)"
	@./bootstrap/bpmn-deploy.sh

bpm-undeploy:
	@./bootstrap/bpmn-deploy.sh --undeploy all

survey-deploy:
	@echo -e "$(BLUE)── provisioning example LimeSurvey survey ──$(NC)"
	@./bootstrap/survey-deploy.sh

survey-delete:
	@./bootstrap/survey-deploy.sh --delete

survey-up:
	@echo -e "$(BLUE)── starting surveys overlay (not part of up-all) ──$(NC)"
	@$(COMPOSE) --env-file $(TEST_ENV) -f docker-compose.yml -f services/limesurvey.yml --profile surveys up -d

# ---------------------------------------------------------------------------
# Lifecycle: bootstrap (all services + provision) / provision / deprovision
# ---------------------------------------------------------------------------
# bootstrap-all  greenfield bring-up of EVERY service then provision it
#                (env -> up-all -> surveys overlay -> provision.sh)
# provision      idempotently provision OIDC clients, demo users, mail rows,
#                BPMN processes and the example survey
# deprovision    reverse provision (survey, BPMN, users, OIDC clients);
#                --data additionally destroys containers + volumes
bootstrap-all:
	@bash scripts/bootstrap.sh

bootstrap-www:
	@bash scripts/bootstrap.sh --tier www

# demo        the 2-minute local eval (website tier ON, --no-website skips)
# demo-dry    plan only: chain, profiles, tier — zero side effects
# demo-live   public HTTPS demo on its own edge (production CA; needs DNS)
demo:
	@bash scripts/demo.sh

demo-dry:
	@bash scripts/demo.sh --dry-run

demo-live:
	@bash scripts/demo-live.sh

preflight:
	@bash scripts/preflight.sh

verify:
	@bash scripts/verify-stack.sh

seed:
	@echo -e "$(BLUE)── importing seed documents into Paperless ──$(NC)"
	@bash bootstrap/seed-deploy.sh

seed-delete:
	@bash bootstrap/seed-deploy.sh --delete

provision:
	@bash scripts/provision.sh

deprovision:
	@bash scripts/deprovision.sh

clean:
	@rm -rf tests/05-e2e/test-results/ tests/05-e2e/playwright-report/
	@rm -f /tmp/opensme-test-*.json
	@echo -e "$(GREEN)✓ Test artifacts cleaned$(NC)"

# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------
help:
	@echo ""
	@echo -e "$(BLUE)openSME — Makefile (PROFILE=$(PROFILE))$(NC)"
	@echo ""
	@echo "  $(GREEN)Architecture: core + optional overlays$(NC)"
	@echo "    Core: Traefik, PostgreSQL, PgBouncer, Redis, Memcached, Portal"
	@echo "    IDM:  Zitadel (default) or Casdoor (idm/casdoor.yml)"
	@echo "    Overlays: opencloud, stalwart, sogo, paperless, monitoring"
	@echo "    Mail backend (XOR): MAIL_BACKEND=stalwart (default) | mailcow → make mailcow-up/-down"
	@echo "    Service profiles:"
	@echo "      --profile invoice   Invoice Ninja (invoicing)"
	@echo "      --profile paperless Paperless-ngx + Gotenberg (document management)"
	@echo "      --profile tika      Paperless-Tika (enhanced OCR)"
	@echo "      --profile chat      Synapse (Matrix chat)"
	@echo "      --profile element   Element-Web (Matrix client)"
	@echo "      --profile collab    CryptPad (collaborative docs)"
	@echo "      --profile ticketing Nosdesk helpdesk (tickets + KB)"
	@echo "      --profile cms       crap-cms (lightweight website CMS)"
	@echo "      --profile store     RaisFast (e-commerce storefront)"
	@echo "      --profile www       opensme-web storefront + cms (the company"
	@echo "                          website + shop on www.*)"
	@echo "      --profile ai        llama.cpp (local OpenAI-compatible backend)"
	@echo "      --profile notes     Notes/Impress (collaborative editing)"
	@echo "      --profile calendar  calrs booking + Radicale CalDAV (opt-in: CALENDAR=1)"
	@echo "                          requires calrs:1.6.0 prebuilt from the upstream"
	@echo "                          checkout — see images/calrs/README.md"
	@echo ""
	@echo "  $(GREEN)VPS Tiers$(NC)"
	@echo "    make up PROFILE=soho     4c /  8 GB  (core only)"
	@echo "    make up PROFILE=www      1c /  2 GB  (website-only: traefik + cms"
	@echo "                             + cms-rest + web — no portal/IdP)"
	@echo "    make up PROFILE=small    8c / 24 GB  (core + office + paperless)"
	@echo "    make up PROFILE=medium  16c / 48 GB  (core + office + mail + paperless)"
	@echo "    make up-login          Start the IdP login UI (needed for browser logins)"
	@echo "    make up PROFILE=custom   Use COMPOSE_FILE from env"
	@echo ""
	@echo "  $(GREEN)Operations$(NC)"
	@echo "    make up                  Start stack (PROFILE=soho|www|small|medium)"
	@echo "    make up-www              Website-only tier (traefik + cms + web)"
	@echo "    make build-web           Build the storefront image (images/web)"
	@echo "    make up-all              Start with ALL optional services"
	@echo "    make bootstrap-all       Greenfield: .env + ALL services + provision"
	@echo "    make bootstrap-www       Greenfield website-only: .env + www tier +"
	@echo "                             cms-seed (--tier www)"
	@echo "    make demo                2-minute local demo (storefront + portal)"
	@echo "    make demo-dry            Demo plan only (chain + profiles, no boot)"
	@echo "    make demo-live           Public HTTPS demo (own edge, real certs)"
	@echo "    make preflight          Host/stack readiness checks (fail-fast)"
	@echo "    make verify             Verify stack: containers + endpoints + SSO"
	@echo "    make seed               Seed demo documents into Paperless"
	@echo "    make provision           Idempotently provision OIDC clients, demo"
	@echo "                             users, mail rows, BPMN + example survey"
	@echo "                             + seed content (paperless profile)"
	@echo "    make deprovision         Reverse provision (state; --data wipes volumes)"
	@echo "    make down                Stop stack"
	@echo "    make down-volumes        Stop + remove volumes (data loss!)"
	@echo "    make status              Show container status"
	@echo "    make logs                Tail logs"
	@echo "    make pull                Pull images"
	@echo ""
	@echo -e "  $(GREEN)Demo Third-Party Setup$(NC)"
	@echo "    make provision-demo-users    Provision 12 demo users in Zitadel (12 person SME)"
	@echo "    make provision-demo-users-clean  Delete + re-provision demo users"
	@echo "    make provision-demo-users-dry    Show demo user config (JSON) without provisioning"
	@echo "    make provision-mail-users    Provision the 12 demo users (IdP accounts + SOGo mail_users rows)"
	@echo "    make provision-invoice-demo   Provision GraphWiz AI demo tenant in Invoice Ninja"
	@echo "    make provision-invoice-demo-clean   Remove demo data from Invoice Ninja"
	@echo "    make provision-invoice-demo-force  Force re-provision Invoice Ninja demo"
	@echo "    make compliance              Generate compliance reports (JSON + MD)"
	@echo ""
	@echo -e "  $(GREEN)Demo Quickstart$(NC)"
	@echo "    ./scripts/demo.sh              Full demo stack (core + Zitadel + OpenCloud)"
	@echo "    ./scripts/demo.sh --with-demo-users      + 12 demo users auto-provisioned"
	@echo "    ./scripts/demo.sh --with-bpmn            + sample workflows (if engine active)"
	@echo "    ./scripts/demo.sh --with-seed-content     + seed content hint"
	@echo "    ./scripts/demo.sh --all-demo              All of the above"
	@echo ""
	@echo -e "  $(GREEN)Testing (Spec / Contract / Test scaffold)$(NC)"
	@echo "    make lint                Layer 0: compose-check + yaml-lint + env-check + secret-scan"
	@echo "    make specs               Layer 1: spec compliance (compose files match specs/)"
	@echo "    make contracts           Layer 2: contract validation (env, ports, health, networks, security)"
	@echo "    make test-static         Layers 0-2 (all static checks, no running stack)"
	@echo "    make container           Layer 3: container health (requires stack)"
	@echo "    make smoke               Layer 3: HTTP smoke tests (requires stack)"
	@echo "    make integration         Layer 4: cross-service wiring tests"
	@echo "    make e2e                 Layer 5: e2e SSO/OIDC flows (running stack; e.g. make e2e DOMAIN=opensme.local)"
	@echo "    make saga                Layer 5: saga journey blueprints (running stack; skips cleanly on partial deployments)"
	@echo "    make security            Layer 6: security audit (exposed ports, secrets, TLS)"
	@echo "    make test                Layers 0-3 (static + container + smoke)"
	@echo "    make test-all            Layers 0-6 (full suite)"
	@echo "    make test-run            Full test runner (python3 tests/run.py --static)"
	@echo "    make fmt                 Apply all formatters (rustfmt, gofmt)"
	@echo "    make lint-code           CI code-quality gates (fmt/clippy/vet/test/shellcheck)"
	@echo ""
	@echo -e "  $(GREEN)Backup / Restore$(NC)"
	@echo "    make backup              Full backup (PG + Traefik + volumes)"
	@echo "    make backup-db           PostgreSQL + Traefik only"
	@echo "    make backup-dry-run      Preview backup"
	@echo "    make restore             List available backups"
	@echo "    make restore-from BACKUP=<ts> [PASSPHRASE=<p>]  Restore from backup (PASSPHRASE for .enc backups)"
	@echo ""
	@echo -e "  $(GREEN)Monitoring images (Nix)$(NC)"
	@echo "    make nix-build            Build dev-agent, predictive-agent, taskfleet images"
	@echo "    make nix-load             Build + load into Docker + tag for registry"
	@echo ""
	@echo -e "  $(GREEN)Dev maintenance bot$(NC)"
	@echo "    make agent-build          Build the dev-maintenance-bot image"
	@echo "    make agent-status         Print the bot's persisted status"
	@echo ""
	@echo -e "  $(GREEN)Other$(NC)"
	@echo "    make bootstrap           Generate a working .env (random secrets) + test deps"
	@echo "    make bpm-deploy          Deploy seed BPMN processes to the Operaton engine"
	@echo "    make clean               Remove test artifacts"
	@echo ""

# ── SSO & Provisioning Monitoring (single services) ─────────────────
provision-status: ## Show provisioning status for all single services
	@./scripts/provision-demo-users.sh --status

provision-monitor: ## Monitor provisioning across all single services
	@./scripts/provision-demo-users.sh --monitor

sso-check: ## Check SSO redirect health for all single services
	@./scripts/sso-check.sh

sso-monitor: ## Monitor SSO health for all single services
	@./scripts/sso-check.sh

# ── Portal Web UI (Next.js frontend, portal/web) ─────────────────
portal-web-install: ## Install portal/web dependencies (npm ci)
	cd portal/web && npm ci

portal-web-lint: ## ESLint (portal/web)
	cd portal/web && npm run lint

portal-web-typecheck: ## TypeScript noEmit (portal/web)
	cd portal/web && npm run typecheck

portal-web-test: ## Vitest unit tests (portal/web)
	cd portal/web && npm test

portal-web-build: ## Next.js standalone production build (portal/web)
	cd portal/web && npm run build

portal-web-image: ## Build the portal-web container image (for docker save | docker load)
	docker build -t compose-portal-web:latest -f portal/web/Dockerfile portal/web

# ── Paperless-ngx (OIDC-enabled image, images/paperless-oidc) ───
paperless-oidc-image: ## Build the allauth/OIDC-enabled paperless image
	docker build -t ghcr.io/tobias-weiss-ai-xr/opensme-compose/paperless-ngx:3.6.2-oidc \
	  --build-context lab-ca=traefik/certs \
	  -f images/paperless-oidc/Dockerfile images/paperless-oidc

# ── NosDesk ticketing (self-built from upstream; ghcr release is amd64-only) ─
nosdesk-image: ## Build the NosDesk ticketing image from upstream source
	./scripts/build-nosdesk.sh

