# Mail deliverability record sheet (campaign P3-1)

State 2026-12-10: Stalwart v1.2.1 runs with `dkimManagement: Automatic` on all three
provisioned mail domains (checked via the JMAP `x:Domain/get` API), but **no DNS records
exist yet** (SPF/DMARC/DKIM all absent) and the web admin UI cannot serve (bundled
webui 2.2.0 requires ≥ 1.2.4). Consequences today: mail works between stack users;
outbound to Gmail/Outlook depends on IP reputation luck and fails DMARC alignment
entirely (no DKIM record, no SPF record at all).

## Publish at IONOS (ui-dns is the zone: graphwiz.ai)

For EACH of `home.opensme.graphwiz.ai` and `mail.home.opensme.graphwiz.ai`
(subdomains of the registered zone — enter the host part relative to the zone):

| type | host | value | purpose |
|---|---|---|---|
| TXT | `@` (the mail domain itself) | `v=spf1 ip4:195.90.216.140 ~all` | SPF — the CT sends directly on :25 |
| TXT | `_dmarc` | `v=DMARC1; p=quarantine; pct=20; rua=mailto:dmarc-report@home.opensme.graphwiz.ai; adkim=s; aspf=s` | start strict-ish, raise to p=reject after 4 weeks of clean reports |
| TXT | `_mta-sts` | `v=STSv1; id=20261210T000000Z` | MTA-STS policy version |
| TXT | `_smtp._tls` | `v=TLSRPTv1; rua=mailto:tlsrpt-report@home.opensme.graphwiz.ai` | failure reports |
| TXT | `<dkim-selector>` | value from Stalwart webadmin → DNS records (after upgrade) | DKIM; selectors auto-rotate (`v{version}-{algorithm}-{date}`, 90-day cycle) — publish new before rotation day, keep the retired ones until deletion date |
| CNAME/A | `mta-sts` | `mta-sts.home.opensme.graphwiz.ai` → 195.90.216.140 + policy file served at `/.well-known/mta-sts.txt` by Stalwart (listener already on the mail host) | MTA-STS host |
| MX | (if users get addresses here) | `mail.home.opensme.graphwiz.ai`, prio 10 | inbound (only if this domain receives) |

DMARC note: `rua` addresses must land in the suite (postmaster mailbox provisioning is a
P3 checklist item — report mail should not bounce); start `pct=20`.

DKIM selectors auto-generated per the template will look like
`v1-rsa-20261210`, `v1-ed25519-20261210` (Ed25519 keys are NOT widely verifiable —
publish the RSA one; Ed25519 optional).

## PTR / reverse DNS (owner-side ticket, one-time)

Outbound src IP for direct :25 sends is **195.90.216.140** (1blu netblock
195.90.216.128/25 — reverse delegation sits with 1blu). Open a ticket:
> Please set the reverse DNS (PTR) record for 195.90.216.140 to
> `mail.home.opensme.graphwiz.ai`. Forward A/AAAA for that name already points
> to 195.90.216.140 (FCrDNS will then align). No other changes.

If .140's PTR must stay whitehouse-bound (edge reuse), instead SNAT Stalwart's
outbound to a dedicated IP (netns + `post_up` route source) — decide at window time.

## Blockers / follow-ups tracked

1. **Stalwart image bump v1.2.1 → ≥1.2.4** (webadmin + REST `api/settings` + DNS-records
   page depend on it). Compose pins `${STALWART_IMAGE:-stalwartlabs/stalwart:v1.2.1}` →
   bump in an announced window; entrypoint cert-import + provision.sh are version-tolerant
   but re-run `docker exec opensme-stalwart sh /provision.sh` after to prove the domain
   config round-trips. DKIM key material survives (stored in the rocksdb dir).
2. Report-mailbox provisioning: `dmarc-report@`/`tlsrpt-report@`/`postmaster@` per
   mail domain (otherwise rua traffic bounces silently).
3. Verification (post-publish):
   ```bash
   dig +short TXT home.opensme.graphwiz.ai
   dig +short TXT _dmarc.home.opensme.graphwiz.ai
   # end-to-end: send via webmail to mail-tester.com → expect 10/10
   swaks --to test-xxx@mail-tester.com --from postmaster@home.opensme.graphwiz.ai --server mail.home.opensme.graphwiz.ai:587
   ```
4. Gmail/Outlook seed-list check after SPF+DKIM live (P3 KPI: <5 % spam-folder) —
   repeatable now via `scripts/smoke-mail-auth.sh` (§ Live-smoke verification below).

