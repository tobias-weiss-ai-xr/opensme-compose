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

1. **Supply-chain gate is still warning-only.** `SBOM_BASELINE=1`, 5156
   CRITICAL/HIGH findings untriaged, 9 images unscanned, and zero digest-pinned
   images in the audit. Triage and set `SBOM_BASELINE=0` for blocking CI.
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
7. **Broker CSRF guard is Origin-based**, not a token. For a browser-facing
   public edge, add a CSRF token or strict portal-side proxy and HTTPS cookies.
