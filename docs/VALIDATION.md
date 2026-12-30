# Validation

How the openSME Compose distribution is validated before release.

## Test layers

| Layer | Tooling | In CI |
|-------|---------|:---:|
| 0 · Static | yaml lint, env completeness, secret scan (`tests/00-static/`) | ✅ |
| 0 · Perf gate | `tests/00-static/check_perf.py` — budgets, limits, log caps, healthchecks | ✅ |
| 0 · Boot contracts | `tests/00-static/check_boot.py` — image pins, entrypoints, Traefik routers, healthcheck binaries; **Check 10**: name-User images (zitadel/zitadel-login) must pin numeric UIDs on service + healthcheck (runc hosts can't resolve the name → unrestartable + permanently unhealthy → edge excludes from routing) | ✅ |
| 0 · World-Office swap (2026-12-26) | Collabora CODE replaced by the in-house **World-Office** WOPI trio in `opencloud/opencloud.yml`: `worldoffice-collaboration` (WOPI proxy, same pinned opencloud image, `opencloud collaboration server`, registered via `COLLABORATION_APP_*`), `worldoffice-docserver` (Rust WOPI client + editor UI on `office.<domain>`, no in-container healthcheck — tooling unknown, dead server surfaces as Traefik 502) and `worldoffice-coauthoring` (session store + ws hub, real curl `/health` probe); one shared `OC_JWT_SECRET` across opencloud ⇄ collaboration ⇄ docserver; co-editing `/sessions` + `/ws` reach coauthoring THROUGH the docserver origin via the priority-200 `worldoffice-ws` router (the OpenCloud gateway strips Upgrade headers); opencloud gained `NATS_NATS_HOST=0.0.0.0`, `STORAGE_USERS_HTTP_ADDR/DATA_SERVER_URL` and `GATEWAY_GRPC_ADDR` for cross-container WOPI (GetFile/PutFile 500 without them); CSP `frame-src` renders `__WORLD_OFFICE_ORIGIN__/` from `WORLD_OFFICE_DOMAIN` in the entrypoint; configured by `WORLD_OFFICE_DOMAIN` + `OC_JWT_SECRET` in `.env.example` (demo.sh generates the secret); tier counts 12 (small) / 14 (medium), soho keeps the trio `donotstart`; contracts, tiles (`worldoffice-docserver` excluded), backup volume, `no-latest-allowlist.txt` (own-registry `:latest`, tracked intentionally) and checkers all follow; rendered-model proof `scripts/ci/wo-render-gate.sh` (trio + CSP mount + ws router in the render, no collabora/code), full gate `python3 tests/run.py` 93/0 | ✅ |
| 0 · E-invoice XML intake | `tests/00-static/check_einvoice_xml_parser.py` — paperless 3.6 rejects raw XML (discovered live 2026-12-23): the paperless-oidc image must ship the `paperless_ngx.parsers` entrypoint plugin (text/xml + application/xml, searchable element dump, raw fallback) and `services/paperless.yml` must use the 3.x `PAPERLESS_CONSUMER_POLLING_INTERVAL` env (old name silently ignored → inotify fallback that never fires across Virtuozzo bind mounts) | ✅ |
| 0 · BPMN compensation | `tests/00-static/check_bpmn_compensation.py` — every AI ServiceTask has a boundary event + compensation handler | ✅ |
| 0 · Backup coverage | `tests/00-static/check_backup.py` — every stateful volume the fragments ship is in backup.sh (drift guard) | ✅ |
| 0 · Restore drill (P6) | `tests/00-static/check_restore_drill.py` — the monthly restore-to-scratch drill contract: `scripts/restore-drill.sh` restores the newest backup set into a **throwaway Compose project** (`RESTORE_DRILL_PROJECT=opensme-restore-drill`) and mechanically **REFUSES the production project** (`opensme-compose`; `--check-target` proves the refusal offline), isolates the scratch postgres with a generated `!override` overlay (container_name renamed + fleet network `opensme-net` detached — the drill container must not hijack the postgres/pgbouncer/redis/memcached aliases), drives scripts/restore.sh itself with `RESTORE_NO_START=1` (data only, no second full stack; the operator tooling, no parallel restore path), plants/verifies the one-row marker database (`restore_drill.drill`) **byte-for-byte** from inside the restored dump, times the run and emits **RTO/RPO JSON** (`rto_seconds`, `rpo_seconds`, `marker_verified`, status-page vocabulary read from scripts/status_page.py, `--selftest`/`--json` offline paths) to `backups/restore-drill.json`; the monthly systemd timer is documented in `docs/backup-restore.md` (operator-installed); tooth `restore-drill-allows-production` proves the production refusal bites | ✅ |
| 0 · GDPR export+erase (P6) | `tests/00-static/check_gdpr_erase.py` — `scripts/gdpr-export.py` (Art. 15 DSGVO) builds ONE subject's bundle (Zitadel profile+memberships, postgres rows, paperless docs tagged `user:<email>`, openCloud drive; JSON or `--zip` with provenance counts) and `scripts/gdpr-erase.py` (Art. 17) runs the FIXED fail-closed cascade **zitadel → postgres row-check → paperless → opencloud**: any remaining fleet row ABORTS the erase before any content system is touched (a half-erased subject is the worst Art. 17 outcome), a real erase REFUSES without `--yes` (exit 2), `--dry-run` lists what WOULD be erased and touches nothing, unknown principals abort at zitadel, every artifact is key-redacted (`[REDACTED]`), and offline `--state` fixture mode + transport-seam tripwires (`_zitadel_http`/`_pg_script`/`_paperless_http`/`_opencloud_http`, the bootstrap-company `_http` pattern) prove it without a stack; documented in `docs/COMPLIANCE.md` §GDPR (indexed in docs/README.md); tooth `gdpr-erase-row-check-disabled` proves the fail-closed row-check bites | ✅ |
| 0 · CI host-port preflight | `tests/00-static/check_ci_host_ports.py` — every CI job that boots a full Compose stack publishes host `:443` through its edge Traefik, and hosted runners are reused, so a leftover stack (or a stale Traefik router) from an earlier job on the same VM makes the next boot die with `failed to bind host port 0.0.0.0:443/tcp: address already in use` and drops the new routers with `middleware "hsts@file" does not exist` (which surfaced as a FALSE `admin UI broken: HTTP 404`, 2026-12-30, three consecutive runs). Each stack-booting job therefore carries a `Free host :443 from leftovers` pre-flight step BEFORE the boot (remove containers publishing 443, then fail loudly if the port is still bound) and an `if: always()` teardown that brings the stack down; the jobs ALSO share one ref-scoped job-level concurrency group (cancel-in-progress false) so they serialize instead of racing for the port; the earlier attempt that looked like the group cancelling a journey was in fact a manual re-run cancelling a newer run at workflow level. Teeth `ci-host-port-preflight-softened` and `ci-stack-jobs-concurrency-group-dropped` prove the gate bites | ✅ |
| 0 · Self-service export core | `tests/00-static/check_export_service.py` — `export-service/app.py` is the offline-testable core of the Art. 15/20 self-service export (`docs/data-export.md`, design in `docs/superpowers/specs/2026-12-29-self-service-data-export-design.md`): `manifest()` emits the pinned `schemaVersion` 1 field set (`user.sub`, `requestedAt`, `finishedAt`, `expiresAt`, per-source `status`/`format`/`itemCounts`/`errors`/timestamps, `partial` when a capped source is declared), `redact()` replaces credential-shaped keys with `[REDACTED]` and keeps counts, `step_up_url()` carries `prompt=login` + `max_age=0` so a download needs a fresh login, `mint_download_token()`/`consume_download_token()` enforce an HMAC ticket bound to `sub` + job with single use, wrong-user rejection and expiry, and the job lifecycle pins one active job per user with supersede, a 24 h rate limit, a 72 h archive TTL with a sweeper that deletes file + record + token entry, a 10 GiB cap (`skipped-size-cap` in a partial manifest) and an offline source registry that records `unavailable` instead of silently omitting an unverified source; there is no erase path (Art. 17 stays in `scripts/gdpr-erase.py`); teeth `export-stepup-prompt-params-dropped` and `export-download-token-single-use-dropped` prove the step-up parameters and the single-use ticket bite. The compose/HTTP rollout stays pending because the image must exist and be scanned before it joins the canonical SBOM inventory | ✅ |
| 0 · Audit-log tier (P6) | `tests/00-static/check_audit_tier.py` — `scripts/audit-archive.py` enforces the DPA audit retention (Art. 28(3) + Art. 5(1)(e) DSGVO) as ONE idempotent command: audit streams older than **14 d** (hot, Loki) are exported ONCE into a **restic snapshot archive** (`tier=audit-cold` labels: selector/through/policy), the hot copy is deleted, and snapshots older than **180 d = 6 months** are `forget --prune`d in the same run — the purge only ever touches tier-labelled snapshots, ordinary logs are never moved, a covered stream is reported `already_archived` and never snapshotted twice (idempotent, its leftover hot copy is purged so the ≤ 14 d window holds), a real run REFUSES without `--yes`, and offline `--state` fixture mode + poisoned transport seams (`_restic`/`_loki_http`/`_loki_export`/`_loki_delete`) prove the boundaries without a stack: 15 d-old archived, 13 d-old and exactly-14 d-old kept hot, 7-month-old snapshot purged, 90 d-old survives, `--dry-run` leaves the state byte-identical; retention documented in DPA language in docs/monitoring.md + docs/backup-restore.md (both still indexed in docs/README.md); tooth `audit-cold-purge-boundary-1d` (purge boundary moved to 1 d) proves the kept-cold assertion bites | ✅ |
| 0 · Client-secret rotation (P6) | `tests/00-static/check_secret_rotation.py` — `scripts/rotate-client-secret.py` rotates ONE Zitadel OIDC client's secret over the SINGLE management seam (`_zitadel_http` over `_http`, the bootstrap-company pattern): query-then-match the app by `oidcConfig.clientId` (projects/_search + apps/_search, the zitadel-client.sh shape), `POST …/generate_client_secret` mints a NEW secret (single-secret cutover — the old one dies at generate), the material is handed over ONLY via `--out-file` (vault sink, mode 0600 — never stdout, never the repo, never an `.env`), and `--retire-old`/`--old-secret-id` explicitly closes a dual-secret grace window via `DELETE …/secrets/{id}`; a real rotation refuses without `--yes`/`--out-file` (exit 2), refuses `--old-secret-id` without `--retire-old` (no silent open grace window), `--dry-run` prints a byte-identical plan (timestamp-free, deterministic) and touches nothing (poisoned-seam proof), every log is key-redacted (`[REDACTED]`, sha256 fingerprint only), and re-running converges on exactly ONE active secret; the policy — 90-day cadence (`ROTATION_CADENCE_DAYS`), the managed clients (portal, paperless, chat, calrs, notes, ticketing, sogo, opencloud, operaton, invoiceninja, intercom-broker, openwebui-mcp) and the vault-only rule — is pinned in `docs/COMPLIANCE.md` §Secret rotation (indexed in docs/README.md); tooth `secret-rotation-dry-run-calls-api` proves the offline-dry-run assertion bites | ✅ |
| 0 · Edge security headers (P6) | `tests/00-static/check_security_headers.py` — the shared `security-headers@docker` traefik middleware (CSP + X-Content-Type-Options + X-Frame-Options + Referrer-Policy + Permissions-Policy) is byte-pinned and chained on EVERY public `Host(…)` router: `services/*.yml` vhost containers each define+use their own copy (self-sufficient in BOTH edge modes — a middleware reference without a same-boot definition makes traefik DROP the router, the permanently-404 class), while the base-compose routers (portal, portal-web, portal-sse, calendar, calendar-dav, events-gateway, vc-room) are covered by the `profiles/system-traefik.yml` overlay label merge (docker-compose.yml is the edge task's file, outside this gate's edit scope; the basicauth `dashboard` and the pure `:80` redirect are the documented exemptions); the CSP is a FALLBACK policy, not theater — `default-src 'self'`, `object-src 'none'`, `base-uri 'self'`, `frame-ancestors 'self'`, `form-action 'self'` deny-by-default, with the SPA budget (`unsafe-inline`/`unsafe-eval` scripts, `https:`/`wss:` connect, `blob:`/`data:` workers/uploads; camera/mic stay `(self)` so Element calls keep working); `scripts/security-audit.sh` audits ufw posture (default-deny incoming, ssh path open, no telnet/rdp/vnc), fail2ban jails (non-empty, sshd jailed, per-jail bans) and the live vhost headers in one command, and its offline `--selftest` proves every parser accepts a good fixture and REJECTS a broken one (no host tools, no network); policy + headers table documented in `docs/COMPLIANCE.md` §P6 Edge security headers (indexed in docs/README.md); tooth `security-headers-dropped-from-element-vhost` (drops the chain from the element vhost) proves the per-router chaining assertion bites | ✅ |
| 0 · Handbooks (P6) | `tests/00-static/check_handbooks.py` — the three P6 handbooks exist and stay honest: `docs/runbook-operator.md` (CI gates, encrypted backup/restore + monthly drill, restic cold tier, reboot recovery, the upgrade train — citing `scripts/upgrade.sh`, `scripts/restore.sh`, `scripts/suite-monitor.sh`), `docs/admin-guide.md` (one page per topic: company manifest → `scripts/instance-factory.py` tenant render → DNS/TLS glue, quota via `scripts/factory-quota.py`, users/onboarding, SSO apps, secret rotation via `scripts/rotate-client-secret.py`, GDPR export/erase, acceptance checklist) and `docs/pricing.md` (the service-model note: Apache-2.0 FOSS, consulting-only, contact `opensme@graphwiz.ai`); every `scripts/…` path cited in any handbook resolves to a real file, all three are indexed in `docs/README.md` (docs-as-contract, same-commit rule), the admin guide is the promised page-per-topic guide (≥ 10 H2 sections), and pricing.md NEVER carries license-shop language (open-core/edition/lizenz/license-tier tokens) or a service-count claim ("N services"); tooth `pricing-license-tier-inserted` (inserts license-tier language into pricing.md) proves the pricing-language assertion bites | ✅ |
| 0 · Ruff production-Python lint | `tests/00-static/check_ruff.py` — E4/E7/E9/F over intercom-broker/, pipeline/, scripts/, tests/06-live/ (ruff.toml; per-file exemptions for B11 import order and journey-runner style) | ✅ |
| 0 · SBOM/VEX gate | `tests/00-static/check_sbom.py` — workflow wiring, pin allowlist, SBOM/VEX JSON, digest dedupe, freshness, artifact hygiene | ✅ |
| 0 · SBOM baseline flip invariant | `tests/00-static/check_sbom_baseline_flip.py` — `SBOM_BASELINE` must equal "0" iff the VEX gate is clean (0 un-triaged CRITICAL/HIGH); forbids deadline-free warn-only drift | ✅ |
| 0 · SBOM VEX delta gate | `tests/00-static/check_sbom_vex_delta.py` — no NEW untriaged CRITICAL may appear vs the newest `docs/sbom/vex-report-history/` snapshot unless triaged `not_affected`; over the live-attested set, no NEW untriaged HIGH on a running image unless it carries any triage disposition; ledger must be valid + date-ordered (baseline mode can no longer hide a regression) | ✅ |
| 0 · Image-audit units | `tests/00-static/check_image_audit.py` — unit teeth for the blocking image gate: digest-pinned refs (`repo:tag@sha256:…`) classify OK (the `startswith('sha256:')` bug masked them), `:latest` still FAILs, severity tally buckets NoSeverity/unknown correctly | ✅ |
| 0 · Compliance report contract | `tests/00-static/check_compliance_report.py` — `compliance.py` records the LAST (suite Total) pass/fail summary, not the first test block, and converts a suite timeout into a readable rc=124 instead of an unhandled traceback | ✅ |
| 0 · SSO-check escaping | `tests/00-static/check_sso_check_escaping.py` — `sso-check.sh` doubles single quotes in the psql domain literal and percent-encodes the auth-mode probe user before interpolation | ✅ |
| 0 · Stalwart auto-ban | `tests/00-static/check_stalwart_autoban.py` — provision.sh allowlists the Docker bridge gateways + sets expiring ban periods (a permanent auto-ban of the gateway kills ALL routing: the 2026-12-15 mail.home 502) | ✅ |
| 0 · Mail auth records (P3-1) | `tests/00-static/check_mail_auth.py` — DKIM keygen wired (provision.sh `dkimManagement: Automatic`, stalwart.yml pins v1.2.4 for the `api/dns/records` dump) + `bootstrap-company.py` renders SPF (fleet relay ip4, `~all`) / DMARC (`p=none` ramp start) / DKIM into the plan and publishes it idempotently (query-then-create, drift converged, pending DKIM never published, live-zone write gated behind `--push-dns`/`publish_dns`) — stubbed-transport journeys, no network | ✅ |
| 0 · Paperless intake loop | `tests/00-static/check_paperless_intake.py` — GoBD intake contract (P2-2): `scripts/paperless-intake.sh` keeps the READ-ONLY IMAP select (no store/expunge), classifies attachments (ZUGFeRD/XRechnung CII + UBL parse, factur-x-in-PDF sniff, filename/subject heuristics; vendor/number/date/amount/currency), writes an atomic `.metadata.json` sidecar next to every consumed file and drops invoices into the tag subfolder — paperless tags them `invoice`+`gobd-10y` via `PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS` while `PAPERLESS_CONSUMER_IGNORE_PATTERNS` keeps the sidecar out of the archive; `docs/paperless-intake.md` documents loop, retention label and manual fallback | ✅ |
| 0 · Live-smoke verifiers (P2-2/P3-1) | `tests/00-static/check_live_smokes.py` — the two pilot-window hand-runs become repeatable verifiers, proven offline: `scripts/smoke-invoice-mail.sh` sends ONE marker-stamped XRechnung invoice to the finance mailbox and polls the paperless search API until the document is indexed — the 5-minute intake SLA is pinned (`DEADLINE_DEFAULT=300`, breach exit 3), `--dry-run` renders the plan with ZERO network (both seams — SMTP submission + paperless API — refuse to dial outside live mode), and `--fixture` JSONL transcripts replay the poll journey under a stepped fake clock (never-indexed → exit 3, in-SLA hit → exit 0 + document id); `scripts/smoke-mail-auth.sh` resolves the P3-1 record set and asserts presence AND well-formedness (SPF `v=spf1` + fleet-relay egress + `~all`-never-`+all`; DMARC `v=DMARC1` with `p∈{none,quarantine,reject}` + `rua=mailto:` + `adkim=s; aspf=s`; DKIM `v=DKIM1` with real key material, never `p=pending`) and parses the delivered-probe spam verdict (`X-Spam-Status`/`X-Spam-Score` vs threshold 5 + `Authentication-Results` spf/dkim/dmarc — DMARC-less senders score as spam, docs/af-int-T3-paperless.txt), `--dry-run` prints the record set with no DNS call (proven with a dig-less `PATH`: live under the same `PATH` exits 2), fixtures cover good / missing-DMARC (exit 3, the Junk-filing failure mode) / `+all` / pending-DKIM / spammy (exit 4); runbooks live in docs/paperless-intake.md §9 and docs/mail-deliverability.md §Live-smoke verification (both still indexed in docs/README.md); tooth `live-smoke-invoice-sla-deadline-removed` (SLA constant zeroed) proves the deadline assertion bites | ✅ |
| 0 · Payments wiring (P2-3) | `tests/00-static/check_payments.py` — the money loop's provider contract: the company manifest declares `payments:` (provider / calrs deposit share / currency / push gate), `bootstrap-company.py` pushes STRIPE_SECRET_KEY + STRIPE_PUBLISHABLE_KEY (read from the operator environment, never the manifest) into the Invoice Ninja company gateway via `_ninja_http` (X-API-TOKEN) — idempotent query-then-create by `gateway_key`, drift converged via PUT, gate closed by default (zero writes without `--push-payments`/`payments.push_payments`), missing credentials/token fail fast naming the env var, compose declares no dead `STRIPE_*` env, and the calrs deposit flow (invoice link per booking) reuses the same gateway (`booking_source: calrs`, `docs/payments.md`) — stubbed-transport journeys, no network | ✅ |
| 0 · DATEV-CSV bookkeeping exit (P2-4) | `tests/00-static/check_datev_export.py` — `scripts/datev-export.sh` renders the classic DATEV **Buchungsstapel** CSV (header `DATEV-Format CSV`, 41 fields, semicolon/quoted, decimal **Komma**, cp1252, CRLF, DDMM Belegdatum; Bruttomethode, BU-Schlüssel 3/2, SKR03 4300/8300 · SKR04 4400/4300, deterministic placeholder Debitor in 10000–69999) from the InvoiceNinja `/api/v1/invoices` JSON — exercised OFFLINE via `--from-json`/`--selftest` round-trip — plus the paperless journal stub (Buchungsjournal CSV + `gobd-10y` sidecar, sha256 evidence) and the manual-import path in `docs/datev-export.md` (full connector = P6+); tooth `datev-decimal-comma-dropped` proves the decimal-comma assertion bites | ✅ |
| 0 · Quote→invoice→booking chain (P2-5) | `tests/00-static/check_quote_chain.py` — `scripts/quote-invoice-chain.sh` pins the chain contract OFFLINE (`--check`/`--render`/`--selftest`, no stack): the portal **Angebot** surface (simple-invoice generator behind the `invoices` router, route-standin) renders InvoiceNinja's exact numbering scheme (`$year-$counter`, `counter_number_padding` 4, yearly reset — one money tile, `contracts/tiles.yml` `angebot_tile`), the invoice keeps its own counter number and carries the `quote_number` reference, and every calrs booking references the customer org (`client_id` join key, `booking_source: calrs`, `deposit_invoice` link) so deposit invoice → paid (`status_id` 4 stops the ladder) → reminder e-mails ride **Stalwart** (DKIM per P3-1) on the P2-3 company gateway; `docs/quote-invoice-chain.md` documents scheme, org reference and flow, `docs/README.md` indexes it; tooth `quote-chain-number-pattern-loosened` proves the numbering pin bites | ✅ |
| 0 · Video meetings gate (P3-4) | `tests/00-static/check_vc_meetings.py` — the `vc` profile renders both services (`vc-livekit` host-net + sanctioned `traefik.enable=false`, `vc-room` on `opensme-net` with the docker-provider labels incl. the **backtick-quoted** `Host(\`${VC_DOMAIN:-…}\`)` rule — unquoted Host() leaves the router permanently disabled), `contracts/tiles.yml` keeps the **Meet** tile resolving `VC_URL`/`VC_DOMAIN` via service/router `vc-room` with `vc-livekit` excluded from the catalog, portal/portal-web receive `VC_URL`, `CALRS_VC_URL` is declared in `.env.example` + consumed by the calendar service and calrs patch 0003 (`{uid}` → one room per booking) is present; `docs/meetings.md` documents the feature and is indexed in `docs/README.md`; tooth `vc-room-host-rule-unquoted` proves the Host-quoting assertion bites | ✅ |
| 0 · Daily ops digest (P3-5) | `tests/00-static/check_notify_digest.py` — `scripts/notify-digest.sh` folds the day's alert sources into ONE mail (grouped by source: suite-monitor `ALERT`/`RECOVERED` spool/log, fail2ban `Ban` lines per jail with `Unban`/`Restore Ban`/`Found` noise filtered, free-form incoming spool archived under `processed/`) and stays idempotent under a timer (cursor advances only on a successful send, `--dry-run` renders without state, a re-run with nothing new sends nothing, a failed send retries instead of dropping the day) while `suite-monitor.sh DIGEST_MODE=1` spools the stanza and returns BEFORE the per-alert `mail` pipe (suppression proof; `DIGEST_MODE=0` keeps the legacy mail); shared `<spool>.lock` flock, agreed spool defaults, systemd unit+timer wiring in `docs/monitoring.md`; tooth `notify-digest-per-alert-mail-restored` proves the suppression assertion bites | ✅ |
| 0 · Calendar depth gate (P3-3) | `tests/00-static/check_calendar_depth.py` — the radicale overlay `services/radicale.yml` ships a default-deny RIGHTS FILE (`rights.type=from_file`, compose config mounted at `/config/rights`; FIRST match wins, no match denied): the calrs booking principal keeps `RrwW` pinned to `${RADICALE_USER}`, every authenticated principal manages its own tree, and the shared RESOURCE ROOMS (`rooms/…`) + PER-ORG GROUP CALENDARS (`org-<org>/…`) trees are READ-ONLY (`r`, no write escalation) for authenticated users; `storage.predefined_collections` bootstraps a VCALENDAR (calendar RESOURCETYPE) into every NEW principal so rooms/org calendars work without a client-side MKCALENDAR; calrs patch 0002 (Radicale `<C:calendar />` resourcetype parser) stays present + referenced, the sogo6 subscription stays a CalDAV REPORT source on the `/dav/booking/main/` collection with the Radicale credentials, and the calendar tile contract is untouched (`calendar` routes calrs, `calendar-radicale` stays catalog-excluded); `docs/calendar.md` documents the depth and docs/README.md keeps indexing it; tooth `calendar-radicale-resourcetype-dropped` proves the resourcetype-bootstrap assertion bites | ✅ |
| 0 · Mobile rollout sheet + QR (P3-2) | `tests/00-static/check_mobile_profiles.py` — `scripts/mobile-rollout.py` reuses the P1-3 builders (imports `config_profiles.py`, no host-mapping re-implementation) and renders the per-user rollout sheet next to the profiles: all three profiles (`.mobileconfig`, Element config, DAVx5 setup card) plus `mobile-rollout.html` with ONE QR per profile encoding the tenant-web download URL `https://home.<sub>.<fleet>/profiles/<artifact>`; every embedded QR is DECODED from its `<rect>` pixels with an independent stdlib decoder (format-info BCH check, mask recovery, zigzag read, de-interleave, Reed–Solomon syndromes) and must equal the expected download URL of the card it sits in, each platform card (iOS / Android-DAVx5 / Element mobile) carries 1-tap steps + the direct download link, the sheet references `docs/config-profiles.md` (still indexed in docs/README.md), and profiles stay username-only / QR payloads are bare https URLs (no userinfo, no query, no credential markers) — the app password is typed per device, never scanned; tooth `mobile-rollout-qr-download-path-flipped` proves the pixel-decode asserts bite | ✅ |
| 0 · Ticketing gate (P4-1) | `tests/00-static/check_ticketing.py` — the `ticketing` profile renders `nosdesk` (version-pinned image, healthcheck on `/health`) on `opensme-net` with the docker-provider labels incl. the **backtick-quoted** `Host(\`help.${OPENSME_DOMAIN:-…}\`)` rule and the `traefik.docker.network=opensme-net` pin — unquoted Host() leaves the router permanently disabled; `DATABASE_URL` connects as `nosdesk_user@postgres:5432/nosdesk_db` behind the fail-closed `${NOSDESK_DB_PASSWORD:?…}` guard that the **postgres** side shares (init script and app can never disagree), migrations run as the instance admin (`MIGRATION_DATABASE_URL`, `${POSTGRES_PASSWORD:?…}`), JWT/MFA secrets carry `:?` guards and `init-env.sh` regenerates the CHANGEME placeholders; postgres-init provisions `nosdesk_db`/`nosdesk_user` (db owner, PG15 migrations) plus the RLS roles `nosdesk_app`/`nosdesk_admin` with the membership grants; the OIDC block is wired end to end (`NOSDESK_OIDC_*` env → `OIDC_*`, `OIDC_REDIRECT_URI` pinned to the help.* callback, `scripts/zitadel-client.sh --app ticketing` registers the client); `contracts/tiles.yml` keeps the **Support** tile resolving `TICKETING_URL` via service `nosdesk`/router `ticketing` with portal+portal-web receiving it; `docs/ticketing.md` documents the feature (incl. the BSL 1.1 license note) and is indexed in `docs/README.md`; tooth `ticketing-host-rule-unquoted` proves the Host-quoting assertion bites | ✅ |
| 0 · Shop gate (P4-2) | `tests/00-static/check_shop.py` — the `store` profile renders raisfast (version-pinned `raisfast:0.4.2`, local build from the **sha256-verified** pinned release artifact — no upstream registry image, watchtower opt-out so the fleet never clobbers a local build) on `opensme-net` with the docker-provider labels incl. the **backtick-quoted** `Host(\`shop.${OPENSME_DOMAIN:-…}\`)` rule and the `traefik.docker.network=opensme-net` pin — unquoted Host() leaves the router permanently disabled — websecure+TLS, port 9898, a wget `/health` healthcheck, resource limits, and the whole state in the named `store-data` volume (`/data`, backup.sh-covered); `.env.example` declares `STORE_ADMIN_PASSWORD`/`STORE_ARCH` (consumed by the service env + build args) and `SHOP_URL`; `contracts/tiles.yml` keeps the **Shop** tile resolving `SHOP_URL` via service/router `store` (host_prefix `shop`); `docs/shop.md` documents the feature (spec-level wiring, live deploy deferred to the operator) and is indexed in `docs/README.md`; tooth `shop-host-rule-unquoted` proves the Host-quoting assertion bites | ✅ |
| 0 · CMS website gate (P4-2) | `tests/00-static/check_cms.py` — the `cms` profile renders `crap-cms` (image default `${CMS_IMAGE:-ghcr.io/dkluhzeb/crap-cms:latest}`, watchtower OFF — `:latest` is mutable) on `opensme-net` with the docker-provider labels incl. the **backtick-quoted** `Host(\`www.${OPENSME_DOMAIN:-…}\`)` rule — unquoted Host() leaves the router permanently disabled; content lives on the NAMED volume `cms-data` mounted at `/config` (config + embedded SQLite + uploads survive re-creates, `scripts/backup.sh` carries it) and the command **init-on-boots**: `crap-cms init --no-input /config` runs BEFORE `serve`, guarded on `/config/crap.toml` (idempotent — a reboot never re-scaffolds over existing content); `CMS_URL` reaches portal(+web) default-off (`${CMS_URL:-}` — the tile renders only once the operator sets it) and `CMS_IMAGE` stays the single pin override (same repo); `contracts/tiles.yml` keeps the **Website** tile resolving `CMS_URL` via service `cms`/router `cms` with `host_prefix` `www`; `docs/cms.md` documents the feature (incl. the upstream-tags-nothing note) and is indexed in `docs/README.md`; tooth `cms-host-rule-unquoted` proves the Host-quoting assertion bites | ✅ |
| 0 · Storefront gate (redesign v1) | `tests/00-static/check_web.py` — the `www` profile renders the `opensme-web` storefront (locally built `opensme/web:0.1.0`, watchtower OFF, stateless — content lives in `cms-data`) on `opensme-net`; it renders cms content via the INTERNAL `cms-rest` JSON gateway (no traefik labels, ever) and takes the **priority-50** catch-all under the cms **priority-100** router, which is PATH-SCOPED to `… && (PathPrefix(\`/admin\`) || PathPrefix(\`/api\`))` on the shared `Host(\`www.${OPENSME_DOMAIN:-…}\`)` vhost (Host()-only rules on both routers would let priority swallow the whole vhost — caught live 2026-12-26 before e2e); `WEB_*` env declared in `.env.example` default-off; `docs/web.md` documents architecture, stale-while-error, the Stripe-Payment-Link shop rail and the `/kontakt` inquiry flow (no RFC1918 literals); teeth `web-priority-collapsed` + `web-image-registry-pinned` | ✅ |
| 0 · Instance factory isolation guard (P5-1) | `tests/00-static/check_factory_isolation.py` — renders TWO fixture tenants (`alpha`, `beta`) via `--render` and proves the per-customer compose model is PAIRWISE isolated: disjoint `COMPOSE_PROJECT_NAME`/compose `name:` (each tenant its own `<sub>`, never the other's), ZERO shared tenant-owned network names (a name in both projects must be `external: true` in both — only the fleet-owned `traefik-web` edge net), ZERO shared named-volume names, ZERO shared `container_name` values, ZERO host port bindings (no `ports:`, no long-syntax `published:`, no `network_mode: host` — the fleet host-netns SFU `vc-livekit` is excluded from tenant renders), and no cross-tenant references (every service volume/network reference resolves inside its OWN project; no volume/network name carries the other tenant's `<sub>-` prefix); `docs/instance-factory.md` documents the guard and stays indexed in `docs/README.md`; teeth `factory-tenant-net-name-unprefixed` + `factory-host-netns-sfu-included` prove the disjointness/host-netns assertions bite | ✅ |
| 0 · Instance factory e2e acceptance (P5-1) | `tests/00-static/check_factory_e2e.py` — the "second company in <1 day" proof: ONE fixture manifest in (`zweitfirma`), the FULL offline dry-run pipeline out with NO step outside the factory — `instance-factory.py --render` (self-contained bundle: `docker-compose.tenant.yml` + `.env.<sub>` + `host_vars/<sub>.yaml`, zero `@@` placeholders to fill in, secrets names-only), `bootstrap-company.py --dry-run` with an EMPTY credential environment (Zitadel org + invite payload + tile overlay + mail TXT set — no `--online`), `instance-factory.py --dns-dry-run` (zone apex + EVERY tenant vhost as an explicit A record on the shared fleet edge + `*.<base>` catch-all; the live zone is never written), cert glue closed (every row terminates TLS on the fleet edge via certresolver `mytlschallenge` ACME HTTP-01, tenant compose joins `traefik-web` external, no manual certificate step), and the whole run deterministic (a second fresh run is byte-identical — nothing hand-edited can hide in the flow); `docs/instance-factory.md` documents the e2e and stays indexed in `docs/README.md`; teeth `factory-env-file-dropped` + `factory-dns-cert-glue-dropped` prove the no-manual-file/cert-glue assertions bite | ✅ |
| 0 · Factory DNS + cert glue (P5-1) | `tests/00-static/check_factory_dns.py` — `scripts/factory-dns.py` renders the per-customer record set (CNAME `<sub>.<tenant_parent>` → fleet edge; customer own-domain → A record to `FLEET_EDGE_IP`, no invented IP; TXT SPF `~all`, TXT `_dmarc.`, DKIM pending-never-rendered) with the values REUSED from the P3-1 builders, plus the tenant-router cert glue (backtick-quoted Host rule, websecure+TLS, `tls.certresolver=mytlschallenge` — the fleet edge's ACME HTTP-01 issues the certificate once DNS resolves, never the in-repo `letsencrypt`); render-only default proven against an exploding transport stub, `--push-dns` without IONOS_DNS_API_PREFIX/SECRET dies naming them, publish is query-then-create idempotent (rerun zero writes, drift converged via one PUT, pending DKIM never published); docs/instance-factory.md indexed in docs/README.md; tooth `factory-dns-dmarc-dropped` proves the record-set assertion bites | ✅ |
| 0 · Quota & metering gate (P5-2) | `tests/00-static/check_quota.py` — `scripts/factory-quota.py` computes the per-org quota sheet OFFLINE from two inputs the operator already maintains (the company manifest `seats` + the tier profile's `x-quota` block; seat ladder small ≤ 25 → medium ≤ 60, a manifest above every cap is flagged `seats_fit: false`, never silently clipped) and `scripts/instance-factory.py` imports the same module so the factory render can never disagree with the sheet: every tier-capped service class gets the profile's `deploy.resources.limits` (cpus AND memory) rendered INTO the tenant compose verbatim, the compose carries the `x-quota` provenance marker, `host_vars/<sub>.yaml` gets `opensme_seats` + the `opensme_quota` block (tier/seat_cap/disk sizes per TENANT volume name) and the heavyweight volumes (`postgres-data`, `opencloud-data`) get disk-quota rows in BOTH provisioning variants (loop image everywhere + LVM `vg-opensme`, mount AT the volume `_data` path) — render-always/publish-never: sizing facts only, no cleartext secrets, no host writes; documented in docs/quota-metering.md (indexed in docs/README.md); tooth `quota-memory-limit-dropped` proves the memory-cap assertion bites | ✅ |
| 0 · Factory own-domains (P5-3) | `tests/00-static/check_owndomains.py` — the optional `own_domain` manifest key (customer brings their own registered domain, e.g. kanzlei-beispiel.de) is served end to end: `scripts/factory-dns.py` renders the own-domain record set (A `<own-domain>` → `FLEET_EDGE_IP` — a CNAME into a foreign zone is the drift the factory exists to prevent; the render DIES without the env var instead of inventing an address — + TXT SPF `~all` and `_dmarc.` on the own domain + the pending DKIM row named with the PER-ORG selector `<sub>._domainkey.<own-domain>`, explicit MAIL_DKIM_SELECTOR still wins) with the values reused from the P3-1 builders, `scripts/instance-factory.py` appends the own domain to the BACKTICK-QUOTED portal Host rule with `tls.certresolver=mytlschallenge` (unquoted Host() = router permanently disabled → 404), mail_domain/company_domain default to the own domain (explicit keys win), the `<sub>.<tenant_parent>` base shape keeps working unchanged when the key is absent, and the dry run publishes nothing (--push-dns without the IONOS hosting-DNS credentials dies naming them); docs/instance-factory.md §Customer own-domains stays indexed in docs/README.md; tooth `own-domain-host-rule-unquoted` proves the Host-quoting assertion bites | ✅ |
| 0 · Update train (P5-4) | `tests/00-static/check_update_train.py` — `scripts/bump-images.py` proposes renovate-style image bumps for the pinned compose chain and its offline `--selftest` proves the whole pipeline without a network or repo writes: scan (the same compose globs `compose_images.py` owns) → plan (same-major by default, `--allow-major` to cross, never onto a mutable tag) → patch → PR body → patch round-trip into a parseable compose tree; the never-auto-merge contract is structural (`AUTO_MERGE = False` pinned in source and at runtime, no apply/merge/push/commit CLI flag, the write-sink guard refuses every `.yml`/`.yaml` and compose-glob path — a bump that silently overwrites compose is an auto-merge by another name — and no `subprocess` import, so the tool cannot execute the patch it renders); EVERY proposal is digest-pinned (`repo:tag@sha256:…`) with the digest travelling into the rendered `git apply` patch; the PR body separates apply from rollout and pins the canary-first ORDER — pilot host → **suite-monitor green gate** → fleet, never straight to the fleet — with `scripts/canary-deploy.sh --rollback` (tag/commit swap back + restic note) in the same interface, and when `scripts/canary-deploy.sh` is on disk its source must implement the green gate and the rollback path; `scripts/upgrade.sh` keeps the pre-flight gate intact (`--all` and `--service` run `make test-static` before any pull/up and abort without touching the stack when red, `--help` answers offline); docs/upgrade.md (runbook, indexed in docs/README.md) documents train + rollback; tooth `update-train-green-gate-dropped` (rollout line loses the green gate) proves the order assertion bites | ✅ |
| 0 · Fleet ops (P5-5) | `tests/00-static/check_fleetops.py` — the per-customer fleet contract for the ONE central Loki + ONE central Alertmanager every P5-1 tenant project ships to: (1) `scripts/fleet-labels.py` renders the `org=<sub>` promtail relabel rules from the instance-factory manifests (the SAME `factory-dns.py` loader seam — a manifest the factory rejects can never label logs) into the BEGIN/END-marked generated region of `monitoring/promtail-config.yml`, two rules per tenant (compose project label AND `<sub>-` container-name prefix), deterministic bytes + `--check` drift gate, and the snippet is pinned to NEVER be a second scrape job (the role appends the rules — a second job would ship every container's logs twice); (2) `monitoring/alertmanager.yml` is valid YAML routing EVERY route child to the SINGLE `fleet-oncall` receiver (one central escalation destination — severity tunes cadence only) with the maintenance-window inhibit rule (`maintenance_window =~ ".+"` source, `severity =~ "warning|critical"` targets, `equal: [org]` scoping); (3) OFFLINE fixture teeth: the committed relabel rules are applied to docker_sd fixture targets (tenant labelled via project label AND name prefix, fleet infra stays unlabelled, a second tenant renders its OWN org rules) and alertmanager's inhibit semantics are evaluated over a fixture alert set (window open → tenant critical/warning inhibited, window closed → pages again, another org → still pages, fleet window → silences fleet alerts); docs/monitoring.md §Fleet ops documents both halves and stays indexed in docs/README.md; tooth `fleet-maintenance-inhibit-rule-dropped` proves the inhibit-rule assertion bites | ✅ |
| 0 · Compose matrix | `tests/00-static/compose_config.py` — every overlay combination renders | ✅ |
| 0 · Agent lint | `tests/00-static/check_agent.py` — dev-maintenance-bot knowledge/spec parity; docker-readonly = RO socket proxy (M12) | ✅ |
| 0 · Realtime SSE gate windows | `tests/00-static/check_realtime_gate.py` — synthetic proof that gated collection windows survive slow POSTs (CI 2026-11-30 flake guard) | ✅ |
| 0 · Suite monitor guards | `tests/00-static/check_monitoring.py` — M1–M9 pin the cron suite monitor (health/edge probes/JWT/auth-errors/**edge-latency**); **M13 pins the C8 contract**: the 7-column `docs/observability/log-sources.tsv` (`in_loki`, `idle_ok`, `loki_service`), the `C8-lokistream-<source>` fail key and that the `idle_ok` marker never hollows out the check (≥ 10 strictly asserted sources); local Layer-0 sweep (`tests/00-static/run.sh`), deliberately not a `run.py` CI entry | — |
| 0 · Suite coverage | `tests/00-static/check_suite_coverage.py` — no silently-dead checks (inventory below) | ✅ |
| 0 · Mutation tests | `tests/00-static/check_mutations.py` — every wired check has teeth (mutation-flipped) or a documented shadow-incompat reason; full-coverage self-check | ✅ |
| 0 · Env-quote hardening | `tests/00-static/check_env_quote.py` — brand.sh emits quoted env values; dotenv loaders scrub unquoted multi-word values (backup + warning, never die, idempotent) before `source` | ✅ |
| 0 · Agentic gate | `tests/00-static/check_agentic.py` — AS6 self-maintenance, **OPT-IN** (`AGENTIC_STRICT=1`) | — |
| 1 · Specs | spec compliance (`tests/01-specs`) | ✅ |
| 2 · Contracts | service/contract validation | ✅ |
| 3 · Smoke | HTTP endpoints + container health (`tests/03-smoke`), including the login v2 UI page at `auth.*/ui/v2/login` | host |
| 4 · Integration | cross-service wiring: DB provisioning, pgbouncer, SSO issuer, live AI proxy | host |
| 5 · E2E | real SSO/OIDC journeys over HTTP (Zitadel Session API, no browser): `run.py` (Epic A–D), `logout.py` (portal logout + single sign-out to OpenCloud), `session_lifecycle.py` (timeout, refresh rotation, cross-service SSO), `saga_smoke.py`, `webmail.py` (SOGo page contract + own database schema + a real login → account bootstrap → mailbox view → submission on 587 → delivery into the INBOX over IMAP → CalDAV/CardDAV reachability (207, own collections, Basic auth), own `mail` job), `stories.py` (epic user stories: portal anonymous/signed-in catalog contract, VC lobby→room→signaling-auth, booking→join-link interop, edge hardening, catalog-driven tile sweep, **signed-in SSO round trips against Invoice/Paperless/Operaton/Synapse via the Session API (Epic J)**, intercom/polls upload round trips), plus the portal security-header contract | ✅ |
| 6 · Security | hardening audit: exposed ports, secrets, TLS, privileges | host |
| 7 · Bench | `tests/07-bench/run_bench.py` — memory + p50/p95/p99 latency | optional (manual) |
| 8 · K8s | cluster deployment health (`tests/08-k8s`) | host |
| Live monitor | cron `*/5 * * * *` runs `scripts/suite-monitor.sh`: C1 container health, C2 edge probes (status + timing), C3 JWT mint, C4 auth-error log scan, C5 **Traefik edge** slow-request scan (mail alert + cooldown) — C5 deliberately reads the edge log, because OpenCloud's own access-log durations measure the upstream TCP connection age, not latency (see `docs/opencloud.md` §3.11) | host |
| Live monitor · C8 Loki coverage | cron `*/5 * * * *` runs `scripts/suite-monitor.sh`: **C8** walks every `in_loki = yes` row of `docs/observability/log-sources.tsv` (minus the per-row `idle_ok` markers) and requires at least one stream in the central Loki within 15 min (`GET /loki/api/v1/query_range`, selector `{service="<loki_service>"}` — the host/service label contract of the promtail role); a miss fails `C8-lokistream-<source>` with the selector used, an unreachable Loki or a missing `service` label is ONE failure, exported as `suite_monitor_check_status{check="C8"}` — the marker excludes single quiet rows, it never widens the window or softens the check (pinned by M13) | host |
| Portal | `cargo test` in `portal/` — in-process HTTP contract tests, mock AI upstream, proptest fuzzing of parsers | ✅ |

Run everything locally: `make test-static`, `make test-all`, `make bench`,
`cd portal && cargo test`.

Layer 5 is split by job: the SSO-flows job runs `run.py` and the journeys
that share its prerequisites, while the heavier operator journeys
(broadcast, resilience, backup, restore drill, rolling recreate,
persistence, portability, intercom, …) run as their own steps in the same
job. Journeys that need an overlay the demo stack does not boot get their
own job when the overlay can be booted in CI: the `mail` job brings up
Stalwart + SOGo on top of the demo stack, registers the `sogo-webmail` OIDC
client in Zitadel (`scripts/zitadel-client.sh --app sogo`) and provisions
the demo users (`scripts/provision-demo-users.sh` with `--component
zitadel` for the IdP accounts, `--component stalwart` for the
`sogo.mail_users` rows — the Stalwart principal auto-provisions on first
login) and runs `webmail.py`, which walks the real SSO flow (Session-API
login, OIDC callback with one cookie jar) and then also sends and receives
a message as that user via XOAUTH2 (587 + STARTTLS → INBOX over IMAP 143)
and checks the calendar/contacts half over DAV (`PROPFIND` 207 with the
user's own collections — Basic auth, not the session cookie). It skips
honestly on a stack without the mail profile,
and fails when a running `opensme-sogo`/`opensme-stalwart` container stops
answering or its published ports disappear. The six `saga_*.py` blueprints
stay local (Operaton, invoice, paperless, notes, ticketing, CMS) — they run
via `make saga` or a full stack. `tests/00-static/check_agentic.py` enforces
that this split is
explicit: with `AGENTIC_STRICT=1` every `tests/05-e2e` journey must be a
CI step or on its documented allowlist.

## Layer-0 check inventory

> Machine-readable fence: `check_suite_coverage.py` verifies this block
> stays in sync with `tests/run.py` (every wired check listed here, nothing
> phantom). Edit this list when you add or rename a `tests/00-static/check_*`
> script.

<!-- CHECK-INVENTORY-BEGIN -->
- [x] `check_ci_host_ports.py` — every CI job that boots a Compose stack frees host :443 before the boot (and fails if it cannot) and keeps an `if: always()` teardown, so a leftover stack cannot produce "address already in use" / "hsts@file does not exist"
- [x] `check_agent.py` — dev-maintenance-bot static lint (Layer 0)
- [x] `check_realtime_gate.py` — synthetic gate-window proof (offline, no stack)
- [x] `check_sbom_baseline_flip.py` — baseline/strict switch tracks the evidence
- [x] `check_sbom_vex_delta.py` — no new untriaged CRITICAL vs history ledger (regression gate); no new untriaged HIGH on the live-attested set
- [x] `check_agentic.py` — AS6 self-maintenance gate (OPT-IN, not default)
- [x] `check_artifacts.py` — committed-artifact hygiene
- [x] `check_backup.py` — every stateful volume is in backup.sh (drift guard)
- [x] `check_backup_restore.py` — backup/restore contract
- [x] `check_export_service.py` — self-service Art. 15/20 export core:
      `export-service/app.py` pins the `schemaVersion` 1 manifest, key
      redaction with counts kept, `prompt=login`/`max_age=0` step-up, the
      single-use HMAC download ticket (reuse/wrong-user/expiry rejected),
      one active job + supersede, 24 h rate limit, 72 h TTL sweeper, the
      10 GiB `skipped-size-cap` partial manifest, the offline source
      registry that records `unavailable` instead of omitting a source,
      and the absence of any erase path; teeth
      `export-stepup-prompt-params-dropped` and
      `export-download-token-single-use-dropped` prove the gates bite
- [x] `check_gdpr_erase.py` — P6 GDPR per-user export+erase:
      `scripts/gdpr-export.py` (Art. 15: Zitadel identity + postgres rows +
      paperless `user:<email>` docs + openCloud drive → JSON/zip bundle,
      redacted, provenance counts) and `scripts/gdpr-erase.py` (Art. 17:
      FIXED fail-closed cascade zitadel → postgres ROW-CHECK → paperless →
      opencloud; remaining rows abort before any content system, refuses
      without `--yes`, `--dry-run` touches nothing, offline `--state`
      fixture mode + poisoned transport seams); tooth
      `gdpr-erase-row-check-disabled` proves the row-check abort bites
- [x] `check_audit_tier.py` — P6 audit-log tier: `scripts/audit-archive.py`
      enforces the DPA audit retention (Art. 28(3) + Art. 5(1)(e) DSGVO) as
      one idempotent command — audit streams older than 14 d (hot, Loki)
      are exported ONCE into a restic snapshot archive (`tier=audit-cold`
      labels: selector/through/policy), the hot copy is deleted, and
      snapshots older than 180 d = 6 months are `forget --prune`d in the
      same run (purge candidates are ONLY tier-labelled snapshots);
      `--dry-run` lists the plan and leaves the fixture state
      byte-identical, a real run refuses without `--yes`, reruns are
      idempotent (covered streams are never snapshotted twice), and the
      offline `--state` fixture + poisoned transport seams
      (`_restic`/`_loki_http`/`_loki_export`/`_loki_delete`) pin the
      boundaries (15 d archived / 13 d + exactly-14 d hot / 7-month-old
      purged / 90 d-old survives / foreign snapshots untouched); the
      retention is documented in DPA language in docs/monitoring.md +
      docs/backup-restore.md (both still indexed in docs/README.md); tooth
      `audit-cold-purge-boundary-1d` proves the 6-month purge boundary bites
- [x] `check_secret_rotation.py` — P6 client-secret rotation:
      `scripts/rotate-client-secret.py` rotates ONE Zitadel OIDC client's
      secret over the single management seam (query-then-match by
      `oidcConfig.clientId` → `POST …/generate_client_secret` → vault
      hand-over via `--out-file`, optional `--retire-old` DELETE of the
      previous secret id): `--dry-run` renders a byte-identical plan and
      touches nothing (tripwired seams), a real rotation refuses without
      `--yes`/`--out-file`, the minted secret is NEW (replace, never
      reuse) and leaves exactly ONE active secret, logs are key-redacted
      (fingerprint only), and the 90d-cadence/vault-only policy is pinned
      in docs/COMPLIANCE.md §Secret rotation; the --json plan is
      timestamp-free (byte-identical across runs is deterministic, not
      second-resolution luck) and `--old-secret-id` without
      `--retire-old` is refused; tooth
      `secret-rotation-dry-run-calls-api` proves the offline dry-run bites
- [x] `check_security_headers.py` — P6 edge security headers: the shared
      `security-headers@docker` middleware (CSP + X-Content-Type-Options +
      X-Frame-Options + Referrer-Policy + Permissions-Policy) is
      byte-pinned and chained on EVERY public `Host(…)` router —
      services/*.yml vhost containers define+use their own copy
      (self-sufficient in both edge modes; a middleware reference without
      a same-boot definition makes traefik DROP the router), and the
      base-compose routers (portal, portal-web, portal-sse, calendar,
      calendar-dav, events-gateway, vc-room) are covered by the
      profiles/system-traefik.yml overlay label merge (exempt on purpose:
      the basicauth `dashboard` + the pure `:80` https redirect); the CSP
      is a fallback policy (default-src 'self', object-src 'none',
      base-uri 'self', frame-ancestors 'self', form-action 'self') with
      the SPA budget (unsafe-inline/eval scripts, https/wss connect,
      blob:/data: workers; camera/mic stay (self) so Element calls keep
      working); `scripts/security-audit.sh` audits ufw posture + fail2ban
      jails + the live vhost headers, its `--selftest` proving the
      parsers offline (good fixture accepted, broken rejected); policy +
      header table in docs/COMPLIANCE.md §P6 (indexed in docs/README.md);
      tooth `security-headers-dropped-from-element-vhost` proves the
      per-router chaining assertion bites
- [x] `check_handbooks.py` — P6 handbooks gate: the three handbooks exist
      and stay honest — `docs/runbook-operator.md` (CI gates, encrypted
      backup + restore + monthly drill, restic cold tier, reboot recovery,
      the upgrade train; must cite scripts/upgrade.sh, scripts/restore.sh
      and scripts/suite-monitor.sh), `docs/admin-guide.md` (one page per
      topic: company manifest → instance factory → DNS/TLS, quota,
      users/onboarding, SSO apps, client-secret rotation, GDPR,
      acceptance checklist — ≥ 10 H2 sections, citing
      scripts/instance-factory.py, scripts/bootstrap-company.py,
      scripts/factory-quota.py, scripts/rotate-client-secret.py) and
      `docs/pricing.md` (the service-model note: Apache-2.0 FOSS +
      consulting-only + the opensme@graphwiz.ai contact anchor); every
      `scripts/…` path cited in any handbook must resolve to a real file,
      all three are indexed in docs/README.md (docs-as-contract,
      same-commit rule), and pricing.md must NEVER carry license-shop
      language (open-core/edition/lizenz/license-tier tokens) or a
      service-count claim; tooth `pricing-license-tier-inserted` proves
      the pricing-language assertion bites
- [x] `check_restore_drill.py` — P6 restore drill: `scripts/restore-drill.sh`
      restores into a throwaway Compose project (default
      `opensme-restore-drill`) and REFUSES the production project
      `opensme-compose` (offline proof via `--check-target`), generates a
      `!override` scratch overlay (container_name renamed + fleet network
      detached), drives scripts/restore.sh with `RESTORE_NO_START=1` and a
      piped 'yes', verifies the planted marker row (`restore_drill.drill`)
      byte-for-byte against `restore-drill-marker.txt`, emits RTO/RPO JSON
      in the scripts/status_page.py vocabulary (`rto_seconds`/`rpo_seconds`/
      `marker_verified`, `--selftest`/`--json` offline paths), and pins the
      operator-installed monthly timer documented in docs/backup-restore.md
      (`opensme-restore-drill.timer`, OnCalendar, Persistent); tooth
      `restore-drill-allows-production` proves the production refusal bites
- [x] `check_boot.py` — image pins, entrypoints, Traefik routers, healthcheck binaries; Check 10: name-User images pin numeric UIDs (restartable + healthcheckable on runc hosts)
- [x] `check_bootstrap.py` — bootstrap seed data (BPMN) + `bootstrap-company.py --online`
      (P1-1): dry-run unchanged, stubbed-transport Zitadel call sequence
      (query-then-create, admin invite, optional P1-4 branding via the org
      label-policy PUT), idempotent rerun skips an existing org, unknown
      manifest keys fail fast; tooth `company-online-idempotence-guard` proves
      the query-then-create guard bites
- [x] `check_compliance_report.py` — compliance.py report contract: the LAST (suite-Total) pass/fail summary wins (not the first test block), and a suite timeout surfaces as a readable rc=124 instead of an unhandled traceback
- [x] `check_image_audit.py` — blocking image gate unit teeth: digest-pinned refs (`repo:tag@sha256:…`) classify OK (the `startswith('sha256:')` bug masked them), `:latest` still FAILs, severity tally buckets NoSeverity/unknown under UNKNOWN
- [x] `check_sso_check_escaping.py` — sso-check.sh injection/breakage guard: psql domain literal doubles single quotes, the auth-mode probe user is percent-encoded before interpolation, file parses as valid shell
- [x] `check_stalwart_autoban.py` — provision.sh allowlists Docker bridge gateways + expiring ban periods (permanent auto-ban of the gateway = total routing loss)
- [x] `check_mail_auth.py` — P3-1 mail deliverability: DKIM keygen wiring (provision.sh
      `dkimManagement: Automatic` + stalwart.yml v1.2.4 pin enabling the
      `api/dns/records` dump), the record set `bootstrap-company.py` renders
      (SPF with the fleet-relay ip4 + `~all` softfail and never `+all`, DMARC
      starting `p=none` with the executable `MAIL_DMARC_POLICY` ramp, DKIM row
      pending until `MAIL_DKIM_TXT`/`MAIL_DKIM_SELECTOR` hand over the
      Stalwart-generated public half), and the idempotent publish journey over
      the stubbed `_dns_http` seam (query-then-create, drift converged via PUT,
      pending DKIM never published, live-zone write gated behind
      `--push-dns`/`publish_dns: true`, missing credentials fail fast);
      teeth `mail-auth-spf-softfail-opened-to-all` +
      `mail-auth-dns-publish-gate-removed` prove both assertions bite
- [x] `check_config_profiles.py` — P1-3 config-profile generator: generates from an
      inline fixture manifest and asserts every artifact parses (plistlib/xml.etree/json)
      and pins the bootstrap-company host mapping (webmail tile = SOGo DAV fleet
      calendar/contacts endpoint, chat tile = Element homeserver, mail.<mail_domain>
      IMAP 993 / SMTP 465, %EMAILADDRESS% autoconfig placeholders);
      tooth `config-profiles-mail-host-flip` proves the host asserts bite
- [x] `check_bpmn_compensation.py` — every AI ServiceTask has a boundary event + compensation handler (Epic AF)
- [x] `check_env.py` — env completeness
- [x] `check_demo_env.py` — demo `.env` completeness (every `${VAR:?}` guard in the demo chain is generated by `scripts/demo.sh`)
- [x] `check_env_quote.py` — env-quote hardening: brand.sh writes double-quoted values; the byte-identical loader block in calendar-setup.sh/demo-data.sh rewrites unquoted multi-word values quoted in place (.bak-<date> + file+line warning) before `source`, never dies, idempotent
- [x] `check_interop.py` — interoperability surfaces (SSO, routing, Redis auth)
- [x] `check_mail_backend.py` — mail backend switch (XOR)
- [x] `check_einvoice_xml_parser.py` — e-invoice XML ingestion contract: parser plugin (text/xml + application/xml via `paperless_ngx.parsers` entrypoint) ships in the paperless-oidc image, Dockerfile asserts the entrypoint, xml_to_text indexes elements w/ raw fallback, `PAPERLESS_CONSUMER_POLLING_INTERVAL` (3.x rename — the old env is silently ignored, inotify never fires across Virtuozzo bind mounts), docs pin both
- [x] `check_monitoring.py` — suite-monitor guards M1–M9: cron monitor exists, guards (accessTokenType event-store, opaque-token signature, traefik edge-latency C5, container health, mail alerting + cooldown, cron wiring); forbids opencloud access-log durations as a latency signal (M9 — they measure the upstream TCP connection age); M13 pins the C8 Loki-coverage contract (7-column `log-sources.tsv`, `C8-lokistream-<source>`, `idle_ok` never hollows out the check)
- [x] `check_mutations.py` — every wired check has teeth (mutation-flipped red) or a documented shadow-incompat reason; prints `mutation-coverage: N/M` and fails on any uncovered wired check
- [x] `check_predictive_agent.py` — predictive-agent privacy/parse gate: HiP gateway endpoint pin (legacy TUD slot), outbound scrub before external LLM calls, docker-ps format avoids `{{.Health}}`, status-derived health, fenced/prose TUD JSON parsing
- [x] `check_portal_ai_privacy.py` — portal AI outbound privacy gate: `llm.ts` exports `scrub()` with the four regex categories (secrets, private IPs, internal hostnames, user paths), `buildTranscript` scrubs author+text before the summarize/draft prompts, categories mirror the predictive-agent scrubber
- [x] `check_oidc.py` — Zitadel OIDC client registration
- [x] `check_outbound_patterns.py` — outbound LLM payload pattern catalog still detects secrets/IPs/paths/hosts (teeth for AE1)
- [x] `check_notes_broker.py` — notes celery broker URL uses DJANGO_ prefix + REDIS_PASSWORD (no passwordless default)
- [x] `check_chat_tuwunel.py` — Synapse→Tuwunel cutover contract: service key stability (DNS/broker/router consumers unaffected), version-pinned image, required registration-token var, federation off, read-only appservice dir, profile/labels/healthcheck preservation, blackbox probe coherence (matrix_sso disabled until OIDC follow-up), .env.example hygiene
- [x] `check_proof_page.py` — tenant proof page contract: self-declared generation time, freshness/staleness honesty (flag AND visible banner), redaction of RFC1918/hostnames/credential-shaped runs in page+JSON, component coverage == canonical inventory, attestation provenance, self-monitor check passthrough
- [x] `check_pipeline_rubric.py` — pipeline rubric + stage machine contract: rubric weights sum, recomputed-total (no-fudging), range/unknown-criterion/gate/https/verified rejections, legal-transition table + human-only reopen, VERSION↔compose-default parity, optional cross-repo drift vs marketing-research upstream
- [x] `check_intercom_broker.py` — tailored openSME API broker contract: Zitadel JWT token exchange (project audience), Basic-auth client, internal OpenCloud/SOGo6/Paperless/Notes/Matrix/CalRS routes, no public Traefik router, optional overlay, Matrix appservice wiring, MCP adapter + OpenWebUI/MCP boundary, exact-origin/CSRF/body/session hardening
- [x] `tests/05-e2e/intercom_broker.py` — self-contained runtime journey (mock OIDC + mock app): login → project-audience token exchange → OpenCloud/WebDAV/SOGo6 proxy, cookie stripping, Matrix appservice proxy, MCP initialize/tools/list/tools/call, exact-origin CORS/Origin-required mutations, logout
- [x] `tests/05-e2e/storefront.py` — storefront content journey (website tier): chrome + empty-safe listings + 404 template, admin content loop over the internal rest gateway (crap-rest shapes verified from upstream source), page/product/service render after the web tier's TTL cache (polled, not slept), Stripe payment-link buy button, contact inquiry POST → ?sent=1 → persisted, honeypot swallows without persisting, edge never proxies /collections/*, unique per-run slugs + best-effort cleanup
- [x] `check_webmail_sso.py` — stalwart webmail-SSO backchannel: oidc directory, idpplain userinfo hop (:8081, external Host), no hardcoded-IP pin in the shared compose (fleet overlay injects host-gateway)
- [x] `check_perf.py` — budgets, limits, log caps, healthchecks
- [x] `check_platform.py` — platform versions (k3s/docker)
- [x] `check_suite_coverage.py` — this inventory's keeper; CI static job must be single-entry (`tests/run.py --static` only — any direct `tests/00-static/*.py` call in ci.yml is a failure)
- [x] `check_ruff.py` — ruff gate for production Python dirs; tooth ruff-gate-blind-to-unused-import proves wiring
- [x] `check_sbom.py` — SBOM/VEX supply-chain gate: workflow wiring, pin allowlist, SBOM/VEX JSON, digest dedupe, freshness, artifact hygiene
- [x] `check_bridge.py` — portal-web component bridge: typed registry contract (slots share.open/cloud.pick/task.create), every slot consumed outside the registry, shell wires share.open → notes tab + task.create → Aufgaben tab, composer posts via existing note API, feed/notes/cloud „Als Aufgabe anlegen“ forward title+link through task.create
- [x] `check_events.py` — portal real-time events: Event/Visibility/EventBus + XADD/XREAD, /api/events behind the session firewall, SSE proxy forwards cookie/last-event-id as a ReadableStream with same-origin EventSource, explicit recipient-scoped task events, polling fallback + Traefik compression exclusion
- [x] `check_event_sync.py` — SSE resume cursor uses XREVRANGE, `?since=` fallback
      with header precedence, proxy query forwarding, bounded SSE-id dedupe,
      unconditional ready dispatch.
- [x] `check_website_polish.py` — German shared copy, state primitives, honest
      feed/AI/palette states, sortable+paginated cloud browser, SSR header auth
      flag and current README wording.
- [x] `check_teaser.py` — German teaser copy, native video with poster/source,
      committed WebM + poster, pinned repeatable Playwright/mock-backend rig,
      anonymous-only shell wiring and component test.
- [x] `check_docmaker_section.py` — German docmakerAI copy, section heading,
      reused teaser video, working /api/auth/login CTA, anonymous-only shell
      wiring and component test.
- [x] `check_events_gateway.py` — opt-in read-only gateway: crate name, shared
      `portal/src/events.rs` path module, verified cookie before SSE, portal
      HMAC cookie format, compose profile/read-only route, linked runbook.
- [x] `check_event_producers.py` — cloud + SSO event producers: actor-scoped pubs in upload/mkdir/delete/share, session.login callback, session.logout with verified cookie, no team-wide or byte-carrying payloads
- [x] `check_broadcast_consumer.py` — queued broadcast contract: cookie-gated
      publish endpoint, `broadcast.requested` with team visibility, no inline
      fanout in the web route, portal-web stream consumer with XACK/XAUTOCLAIM,
      queued UI status, backend-aware mail leg (`MAIL_BACKEND=mailcow` →
      `postfix-mailcow`), and mailcow.sh portal attachment/detachment
- [x] `check_polls_events.py` — polls realtime events: `poll.created` (create +
      upload) and `poll.voted` published with Team visibility and a viewer-neutral
      payload, hook listens to both kinds, panel merges deltas and reconciles on
      `portal.ready`
- [x] `check_cloud_bridge.py` — portal cloud-file bridge: mkdir + path-delete routes, both behind the session firewall, caller path validated, DAV client scoped to the session user, all four cloud error helpers used, catch-all proxy forwards cookie/body, browser calls both endpoints
- [x] `check_docs_index.py` — docs-as-contract: every top-level docs/*.md is linked from docs/README.md or the README documentation table, and every link in both places resolves
- [x] `check_portal_cors.py` — same-origin CORS contract: scoped edge middleware for direct DAV/OCS, no permissive CORS in the Rust portal, Next.js catch-all proxy as the single browser entry point
- [x] `check_webdav_archive.py` — opt-in WebDAV archival: invoice/Paperless sidecars are profile-gated, mount their source read-only, idle without credentials and use distinct remote folders
- [x] `check_xoauth_sidecar.py` — XOAUTH2 sidecar for the paperless inbox (P2-2 unblock): stdlib-only script, netns passenger wiring (no ports/extra_hosts/networks, `restart: true` depends_on, loopback-only listener), `.env.example` coverage with non-empty `:?` guards, and an OFFLINE end-to-end session against a fake TLS Stalwart + fake Zitadel token endpoint (asserts SASL XOAUTH2 upstream, no clear-text LOGIN leak, byte-verbatim post-auth relay, wrong-password refusal before any upstream auth, token refetch `TOKEN_REFRESH_SKEW` s before expiry, tagged NO when the token endpoint dies), the REAL entrypoint as a subprocess (ephemeral listener, SIGTERM → exit 0) and the enabled MailAccount recipe in docs/mail-deliverability.md; tooth `xoauth-sidecar-login-bridged-as-plain` proves the XOAUTH2 rewrite bites
- [x] `check_paperless_intake.py` — paperless invoice GoBD intake loop (P2-2): the intake script classifies every attachment (ZUGFeRD/Factur-X/XRechnung CII + UBL roots → vendor/number/date/amount/currency, ZUGFeRD-in-PDF/A-3 sniff, filename/subject heuristics), emits an atomic `.metadata.json` sidecar (mailbox/UID/Message-ID/SHA-256 evidence + `retention.gobd-10y`/`retain_until`), drops invoice-shaped files into the env-overridable tag subfolder, keeps the READ-ONLY IMAP select (no store/expunge/flags), compose enables `PAPERLESS_CONSUMER_RECURSIVE` + `PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS` and excludes the sidecar via `PAPERLESS_CONSUMER_IGNORE_PATTERNS`, and docs/paperless-intake.md documents loop + retention label + manual fallback; tooth `paperless-intake-readonly-select-dropped` proves the copy-semantics assertion bites
- [x] `check_live_smokes.py` — live-smoke verifiers (P2-2/P3-1): the two pilot
      hand-runs become repeatable scripts, proven offline. Invoice smoke
      (`scripts/smoke-invoice-mail.sh`): one marker-stamped XRechnung invoice
      → finance mailbox, poll paperless search until indexed, 5-min SLA
      pinned (`DEADLINE_DEFAULT=300`, breach exit 3), `--dry-run` renders the
      plan with ZERO network (SMTP + paperless seams refuse to dial outside
      live mode), `--fixture` JSONL transcripts + stepped fake clock make the
      deadline journey instant (never-indexed → exit 3, in-SLA hit → exit 0).
      Mail-auth smoke (`scripts/smoke-mail-auth.sh`): resolves SPF/DMARC/DKIM
      and asserts well-formedness (`v=spf1` + egress + `~all` never `+all`,
      `v=DMARC1` + `p=` + `rua=mailto:` + `adkim/aspf=s`, `v=DKIM1` real key
      never `p=pending`), parses the delivered-probe spam verdict
      (`X-Spam-Status`/`-Score` vs threshold 5 + `Authentication-Results`
      spf/dkim/dmarc — DMARC-less senders score as spam); `--dry-run` makes
      no DNS call (dig-less `PATH` proof: live exits 2 under it); fixtures
      catch missing DMARC (exit 3), `+all`, `p=pending`, spammy verdict
      (exit 4). Runbooks: docs/paperless-intake.md §9 +
      docs/mail-deliverability.md §Live-smoke verification (both indexed in
      docs/README.md); tooth `live-smoke-invoice-sla-deadline-removed`
      proves the SLA assertion bites
- [x] `check_payments.py` — payments wiring (P2-3): `bootstrap-company.py` accepts a `payments:`
      manifest block (provider / calrs deposit share / currency / push gate), renders a
      secret-free plan (env var NAMES only — STRIPE_SECRET_KEY/STRIPE_PUBLISHABLE_KEY come
      from the operator environment) and pushes the credentials into the Invoice Ninja
      company gateway over the dedicated `_ninja_http` seam (X-API-TOKEN): query-then-create
      by `gateway_key`, equal → skip, drift → PUT, missing → POST; gate closed by default
      (plain `--online` makes zero Ninja writes), missing creds/token fail fast naming the
      env var, invoice-ninja.yml declares no dead `STRIPE_*` env, and the calrs deposit flow
      reuses the same gateway (`booking_source: calrs`, per-booking `/client/invoice` link
      base, `docs/payments.md`); tooth `payments-ninja-gateway-idempotence-guard` proves the
      query-then-create guard bites
- [x] `check_datev_export.py` — P2-4 DATEV-CSV bookkeeping exit: `scripts/datev-export.sh`
      maps the InvoiceNinja `/api/v1/invoices` JSON (live `--api` or offline
      `--from-json`/`--selftest`) into the classic DATEV Buchungsstapel CSV
      (header `DATEV-Format CSV` v13, 41 fields, semicolon/quoted, decimal
      Komma, cp1252, CRLF, Belegdatum DDMM; Bruttomethode, BU-Schlüssel
      3=19%/2=7%, SKR03 4300/8300 · SKR04 4400/4300, deterministic crc32
      placeholder Debitor in 10000–69999, status window 2,3,4, parse-back
      validation) and writes the paperless journal stub (Buchungsjournal CSV
      + `.metadata.json` sidecar with gobd-10y retention + sha256 evidence);
      services/invoice-ninja.yml documents the manual-assist path and
      docs/datev-export.md the manual import into Kanzlei-Rechnungswesen
      (full DATEV connector = P6+); tooth `datev-decimal-comma-dropped`
      proves the decimal-comma/round-trip assertions bite
- [x] `check_quote_chain.py` — P2-5 quote→invoice→booking chain: `scripts/quote-invoice-chain.sh`
      validates chain documents OFFLINE (`--check` file/stdin, `--render`,
      `--selftest` round-trip): the Angebot surface renders InvoiceNinja's
      numbering (`$year-$counter`, `counter_number_padding` 4, yearly
      reset — quote/invoice counters separate per entity, one shared
      shape), the invoice keeps its own counter number and carries the
      `quote_number` reference, calrs bookings reference the customer org
      (`client_id` join, `booking_source: calrs`, `deposit_invoice` link),
      deposit bounds 1–100 shared with the manifest schema and the reminder
      ladder rides Stalwart (DKIM P3-1) with paid (status_id 4) stopping it;
      `contracts/tiles.yml` aligns the invoice tile as the Angebot surface
      (`angebot_tile`/`number_pattern`/`number_padding`/`booking_source`/
      `chain_doc`) and `docs/quote-invoice-chain.md` documents scheme +
      org reference + deposit→paid→reminder flow; tooth
      `quote-chain-number-pattern-loosened` proves the numbering pin bites
- [x] `check_vc_meetings.py` — P3-4 video meetings gate: the `vc` profile
      renders `vc-livekit` (host-net, sanctioned `traefik.enable=false`)
      and `vc-room` (opensme-net) with the docker-provider router labels —
      network pin, websecure/TLS/letsencrypt, port 8090 and the
      **backtick-quoted** `Host(\`${VC_DOMAIN:-…}\`)` rule (unquoted Host()
      = permanently disabled router, 404ing vhost); `contracts/tiles.yml`
      keeps the Meet tile resolving `VC_URL`/`VC_DOMAIN` via `vc-room`
      with `vc-livekit` catalog-excluded, portal(+web) receive `VC_URL`,
      `CALRS_VC_URL` is declared and consumed by the calendar service and
      calrs patch 0003 (`{uid}` per-booking room URL) is present;
      `docs/meetings.md` documents the feature and docs/README.md indexes
      it; tooth `vc-room-host-rule-unquoted` proves the Host-quoting
      assertion bites
- [x] `check_notify_digest.py` — P3-5 unified notification digest: `scripts/notify-digest.sh`
      (executable, `set -uo pipefail`, exactly ONE `mail -r` per run) renders ONE
      grouped digest from a fixture — suite-monitor section (spool stanzas plus the
      still-failing gauge state), fail2ban section grouped per jail with the banned
      IPs (`Unban`/`Restore Ban`/`Found` lines stay out), incoming spool carried
      verbatim — with a subject naming the digest day and per-source counts;
      idempotent under a systemd timer (cursor advances only after a successful
      send, `--dry-run` renders without touching state, a re-run with nothing new
      sends nothing, a failed send exits non-zero and leaves cursor/spool/incoming
      intact so the retry re-sends the same day, `--force` sends when quiet) and
      archives consumed spool stanzas under `processed/` (never re-sent);
      `suite-monitor.sh` gains the `DIGEST_MODE` switch (default off): `maybe_alert`
      spools the stanza and returns BEFORE the `mail` pipe (no per-alert mail — the
      daily digest owns delivery; `RECOVERED` notices spool the same way), while
      `DIGEST_MODE=0` keeps the legacy per-alert mail and spools nothing (no double
      delivery); both scripts declare agreeing default spool paths and share the
      `<spool>.lock` flock (a stanza appended while the digest consumes waits and
      lands in the fresh spool); `docs/monitoring.md` documents the digest, the
      `DIGEST_MODE` switch and the systemd unit+timer wiring (OnCalendar +
      Persistent, no RFC1918 literals) with fail2ban named as a source, and
      `docs/README.md` keeps indexing it; tooth
      `notify-digest-per-alert-mail-restored` drops the digest-mode return and
      proves the suppression assertion bites
- [x] `check_calendar_depth.py` — P3-3 calendar depth gate: the radicale
      overlay `services/radicale.yml` ships a default-deny rights file
      (`rights.type=from_file`, config mounted at `/config/rights`; FIRST
      match wins, no match denied) — the calrs booking principal keeps
      `RrwW` pinned to `${RADICALE_USER}`, every principal manages its own
      tree, and the shared `rooms/…` + `org-<org>/…` trees stay READ-ONLY
      (`r`) for authenticated users; `storage.predefined_collections`
      bootstraps a VCALENDAR (calendar RESOURCETYPE) into every NEW
      principal (rooms/org calendars usable without a client-side
      MKCALENDAR); calrs patch 0002 (`<C:calendar />` resourcetype parser)
      stays present + referenced, the sogo6 subscription stays a CalDAV
      REPORT source on `/dav/booking/main/` with the Radicale credentials,
      and the calendar tile contract is untouched (`calendar` routes calrs,
      `calendar-radicale` stays catalog-excluded); `docs/calendar.md`
      documents the depth and docs/README.md keeps indexing it; tooth
      `calendar-radicale-resourcetype-dropped` proves the
      resourcetype-bootstrap assertion bites
- [x] `check_mobile_profiles.py` — P3-2 mobile rollout sheet + QR:
      `scripts/mobile-rollout.py` reuses the P1-3 builders (imports
      `config_profiles.py` — no host-mapping drift) and renders all three
      profiles (`.mobileconfig`, Element config, DAVx5 setup card) plus the
      `mobile-rollout.html` sheet with ONE QR per profile; every embedded QR
      is DECODED from its `<rect>` pixels with an independent stdlib decoder
      (format-info BCH check, mask recovery, zigzag read, de-interleave,
      Reed–Solomon syndromes) and must equal the expected tenant-web download
      URL (`https://home.<sub>.<fleet>/profiles/<artifact>`) of the card it
      sits in, each platform card (iOS / Android-DAVx5 / Element mobile)
      carries 1-tap steps + the direct download link, the sheet references
      `docs/config-profiles.md` (still indexed in docs/README.md), and QR
      payloads are bare https URLs (no userinfo/query/credential markers) —
      app passwords are typed per device, never scanned; tooth
      `mobile-rollout-qr-download-path-flipped` proves the pixel-decode
      asserts bite
- [x] `check_ticketing.py` — P4-1 ticketing gate: the `ticketing` profile
      renders `nosdesk` (version-pinned image, opensme-net, healthcheck on
      `/health`) with the docker-provider router labels — network pin,
      websecure/TLS, port 8080 and the **backtick-quoted**
      `Host(\`help.${OPENSME_DOMAIN:-…}\`)` rule (unquoted Host() =
      permanently disabled router, 404ing vhost); `DATABASE_URL` connects
      as `nosdesk_user` to `postgres:5432/nosdesk_db` behind the
      fail-closed `${NOSDESK_DB_PASSWORD:?…}` guard that the postgres
      init side shares (init script and app can never disagree),
      migrations run as the instance admin (`MIGRATION_DATABASE_URL`,
      `${POSTGRES_PASSWORD:?…}`) into the same db, JWT/MFA secrets carry
      `:?` guards and `scripts/init-env.sh` regenerates the CHANGEME_
      placeholders; postgres-init pre-creates `nosdesk_db`/`nosdesk_user`
      (database owner for the PG15 public-schema migrations) plus the RLS
      roles `nosdesk_app`/`nosdesk_admin` with the membership grants; the
      OIDC block is wired end to end (`NOSDESK_OIDC_*` env → `OIDC_*`,
      `OIDC_REDIRECT_URI` pinned to the help.* `/auth/oidc/callback`,
      `scripts/zitadel-client.sh --app ticketing` registers the client);
      `contracts/tiles.yml` keeps the Support tile resolving
      `TICKETING_URL` via `nosdesk`/router `ticketing` and portal(+web)
      receive it; `docs/ticketing.md` documents the feature (incl. the
      BSL 1.1 license note) and docs/README.md indexes it; tooth
      `ticketing-host-rule-unquoted` proves the Host-quoting assertion
      bites
- [x] `check_shop.py` — P4-2 shop gate: the `store` profile renders
      raisfast (version-pinned `raisfast:0.4.2`, local build from the
      **sha256-verified** pinned release artifact — no upstream registry
      image, watchtower opt-out so the fleet never clobbers a local
      build) on `opensme-net` with the docker-provider router labels —
      network pin, websecure/TLS, port 9898 and the **backtick-quoted**
      `Host(\`shop.${OPENSME_DOMAIN:-…}\`)` rule (unquoted Host() =
      permanently disabled router, 404ing vhost), a wget `/health`
      healthcheck, resource limits and the whole state in the named
      `store-data` volume (`/data`, backup.sh-covered); `.env.example`
      declares `STORE_ADMIN_PASSWORD`/`STORE_ARCH` (consumed by the
      service env + build args) and `SHOP_URL`; `contracts/tiles.yml`
      keeps the Shop tile resolving `SHOP_URL` via service/router
      `store` (host_prefix `shop`); docs/shop.md documents the feature
      and docs/README.md indexes it; tooth `shop-host-rule-unquoted`
      proves the Host-quoting assertion bites
- [x] `check_cms.py` — P4-2 CMS website gate: the `cms` profile renders
- [x] `check_web.py` — storefront gate (redesign v1): www profile + locally built image + path-scoped priority split (cms 100 `/admin`+`/api` / web 50 catch-all) + internal cms-rest + stateless web tier + docs/web.md contract
      `crap-cms` (image default
      `${CMS_IMAGE:-ghcr.io/dkluhzeb/crap-cms:latest}`, watchtower
      auto-updates OFF — `:latest` is mutable and stays allowlisted,
      healthcheck on its own :3000, deploy limits kept) on `opensme-net`
      with the docker-provider router labels — network pin, websecure/TLS,
      port 3000 and the **backtick-quoted**
      `Host(\`www.${OPENSME_DOMAIN:-…}\`)` rule (unquoted Host() =
      permanently disabled router, 404ing www.* vhost); content lives on
      the NAMED volume `cms-data` mounted at `/config` (declared
      top-level, carried by `scripts/backup.sh`) and the command
      init-on-boots: `crap-cms init --no-input /config` runs BEFORE
      `crap-cms -C /config serve`, guarded on `/config/crap.toml`
      (idempotent — a reboot never re-scaffolds over existing content);
      `.env.example` declares `CMS_URL`/`CMS_IMAGE` (same-repo pin
      override) and portal(+web) receive `CMS_URL` default-off
      (`${CMS_URL:-}`) so the Website tile renders only once the operator
      sets it; `contracts/tiles.yml` keeps the Website tile resolving
      `CMS_URL` via service `cms`/router `cms` with `host_prefix` www;
      `docs/cms.md` documents the feature (incl. the
      upstream-tags-nothing note) and docs/README.md indexes it; tooth
      `cms-host-rule-unquoted` proves the Host-quoting assertion bites
- [x] `check_surveys.py` — P4-3 surveys gate: the `surveys` profile renders LimeSurvey CE, the portal "Umfragen" tile resolves `SURVEYS_URL`, the `surveys.*` vhost keeps the backtick-quoted `Host(\`surveys.${OPENSME_DOMAIN:-…}\`)` rule on `opensme-net`, the PUBLIC respondent link is anonymous AND IP-free (no SSO/tokens, `anonymized=Y` — DSGVO) and distinct from the internal admin/RemoteControl surface, and `scripts/surveys-template.sh` ships the idempotent public feedback template (customer-feedback-v1, offline-provable); docs/surveys.md indexed in docs/README.md; tooth proves the Host-quoting assertion bites
- [x] `check_factory_core.py` — P5-1 instance-factory gate: `scripts/instance-factory.py --selftest` stays green AND an independent fixture render proves one docker-compose project per customer —
      `COMPOSE_PROJECT_NAME=<sub>`, tenant-owned networks/named
      volumes/container_names ALL `<sub>-` prefixed (no unprefixed shared
      name; the fleet edge network `traefik-web` stays shared external by
      design), the fleet traefik pair dropped, `.env.<sub>` carries NO
      cleartext secret (`${VAR:?}` guards stay unassigned hint comments),
      tile URLs resolve inside `<sub>.<tenant_parent>` via the single
      source `bootstrap-company.tile_overlay`, `host_vars/<sub>.yaml` is
      valid YAML naming the project (secrets names-only), `postgres-init/`
      copied in (tenant dir boots standalone); docs/instance-factory.md
      indexed in docs/README.md; tooth `factory-volume-prefix-dropped`
      proves the volume-prefix assertion bites
- [x] `check_factory_isolation.py` — P5-1 isolation guard (pairwise): renders TWO fixture
      tenants (`alpha`, `beta`) via `instance-factory.py --render` and asserts they share ZERO
      mutable compose state — disjoint `COMPOSE_PROJECT_NAME` + compose `name:` (each tenant
      exactly its own `<sub>`), zero shared tenant-owned network names (a name in both projects
      must be `external: true` in both — only the fleet-owned `traefik-web` edge net), zero
      shared named-volume names, zero shared `container_name` values, zero host port bindings
      (no `ports:`, no long-syntax `published:`, no `network_mode: host` — the fleet host-netns
      SFU `vc-livekit` is excluded from tenant renders), and no tenant references the other
      tenant's volumes/networks (every reference resolves inside its OWN project; no name
      carries the other `<sub>-` prefix); docs/instance-factory.md documents the guard and
      stays indexed in docs/README.md; teeth `factory-tenant-net-name-unprefixed` +
      `factory-host-netns-sfu-included` prove the disjointness/host-netns assertions bite
- [x] `check_factory_e2e.py` — P5-1 e2e acceptance ("second company in <1 day"): the FULL offline
      dry-run pipeline for ONE fixture manifest (`zweitfirma`) with NO step outside the factory —
      `instance-factory.py --render` produces the self-contained bundle (compose + `.env.<sub>` +
      `host_vars/<sub>.yaml`, zero `@@` placeholders, secrets names-only), `bootstrap-company.py
      --dry-run` (NO `--online`, empty credential env) renders the review-ready plan (Zitadel org +
      invite payload + tile overlay + mail TXT set), `instance-factory.py --dns-dry-run` renders the
      tenant record set (zone apex, EVERY vhost as an explicit A record on the shared fleet edge,
      `*.<base>` catch-all, live zone never written), the cert glue is closed (every row terminates
      TLS on the fleet edge via certresolver `mytlschallenge` HTTP-01, tenant joins `traefik-web`
      external), and a full second run is byte-identical (nothing hand-edited can hide in the flow);
      docs/instance-factory.md documents the e2e and stays indexed in docs/README.md; teeth
      `factory-env-file-dropped` + `factory-dns-cert-glue-dropped` prove the no-manual-file and
      cert-glue assertions bite
- [x] `check_factory_dns.py` — P5-1 cert+DNS glue: `scripts/factory-dns.py` renders the idempotent 4-row per-customer record set (CNAME `<sub>.<tenant_parent>` → fleet edge / own-domain A to `FLEET_EDGE_IP`, TXT SPF `~all`, TXT `_dmarc.`, DKIM pending without MAIL_DKIM_*) with the values reused from the P3-1 builders (one source of truth with check_mail_auth.py), emits the tenant-router cert-glue labels (`tls.certresolver=mytlschallenge` — the fleet ACME HTTP-01 certificate is automatic once DNS resolves; never `letsencrypt`), proves the dry run makes ZERO transport calls, the publish gate dies naming IONOS_DNS_API_PREFIX/SECRET without credentials, and publish idempotence against a stubbed zone (create → no-op rerun → one-PUT DMARC drift convergence, pending DKIM never published); docs/instance-factory.md indexed in docs/README.md; tooth `factory-dns-dmarc-dropped` proves the record-set assertion bites
- [x] `check_quota.py` — P5-2 quota & metering gate: `scripts/factory-quota.py --selftest` (seat ladder, limits round-trip, overlay shape, disk rows) plus an independent re-proof on a REAL factory render — every tier-capped service class carries the profile's `deploy.resources.limits` (cpus AND memory) verbatim in the tenant compose, the compose `x-quota` provenance marker matches the sheet, manifest `seats` flow into host_vars `opensme_seats`/`opensme_quota` (tier ladder incl. the `seats_fit: false` flag above every cap), the heavyweight volumes (`postgres-data`, `opencloud-data`) get disk-quota rows in BOTH provisioning variants (loop image + LVM `vg-opensme`, mount AT the volume `_data` path, sizes from the tier `x-quota` block), and the sheet/JSON/overlay/.env/host_vars artifacts carry sizing facts only (no cleartext secrets, the `${VAR:?}` guards stay unassigned); docs/quota-metering.md indexed in docs/README.md; wired into tests/run.py Layer 0; tooth `quota-memory-limit-dropped` proves the memory-cap assertion bites
- [x] `check_owndomains.py` — P5-3 customer own-domains: the optional `own_domain` manifest key is accepted by the factory loader (defaults mail_domain/company_domain, explicit keys win, scripts/company.example.yml documents it) and `scripts/factory-dns.py` renders the own-domain record set — A `<own-domain>` → `FLEET_EDGE_IP` with the mytlschallenge purpose (no CNAME into a foreign zone; no FLEET_EDGE_IP dies loudly), TXT SPF `~all` + `_dmarc.` on the own domain, DKIM row named with the per-org selector `<sub>._domainkey.<own-domain>` (pending without MAIL_DKIM_TXT, explicit MAIL_DKIM_SELECTOR wins) — and `scripts/instance-factory.py` appends the own domain to the backtick-quoted portal Host rule (`Host(`portal.<sub>.<tenant_parent>`) || Host(`<own-domain>`)`) with `tls.certresolver=mytlschallenge`, no letsencrypt, no unquoted Host(); the `<sub>.<tenant_parent>` base shape keeps working unchanged when own_domain is absent (CNAME edge row, literal `<selector>` DKIM name, own host never in the rule); the CLI dry run renders the sheet and publishes nothing and `--push-dns` without IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET dies naming them; docs/instance-factory.md §Customer own-domains indexed in docs/README.md; tooth `own-domain-host-rule-unquoted` proves the Host-quoting assertion bites
- [x] `check_update_train.py` — P5-4 update train gate: `scripts/bump-images.py --selftest` proves the bump pipeline offline (scan → plan → patch → PR body → round-trip, no network, no repo writes) and the gate pins the honesty rules structurally — `AUTO_MERGE = False` (source + runtime), no apply/merge/push/commit CLI flag, the write-sink guard refuses every `.yml`/`.yaml` and compose-glob path, no `subprocess` import (the tool cannot execute the patch it renders, a human runs `git apply`); EVERY proposal is digest-pinned (`repo:tag@sha256:…`, digest travels into the patch); the PR body separates apply from rollout and pins the canary-first ORDER — pilot host → suite-monitor green gate → fleet, never straight to the fleet — with `--rollback` (tag/commit swap back + restic note) in the same interface (deepened automatically once `scripts/canary-deploy.sh` lands); `scripts/upgrade.sh` keeps the pre-flight gate (`--all`/`--service` run `make test-static` before any pull/up, abort without touching the stack when red); docs/upgrade.md (update train + rollback runbook) indexed in docs/README.md; wired into tests/run.py Layer 0; tooth `update-train-green-gate-dropped` proves the green-gate order assertion bites
- [x] `check_fleetops.py` — P5-5 fleet ops gate: `scripts/fleet-labels.py`
      renders the per-customer `org=<sub>` promtail relabel rules from the
      instance-factory manifests (the factory-dns.py loader seam) into the
      BEGIN/END-marked generated region of `monitoring/promtail-config.yml`
      (two rules per tenant: compose project label AND `<sub>-` name
      prefix; deterministic bytes; `--check` drift gate; never a second
      scrape job — the promtail role appends the rules), and
      `monitoring/alertmanager.yml` is the CENTRAL Alertmanager config:
      every route child lands on the SINGLE `fleet-oncall` receiver (one
      escalation destination) and a maintenance-window alert (label
      `maintenance_window` set, scoped `equal: [org]`) inhibits that org's
      warning/critical alerts; proven offline with docker_sd fixture
      targets (tenant labelled both ways, fleet infra unlabelled, second
      tenant renders its own rules) and an inhibit-semantics fixture alert
      set (window open/closed, other org, fleet window);
      docs/monitoring.md §Fleet ops stays indexed in docs/README.md; wired
      into tests/run.py Layer 0; tooth `fleet-maintenance-inhibit-rule-dropped`
      proves the inhibit-rule assertion bites
- [x] `check_caldav_portal.py` — CalDAV/CardDAV integration: SOGo secondary DAV sources, edge routers, env endpoint helpers and tile-based portal calendar/contacts contract
- [x] `check_engine_rest_guard.py` — Operaton public `/engine-rest` block: security note, high-priority `camunda-rest-block` router with `noop@internal`, ordinary router host-only, bootstrap docs state internal-only access
- [x] `check_tasks.py` — portal team-tasks backend contract: stores-Pfad `TASKS_DATA_PATH`/Cap `TASKS_MAX_TASKS`, Cap-Eviction nur erledigter Aufgaben, `may_complete`-Guard (nur Zuständiger/Autor bei Status/Löschen), 5 `/api/tasks`-Routen hinter `require_session`, Author aus Session, 403-Helper
- [x] `check_tiles.py` — portal function catalog
- [x] `check_netns_discipline.py` — namespace-group safety (R1 mutual-exclusion, R2 extra_hosts✕network_mode, R3 passenger alias coverage)
- [x] `check_status_page.py` — P4-4 status page LIVE: `status_page.py --selftest` replays an embedded sample through the real pipeline and asserts the feed contract (sorted components, full operational/degraded/down vocabulary, worst-of-checks, UTC `generated`), `--fixture` renders the recorded fleet shape to `--out`; `services/status-page.yml` declares BOTH halves of the live wiring — the `x-status-page-systemd` pair (oneshot service execs `status_page.py → /var/www/status/status.json`, timer `OnCalendar=*:0/5` + `Persistent=true`, `WantedBy=timers.target`) and the feed vhost (read-only publish-dir mount = served dir, **backtick-quoted** `Host(\`status.${OPENSME_DOMAIN:-…}\`)` rule, websecure+letsencrypt, 60 s Cache-Control, `traefik.docker.network=opensme-net`, healthcheck probes `/status.json` itself); docs/README.md Status Page tile link resolves, docs/monitoring.md documents the live schedule, `contracts/tiles.yml` keeps `status-page` catalog-excluded, `.env.example` documents `STATUS_PUBLISH_DIR`/`STATUS_PAGE_IMAGE`; tooth `status-vhost-host-rule-unquoted` proves the quoting assertion bites
- [x] `compose_config.py` — overlay matrix
- [x] `scan_secrets.py` — secret scan
- [x] `yaml_lint.py` — YAML syntax lint
<!-- CHECK-INVENTORY-END -->

The inventory fences the full set of `tests/00-static` checks; see the
"Static gate" section for what CI actually blocks.

## Static gate (what CI blocks)

`tests/run.py --static` must pass on every commit:

- every YAML overlay parses; every secret pattern absent from the tree
  (RFC1918/link-local IPs, host paths);
- every service has `deploy.resources.limits` (cpu+memory), a `json-file`
  logging cap (50m×3), and a healthcheck when long-running;
- reservation sums per tier ≤ budgets (soho 6G / small 20G / medium 40G);
- digest-pin variables documented in `.env.example`;
- spec + contract suites green.

## Perf budgets (current)

SOHO ~0.8G, Small ~3.4G, Medium ~8.0G Σ reservations — see
[perf/baselines.md](perf/baselines.md).

## Release checklist

1. `make test-static` green locally.
2. CI green on the branch (static suite, internal-ref scan, code quality
   incl. portal `cargo test`, and the E2E SSO job).
3. On a reference host: `make up` for each tier, `make test`, `make bench`
   (record results in `docs/perf/benchmark-run.md`).
4. `openspec validate` for any in-flight changes; archive when complete.
