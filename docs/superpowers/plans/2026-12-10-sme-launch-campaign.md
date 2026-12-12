# openSME Launch Campaign — from working fleet to a product an SME starts its business on

Date: 2026-12-10 · Status: **proposal for approval**
Reference stack: openedusuite.org (prod pilot), contextual-intelligence (CI/second tenant candidate)

## Thesis

openSME already *runs* — 80+ services deployed, one login (Zitadel), SSO wired, backups
proven (restic, 26 GiB verified today), contract-test pyramid in CI, monitoring that
pages (suite-monitor C1–C9, Prometheus/Loki/Grafana, Alertmanager→Matrix+Mail).
What it is **not** yet: something a non-technical SME owner can adopt in an afternoon
and trust with the business. The gap is not missing features — the tile catalog
(`contracts/tiles.yml`) already spans mail/files/calendar/office/archive/invoice/chat/
vc/ai/surveys/ticketing/cms/shop. The gap is *productization*: onboarding,
compliance, deliverability, tenancy economics, and honest scope.

**Campaign definition of done:** one real, non-technical pilot company (5–15 seats) runs
its first operating month on openSME under its own org/branding — sending real
(rechtskonforme) invoices, archiving them per GoBD, meeting on the stack's own video,
mail arriving in Gmail/Outlook inboxes on day one — with the operator involved only
in planned maintenance windows.

## Current-state audit (evidence, 2026-12-09/10)

Solid ✅
- Identity/SSO: Zitadel OIDC everywhere; SSO-checks green incl. live JWT mint (C3); token-exchange chains repaired and documented (skill).
- Core apps deployed & healthy: sogo6 webmail (+Stalwart), OpenCloud+Collabora, paperless(+gotenberg/cloud-sync), InvoiceNinja (netns quartet), tuwunel/element, notes, limesurvey, openwebui/litellm/ollama, vc-livekit.
- Ops backbone: prometheus+loki+grafana+node_exporter, alertmanager (matrix default, critical fanout), suite-monitor with per-check cooldown+mail, backup/timers (restic check last=ok), oom-guard, wedge-watchers, CI with SBOM/VEX/provenance jobs, flake taxonomy + AGENTS.md discipline.
- Resilience lessons banked: OpenVZ numiptent model (44/netns permanent — `docs/openvz-numiptent-limit.md`), netns groups (owner+aliases discipline), ufw boot-safe DOCKER-USER, transient-alert pattern.

Fragile ⚠️
- **Budget headroom**: 1716/2000 entries (the parallel analytics refactor gave the
  oauth2-proxy its own namespace back: +55) — ~5 bridge containers left on this CT. Every
  future service must pass the netns-cost gate (host-net or passenger by default).
- **Single-CT blast radius** (one VE = one failure domain; reboot recovery still partly
  manual — 17/49 needed hand-start last reboot).
- Analytics thread mid-refactor in a parallel session (proxy↔`extra_hosts`/`network_mode`
  conflict still errors on create; `/script.js` 404 — njs sidecar committed, not deployed).
- Two containers wear false `unhealthy` badges (dev-agent runc-exec quirk → healthcheck
  now disabled pending upstream `/etc` fix; grafana probe port corrected — watch next boots).
- DKIM/SPF/DMARC for the mail domains: **no TXT records found at all** on
  home./apex → external delivery quality is luck, not configuration.

Half-finished ⛔ (the "full promise" tiles)
- Ticketing (`nosdesk`), CMS (`crap-cms`), Shop (`raisfast`) have compose + tile entries
  but are **not deployed on the pilot** and have no contract-test coverage visible in
  suite-monitor C1. Surveys exists. Status page (kuvasz) just landed, probes unwired.
- Onboarding = operator rituals (`scripts/demo.sh`, zitadel setup steps, sogo6-users-init.sql,
  `scripts/zitadel-client.sh --app …`) — not a self-service flow; no company bootstrap
  manifest; no tenant vocabulary (single-org today).
- CalRS booking system + deposits exist (skill: patches, LiveKit `{uid}` rooms, Stalwart SMTP)
  but the quote→invoice→payment→archive loop is not closed end-to-end (no e-invoice
  format, no IMAP auto-ingest of incoming invoices, no DATEV/GXFS export story).

## Target Day-1 journey (what the campaign must make true)

