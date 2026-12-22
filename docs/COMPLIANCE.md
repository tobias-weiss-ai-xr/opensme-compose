# openSME Compliance

This document describes the compliance testing and reporting infrastructure for openSME.

## Quick Start

Generate compliance reports:

```bash
make compliance
```

This runs the full static test suite and produces timestamped reports in `target/compliance/`:
- `compliance-<timestamp>.json` — Machine-readable JSON report
- `compliance-<timestamp>.md` — Human-readable Markdown report

## Reports

### JSON Report

The JSON report contains:
- Timestamp of the run
- Overall compliance status (PASS/FAIL)
- Exit code of the test suite
- Total duration in seconds
- Command that was executed
- Git information (branch, commit, dirty status)
- Environment information (OS, Python version, hostname)
- Test result counts (passed, failed, warnings, skipped)
- Full stdout and stderr from the test run

### Markdown Report

The Markdown report is designed for human consumption and includes:
- Status summary (PASS/FAIL)
- Timing information
- Git context
- Environment details
- Test result counts
- Full command output
- Error output (if any)

## Usage Examples

```bash
# Run compliance with default output location
make compliance

# Run compliance with custom output directory
python3 scripts/compliance.py /path/to/reports

# Self-check the compliance script
python3 scripts/compliance.py --selfcheck
```

## Integration

### CI/CD

The compliance script is designed to run in CI/CD pipelines. Exit codes:
- `0` — All tests passed, compliance achieved
- `1` — Tests failed, compliance not achieved

Example CI step:

```yaml
- name: Compliance Check
  run: make compliance
```

### Scheduling

Run compliance reports on a schedule to track regression:

```bash
# Daily compliance report
0 2 * * * cd /path/to/openSME-compose && make compliance
```

## GDPR: per-user export & erase (Art. 15 / Art. 17 DSGVO)

GDPR/DSGVO requests are a right with a deadline (Art. 12(3): one month), so
they are handled by TWO runnable scripts — not by prose or manual SQL:

| Script | Right | What it does |
|--------|-------|--------------|
| `scripts/gdpr-export.py` | Art. 15 (Auskunft) | Gathers everything the fleet holds about ONE data subject — Zitadel profile + org memberships (+ PAT/machine-key counts), the postgres rows that reference them, paperless documents tagged `user:<email>` (or owned by them), openCloud drive entries — into one JSON (or `--zip`) bundle with per-section provenance. |
| `scripts/gdpr-erase.py` | Art. 17 (Löschung) | Erases ONE subject as a FIXED cascade: **zitadel → postgres row-check → paperless → opencloud**. |

### The erase cascade is fail-closed

1. **zitadel** — delete the user (v2 `DeleteUser`); the cascade takes auth
   methods, PATs, machine keys, memberships and Zitadel's own projection
   rows with the account.
2. **postgres** — row-count check across the fleet databases. If ANY row
   still references the subject, the erase **aborts** (exit 1,
   `aborted_at: postgres`) BEFORE any content system is touched: a
   half-erased subject (identity gone, data left) is the worst possible
   Art. 17 outcome. Zitadel-owned tables are marked
   `cleared_by_zitadel_cascade` — their rows died in step 1.
3. **paperless** — delete the documents tagged `user:<email>` / owned by
   the subject.
4. **opencloud** — delete the subject's drive (files + the shares they
   granted).

The erase log records the cascade order it actually ran (`order`) plus
per-step status/detail, so an auditor can diff contract vs. reality.

### Safety rails

- A real erase **refuses to run without `--yes`** (exit 2) — no prompt,
  no "assume yes later".
- `--dry-run` lists what WOULD be erased, in cascade order, and **touches
  nothing** (no transport call, no state write; `--out-state` is ignored).
- Every emitted artifact (bundle, plan, erase log, post-erase state) goes
  through key-shaped **redaction** — `token`/`secret`/`password`/
  `api_key`/`credential`/PAT keys are replaced with `[REDACTED]`. Art. 15
  is a right to the DATA, never to the fleet's credentials (counts stay
  visible; material never does).
- Unknown principals abort at zitadel (exit 1) — the tool never guesses.