## Why it currently fails (evidence 2026-12-10)

* `dig TXT home.opensme.graphwiz.ai` / `_dmarc.…` → empty.
* Stalwart domain objects: `dkimManagement: Automatic`, so signatures ARE applied
  to outbound messages already — recipients see `d=home.opensme.graphwiz.ai;s=v1-rsa-…`
  and hard-fail the lookup (no TXT): pass → fail.
* `api/dns/records` on 1.2.1 → 404 (REST API arrived with the 1.2.4-era webui split),
  and the JMAP surface exposes no record dump — hence the image bump as precondition
  for retrieving key values without store surgery.
## Auth model reality (discovered live 2026-12-10)

Stalwart community build runs a single global auth directory (the x:Authentication
singleton) — provisioned to **Zitadel OIDC**, server-wide (Enterprise is required for
per-domain directory selection; see mail/stalwart/provision.sh comments from the
2026-12-01 CI mail-profile fix). Consequences:

* IMAP/SMTP AUTH with plain passwords returns `454 4.7.0 Temporary authentication
  failure` — mail accounts must authenticate via **XOAUTH2/OAUTHBEARER with Zitadel
  tokens**. Thunderbird/Apple Mail OAuth2 support covers humans; machines need an app.
* Consequence for the incoming-invoice loop (campaign P2-2): **UNBLOCKED** — the
  paperless MailAccount runs against a local XOAUTH2 sidecar, because this fork's
  MailAccount exposes NO auth-mechanism/oauth fields (verified via Django meta,
  2026-12-10), so the app itself can never speak XOAUTH2.
  `scripts/paperless_xoauth_sidecar.py` (stdlib only, deployed as the
  `paperless-xoauth-sidecar` passenger of `paperless-ngx` in
  services/paperless.yml) closes the gap:
  1. paperless dials **127.0.0.1:11143** in clear text and sends
     `LOGIN <any-user> <SIDECAR_PASSWORD>`;
  2. the sidecar checks that password against `SIDECAR_PASSWORD`
     (`PAPERLESS_XOAUTH_SIDECAR_PASSWORD` in `.env`) and authenticates to
     `stalwart:993` over verified TLS with **SASL XOAUTH2**, using a Zitadel
     `client_credentials` token (`PAPERLESS_XOAUTH_TOKEN_URL` +
     `PAPERLESS_XOAUTH_OIDC_CLIENT_ID`/`_SECRET`) for the mailbox in
     `PAPERLESS_XOAUTH_USER`; the token is cached until ~60s before expiry;
  3. after the upstream OK the session is a transparent byte pipe — paperless
     never learns that OAuth happened.

  **MailAccount recipe — apply in the paperless admin UI during pilot onboarding:**
  `enabled=true`, IMAP host `127.0.0.1`, port `11143`, security **NONE**,
  username arbitrary (ignored), password `PAPERLESS_XOAUTH_SIDECAR_PASSWORD`.
  Register the sidecar's Zitadel app manually (console or Management API):
  an **API** app with the `client_credentials` grant auth method, whose
  *service user* is named exactly like the invoice mailbox — Stalwart resolves
  the token's user claim against its OIDC directory, so a service user without
  that login name authenticates but owns no mailbox. (`scripts/zitadel-client.sh`
  has no `--app paperless-xoauth` entry yet — worth adding once the pilot
  confirms the scope set.)
  No host port is published: the listener binds the netns loopback, so only
  paperless (the netns owner) can reach it — probe from inside the container
  (`docker exec opensme-paperless python3 -c "import
  socket;socket.create_connection(('127.0.0.1',11143),5)"`), then re-run the
  RE-2026-E2E fixture. Regression cover: `tests/00-static/check_xoauth_sidecar.py`
  (offline: fake TLS Stalwart + fake token endpoint, full LOGIN+LIST journey).

* Port availability fixed today: mail ports (25/143/465/587/993) were never in the
  ufw allowlist — only intra-docker mail worked. Now opened (host_vars firewall_rules,
  role applied, verified: submission banner + DNAT path from LAN IP; note host-local
  dials must use 192.168.42.9, not 127.0.0.1 — ufw excludes loopback from Docker DNAT). <!--nosecret-->

## Published 2026-12-10 08:2x UTC (IONOS hosting API, api.hosting.ionos.com X-API-Key)