> Anequado GmbH, 8 people, no IT staff. Day 0 afternoon: sign up → choose
> `anequado.opensme.graphwiz.ai` (later own domain) → admins invited → MFA enforced.
> Day 1 09:00: everyone logs in at the portal — one password. Mail works on phones
> (IMAP/EAS profiles downloadable), calendars sync (CalDAV/WebDAV), files+Office online
> share with customers, the first offer PDF goes out **as E-Rechnung-capable ZUGFeRD/XRechnung**,
> the incoming supplier invoice lands in Gmail and is auto-filed to Archiv (GoBD-safe),
> the weekly team meets in the stack's own video room, AI answers in house-local model,
> the bookkeeper exports the month to DATEV-compatible CSV, and the owner sees all of
> it behind their tiles — nothing 404s, because C9 contract tests prove it every 15 min.

## Gap analysis → campaign waves

| # | Wave | Closes | Why it blocks "start a business" |
|---|------|--------|----------------------------------|
| P0 | Stabilize & be honest | ⚠️ items above; tile integrity (no dead links) | A pilot cannot start on blinking tiles |
| P1 | One-day launch | Onboarding wizard, org bootstrap, branding | Operator-only setup is not adoption |
| P2 | The money loop | E-Rechnung, GoBD archive loop, payments, DATEV export | German SME legal baseline (receipt mandate live since 2025) |
| P3 | Team daily | Deliverability (SPF/DKIM/DMARC), mobile, calendars, meetings, notifications | Email that lands in spam kills the mail pillar |
| P4 | Full promise | Validate/deploy ticketing, cms, shop; status-page probes; surveys polish | README sells them — pilot must or mustn't click them |
| P5 | Many customers | Instance factory (per-customer CT), quota/metering, update train | One CT cannot host two tenants (numiptent math says: baseline > 1 tenant/host) |
| P6 | Trust | GDPR procedures, audit tier, security review, handbooks, restore-drill RTO | Who trusts their books to a system they can't audit? |

---

### P0 — Stabilize & be honest (S/M; before any pilot conversation)
- **P0-1** Deploy analytics refactor — **DONE 2026-12-10** (deployed the parallel
  session's design; `script.js` 200, `/api/send` 400 = validation-layer live, OAuth
  round-trip 302, dashboard 403 behind allow-list). Note: their design keeps the proxy
  on its own netns (+55 entries) — revisit as passenger later if headroom matters.
- **P0-2** Tile integrity gate: every `contracts/tiles.yml` entry either deployed+green
  or explicitly marked `status: experimental` and hidden from the portal grid until GA
  (nosdesk, cms, store today). Acceptance: portal shows zero dead tiles; C9 extends to
  all catalog rows with `deployed: true`.
- **P0-3** Reboot recovery automation: generalize the self-disarmed post-reboot one-shot
  into a real ordered bring-up (`docker compose up -d` across the chain + the dependency
  lesson from 2026-12-09 morning); mask the two VE-inapplicable boot units
  (`ifupdown-pre`, `systemd-networkd-wait-online`). Acceptance: dry-run on staging
  snapshot: `reboot` → suite-monitor green < 5 min with zero hands.
- **P0-4** Close carried backlog: sogo6-webmail-activate compose-file guard; functional
  restore check of a 1blu backup (P6 seed); apply `ip6tables:false` on the planned
  dockerd-restart window (Flake checklist, traefik last).
- **P0-5** Netns cost gate in AGENTS.md/CI: any new service declares its namespace plan
  (host-net or passenger of X with owner aliases) — lint the compose chain for new
  ungrouped bridge services when > 30 exist. (Today's merges recovered 220 entries;
  the ceiling returns quietly otherwise.)

### P1 — One-day launch (M–L; the product heart)
- **P1-1 Company bootstrap manifest** — **--online EXECUTION merged af/sme-backlog-5 T-106 2026-12-12** (Zitadel org create + invite + branding fields, idempotent query-then-create, stubbed-transport test)
  (original scope): `company.yml` (name, admin email(s), seats, org
  domain/subdomain, IBAN/branding for invoice, locale) → idempotent script: creates
  Zitadel org + users (invite flow) + groups, SOGo users/mail domain, OpenCloud tenants,
  Element homespace + channels (#all #it), portal tile set, umami website, limesurvey
  user, calrs org. Reuse today's rituals (`scripts/zitadel-client.sh`, sogo6-users-init.sql,
  provisioning/steps.yaml) as the kernel. Acceptance: fresh namespace on staging CT →
  `bootstrap-company.sh company.yml` → login as the invited admin, tiles green.
- **P1-2 Portal-first onboarding wizard** (portal-web): brand fields → subdomain pick →
  admin invite → MFA-enforced first login → tile grid with setup-progress badges (drives
  the same bootstrap manifest). Stretch: public sign-up + Zitadel self-service org creation.
