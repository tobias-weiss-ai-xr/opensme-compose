<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# Security hardening — review remediation

This document records the security review's implemented fixes and the risks
that remain. The executable artifacts (compose, contracts, tests) are normative;
this prose explains the hardening choices.

## Implemented in this pass

### Portal authorization

- `PORTAL_ADMIN_EMAILS` is a comma-separated operator/admin allowlist.
- `POST /api/events/publish` with `broadcast.requested` requires an operator
  admin. Any signed-in member cannot trigger the broadcast.
- `POST /api/intercom` accepts `kind=note` from any signed-in member, but
  `kind=info` / `kind=warn` operator banners require an admin.
- `DELETE /api/intercom/{id}` requires the note author or an operator admin.
- Task reassignment is limited to the task author, current assignee, or an
  operator admin; unrelated members cannot reassign a task to themselves and
  then use the completion rule. Task delete/complete keeps the author/assignee
  rule, with an admin override.

### Monitoring APIs

- `dev-agent` and `predictive-agent` bind their metrics/API endpoints to
  loopback (`127.0.0.1`) by default. `/status`, `/history`, `/cache`,
  `/reanalyze`, `/heal`, and draft-approval endpoints are no longer exposed to
  every peer container. `DEV_AGENT_ALLOW_HEAL` remains off by default.
- Operators can override the bind addresses explicitly for a bridge-address
  curl/extension path, but that is a deliberate trust-boundary change.

### Taskfleet

- `TF_LOCAL_ONLY=1` is the default, blocking external API workers.
- The read-write `/var/run/docker.sock` mount remains a high-privilege surface;
  run taskfleet only on a dedicated build host and remove the mount if it does
  not build containers. This is documented, not eliminated.

### Broker hardening

- Exact `INTERCOM_BROKER_ALLOWED_ORIGINS` allowlist instead of a catch-all
  HTTPS regex.
- Browser mutations on `/broker/*` require an allowed `Origin` header
  (CSRF-style origin guard); `/mcp` remains bearer-authenticated.
- `INTERCOM_BROKER_MAX_BODY_BYTES` caps request bodies.
- Memory-session fallback has a TTL and `INTERCOM_BROKER_MEMORY_SESSION_MAX`
  cap; Redis outages fail safe without unbounded growth.
- Session cookies are `Secure` automatically when `INTERCOM_BROKER_PUBLIC_URL`
  is HTTPS. The overlay still has no public Traefik router by default.
- Security headers (`nosniff`, `no-referrer`, `DENY` framing) are added.

### OpenWebUI bootstrap

- Signup, OAuth signup, and email account-merging default to `false`.
- `OPENWEBUI_FORWARD_USER_INFO_HEADERS=false` by default.
- Required Zitadel OAuth variables are documented and added to `.env.example`:
  `OPENWEBUI_OAUTH_CLIENT_ID`, `OPENWEBUI_OAUTH_CLIENT_SECRET`,
  `OPENID_PROVIDER_URL`.
- Bootstrap instruction: enable signup once, create the known admin, then
  disable signup and recreate. Do not leave `CHANGEME` secrets in production.

### AI authentication and bot invitations

- `services/ai.yml` requires `AI_API_KEY`; the AI route is not open by default.
- `services/ai-bot.yml` requires `E2E_TESTUSER_PASSWORD` rather than falling
  back to `eval2026`.
- `scripts/ai-room-bot.py` refuses arbitrary Matrix invites unless the room ID
  is in `AI_BOT_ALLOWED_ROOMS`; empty means no arbitrary invites. `!brief`
  therefore stays within explicitly allowed rooms.

### Contract completeness

- AI overlays (`services/ai.yml`, `services/ai-bot.yml`, `services/litellm.yml`,
  `services/openwebui.yml`) are now covered by env/network/security contracts.
- LiteLLM's `127.0.0.1:4000` host-side test port is an explicit loopback-only
  exception in the port contract.

## Remaining risks / follow-ups

1. **Supply-chain gate is still warning-only for upstream images.**
   `SBOM_BASELINE=1`; owned images are gate-blocked (VEX-justified CRITICALs
   pass). Per-CVE triage continues; set `SBOM_BASELINE=0` when the upstream
   pool is triaged or at a defensible cut.
2. **Cloud bridge still uses one shared WebDAV service account.** Any signed-in
   portal user can access that account's tree. This is a single-tenant boundary,
   not per-user isolation.