All six rows live (verified via dig): SPF, DMARC(p=quarantine,pct=20), DKIM
(v1-rsa-20261201.home.opensme), TLSRPT, STSv1 TXT + A mta-sts → .140, policy
file served (mode: testing, max_age 604800, mx mail.home.opensme.graphwiz.ai).
Note: the IONOS **hosting** DNS API (ui-dns*) is a different product from
Cloud DNS (api.ionos.com/dns/v1 → 404 red herring); record `name` must be FQDN.
Follow-ups: PTR ticket (see above); LE renewal failures for *.home.openedusuite.org
(hit 429 during the window — different zone (vault has its id) — verify challenge
reachability for that domain separately); ed25519 selector optional.

## Company bootstrap publish (P3-1, added 2026-12-14) — new domains get SPF/DMARC/DKIM automatically

The record sheet above is the ONE-OFF for the fleet mail domains. Every NEW
company mail domain (`<subdomain>.<tenant_parent>`) gets its deliverability
records through the company bootstrap instead — `scripts/bootstrap-company.py`
renders the full record set into the plan (also `--dry-run`, zero side
effects) and publishes it idempotently when the gate is open:

```bash
# render only (plan JSON carries the `dns` rows; review, then publish):
scripts/bootstrap-company.py company.yml --dry-run
# publish into the live zone (needs the IONOS hosting-DNS credentials):
IONOS_DNS_API_PREFIX=… IONOS_DNS_API_SECRET=… \
  scripts/bootstrap-company.py company.yml --online --push-dns
```

The gate is deliberately opt-in (`--push-dns` or `publish_dns: true` in the
manifest): the publish is an EXTERNAL control-plane write into a LIVE shared
zone, so a plain `--online` (org + admins + branding) never touches DNS.
Publishing is query-then-create idempotent — zone records are read first,
equal records are skipped, drifted ones are converged in place, missing ones
are created — so every rerun converges instead of thrashing the zone. The
same publish is how the DMARC ramp below is applied (the record is converged,
not duplicated).

What is rendered for the new mail domain:

| type | host (relative to the zone) | value | purpose |
|---|---|---|---|
| TXT | the mail domain itself | `v=spf1 ip4:195.90.216.140 ~all` | SPF — authorizes the fleet relay egress (everything funnels through Stalwart and it sends directly on :25); `~all` softfail so forwarders survive while the world still fails. A smarthost path can be added with `MAIL_SPF_INCLUDE` |
| TXT | `_dmarc.<mail_domain>` | `v=DMARC1; p=none; rua=mailto:dmarc-report@<mail_domain>; adkim=s; aspf=s` | DMARC — starts monitor-only; strict alignment (adkim/aspf=s) so only OUR SPF/DKIM can pass |
| TXT | `<selector>._domainkey.<mail_domain>` | value from Stalwart's `api/dns/records` dump | DKIM — the public half of the key Stalwart generated |

**DKIM keygen happens inside Stalwart, publish is the bootstrap's job.**
`mail/stalwart/provision.sh` provisions every hosted domain with
`dkimManagement: Automatic` (mail/stalwart.yml pins v1.2.4 — the first image
whose REST `api/dns/records` dump exposes the generated public key; 1.2.1
could not serve it, see the blockers above). A company mail domain must be
provisioned FIRST (the bootstrap prints the command):

```bash
docker exec -e MAIL_EXTRA_DOMAINS="<previous>,<new-mail-domain>" \
  opensme-stalwart sh /provision.sh
docker exec opensme-stalwart sh -c \
  'curl -s -u "admin:$STALWART_ADMIN_PASSWORD" http://127.0.0.1:8080/api/dns/records'
```

Hand the dump's DKIM TXT to the publish step via `MAIL_DKIM_TXT` +
`MAIL_DKIM_SELECTOR` (the selector Stalwart signs with, e.g.
`v1-rsa-20261201`; publish the RSA one — ed25519 is not widely verifiable).
Without them the DKIM row stays **pending** and the bootstrap REFUSES to
publish it — a placeholder TXT would be worse than no record (every big
receiver hard-fails an unverifiable signature, turning the current
none → fail anyway).

**Why all three, in one window (the spam-score rationale).** The live
evidence is in `docs/af-int-T3-paperless.txt`: DMARC-less senders score as
spam, and a sender whose DMARC evaluation fails got Stalwart to file test
invoices to "Junk Mail" — the incoming-invoice loop (P2-2) misfiling real
invoices is the failure mode. Each record alone does not fix it: DKIM-signed
mail without a published TXT hard-fails the lookup (worse than unsigned),
SPF without aligned DKIM/DMARC still lands in spam at Gmail/Outlook, and
DMARC without SPF/DKIM has nothing to evaluate. P3 KPI: <5 % spam-folder on
the Gmail/Outlook seed list once all three are live.