- **P1-3 Config-profile generator** — **merged T-101 2026-12-12** (.mobileconfig CalDAV/CardDAV/mail, Element config, Thunderbird autoconfig; docs/config-profiles.md): downloadable IMAP/SMTP/CalDAV/CardDAV/EAS profiles
  (Apple mobileconfig, Outlook XML, Android intent URL) per user from the portal.
  Acceptance: iPhone wizard done from the webmail tile in < 3 min.
- **P1-4 Branding/white-label v1**: portal logo/company name/primary color + ACME on
  `*.customer-domain` (own-domain task deferred to P5-3); cookie/link consistency
  (all hosts under one parent by default — matches the coexist/standin router design).
- **P1-5 Docs: "Launch in a day" runbook** (operator) + "Day 1 for teams" guide
  (owner-side). Both short, tied to the wizard's vocabulary.

### P2 — The money loop (M; legal must-have for DE SMEs)
- **P2-1 E-Rechnung in InvoiceNinja** — **enablement + validation runbook merged T-102 2026-12-12** (docs/e-invoice.md; live pilot smoke still open): enable/validate built-in EN16931 profile
  (ZUGFeRD mixed + XRechnung XML) against the Peppol/FTS-ax checks; ship the format
  selection in company bootstrap (default ZUGFeRD). Acceptance: test invoice passes
  the xRechnung validator (id_19 style) and renders in the stack's own viewer.
- **P2-2 Incoming-invoice GoBD loop**: paperless `mailbox` consumer polls the company
  IMAP (Stalwart) → classifies → tags → PDF/XML+ZUGFeRD metadata archived; cloud-sync
  already mirrors to OpenCloud — make the archive the single source of truth, with
  retention labels. Acceptance: send an invoice mail to finance@ → indexed document
  within 5 min, searchable by vendor/date/amount (ZUGFeRD metadata).
- **P2-3 Payments**: Stripe (and SEPA-SSP later) credentials in company manifest →
  Ninja payment settings → calrs deposit flow (already specced in skill: invoice link
  per booking) reuses the same provider.
- **P2-4 Bookkeeping exit**: DATEV-CSV export from Ninja + paperless journal export stub;
  document the manual-import path (full DATEV connector = stretch, P6+).
- **P2-5 Quote→invoice→booking chain**: portal tile "Angebot" (existing simple-invoice
  generator behind the invoices router, sogo6 route-standin) aligns numbering with
  Ninja; CalRS bookings reference customer org (deposit invoice → paid → reminder
  e-mails through Stalwart with DKIM from P3).

### P3 — Team daily (S–M)
- **P3-1 Deliverability** …plus **Stalwart webadmin SPA merged T-107 2026-12-12**
  (profile `mail-admin`, basic-auth, password-property + cert visibility — closes the
  'webadmin bundle incompat' loose end); campaign-wide tooling: `--online` bootstrap,
  client profiles, E-Rechnung docs, status feed, XOAUTH2 sidecar (see wave table refs).
- **P3-1 Deliverability**: DKIM keygen+publish (Stalwart built-in), SPF (+include
  of the CT), DMARC (p=quarantine→reject ladder), MTA-STS + TLS-RPT reports; PTR
  check with 1blu (per-CT reverse DNS ticket — cheap, one-time). Acceptance: Gmail
  "show original" shows PASS×3; DMARC aggregate shows 100 % alignment for sent mail.
- **P3-2 Mobile first-class**: Element+OpenCloud+DAVx5 rollout sheet from P1-3 profiles;
  WebPush/APNs via matrix push gateway (sygnal) if not already in events-gateway profile.
- **P3-3 Calendar depth**: group calendars + resource rooms (radicale backend for
  CalRS exists — surface rooms as bookable resources in SOGo), free/busy across org
  via SOGo/Stalwart.
- **P3-4 Meetings**: vc tile e2e (LiveKit room `{uid}` from CalRS; embed join link in
  invites), recording → OpenCloud (stretch).
- **P3-5 Notifications**: unify the noisy bits — fail2ban/monitor mail digest (one
  per day unless critical), suite alerts → Matrix bot topic #status (Alertmanager
  already routes; add Loki-backed kuvasz status page as the public view).

### P4 — Full promise (M; only after P1–P3 green)
- **P4-1 Ticketing (nosdesk)**: deploy under pilot profile, SSO via Zitadel (has OIDC),
  SLA policies minimal, channel: mail-in via Stalwart + form; contract test row flips
  to deployed. Kill-or-keep decision if it fights the netns budget (needs DB — merge
  into postgres cluster, passenger discipline per lessons).