### Offline mode: `--state <fixture.json>`

Both scripts run without a stack: `--state` treats a JSON fixture as the
whole fleet state (no transport is ever called — the test suite poisons
the seams to prove it). Fixture schema:

```json
{
  "zitadel": {"users": [{"id": "u-1", "userName": "jane.doe",
    "profile": {"email": "jane.doe@testwerk.example"},
    "memberships": [{"orgId": "org-24", "role": "ORG_OWNER"}],
    "personalAccessTokens": 2, "machineKeys": 1}]},
  "postgres": {"databases": [{"name": "notes", "tables": [
    {"schema": "public", "table": "notes_note", "rows": 2,
     "samples": [{"title": "…"}]}]}]},
  "paperless": {"documents": [{"id": 4711, "owner": "jane.doe@…",
    "tags": ["user:jane.doe@…"]}]},
  "opencloud": {"files": [{"path": "jane/x.pdf", "owner": "jane.doe@…"}],
    "shares_granted_by_user": 3}
}
```

`rows` is the per-table row count that still references the subject (what
the live `information_schema` probe returns); tables marked
`cleared_by_zitadel_cascade: true` are zitadel-owned and assumed emptied
by cascade step 1. A real erase additionally writes the post-erase state
to `--out-state` for the audit file.

### Live mode (operator)

Without `--state` the same cascade runs over the four transport seams
(`_zitadel_http` / `_pg_script` / `_paperless_http` / `_opencloud_http` —
the single-seam pattern of `scripts/bootstrap-company.py`). Credentials
come from the environment and are never logged:
`ZITADEL_BASE`/`ZITADEL_PAT`, `PAPERLESS_BASE`/`PAPERLESS_TOKEN`,
`OPENCLOUD_BASE`/`OPENCLOUD_TOKEN`, `GDPR_DATABASES` (comma-separated
row-check list, default `zitadel,paperless,notes,invoiceninja`).

### Test wiring

`tests/00-static/check_gdpr_erase.py` (Layer 0) pins the whole contract
offline: executability, cascade order, dry-run touches nothing, the
fail-closed row-check aborts before paperless/opencloud, the `--yes`
gate, the Art. 15 JSON/zip bundle, and redaction. The mutation tooth
`gdpr-erase-row-check-disabled` (in `tests/00-static/check_mutations.py`)
flips the row-check off and proves the gate goes red.

## Secret rotation: Zitadel OIDC client secrets (P6)

OIDC client secrets are bearer-equivalent credentials with a **90-day**
rotation cadence (`ROTATION_CADENCE_DAYS` in
`scripts/rotate-client-secret.py`), so "the operator knows where the
secret lives" is not a control — rotation is ONE command with an audit
log, like the GDPR exit above.

### Scope — which clients rotate

Every CONFIDENTIAL OIDC client the fleet registers via
`scripts/zitadel-client.sh --app <kind>` rotates on the cadence above
(and immediately on suspicion):

| Client | Surface | Secret env sink (vault — never the repo) |
|--------|---------|-------------------------------------------|
| `portal` | portal/web NextAuth callback | `PORTAL_OIDC_CLIENT_SECRET` |
| `paperless` | paperless-ngx SSO | `PAPERLESS_OIDC_CLIENT_SECRET` |
| `chat` | tuwunel/synapse + Element (matrix SSO) | `SYNAPSE_OIDC_CLIENT_SECRET` |
| `calrs` | calendar booking (P3-3) | `CALRS_OIDC_CLIENT_SECRET` |
| `notes` | impress/django notes | `NOTES_OIDC_CLIENT_SECRET` |
| `ticketing` | nosdesk helpdesk | `NOSDESK_OIDC_CLIENT_SECRET` |
| `sogo` | webmail | `SOGO_OIDC_CLIENT_SECRET` |
| `opencloud` | oCIS drive | `OC_OIDC_CLIENT_SECRET` |
| `operaton` | BPMN webapps | `OPERATON_OIDC_CLIENT_SECRET` |
| `invoiceninja` | Invoice Ninja | `INVOICENINJA_OIDC_CLIENT_SECRET` |
| `intercom-broker` | OIDC API broker / agent principals | `INTERCOM_BROKER_OIDC_CLIENT_SECRET` |
| `openwebui-mcp` | OpenWebUI MCP adapter | `OPENWEBUI_MCP_OIDC_CLIENT_SECRET` |