**The DMARC ramp (none → quarantine → reject).** `p=none` only observes —
it is the safe START, not the goal. Ramp one step at a time and let the
aggregate reports (rua) drive:

1. `p=none` — ≥ 2 weeks of clean reports; confirm `dmarc-report@<mail_domain>`
   actually receives them (report-mailbox provisioning is the P3 checklist
   item — rua traffic must not bounce);
2. `MAIL_DMARC_POLICY=quarantine MAIL_DMARC_PCT=20` + `--push-dns` — 20 % of
   failing mail to spam; raise to `PCT=100` after another clean stretch;
3. `MAIL_DMARC_POLICY=reject` — only when reports show no legitimate source
   failing alignment. An invalid `MAIL_DMARC_POLICY` value fails fast instead
   of rendering an unparsable record.

**Credentials:** the same IONOS hosting-DNS pair as above —
`IONOS_DNS_API_PREFIX`/`IONOS_DNS_API_SECRET` (both sent together in the
API key header, `<prefix>.<secret>`); the values live in the ansible vault
(see Credentials below). The zone is resolved from the API zone list
(`MAIL_DNS_ZONE` override; default = last two labels of the mail domain,
i.e. the `graphwiz.ai` ui-dns zone). Verification per record:

```bash
dig +short TXT <mail_domain>
dig +short TXT _dmarc.<mail_domain>
dig +short TXT <selector>._domainkey.<mail_domain>
```


## Credentials — three homes (2026-12-10)

1. **ansible-private** `inventory/group_vars/all/vault.yml` (gitignored by
   design; password file `~/.ansible/vault_password`) — carries identical
   `vault_ionos_dns_api_prefix` / `_secret` + both zone ids; re-verified live
   against the API this window. Its `vault_ionos_dns_api_key` is an
   unresolvable Jinja reference with no consumers — ignore it; the DNS API
   authenticates via the `prefix.secret` pair.
2. **weissto--personal_stack** `scs/ansible/group_vars/all/vault.yml`
   (password `~/.ansible-vault-scs`) — versioned ciphertext, pushed to gitlab.
3. Recovery insurance: `~/ansible-recovery/backups/vault.yml.pre-recovery-20261201.enc`.

API base: `https://api.hosting.ionos.com/dns/v1` (the hosting product — NOT
`api.ionos.com/dns/v1`, which is Cloud DNS and 404s these keys). Record
`name` values must be FQDNs; auth header `X-API-Key: <prefix>.<secret>`. <!--nosecret-->

## Administration — Stalwart webadmin SPA (added 2026-12-12)

The management SPA gets its own host instead of piggy-backing on the mail
host: `mail/stalwart.yml` now declares a `stalwart-webadmin` service, a
**netns passenger of `stalwart`** (one netns, no extra port publishes; the
SPA reaches the management API at `127.0.0.1:8080` inside the shared
namespace). Edge surface:

| what | value |
|---|---|
| Router | `Host(\`${STALWART_ADMIN_DOMAIN}\`)` on `websecure`, TLS `certresolver=mytlschallenge` (fleet resolver — the file's own mail router stays on `letsencrypt` for the in-repo edge) |
| Auth | basic-auth middleware `stalwart-webadmin-auth` fed by `TRAEFIK_BASICAUTH_USERS` (htpasswd format, `$$`-escaped in `.env`) |
| Routes | ONE router — the SPA calls same-origin `/api`, which the container proxies to the co-located server; no extra path routes |
| Enable | `docker compose --profile mail-admin up -d stalwart-webadmin` (profile-gated, see registry status below) |

**Domain provenance.** `STALWART_ADMIN_DOMAIN` (new in `.env.example`,
default `mail-admin.opensme.graphwiz.ai`) follows the repo-wide service-domain
convention — `<role>.<zone>`, same family as `cloud.`/`webmail.`/`auth.`. It
is NOT a published DNS record yet: on the fleet set it to
`mail-admin.home.opensme.graphwiz.ai` and publish an A record →
`195.90.216.140` at IONOS (ui-dns) next to the mail host's, then set the
variable in the fleet `.env`. Until that record exists the router has no
valid vhost and traefik answers 404 for the name.

**Registry status (verified live 2026-12-12).** Upstream does not publish the
SPA as a container image: the docker hub org `stalwartlabs` has no
`webadmin` repository (hub API org listing + tags endpoint), `quay.io/stalwartlabs`
has zero public repositories, `ghcr.io/stalwartlabs/webadmin` does not exist,
and the GitHub repo `stalwartlabs/webadmin` is archived — superseded by
`stalwartlabs/webui`, whose releases ship the SPA as static `webui.zip`
assets (the server image bundles it since v1.2.4). The compose pin therefore
stays on the task's ref (`stalwartlabs/webadmin:v1.2.4`, same tag as the
server's in-file default) but is overridable via `STALWART_WEBADMIN_IMAGE`
and the whole service is profile-gated so a plain `compose up` never trips
over the un-pullable ref. To actually boot the SPA before upstream publishes
an image: build the static assets from `stalwartlabs/webui` (release
`v2.2.0` — the version the v1.2.4 server bundles), put them behind any
static file server image that proxies `/api` → `127.0.0.1:8080`, and point
`STALWART_WEBADMIN_IMAGE` at it.

**Server-side `password` identity property.** With the v1.2.4 server the
identity `password` property is manageable outside the webadmin (admin REST/
JMAP identity update), so mail-identity password resets no longer require
the SPA — scripts and the provisioner can rotate them directly; the webadmin
remains the human-facing surface for everything else.

## Live-smoke verification (repeatable, added 2026-12-22)

`scripts/smoke-mail-auth.sh` turns the hand-run verification above (three
`dig` calls + a mail-tester round-trip) into a verifier:

1. **Record half** — it resolves the published record set for the mail
   domain (SPF TXT on the domain itself, DMARC on `_dmarc.<domain>`, DKIM
   on `<selector>._domainkey.<domain>`; defaults:
   `SMOKE_MAIL_AUTH_DOMAIN`/`SMOKE_MAIL_AUTH_SELECTOR`/`SMOKE_MAIL_AUTH_SPF_IP`)
   and asserts each record is present AND well-formed: SPF starts
   `v=spf1`, authorizes the fleet relay egress (`ip4:`/`include:`) and
   soft-fails the world (`~all`/`-all`, never `+all`); DMARC carries a
   ramp policy (`p=none|quarantine|reject`), a `rua=mailto:` report target
   and strict alignment (`adkim=s; aspf=s`); DKIM carries real key
   material — the `p=pending` placeholder the bootstrap refuses to publish
   goes red (§ Company bootstrap publish above).
2. **Spam half** — it parses the verdict for a DELIVERED probe mail:
   `X-Spam-Status`/`X-Spam-Score` against the threshold
   (`SMOKE_MAIL_AUTH_SPAM_THRESHOLD`, default 5 — the P3 KPI budget
   behind "<5 % spam-folder") plus the `Authentication-Results`
   spf/dkim/dmarc verdicts. Feed it the delivered copy of the invoice
   smoke probe (`scripts/smoke-invoice-mail.sh`, docs/paperless-intake.md
   §9) or a seed/evaluator message (mail-tester) via `--headers FILE`.

```sh
./scripts/smoke-mail-auth.sh                 # live: dig + header analysis
./scripts/smoke-mail-auth.sh --dry-run       # print the record set, ZERO network
./scripts/smoke-mail-auth.sh --selftest      # offline fixture journeys
./scripts/smoke-mail-auth.sh --fixture fx.json               # offline transcript
./scripts/smoke-mail-auth.sh --headers /tmp/probe.eml        # spam half, live
./scripts/smoke-mail-auth.sh --domain d --selector s --threshold 5
```

Offline testability: `--dry-run` prints the record set it WOULD resolve and
makes no DNS call (provable with a dig-less `PATH` — a live run under the
same `PATH` exits 2, missing prerequisite); `--fixture` replays a JSON
transcript `{"dns": {"spf": […], "dmarc": […], "dkim": […]},
"headers": "…"}` (keys are the exact DNS names, dig quoting optional) —
`tests/00-static/check_live_smokes.py` (Layer 0) drives the journeys and
proves a MISSING DMARC record fails the smoke (exit 3, the DMARC-less
senders-score-as-spam failure mode), `+all` fails, `p=pending` fails and a
spammy verdict (score over threshold / `dmarc=fail`) fails with exit 4.
Exit codes: 0 pass · 1 usage · 2 missing prerequisite · 3 record set
red · 4 spam verdict red.