- **P4-2 CMS (crap-cms) & Shop (raisfast)**: same treatment — deploy on a canary org,
  harden, tile-flip, or move to "recipes" (documented add-on, not core promise).
- **P4-3 Surveys/feedback**: limesurvey already green; add public template (customer
  satisfaction after booking/calrs) — closes marketing loop with website tile.
- **P4-4 Status page** — **feed generator merged T-104 2026-12-12** (scripts/status_page.py --prom/--fixture; timer unit documented, not yet installed): kuvasz probes wired to suite-monitor results (C1–C9 → status
  API) so customers see our own health; includes maintenance-window announcement.

### P5 — Many customers (L; business model reality)
- **P5-1 Instance factory**: one small CT per customer (budget math is forced: the pilot
  fleet's ~1400-entry baseline means **no co-tenancy on this CT class**). Playbook:
  1blu provisioning (API/ticket) → ansible `opensme-suite` role (already host_vars
  parameterized) → bootstrap manifest (P1-1) → cert + DNS glue. Acceptance: second
  real company (or contextual-intelligence repurposed as demo tenant) stood up in
  < 1 working day, no steps outside the playbooks.
- **P5-2 Quota & metering**: docker resource limits per service class (small/medium
  overlays exist — extend: per-org seat caps in bootstrap, disk quota via LVM/loop
  on OpenCloud+postgres, usage panel (umami+ninja+storage) per org.
- **P5-3 Own domains**: ACME HTTP-01 already on the fleet traefik (mytlschallenge) —
  add DNS instructions per record (CNAME+TXT), certresolver automation for entered
  domains; store in company manifest. (Stretch: mail for own sender domain incl. DKIM
  selectors per org in Stalwart.)
- **P5-4 Update train**: renovate-style image-bump PRs (digests pinned by policy),
  canary = pilot CT first, fleet apply after suite-monitor green; document the
  roll-forward rollback (restic + tag swap).
- **P5-5 Fleet ops**: per-host dashboards/alert routing already multi-host — add
  per-customer views (loki label `org=`), central (Grafana OnCall or plain Alertmanager)
  escalation, and a maintenance-window mechanism (inhibit rules).

### P6 — Trust (ongoing from here on)
- GDPR procedures: per-user export+erase runbook executed once against staging
  (Zitadel erase cascade → postgres row checks → paperless/opencloud cleanup).
- Audit log tier: 14 d hot (loki) → 6 mo cold (restic-snapshot archive); retention
  documented in DPA language.
- Security review pass: ufw/fail2ban audit, Zitadel client-secret rotation policy,
  Content-Security-Policy consolidation (route-standin* already ships some middlewares),
  optional external pen-test before selling P5.
- Restore drills (P0-4 seed): monthly automated restore-to-scratch + suite-monitor →
  publish RTO/RPO measured numbers on the status page (P4-4).
- Handbooks: admin guide (10 pages), user guide (tile-per-page), operator runbook (CI
  + restic + reboot + upgrade), pricing/service-model note (consulting-only, per README).

## Cross-cutting constraints (binding, from today's receipts)

1. **Namespace cost gate** — every new service: host-net or passenger-with-owner-aliases;
   no unmanaged bridge netns once held > 80 % (the 44 tax is permanent, no reboot escapes it).
2. **Netns groups are recreated as units** (`up -d --force-recreate owner+all`), passengers
   depend on the owner; file-provider stand-ins/repins point at owners, never passengers
   (empty Networks silently skips renders — this nearly broke webmail twice today).
3. **Role-owned overlays**: mail/sogo6.yml, prod-tuning, opensme-live, ollama-vpn,
   opensme-coexist, stalwart-idpplain deploy from `roles/opensme_suite` — compose edits
   go to repo **and** role file together.
4. promtool rules gate + shellcheck on every collector/alert change; transient-alert pattern
   for permanently-true conditions; never an alert that cries forever into the 4 h repeat route.
5. Pilot-CT is production — schema/backup-sensitive steps (e.g. the pending dockerd
   restart, Postgres 18) only in announced windows; CI-VM first whenever possible.

### P5 status: DEFERRED (decision 2026-12-10, user: "no need for multi tenant in current status")

One company per stack is the operating model — the pilot. Multi-tenancy work
(factory provisioning, shared-org flows, quota/metering) waits for demand:
first pilot live + a second customer in sight, or kernel-controlled hardware
where the 44-namespace tax vanishes and shared economics flip back into
plausible. Parts already banked (label-derived compose chains, the company
manifest, per-domain mail) serve the single pilot on their own.

## Risk register (top)

| Risk | Impact | Mitigation |
|------|--------|-----------|
| numiptent ceiling blocks growth on pilot CT | new features refused at runtime | P0-5 gate; P5-1 per-customer CTs (right-sized anyway) |
| Single-CT outage = whole company down | reputational | restore drill culture (P6), documented cold-start (<2 h), kuvasz transparency |
| Half-finished tiles erode trust (nosdesk/cms/shop) | "vaporware" feel | P0-2 honest labeling **now**; P4 GA or recipe |
| E-Rechnung depth underestimated (XRechnung mandatory for B2B receipt; issuance phases to 2028) | legal exposure for customers | P2-1 first external validator test early; hire-in expertise if Ninja gaps appear |
| Concurrent-session drift (today: analytics, kuvasz, portal) | broken merges, duplicate work | branch-per-wave, rebase+promtool/config gate before push (already practiced), CODEOWNERS-style tile ownership |
| Mail-to-spam | mail pillar fails first impression | P3-1 deliverability before onboarding any new customer |

## KPIs (measure at each wave exit)

- Time-to-launch (invite → productive tiles): target < 4 h operator time, day-one usable
- suite-monitor C1–C9 green ≥ 99 % (alert-caused downtime minutes / month)
- Mail: DMARC alignment 100 %, spam-folder rate (seed list) < 5 %
- Invoice: first external e-invoice validator pass; supplier-mail → Archiv P95 < 10 min
- Restore: drill RTO < 2 h, monthly, evidence on status page
- Onboarding NPS of the pilot company at day 30 (one question, limesurvey — dogfooding)

## Wave status (updated 2026-12-10, "run it" pass)

| Item | Status | Evidence / note |
|---|---|---|
| P0-1 analytics e2e | ✅ done | script.js 200, OAuth round-trip, dashboard 403-gated (earlier pass) |
| P0-2 tile honesty | ✅ done | `status: experimental` on support/website/shop; umami pair excluded; `check_tiles.py` PASS |
| P0-3 boot recovery | ✅ deployed | `opensme-boot-recovery.service` enabled + dry-run 6 s green; noisy units masked; real-reboot proof deferred to announced window |
| P0-4 activate-script chain | ✅ done | chain now derived from container labels (survives renames like synapse→tuwunel); dry-run exit 0 |
| P0-4 restore drill | ✅ first drill done | pg_dumpall → throwaway postgres:17: zitadel 144 tables, paperless 75 (+250 rows), synapse 175. **Found:** opensme db empty in prod (legacy), role-GRANT noise at dump head (benign), restic lives on another host — drill doc needed |
| P2-2 incoming-invoice loop | 🟡 wired, auth-gated | MailAccount+rule deployed (enabled=false pending auth); mail ports opened in ufw (role run); blocker: Stalwart community single-directory => XOAUTH2 (recipe + fork-capability check in docs/mail-deliverability.md) |
| P3-1 deliverability | 🟡 sheet ready | `docs/mail-deliverability.md`; DKIM *values* blocked on Stalwart 1.2.1→≥1.2.4 bump (webui/REST need it) + IONOS publishing creds + 1blu PTR ticket; ports fixed (see P2-2 row) |
| P1-1 bootstrap scaffold | ✅ first slice | `scripts/bootstrap-company.py --dry-run` works locally **and on host**; SOGo SQL + Zitadel payloads + tile overlay render; `--online` wiring = next P1 task |
| P0-4 ip6tables window | ⏸ awaiting | dockerd restart only in announced window (traefik last, Flake checklist) |

## Proposed sequencing & effort

Week 1–2: P0 (all) + P3-1 (DNS/ticket work runs in background).
Week 3–6: P1 (wizard = biggest single build; reuse sso-check/portal components).
Parallel: P2-1/2-2 (money loop — independent surface, high value).
Week 7+: P4 triage per tile (1 week each, GA-or-recipe), then P5 factory (needs
1blu capacity plan) and permanent P6 cadence.
Owners noted where parallel sessions already hold the thread (analytics/kuvasz:
other session; portal: theirs too).

## Not in this campaign

- Kubernetes/microservices migration (compose+ansible is the product shape).
- Per-seat SaaS billing mechanics (consulting model per README).
- Own DC/HA pairs — P5 economics say multiple small CTs, not one big HA cluster,
  until > 20 customers.