3. **Committed lab TLS key.** `traefik/certs/selfsigned.key` is the only tracked
   private-key file and is pinned to an explicit scanner allowlist (`PRIVATE_KEY_FIXTURE_ALLOWLIST`
   in `tests/00-static/scan_secrets.py`) — any other tracked `.key`/`.pem` file now
   fails the secret scan (mutation-guarded). The fixture itself is a regenerable
   throwaway (`scripts/gen-lab-cert.sh`, `*.lab` SANs only); do not reuse it in
   production and keep it off public-facing deployments.
4. **`eval2026` demo baseline (demo IdP user).** All production-path fallbacks
   are gone: portal broadcast, `booking-notify.sh`, `provision-sogo-caldav.sh`
   and `sogo6-webmail-activate.sh` require `MATRIX_PASSWORD` / `E2E_TESTUSER_PASSWORD`
   from the environment (read-only `--dry-run`/`--check` still work without).
   The literal remains only in the demo IdP user fixture and e2e test files,
   which is the intended single-tenant demo credential.
5. **Taskfleet Docker socket** is still read-write and runs root; pin/triage the
   un-scanned `taskfleet:latest` image and isolate it on a dedicated host.
6. **Portal AI summarize/draft scrub.** CLOSED: intercom transcripts are
   now scrubbed (secrets, private IPs, internal hostnames, user paths) in
   `buildTranscript` before any summarize/draft prompt leaves the stack —
   gated by `tests/00-static/check_portal_ai_privacy.py` and the
   `portal-ai-scrub-removed` mutation. Remaining: an explicit consent
   banner if the upstream leaves the stack.
7. **Broker CSRF guard is Origin-based**, not a token. CLOSED (2026-11-29): `/broker/*`
   mutations now additionally require a double-submit CSRF token — login
   issues a per-session token in the `INTERCOM_BROKER_CSRF` cookie
   (`SameSite=Strict`, JS-readable) and mutations must echo it in
   `X-CSRF-Token` (constant-time compare). Pinned by `check_intercom_broker.py`
   (B12) and covered by the broker e2e journey. The origin guard stays as
   defense in depth.


## Hardening pass 2026-11-30b (docker socket isolation, M12)

- **Raw docker.sock mounts are proxy-only now.** `monitoring/taskfleet.yml`
  lost its read-write socket mount (root-equivalent on the host); the fleet
  reaches the daemon via `DOCKER_HOST=tcp://taskfleet-docker-proxy:2375`
  (tecnativa/docker-socket-proxy:0.3.0, grants: containers/images/build/
  session/networks/volumes/exec/system + POST — no swarm/node/secrets).
  dev-agent, dev-maintenance-bot and predictive-agent dropped their `:ro`
  socket mounts (which never stopped POSTs — the bind flag is cosmetic on a
  socket) and use the shared GET-only `docker-proxy-ro` (CONTAINERS+SYSTEM,
  POST denied). Both proxies live on internal-only networks unreachable
  from opensme-net peers; grants verified live (GET ok / POST 403 /
  `compose up --build` over the RW proxy works end-to-end).
