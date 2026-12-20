# Client config profiles (P1-3 onboarding)

`scripts/config_profiles.py` turns a company bootstrap manifest into
**downloadable client profiles** — the "day 1" artifact set of the
[sme-launch campaign](superpowers/plans/2026-12-10-sme-launch-campaign.md)
(P1-3): a new employee gets working Mail, Contacts, Calendar and Chat on
phone and desktop without touching a service UI.

## Generate profiles

```sh
# manifest = same schema as scripts/company.example.yml (P1-1)
scripts/config_profiles.py company-anequado.yml \
    --domain opensme.graphwiz.ai \
    --outdir ./profiles-anequado \
    [--user max@anequado.opensme.graphwiz.ai]
```

| Flag | Meaning |
|------|---------|
| `manifest` | company YAML (`company`, `subdomain`, `tenant_parent`, `admins`, optional `users`/`mail_domain`) |
| `--domain` | fleet domain = `tenant_parent` override; defaults to the manifest value, else `opensme.graphwiz.ai` |
| `--outdir` | target directory, created on demand |
| `--user` | mailbox/DAV identity stamped into the profiles; defaults to the first manifest admin |

Output is **deterministic** (uuid5 payload IDs, sorted keys) — re-runs are
diffable and safe to regenerate on every bootstrap run. Exit 0 = profiles
written:

```
profiles-anequado/anequado.mobileconfig
profiles-anequado/anequado-element-config.json
profiles-anequado/anequado-thunderbird-autoconfig.xml
```

## What each profile is for

| Artifact | Client | Contents |
|----------|--------|----------|
| `<sub>.mobileconfig` | Apple Mail/Calendar/Contacts (iOS, macOS) | One signed-free configuration payload with **CalDAV** (calendar), **CardDAV** (contacts) and an **IMAP/SMTP mail account**. Install via AirDrop/Safari download or an MDM push. |
| `<sub>-element-config.json` | Element Desktop | `default_server_config` pins the tenant homeserver, so the server-picker never shows; plus brand and room-directory defaults. Drop it into the Element user config directory. |
| `<sub>-thunderbird-autoconfig.xml` | Thunderbird | ISPDB autoconfig: IMAP/SMTP host, ports, SSL and the `%EMAILADDRESS%` username placeholder — the account wizard fills itself. |

## Host mapping (single source of truth)

The profiles must never disagree with the deployed routes. The tile hosts
are therefore **imported from `scripts/bootstrap-company.py`**
(`tile_overlay`) — the same mapping the bootstrap renders into the
`TILE_*_URL` env overlay. For a tenant with `subdomain: anequado` and
`tenant_parent: opensme.graphwiz.ai`:

| Endpoint | Host | Source |
|----------|------|--------|
| Fleet calendar/contacts (SOGo DAV) | `webmail.anequado.opensme.graphwiz.ai`, principal `/SOGo/dav/<user>/` | `MAIL` tile |
| Element homeserver | `chat.anequado.opensme.graphwiz.ai` | `CHAT` tile |
| IMAP (993, SSL) / SMTP (465, SSL) | `mail.anequado.opensme.graphwiz.ai` | `mail.<mail_domain>` (the hostname the fleet certificate is synced to, `scripts/sync-mail-cert.py`; MX record, see [mail-deliverability.md](mail-deliverability.md)) |

Layer 0 pins this: `tests/00-static/check_config_profiles.py` generates
from a fixture manifest and asserts every artifact parses and carries the
exact hostnames; the mutation tooth `config-profiles-mail-host-flip`
proves the asserts bite.

## Credentials — app passwords, not SSO

DAV (`/SOGo/dav/`) and direct IMAP/SMTP accept **HTTP Basic / password
auth only** — the SSO session cookie is rejected there by design (the
identity contract: Zitadel e-mail = `sogo.mail_users.c_uid` = Stalwart
principal). Generate a per-device app password with
`scripts/stalwart-app-password.sh <email> <label>` and hand it to the user
together with the profile; the profiles carry only usernames, never
secrets. Webmail itself keeps logging in via SSO/XOAUTH2.

## Publishing

* **mobileconfig**: serve from the tenant web (`https://home.<sub>.<fleet>`
  download tile, P1-2 wizard) or push via MDM. iOS walks the user through
  each account after install — one wizard, done in under three minutes.
* **autoconfig**: publish at
  `https://<mail_domain>/.well-known/autoconfig/mail/config-v1.1.xml`
  so Thunderbird's ISPDB lookup finds it (the generator prints the exact
  URL). Any static host with the mail domain's certificate works.
* **Element config**: ship alongside the desktop installer or drop into
  `%APPDATA%/Element` / `~/.config/Element` per workstation.

## Mobile rollout sheet + QR codes (P3-2)

The profiles are only half of onboarding — the phone in the new employee's
hand is the other half. `scripts/mobile-rollout.py` reuses the P1-3 builders
(it imports `config_profiles.py`, which imports the bootstrap-company tile
mapping, so the sheet can never disagree with the deployed routes) and
renders a per-user, printable **mobile rollout sheet** next to the profiles:

```sh
scripts/mobile-rollout.py company-anequado.yml \
    --domain opensme.graphwiz.ai \
    --outdir ./profiles-anequado \
    [--user max@anequado.opensme.graphwiz.ai] [--base-url https://home.…]
```

Output is deterministic (re-runs are diffable); exit 0 = profiles + sheet
written:

```
profiles-anequado/anequado.mobileconfig                 P1-3
profiles-anequado/anequado-element-config.json          P1-3
profiles-anequado/anequado-thunderbird-autoconfig.xml   P1-3
profiles-anequado/anequado-davx5-setup.txt              P3-2 Android paste card
profiles-anequado/mobile-rollout.html                   P3-2 the rollout sheet
```

The sheet carries **one QR code per profile**, each encoding the tenant-web
download URL the PORTAL tile serves (`https://home.<sub>.<fleet>/profiles/
<artifact>`): the `.mobileconfig` (iOS Mail/Calendar/Contacts in one
payload), the DAVx5 setup card (Android calendar/contacts) and the Element
config. Scan → download opens → install wizard. Every platform card is
1-tap: iOS profile install (Settings → Profile → Install), DAVx5
"login URL" flow with the SOGo DAV endpoint pre-printed, Element mobile with
the homeserver pinned to `chat.<sub>.<fleet>`. The DAVx5 card also names the
IMAP/SMTP host (`mail.<mail_domain>`, 993/465 SSL) for the optional mail app.

Per-device summary:

| Device | Calendar/Contacts | Mail | Chat | Notes |
|--------|-------------------|------|------|-------|
| iPhone/iPad | `.mobileconfig` QR (CalDAV + CardDAV) | `.mobileconfig` QR (IMAP/SMTP) | Element iOS, homeserver `chat.<sub>.<fleet>` | One install prompt per account; app password on first sync |
| macOS | `.mobileconfig` QR | `.mobileconfig` QR | Element Desktop + `element-config.json` | System Settings → Profiles shows all three |
| Android | DAVx5 setup-card QR → `https://webmail.<sub>.<fleet>/SOGo/dav/<user>/` | any IMAP app, host from the card | Element Android | App password typed, never scanned |
| Thunderbird | calendar via SOGo DAV | autoconfig XML (zero-click wizard) | — | Host the XML at the `.well-known` URL |

**QRs carry URLs only — never secrets.** DAV and IMAP accept per-device app
passwords (`scripts/stalwart-app-password.sh`), which are typed, not
scanned. QR payloads are bare https URLs: no userinfo, no query string, no
credential-looking token, and the profiles themselves stay username-only.

The pixels are proven, not trusted: `tests/00-static/check_mobile_profiles.py`
renders from a fixture manifest and DECODES every embedded QR with its own
stdlib decoder (format-info BCH check, mask recovery, zigzag read,
de-interleave, Reed–Solomon syndrome check), asserting each QR decodes to
exactly the expected download URL of the profile in its card and matches the
`data-qr-payload` attribute. The mutation tooth
`mobile-rollout-qr-download-path-flipped` flips the served path and requires
the check to go red — a wrong URL inside the pixels fails even when the
sheet text still looks plausible. The QR encoder itself (byte mode, EC level
L, versions 1–10, all eight masks scored) is ~120 lines of auditable
stdlib-only Python — no new dependency — and is verified bit-exact against a
reference QR library across versions and masks.

Outlook (EAS) and Android intent-URL profiles stay a follow-up;
the manifest and host mapping already carry everything they need.

## Bootstrap execution

The profile generator renders **client** artifacts; the company **server-side**
provisioning lives in [`scripts/bootstrap-company.py`](../scripts/bootstrap-company.py).
`--online` executes the Zitadel side of the bootstrap (P1-1) against the
management REST API — the same manifest these profiles are generated from:

```sh
ZITADEL_PAT="$(cat /machinekey/pat)" scripts/bootstrap-company.py company-anequado.yml \
    --online --skip sogo --skip element
```

The idp step is one authenticated, **idempotent** sequence:

1. **Query** (`POST /v2/organizations/_search`, by company domain) — an
   existing org is skipped, exactly the query-then-create guard the mutation
   tooth `company-online-idempotence-guard` pins;
2. **Create** (`POST /v2/organizations`) when absent, honouring the rendered
   `orgName`;
3. **Admin invite** (`POST /v2/users/human`, one per `admins` entry — a 409
   "already present" is an idempotent skip);
4. **Branding** (P1-4, optional): manifest `logo_url` / `company_color` →
   `PUT /management/v1/policies/label` (org private-label policy). Tolerant
   of 4xx — a refused theme prints a clear stderr error but does not abort
   the org + admin bootstrap.

All HTTP flows through the single module-level `_http()` seam (nothing else
talks to the network), which is what lets Layer 0
(`tests/00-static/check_bootstrap.py`) pin the call sequence with a stubbed
transport. Endpoints resolve from `IDP_URL`/`ZITADEL_API`/`ZITADEL_DOMAIN`,
credentials from `ZITADEL_PAT`/`E2E_ZITADEL_PAT` (see
[`scripts/zitadel-client.sh`](../scripts/zitadel-client.sh) token minting).