### The rotation is three management calls plus a local hand-over

1. **resolve-app** — `POST /management/v1/projects/_search`, then per
   project `POST /management/v1/projects/{projectId}/apps/_search`,
   matching the app whose `oidcConfig.clientId` equals the requested
   client id (the same query shape `zitadel-client.sh` uses — the
   operator never supplies an app id).
2. **generate-new-secret** —
   `POST /management/v1/projects/{projectId}/apps/{appId}/generate_client_secret`:
   Zitadel mints a NEW secret and invalidates the previous one at that
   instant (single-secret cutover, documented Zitadel semantics).
3. **hand-over** — the NEW secret is written ONLY to `--out-file` (the
   vault sink, mode 0600). stdout and the audit log carry a sha256
   fingerprint and `[REDACTED]` — never material.
4. **retire-old** — optional (`--retire-old`): close a dual-secret grace
   window by `DELETE …/apps/{appId}/secrets/{secretId}` for the previous
   secret id (`--old-secret-id`); without an id the cutover
   invalidation of step 2 is recorded instead.

### Safety rails

- A real rotation **refuses to run without `--yes`** and **without
  `--out-file`** (exit 2) — a rotation that cannot hand its secret over
  must not mint it. It likewise refuses `--old-secret-id` without
  `--retire-old`: contradictory flags must not leave the grace window
  open while the audit claims otherwise.
- `--dry-run` prints the plan and **touches nothing** (the transport seam
  is provably not dialled; two dry-runs render byte-identical plans).
- Every emitted log goes through **key-shaped redaction** —
  `token`/`secret`/`password`/`credential` keys are replaced with
  `[REDACTED]`, exactly like the GDPR artifacts above.
- **Secrets never land in the repo or an `.env`**: the rotation output
  goes to the vault sink only; the client secret is then applied to the
  service by the operator's secret workflow (vault), not by committing
  material.
- Idempotence: re-running is safe — each rotation converges the client on
  exactly ONE active secret (Zitadel's generate replaces, never
  accumulates), and every rotation is recorded as one audit log.

All HTTP flows through ONE stubbable seam (`_zitadel_http` over `_http`,
the `scripts/bootstrap-company.py` pattern), so the whole contract is
provable offline: `tests/00-static/check_secret_rotation.py` (Layer 0)
poisons the seam with tripwires, runs the rotation against a recording
stub and pins the call sequence. The mutation tooth
`secret-rotation-dry-run-calls-api` (in
`tests/00-static/check_mutations.py`) flips the offline dry-run into a
live resolve and proves the gate goes red.

## Test Suite Layers

The compliance script drives `tests/run.py --static` which executes:

| Layer | Description | Scope |
|-------|-------------|-------|
| Layer 0 | Static validation | YAML lint, compose config, env checks, secret scan |
| Layer 1 | Spec compliance | Docker compose files match service specifications |
| Layer 2 | Contract validation | Networks, ports, health checks, security constraints |

All layers must pass for compliance to be achieved.

## Script Details

The compliance script (`scripts/compliance.py`):
- Uses `argparse` for option parsing
- Runs tests via `subprocess.run()`
- Generates reports with full provenance
- Exit code matches test suite exit code

## Git Information

Reports capture:
- Current branch
- Current commit hash
- Dirty working tree status (uncommitted changes)

This helps correlate compliance results with specific code states.

## Environment Information

Reports capture:
- Operating system and version
- Python version
- Hostname

This helps diagnose environment-specific issues.

## P6: Edge security headers (CSP & friends) + host-edge audit

Before P6 the repo shipped exactly ONE Content-Security-Policy
(`services/invoice-ninja/nginx.conf`) — every other public vhost answered
with no CSP, no `X-Frame-Options`, no `X-Content-Type-Options`. The
scriptable part of the security review is now enforced by three artifacts:

### 1. The `security-headers@docker` middleware on every public vhost

One shared traefik middleware carries the five response headers:

| Header | Value | Why this value |
|--------|-------|----------------|
| `Content-Security-Policy` | `default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self' https: wss: ws:; media-src 'self' blob: https:; worker-src 'self' blob:; frame-src 'self' https:; frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'` | A fallback policy, not theater: `default-src 'self'`, `object-src 'none'`, `base-uri 'self'`, `frame-ancestors 'self'`, `form-action 'self'` are deny-by-default; the `unsafe-inline`/`unsafe-eval` script budget and `https:/wss:` connect set keep the SPAs (portal, Element, CryptPad, SOGo) alive; `blob:`/`data:` keep workers and uploads alive. |
| `X-Content-Type-Options` | `nosniff` | No MIME sniffing. |
| `X-Frame-Options` | `SAMEORIGIN` | Backstop for `frame-ancestors 'self'`. |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Modern default; same-site flows keep working. |
| `Permissions-Policy` | `geolocation=(), camera=(self), microphone=(self), payment=()` | Deny-by-default, but camera/mic stay `(self)` so Element calls keep working. |

**Where it is chained.** Every public router (a `Host(…)` rule on
`websecure`) references `security-headers@docker`:

- `services/*.yml` — each public vhost container (element, store, cms,
  ticketing, surveys, notes, paperless, matrix, pad, invoices, camunda,
  umami, status, ai/openwebui) defines the middleware on its own labels AND
  chains it on its routers. Define+use live on the same container so the
  chain exists in BOTH edge modes (built-in traefik demo AND the
  fleet/system traefik) — a reference without a same-boot definition makes
  traefik DROP the router (the permanently-404 failure class).
- `profiles/system-traefik.yml` — the middleware is defined once on the
  portal container and merged onto every router whose labels live in
  `docker-compose.yml` (portal, portal-web, portal-sse, calendar,
  calendar-dav, events-gateway, vc-room). Exempt on purpose: the
  basicauth-protected traefik dashboard (`auth` middleware) and the pure
  `:80` https-redirect router.

### 2. `scripts/security-audit.sh` — the host-edge audit

One command, three surfaces, exit 1 on any finding:

- **ufw posture** — firewall active, default-deny incoming, an ssh admin
  path still open (else the operator is locked out), no telnet/rdp/vnc
  openings.
- **fail2ban enforcement** — jail list non-empty, sshd jailed, per-jail
  "currently banned" counts.
- **edge security headers** — probes the live vhosts (`--urls` or
  derived from `OPENSME_DOMAIN`) for the five headers + HSTS, and checks
  CSP/XFO/XCTO sanity.

`--selftest` runs the same parsers against embedded good/bad fixtures —
offline, no host tools, no network. That is the path the gate exercises.

### 3. The gate

`tests/00-static/check_security_headers.py` (Layer 0, wired in
`tests/run.py`) asserts the per-router chaining, the byte-pinned CSP and
header values, the audit script's offline selftest, the docs wiring — and
the mutation tooth `security-headers-dropped-from-element-vhost` in
`tests/00-static/check_mutations.py` proves the per-router assertion has
teeth (drop the chain from one vhost → the gate goes red).

## History

| Date | Author | Change |
|------|--------|--------|
| 2026-10-12 | generated by agentflow PW-1 | Initial compliance infrastructure |
| 2026-12-22 | agentflow T-603 | GDPR per-user export (`scripts/gdpr-export.py`, Art. 15) + erase (`scripts/gdpr-erase.py`, Art. 17) as runnable, offline-testable scripts with a fail-closed cascade |
| 2026-12-22 | agentflow T-605 | Secret rotation (P6): `scripts/rotate-client-secret.py` — one-command Zitadel OIDC client-secret rotation (90d cadence, vault-only hand-over, offline dry-run, redacted audit), policy + gate |
| 2026-12-23 | agentflow T-703 | Edge security headers (P6): `security-headers@docker` middleware (CSP + X-Content-Type-Options + X-Frame-Options + Referrer-Policy + Permissions-Policy) chained on every public vhost router, `scripts/security-audit.sh` (ufw + fail2ban + live-header audit with offline `--selftest`), gate `tests/00-static/check_security_headers.py` |