- **New check M12** in `check_monitoring.py` (proxy-only socket mounts +
  DOCKER_HOST=tcp:// consumers), enforced across the monitoring chain;
  `check_agent.py`'s "docker-readonly" semantics migrated from `:ro` mount
  (meaningless) to the RO-proxy wiring; `contracts/agents.yml` and
  `specs/monitoring.yml` updated (taskfleet tool renamed docker-build-api,
  proxy services spec'd, stale `predictive-agent:latest` spec default fixed
  to the digest-pinned owned ref). Healthcheck gate satisfied via
  `nc -z 127.0.0.1 2375`; `DISABLE_IPV6=1` required on this host's kernel
  (haproxy `[::]:2375` bind otherwise fails at startup).
- **Completed in the same pass**: traefik (root compose) now also reaches
  the daemon via its RO `traefik-docker-proxy` sidecar (profile standalone;
  grants containers/networks/system — POST denied, verified live), and M12
  covers `docker-compose.yml`. Mailcow stays upstream-managed (submodule,
  out of scope).

## Hardening pass 2026-11-30 (owned-namespace saturation, round 2)

- **All repo-built images now live in the owned ghcr namespace (M11).**
  calrs (`…/calrs:1.6.0-openSME`), vc-room (`…/vc-room:1.0.0`),
  paperless-ngx (`…/paperless-ngx:3.5.1-oidc`, rebased from 3.3.4 — anchor
  patch verified on the 3.5.1 base) and intercom-broker
  (`…/intercom-broker:0.1.0`) default to exactly the versioned refs CI
  builds and pushes (`nix-images.yml` gained Dockerfile-image build/push in
  both the x86 and the arm64 job, tags derived from the Dockerfile FROM
  line / `intercom-broker/VERSION`). Compose defaults, spec mirrors and
  `.env.example` are pinned by new check M11 in `check_monitoring.py`
  (mutation tooth `owned-local-build-namespace` proves it flips). The old
  local tags (`calrs:1.6.0`, `opensme/paperless-ngx:3.3.4-oidc`,
  `opensme/intercom-broker:0.1.0`) are gone from the inventory.
- **VEX-justified exceptions unblock the owned gate.**
  `image_security_audit.py` now subtracts `not_affected` statements from
  `docs/sbom/openvex.json` (per finding) from the owned-CRITICAL tally;
  justified images surface in `vex_justified_review`, unjustified CRITICALs
  still block. First triage entries in `sbom-triage.json` (all verified):
  calrs CVE-2026-46428 (lettre boring-tls — calrs compiles rustls only,
  vulnerable module not linked), paperless CVE-2026-135736 (libavfilter
  deband via sendcmd/zmq — no ffmpeg binary, no filter graph in the image),
  CVE-2026-44172/49261 (mariadb client family — stack is PostgreSQL-only),
  CVE-2026-6653 (system libxml2 — lxml wheel bundles fixed 2.14.6).
  nltk CRITICAL CVE-2026-128138 was FIXED in-image (pip bump 3.10.3→3.10.4).
- **Evidence chain regenerated**: 64/64 scans, audit rc=0 with zero
  recommendations, freshness PASS, fleet CRITICAL 137→113. Untriaged
  CRIT/HIGH pool 3801→3620.

## Hardening pass 2026-11-29 (image security saturation)

- **Scan coverage 64/64.** All canonical images now have Trivy evidence: the 9
  previously-unscanned images were scanned (calrs:1.6.0, paperless-ngx:3.3.4-oidc,
  opencloud:9.1.0-nix, invoiceninja-pg:5, vc-room:1.0.0, raisfast:0.4.2,
  opensme-dev-maintenance-bot, dev-agent, taskfleet). `scan-sbom.sh` gained a
  syft → `trivy sbom` fallback for nix streamLayeredImages that `trivy image`
  cannot unpack (opencloud). All artifacts imported with correct meta sidecars.
- **Owned-image CRITICAL gate (blocking).** `image_security_audit.py` fails on any
  CRITICAL in `ghcr.io/tobias-weiss-ai-xr/opensme-compose/*` regardless of
  `SBOM_BASELINE`. Validated by `check_sbom.py` against the committed audit.
- **Monitoring images got real provenance.** dev-agent/predictive-agent/taskfleet
  were referenced as `ghcr.io/tobias-weiss-ai-xr/<name>:latest` — packages that
  never existed (404). They are now versioned (3.1.0 / 4.0.0 / 1.0.0), built from
  `monitoring/nix`, and pushed by `nix-images.yml` to the owned
  `opensme-compose/` namespace; compose defaults + spec mirrors retargeted;
  drift pinned by `check_monitoring.py` M10. allowlist lost the 4 obsolete
  rolling entries.
- **dev-agent no longer ships a container runtime.** The image carried dockerd,
  containerd, runc, buildx, compose (24 CRITICAL from their Go stdlib alone).
  Now `docker-client` only. nixpkgs base bumped 25.05 (frozen 2026-01-02) →
  26.11 for BOTH flakes; predictive-agent 594→28 HIGH, taskfleet 632→38 HIGH,
  dev-agent 594→7 HIGH, 0 CRITICAL everywhere owned.
- **maintenance-bot bases refreshed** (golang:1.22-alpine → 1.25-alpine,
  alpine:3.19 → 3.22): 1 CRITICAL → 0.
- **Broker CSRF token (double-submit)** added on top of the Origin guard:
  `INTERCOM_BROKER_CSRF` cookie (SameSite=Strict) + `X-CSRF-Token` header on
  `/broker/*` mutations, constant-time compare, cleared on logout. Pinned by
  B12 + e2e (IB19 extended). security-hardening #7 CLOSED.
- Follow-ups: per-CVE VEX triage of upstream findings then `SBOM_BASELINE=0`;
  digest-pin owned refs after the first CI push creates the ghcr packages.
