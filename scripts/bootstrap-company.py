#!/usr/bin/env python3
"""bootstrap-company.py — openSME company bootstrap (campaign P1-1, scaffold).

One manifest per company; the script is the single entry point that composes
the existing operator rituals into one idempotent, auditable command:

    scripts/bootstrap-company.py company.yml [--dry-run] [--skip idp]

What --dry-run does end-to-end today (no external side effects):
  * validate the manifest schema (required keys, types, email syntax)
  * render the SOGo users-INSERT statements (same table sogo6-users-init.sql uses)
  * render the Zitadel org/user API payloads the machine-user flow would post
  * plan Element #all channel creation
  * render the DNS deliverability record set for the mail domain (P3-1:
    SPF authorizing the fleet relay, DMARC starting at p=none, the DKIM
    TXT row once the Stalwart-generated public key is provided)
  * print the env/tile overlay block (TILE_*_URL additions for company subdomain)
  * website manifests: plan the www vhost + the cms-seed follow-up step
    (the storefront rides the factory bundle; content pack + CMS logins
    install AFTER up)

--online execution is deliberately incremental: Zitadel org + admin invite +
branding run first (all via the Zitadel management REST API through the one
_http() transport seam); SOGo users and Element/OpenCloud steps emit TODO
and are wired in the P1 milestone proper. Every step is idempotent: the org
is queried by its domain before it is created (query-then-create), a rerun
skips an existing org and only re-invites admins / re-applies branding.
Branding (P1-4 folded in) is tolerant of 4xx with a clear stderr error —
the org bootstrap must not fail because the label-policy endpoint refused
an optional theme. Exit 0 = executed/plan-only success.

DNS publish (P3-1, campaign milestone "mail deliverability"): the record
set is ALWAYS rendered into the plan (auditable, zero side effects), but
the actual publish into the LIVE zone is gated: it only fires when the
manifest opts in (`publish_dns: true`) or --push-dns is passed, and the
IONOS hosting-DNS credentials are present. Publishing is idempotent the
same way the org is: zone records are read first, equal records are
skipped, drifted ones are converged, missing ones created (query-then-
create). The DKIM TXT value comes from Stalwart's own automatic keygen
(provision.sh provisions every hosted domain with dkimManagement:
Automatic); it must be handed over via MAIL_DKIM_TXT/MAIL_DKIM_SELECTOR —
a pending DKIM row is NEVER published (a placeholder TXT would be worse
than no record: every big receiver hard-fails an unverifiable signature).

Payments (P2-3, campaign milestone "the money loop"): the Stripe payment
credentials flow from the operator environment (STRIPE_SECRET_KEY /
STRIPE_PUBLISHABLE_KEY — never the manifest itself) into Invoice Ninja's
company gateway (Settings → Online Payments) with `--push-payments` or
manifest `payments.push_payments: true`, the same render-always/push-gated
discipline as the DNS publish. The push is idempotent (query-then-create by
gateway_key, drift converged). The calrs booking-deposit flow (invoice link
per booking) reuses exactly this gateway — calrs holds no payment keys of
its own (docs/payments.md).
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

try:
    import yaml
except ImportError:
    sys.exit("pyyaml required (apt install python3-yaml)")

REQUIRED = ["company", "subdomain", "admins"]
# Manifest keys the loader accepts (schema: scripts/company.example.yml).
# Unknown keys fail fast — a typo'd brand field must never silently change
# the bootstrap (or skip the branding step P1-4 would have applied).
ALLOWED = REQUIRED + [
    "tenant_parent", "users", "mail_domain", "company_domain",
    "seats", "invoice", "logo_url", "company_color",
    # P3-1: opt-in publish of the SPF/DMARC/DKIM record set into the live
    # zone during --online (CLI equivalent: --push-dns). Default off — the
    # bootstrap must never write the shared zone by accident.
    "publish_dns",
    # P2-3: payments (Stripe now, SEPA-SSP later) → Invoice Ninja payment
    # settings, reused by the calrs deposit flow (docs/payments.md).
    "payments",
    # Website tier (generic bootstrap): merges the storefront fragments
    # (services/cms.yml + services/web.yml: crap-cms, cms-rest,
    # opensme-web) into the tenant bundle and renders the
    # www.<sub>.<tenant_parent> vhost + DNS row. The brand seeds the CMS
    # site settings once; the CMS logins stay operator secrets.
    "website",
]
# Payments sub-schema: provider (Stripe; SEPA-SSP later), the calrs deposit
# share and the opt-in push of the credentials into Invoice Ninja (CLI
# equivalent: --push-payments, same gating discipline as publish_dns).
PAYMENTS_ALLOWED = ["provider", "deposit_percentage", "deposit_currency",
                    "push_payments"]
# Invoice Ninja v5 gateway registry keys (GatewaySeeder; the company
# gateway row references the provider by this key, not by name).
NINJA_GATEWAY_KEYS = {"stripe": "3b52ac4d1f0d37f5cd1c9feed3e239f7"}
# Stripe credentials NEVER live in the manifest (a repo-tracked YAML is not
# a secret store): the bootstrap reads them from the operator environment
# and pushes only their VALUES into the Ninja company gateway config.
STRIPE_SECRET_ENV = "STRIPE_SECRET_KEY"
STRIPE_PUBLISHABLE_ENV = "STRIPE_PUBLISHABLE_KEY"
DEFAULT_DEPOSIT_PCT = 30
DEFAULT_DEPOSIT_CURRENCY = "EUR"
EMAIL_RE = re.compile(r"^[^@\s]+@([^@\s]+)$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
URL_RE = re.compile(r"^https?://\S+$")


def die(msg, code=2):
    print(f"[bootstrap] x {msg}", file=sys.stderr)
    sys.exit(code)


def load(path):
    d = yaml.safe_load(open(path))
    if not isinstance(d, dict):
        die("manifest is not a mapping")
    for k in REQUIRED:
        if k not in d:
            die(f"missing required key: {k}")
    unknown = sorted(set(d) - set(ALLOWED))
    if unknown:
        die(f"unknown manifest key(s): {', '.join(unknown)}")
    if not re.match(r"^[a-z0-9][a-z0-9-]*$", d["subdomain"]):
        die("subdomain must be lowercase hostname-safe")
    for a in d["admins"]:
        if not EMAIL_RE.match(a.get("email", "")):
            die(f"admin email invalid: {a}")
    if "logo_url" in d and not URL_RE.match(str(d["logo_url"])):
        die("logo_url must be an http(s) URL")
    if "company_color" in d and not HEX_COLOR_RE.match(str(d["company_color"])):
        die("company_color must be a hex color (#rrggbb)")
    pay = d.get("payments")
    if pay is not None:
        if not isinstance(pay, dict):
            die("payments must be a mapping "
                "(provider/deposit_percentage/deposit_currency/push_payments)")
        unknown = sorted(set(pay) - set(PAYMENTS_ALLOWED))
        if unknown:
            die(f"unknown payments key(s): {', '.join(unknown)}")
        provider = pay.get("provider", "stripe")
        if provider not in NINJA_GATEWAY_KEYS:
            die(f"payments.provider must be one of {sorted(NINJA_GATEWAY_KEYS)} "
                f"(SEPA-SSP later) — got {provider!r}")
        pct = pay.get("deposit_percentage", DEFAULT_DEPOSIT_PCT)
        if not isinstance(pct, int) or isinstance(pct, bool) or not 0 < pct <= 100:
            die("payments.deposit_percentage must be an integer 1-100 "
                "(the calrs deposit share of the booking price)")
        cur = str(pay.get("deposit_currency", DEFAULT_DEPOSIT_CURRENCY))
        if not re.match(r"^[A-Z]{3}$", cur):
            die("payments.deposit_currency must be an ISO-4217 code (e.g. EUR)")
    return d


def sogo_sql(m):
    """Users table mirrors mail/sogo6-users-init.sql (single relational source)."""
    dom = m["mail_domain"]
    rows = []
    for u in m["users"] if "users" in m else []:
        local = u["email"].split("@")[0]
        rows.append(
            "INSERT INTO sogo_users_v1 (c_uid, c_name, c_password, c_cn, mail, maildomain) "
            f"VALUES ('{local}', '{local}@{dom}', '{u.get('password_env','CHANGEME')}', "
            f"'{u.get('cn', local)}', '{u['email']}', '{dom}') "
            "ON CONFLICT (c_uid) DO UPDATE SET c_cn=EXCLUDED.c_cn, mail=EXCLUDED.mail;")
    return rows


def zitadel_plan(m):
    dom = m["company_domain"]
    org = {"orgName": m["company"], "domainQuery": {"text": dom, "method": 1}}
    users = [{"userName": u["email"].split("@")[0],
              "profile": {"firstName": u.get("cn", u["email"]), "lastName": "—",
                          "email": u["email"]},
              "password": {"changePassword": True}} for u in m.get("users", [])]
    return org, users


def tile_overlay(m):
    base = m["subdomain"] + "." + m.get("tenant_parent", "opensme.graphwiz.ai")
    return [f"{k}_URL=https://{v}.{base}" for k, v in
            {"PORTAL": "home", "MAIL": "webmail", "CHAT": "chat", "CLOUD": "cloud",
             "INVOICE": "invoices", "PAPERLESS": "papers", "AI": "ai"}.items()]


# ─────────────────────────────────────────────────────────────────────────
# Zitadel management REST (P1-1 --online + P1-4 branding).
#
# Every HTTP request of the online bootstrap flows through _http() — the ONE
# Zitadel transport seam. tests/00-static/check_bootstrap.py monkey-
# patches _http into a recording stub to pin the exact call sequence, so
# no other function may talk to the Zitadel API directly. The DNS provider
# (P3-1 publish) has its own seam, _dns_http() below: the IONOS hosting DNS
# API authenticates with an X-API-Key header (not a Bearer token), so it
# cannot reuse _http() — tests/00-static/check_mail_auth.py stubs it the
# same way to pin the idempotent record sequence.
#
# Endpoints (Zitadel REST, base = https://<ZITADEL_DOMAIN>):
#   POST  /v2/organizations/_search       query-then-create idempotence
#   POST  /v2/organizations               create org (name honoured from plan)
#   POST  /v2/users/human                 admin invite (user payload shape)
#   PUT   /management/v1/policies/label   branding (label/private-label policy)
#
# _http() NEVER raises on an HTTP 4xx/5xx — it returns (status, parsed body)
# so callers can be tolerant (branding) or fail with a clear message
# (org create / admin invite). Only transport-level failures raise.
# ─────────────────────────────────────────────────────────────────────────


def _http(method, url, body=None, token=None, org=None, timeout=30):
    """Single small transport: returns (status:int, payload:dict).

    All --online HTTP flows through here so tests can monkeypatch it.
    HTTP errors (4xx/5xx) are returned as (code, parsed-body), not raised.
    """
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if org:
        headers["x-zitadel-orgid"] = org
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    import ssl
    try:
        with urllib.request.urlopen(
                req, timeout=timeout,
                context=ssl._create_unverified_context()) as resp:
            raw = resp.read()
        code = getattr(resp, "status", 200)
        return code, (json.loads(raw or b"{}") if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw or b"{}")
        except Exception:
            payload = {"message": raw.decode(errors="replace")}
        return e.code, payload


def _resp_message(payload):
    if not isinstance(payload, dict):
        return str(payload)
    return (str(payload.get("message") or payload.get("error") or payload.get("code")
            or payload))


def _zitadel_base():
    """Management API base URL: IDP_URL/ZITADEL_API override, else the
    Zitadel domain, else the fleet default (mirrors scripts/zitadel-client.sh)."""
    over = os.getenv("IDP_URL") or os.getenv("ZITADEL_API")
    if over:
        return over.rstrip("/")
    dom = os.getenv("ZITADEL_DOMAIN") or "auth.opensme.graphwiz.ai"
    return f"https://{dom}"


def _zitadel_token():
    pat = os.getenv("ZITADEL_PAT") or os.getenv("E2E_ZITADEL_PAT") or ""
    if not pat:
        die("--online needs a machine PAT (set ZITADEL_PAT or E2E_ZITADEL_PAT)")
    return pat


def _org_by_domain(base, token, domain):
    """Idempotence query — find the company org by its primary domain.

    The filter keeps the domainQuery sub-shape of the rendered Zitadel plan
    ({text, method}); a rerun therefore finds the org created by an earlier
    --online and skips the create. Tolerant of 4xx/5xx (returns None): a
    real error still surfaces from the create (or the rerun's admin/brand
    steps) with a clear message.
    """
    status, payload = _http(
        "POST", f"{base}/v2/organizations/_search",
        {"queries": [{"domainQuery": {"text": domain, "method": 1}}]},
        token=token,
    )
    if status not in (200, 201):
        return None
    for org in payload.get("result", []) or []:
        if (org.get("primary_domain") or org.get("domain") or "").lower() == \
                domain.lower():
            return org
    return None


def _create_org(base, token, m, domain):
    """Create the company Zitadel org. The body honours the rendered plan's
    orgName (org payload shape) while matching the v2 create request."""
    org_plan, _users = zitadel_plan(m)
    status, payload = _http(
        "POST", f"{base}/v2/organizations",
        {"name": org_plan["orgName"], "domain": {"domain": domain}},
        token=token,
    )
    if status not in (200, 201):
        die(f"Zitadel org create failed ({status}): {_resp_message(payload)}")
    org_id = payload.get("id") or payload.get("organizationId")
    if not org_id:
        die("Zitadel org created but no id returned")
    print(f"[bootstrap] ~ created Zitadel org {org_plan['orgName']!r} ({org_id})")
    return org_id


def _invite_admins(base, token, m, org_id):
    """Invite the manifest admins — same userName/profile/password payload
    shape the plan renders for users. A 409 (already exists) is an
    idempotent skip; any other 4xx/5xx fails with a clear error."""
    for a in m["admins"]:
        body = {
            "userName": a["email"].split("@")[0],
            "profile": {"firstName": a.get("cn") or a["email"].split("@")[0],
                        "lastName": "—", "email": a["email"]},
            "password": {"changePassword": True},
        }
        status, payload = _http(
            "POST", f"{base}/v2/users/human", body, token=token, org=org_id)
        if status in (200, 201):
            print(f"[bootstrap] ~ invited admin {a['email']}")
        elif status == 409:
            print(f"[bootstrap] = admin {a['email']} already present (skip)")
        else:
            die(f"admin invite {a['email']} failed ({status}): {_resp_message(payload)}")


def _apply_branding(base, token, m, org_id):
    """P1-4 branding v1: optional logo_url/company_color → Zitadel org
    private-label (label) policy. Best-effort and tolerant: a 4xx/5xx prints
    a clear error but does NOT abort the bootstrap — the org still exists and
    admins are invited; the theme is cosmetic."""
    if not m.get("logo_url") and not m.get("company_color"):
        return None
    policy = {}
    if m.get("company_color"):
        policy["primary_color"] = m["company_color"]
    if m.get("logo_url"):
        policy["logo_url"] = m["logo_url"]
    status, payload = _http(
        "PUT", f"{base}/management/v1/policies/label", policy,
        token=token, org=org_id)
    if status in (200, 201):
        print(f"[bootstrap] ~ branded Zitadel label policy ({', '.join(policy)})")
        return status
    print(f"[bootstrap] ! branding not applied — label policy returned "
          f"{status}: {_resp_message(payload)}", file=sys.stderr)
    return status


def _ensure_zitadel_org(base, token, m):
    """Query-then-create: find the org by its domain, create it only if
    absent. This is the idempotence guard — the line below is what the
    Layer-0 mutation tooth 'company-online-idempotence-guard' deletes."""
    dom = m["company_domain"]
    existing = _org_by_domain(base, token, dom)  # IDEMPOTENCE GUARD: query-then-create
    if existing:
        print(f"[bootstrap] = org {dom!r} already exists "
              f"({existing.get('id')}) — skip create")
        return existing.get("id")
    return _create_org(base, token, m, dom)


# ─────────────────────────────────────────────────────────────────────────
# DNS deliverability (P3-1): SPF + DMARC + DKIM publish for the mail domain.
#
# Stalwart generates the DKIM signing key itself — provision.sh provisions
# every hosted domain with `dkimManagement: Automatic`, and mail/stalwart.yml
# pins v1.2.4, the first image whose REST `api/dns/records` dump exposes the
# generated key material. What Stalwart does NOT do is publish the DNS side,
# and an unsigned/unaligned domain is spam-foldered: DMARC-less senders score
# as spam (docs/af-int-T3-paperless.txt — test invoices filed to "Junk").
#
# bootstrap-company therefore renders the record set for mail_domain and —
# with the gate open (manifest `publish_dns: true` or --push-dns) and the
# IONOS DNS credentials present — publishes it through _dns_http(), the
# second module-level transport seam. Publishing is idempotent: zone records
# are READ first, equal records are skipped, drifted ones are converged,
# missing ones are created (query-then-create, same discipline as the org).
#
# Endpoints (IONOS hosting DNS, base = https://api.hosting.ionos.com/dns/v1;
# NOT api.ionos.com — that is Cloud DNS and 404s these keys):
#   GET  /v1/zones                        → zone list (resolve the zone id)
#   GET  /v1/zones/{zoneId}               → zone detail incl. all records
#   POST /v1/zones/{zoneId}               → create one record
#   PUT  /v1/zones/{zoneId}/records/{id}  → converge a drifted record
# Record `name` values are FQDNs (API requirement, docs/mail-deliverability.md).
# ─────────────────────────────────────────────────────────────────────────

DNS_API_BASE = "https://api.hosting.ionos.com/dns/v1"
# Outbound egress of the fleet relay: everything funnels through Stalwart
# (submission :587 / internal :25) and it sends directly — so the SPF record
# authorizes that host IP. Public, documented in docs/mail-deliverability.md.
DEFAULT_SPF_IP4 = "195.90.216.140"
DNS_TTL = 3600
# The DKIM public half is retrieved from the server's DNS-records dump
# (v1.2.4 REST) and handed to the bootstrap via env — never guessed here.
DKIM_RETRIEVAL = ("docker exec opensme-stalwart sh -c 'curl -s -u "
                  "\"admin:$STALWART_ADMIN_PASSWORD\" "
                  "http://127.0.0.1:8080/api/dns/records'")


def spf_value():
    """SPF for the mail domain: authorize the fleet relay egress (ip4, the
    only outbound path the stack has) plus any third-party include, then
    SOFT-fail everything else. `~all` on purpose — `-all` hard-fails mail
    in flight while forwarders/aliases are still settling, but `+all`
    authorizes the entire internet and voids the record."""
    parts = ["v=spf1"]
    for ip in (os.getenv("MAIL_SPF_IP4") or DEFAULT_SPF_IP4).split(","):
        ip = ip.strip()
        if ip:
            parts.append(f"ip4:{ip}")
    inc = os.getenv("MAIL_SPF_INCLUDE", "").strip()
    if inc:
        parts.append(f"include:{inc}")
    parts.append("~all")
    return " ".join(parts)


def dmarc_value(mail_domain):
    """DMARC for the mail domain — starts at p=none (monitor only) and ramps
    to quarantine/reject once the aggregate reports are clean (the ramp and
    its preconditions are documented in docs/mail-deliverability.md). The
    current step is picked with MAIL_DMARC_POLICY (none|quarantine|reject,
    optional MAIL_DMARC_PCT), so the RAMP ITSELF is a bootstrap rerun: the
    publish converges the _dmarc record in place. rua lands in the report
    mailbox that must be provisioned with the domain; adkim/aspf=s strict
    alignment so only OUR SPF/DKIM can pass."""
    rua = os.getenv("MAIL_DMARC_RUA", "").strip() or f"dmarc-report@{mail_domain}"
    policy = os.getenv("MAIL_DMARC_POLICY", "none").strip().lower()
    if policy not in ("none", "quarantine", "reject"):
        die(f"MAIL_DMARC_POLICY must be none|quarantine|reject — got {policy!r}")
    rec = f"v=DMARC1; p={policy}; rua=mailto:{rua}; adkim=s; aspf=s"
    pct = os.getenv("MAIL_DMARC_PCT", "").strip()
    if pct:
        if not pct.isdigit() or not 0 <= int(pct) <= 100:
            die(f"MAIL_DMARC_PCT must be an integer 0-100 — got {pct!r}")
        rec += f"; pct={pct}"
    return rec


def dkim_record(mail_domain):
    """DKIM TXT row for the mail domain. The signing key is generated and
    rotated by Stalwart (dkimManagement: Automatic); its public half is
    handed over via MAIL_DKIM_TXT (+ MAIL_DKIM_SELECTOR). Without both the
    row stays pending and _ensure_dns_records refuses to publish it."""
    selector = os.getenv("MAIL_DKIM_SELECTOR", "").strip()
    txt = os.getenv("MAIL_DKIM_TXT", "").strip()
    if selector and txt:
        return {"type": "TXT", "name": f"{selector}._domainkey.{mail_domain}",
                "value": txt, "pending": False,
                "purpose": "DKIM — Stalwart automatic signing key (public half)"}
    return {"type": "TXT", "name": f"<selector>._domainkey.{mail_domain}",
            "value": None, "pending": True, "retrieval": DKIM_RETRIEVAL,
            "purpose": "DKIM — value pending; never published as a placeholder"}


def dns_records(m):
    """The deliverability record set for the company mail domain (P3-1)."""
    dom = m["mail_domain"]
    return [
        {"type": "TXT", "name": dom, "value": spf_value(), "pending": False,
         "purpose": "SPF — authorizes the fleet relay egress, soft-fails the rest"},
        {"type": "TXT", "name": f"_dmarc.{dom}", "value": dmarc_value(dom),
         "pending": False,
         "purpose": "DMARC — starts p=none, ramp to quarantine/reject documented"},
        dkim_record(dom),
    ]


def _dns_api_key():
    """X-API-Key credential for the hosting DNS API: `prefix.secret`.
    Fail FAST when a publish was requested but the credentials are missing —
    a silent skip would leave the domain believing it is protected."""
    prefix = os.getenv("IONOS_DNS_API_PREFIX", "").strip()
    secret = os.getenv("IONOS_DNS_API_SECRET", "").strip()
    if not (prefix and secret):
        die("DNS publish requested but IONOS_DNS_API_PREFIX/IONOS_DNS_API_SECRET "
            "are not set (the hosting DNS API authenticates with the API key "
            "header <prefix>.<secret>, see docs/mail-deliverability.md)")
    return f"{prefix}.{secret}"


def _dns_http(method, url, body=None, api_key=None, timeout=30):
    """Second small transport: the DNS provider API only (Zitadel goes
    through _http). Same contract as _http: returns (status:int, payload),
    HTTP 4xx/5xx are returned not raised, only transport failures raise.
    Auth is the hosting API's X-API-Key header, not a Bearer token."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json", "X-API-Key": api_key or ""})
    import ssl
    try:
        with urllib.request.urlopen(
                req, timeout=timeout,
                context=ssl._create_unverified_context()) as resp:
            raw = resp.read()
        code = getattr(resp, "status", 200)
        return code, (json.loads(raw or b"{}") if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw or b"{}")
        except Exception:
            payload = {"message": raw.decode(errors="replace")}
        return e.code, payload


def _dns_zone(mail_domain):
    """The registered zone that holds mail_domain (a subdomain of it):
    MAIL_DNS_ZONE override, else the last two labels (graphwiz.ai for
    *.opensme.graphwiz.ai — the ui-dns zone, docs/mail-deliverability.md)."""
    zone = os.getenv("MAIL_DNS_ZONE", "").strip().rstrip(".")
    if zone:
        return zone
    labels = mail_domain.split(".")
    return ".".join(labels[-2:]) if len(labels) > 2 else mail_domain


def _zone_id(base, key, zone):
    """Resolve the zone id by name from the zone list (query-before-write)."""
    status, payload = _dns_http("GET", f"{base}/zones", api_key=key)
    if status not in (200, 201):
        die(f"DNS zone list failed ({status}): {_resp_message(payload)}")
    zones = payload if isinstance(payload, list) else payload.get("zones", []) or []
    for z in zones:
        if (z.get("name") or "").rstrip(".").lower() == zone.lower():
            return z.get("id")
    die(f"DNS zone {zone!r} not in the API zone list — set MAIL_DNS_ZONE")


def _zone_records(base, key, zone_id):
    """All records of the zone as (name, TYPE, content, id) — the idempotence
    query for _ensure_dns_records. TXT content is returned unquoted."""
    status, payload = _dns_http("GET", f"{base}/zones/{zone_id}", api_key=key)
    if status not in (200, 201):
        die(f"DNS zone detail failed ({status}): {_resp_message(payload)}")
    recs = payload.get("records", []) if isinstance(payload, dict) else payload or []
    return [((r.get("name") or "").rstrip("."),
             (r.get("type") or "").upper(),
             (r.get("content") or "").strip().strip('"'),
             r.get("id")) for r in recs]


def _ensure_dns_records(base, key, m, zone_id):
    """Publish the P3-1 record set, idempotently: every record is compared
    against the zone (query-then-create); equal records are skipped, drifted
    ones are converged in place, missing ones are created, and a pending
    DKIM row is NEVER published (a placeholder TXT is worse than none)."""
    dom = m["mail_domain"]
    existing = _zone_records(base, key, zone_id)  # IDEMPOTENCE GUARD: query-then-create
    created = converged = kept = failed = 0
    for want in dns_records(m):
        if want.get("pending"):
            print(f"[bootstrap] ! DKIM record NOT published — value pending "
                  f"(set MAIL_DKIM_TXT + MAIL_DKIM_SELECTOR); retrieve with:\n"
                  f"    {want['retrieval']}", file=sys.stderr)
            continue
        body = {"name": want["name"], "type": want["type"],
                "content": want["value"], "ttl": DNS_TTL}
        match = next((r for r in existing
                      if r[0] == want["name"].rstrip(".") and r[1] == want["type"]),
                     None)
        if match and match[2] == want["value"]:
            kept += 1
            print(f"[bootstrap] = {want['type']} {want['name']} already published (skip)")
            continue
        if match:
            status, payload = _dns_http(
                "PUT", f"{base}/zones/{zone_id}/records/{match[3]}", body, api_key=key)
            if status in (200, 201, 204):
                converged += 1
                print(f"[bootstrap] ~ converged {want['type']} {want['name']}")
            else:
                failed += 1
                print(f"[bootstrap] ! {want['type']} {want['name']} update failed "
                      f"({status}): {_resp_message(payload)}", file=sys.stderr)
            continue
        status, payload = _dns_http(
            "POST", f"{base}/zones/{zone_id}", body, api_key=key)
        if status in (200, 201):
            created += 1
            print(f"[bootstrap] ~ published {want['type']} {want['name']}")
        else:
            failed += 1
            print(f"[bootstrap] ! {want['type']} {want['name']} create failed "
                  f"({status}): {_resp_message(payload)}", file=sys.stderr)
    print(f"[bootstrap] ~ DNS for {dom!r}: {created} created, {converged} converged, "
          f"{kept} already correct, {failed} failed "
          f"(rerun converges — query-then-create)")
    return failed == 0


def _dns_publish_requested(m, args):
    """P3-1 gate. The DNS publish is an EXTERNAL control-plane write into a
    LIVE, shared zone — it only fires when the manifest opts in
    (`publish_dns: true`) or --push-dns is passed. Rendering always happens;
    the default --online stays read-only for DNS."""
    return bool(m.get("publish_dns")) or args.push_dns


def _provision_stalwart_domain_hint(m):
    """A NEW mail domain must exist as a Stalwart Domain object (with
    dkimManagement: Automatic) BEFORE its DKIM key/record can exist. The
    provisioner consumes MAIL_EXTRA_DOMAINS (mail/stalwart.yml) — print the
    exact command when the domain is not covered yet."""
    primary = os.getenv("MAIL_DOMAIN", "").strip().rstrip(".")
    extras = [d.strip().rstrip(".") for d in
              os.getenv("MAIL_EXTRA_DOMAINS", "").split(",") if d.strip()]
    dom = m["mail_domain"].rstrip(".")
    if dom == primary or dom in extras:
        return
    print(f"[bootstrap] ! provision the new mail domain in Stalwart first — "
          f"its DKIM key is generated by the server (dkimManagement: "
          f"Automatic), rerun the provisioner with it in MAIL_EXTRA_DOMAINS:\n"
          f"    docker exec -e MAIL_EXTRA_DOMAINS=\"{','.join(extras + [dom])}\" "
          f"opensme-stalwart sh /provision.sh", file=sys.stderr)


# ─────────────────────────────────────────────────────────────────────────
# Payments (P2-3): Stripe → Invoice Ninja payment settings, reused by the
# calrs deposit flow (docs/payments.md).
#
# The money loop has exactly ONE provider configuration per company: the
# Stripe credentials are declared for the company bootstrap, pushed ONCE
# into Invoice Ninja's company gateway (Settings → Online Payments), and
# EVERYTHING downstream — invoice "Pay Now" buttons AND the calrs booking
# deposit links — reuses that same gateway. calrs (booking system) holds no
# payment keys of its own; a second Stripe account per service would split
# the money trail and break the GoBD/DATEV reconciliation story.
#
# Credentials NEVER travel in the manifest (a repo-tracked YAML is not a
# secret store — the same rule as MAIL_DKIM_TXT and ZITADEL_PAT): the
# bootstrap reads STRIPE_SECRET_KEY / STRIPE_PUBLISHABLE_KEY from the
# operator environment. The plan renders only the env var NAMES; the push
# writes only into Ninja's gateway config, and nothing is printed back.
#
# The push is gated exactly like the DNS publish (P3-1): rendering always
# happens, writing only with `payments.push_payments: true` in the manifest
# or --push-payments on the CLI, and the Invoice Ninja API token present
# (X-API-TOKEN). It is idempotent the same way the org and the DNS records
# are: the company gateway is queried by its provider key first
# (query-then-create), an equal gateway is skipped, a drifted one is
# converged in place, a missing one is created.
#
# Endpoints (Invoice Ninja v5 REST, base = https://invoices.<tenant>):
#   GET  /api/v1/gateways?gateway_key=<key>   query-then-create idempotence
#   POST /api/v1/gateways                     create the company gateway
#   PUT  /api/v1/gateways/{id}                converge drifted credentials
#
# The third module-level transport seam, _ninja_http(), exists because
# Invoice Ninja authenticates with X-API-TOKEN (not a Bearer token, not the
# DNS provider's X-API-Key) — tests/00-static/check_payments.py stubs it to
# pin the idempotent gateway sequence, exactly like check_mail_auth.py
# stubs _dns_http().
# ─────────────────────────────────────────────────────────────────────────


def payments_plan(m):
    """The P2-3 payments plan — ALWAYS rendered (auditable, zero side
    effects) and deliberately secret-free: it names the env vars the
    credentials come from, never their values."""
    pay = m.get("payments") or {}
    provider = pay.get("provider", "stripe")
    base = _ninja_base(m)
    return {
        "provider": provider,
        "gateway_key": NINJA_GATEWAY_KEYS[provider],
        "secret_key_env": STRIPE_SECRET_ENV,
        "publishable_key_env": STRIPE_PUBLISHABLE_ENV,
        "ninja_base": base,
        "deposit": {
            "percentage": pay.get("deposit_percentage", DEFAULT_DEPOSIT_PCT),
            "currency": pay.get("deposit_currency", DEFAULT_DEPOSIT_CURRENCY),
            "booking_source": "calrs",
            # Per-booking deposit invoices live under Ninja's client
            # invitation links; calrs embeds this link in the confirmation.
            "invoice_link_base": f"{base}/client/invoice",
        },
    }


def _ninja_base(m=None):
    """Invoice Ninja REST base: INVOICENINJA_URL override, else the
    tenant's invoices vhost (matches the INVOICE tile overlay)."""
    over = os.getenv("INVOICENINJA_URL", "").strip().rstrip("/")
    if over:
        return over
    if m is not None:
        host = "invoices." + m["subdomain"] + "." + \
            m.get("tenant_parent", "opensme.graphwiz.ai")
        return f"https://{host}"
    dom = os.getenv("OPENSME_DOMAIN") or "opensme.graphwiz.ai"
    return f"https://invoices.{dom}"


def _ninja_token():
    """X-API-TOKEN credential for the Invoice Ninja REST API (Settings →
    Account Management → API Tokens). Fail FAST when a push was requested
    without it — a silent skip would leave the company believing payments
    are wired."""
    tok = os.getenv("INVOICENINJA_API_TOKEN", "").strip()
    if not tok:
        die("payment push requested but INVOICENINJA_API_TOKEN is not set "
            "(mint one in Invoice Ninja → Settings → Account Management → "
            "API Tokens; it authenticates X-API-TOKEN, see docs/payments.md)")
    return tok


def _stripe_creds():
    """The Stripe credentials from the operator environment. Both halves
    are required — a publishable key alone gives the checkout widget no
    merchant, a secret key alone gives it no identity."""
    sk = os.getenv(STRIPE_SECRET_ENV, "").strip()
    pk = os.getenv(STRIPE_PUBLISHABLE_ENV, "").strip()
    if not (sk and pk):
        die(f"payment push requested but {STRIPE_SECRET_ENV} and "
            f"{STRIPE_PUBLISHABLE_ENV} must both be set (test-mode keys "
            "first — sk_test…/pk_test…, see docs/payments.md)")
    return sk, pk


def _ninja_http(method, url, body=None, api_token=None, timeout=30):
    """Third small transport: the Invoice Ninja REST API only (Zitadel goes
    through _http, the DNS provider through _dns_http). Same contract:
    returns (status:int, payload:dict), HTTP 4xx/5xx are returned not
    raised, only transport failures raise. Auth is Ninja's X-API-TOKEN
    header."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json",
                 "X-API-TOKEN": api_token or ""})
    import ssl
    try:
        with urllib.request.urlopen(
                req, timeout=timeout,
                context=ssl._create_unverified_context()) as resp:
            raw = resp.read()
        code = getattr(resp, "status", 200)
        return code, (json.loads(raw or b"{}") if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw or b"{}")
        except Exception:
            payload = {"message": raw.decode(errors="replace")}
        return e.code, payload


def _gateway_body(provider, sk, pk):
    """The CompanyGateway payload: provider key (Ninja's gateway registry),
    the credential config and the card brands the deposit checkout accepts
    (Ninja bitmap: 1 = Visa, 4 = Mastercard)."""
    return {
        "gateway_key": NINJA_GATEWAY_KEYS[provider],
        "name": f"{provider} (openSME company bootstrap)",
        "config": {
            "stripe_publishable_key": pk,
            "stripe_api_key": sk,
            "stripe_account_id": "",
        },
        "accepted_credit_cards": "1,4",
    }


def _find_gateway(base, token, gw_key):
    """Idempotence query — find the company gateway by its provider key.

    Invoice Ninja keeps one CompanyGateway row per configured provider;
    the query keeps a rerun from stacking duplicate Stripe gateways (each
    duplicate would mint a second payment widget and split the money
    trail). Tolerant of 4xx/5xx (returns None): a real error still
    surfaces from the create with a clear message."""
    status, payload = _ninja_http(
        "GET", f"{base}/api/v1/gateways?gateway_key={gw_key}",
        api_token=token)
    if status not in (200, 201):
        return None
    for gw in payload.get("data", []) or []:
        if gw.get("gateway_key") == gw_key:
            return gw
    return None


def _ensure_ninja_gateway(base, token, m):
    """Push the P2-3 Stripe credentials into the Invoice Ninja payment
    settings, idempotently: the gateway is compared against the company's
    existing one (query-then-create); an equal gateway is skipped, drifted
    credentials are converged via PUT, a missing gateway is created.
    Credential values are NEVER printed."""
    plan = payments_plan(m)
    provider, gw_key = plan["provider"], plan["gateway_key"]
    sk, pk = _stripe_creds()
    body = _gateway_body(provider, sk, pk)
    existing = _find_gateway(base, token, gw_key)  # IDEMPOTENCE GUARD: query-then-create
    if existing:
        have = existing.get("config") or {}
        if isinstance(have, str):
            try:
                have = json.loads(have)
            except Exception:
                have = {}
        if (have.get("stripe_api_key") == sk
                and have.get("stripe_publishable_key") == pk):
            print(f"[bootstrap] = Invoice Ninja gateway {provider!r} already "
                  f"configured ({existing.get('id')}) — skip")
            return existing.get("id")
        status, payload = _ninja_http(
            "PUT", f"{base}/api/v1/gateways/{existing.get('id')}", body,
            api_token=token)
        if status in (200, 201):
            print(f"[bootstrap] ~ converged Invoice Ninja gateway "
                  f"{provider!r} credentials ({existing.get('id')})")
            return existing.get("id")
        die(f"Invoice Ninja gateway update failed ({status}): "
            f"{_resp_message(payload)}")
    status, payload = _ninja_http(
        "POST", f"{base}/api/v1/gateways", body, api_token=token)
    if status in (200, 201):
        data = payload.get("data") or payload or {}
        gw_id = data.get("id")
        print(f"[bootstrap] ~ pushed Stripe payment settings into Invoice "
              f"Ninja (company gateway {gw_id})")
        return gw_id
    die(f"Invoice Ninja gateway create failed ({status}): "
        f"{_resp_message(payload)}")


def _payments_push_requested(m, args):
    """P2-3 gate, same discipline as the DNS publish: the credential push
    is an EXTERNAL control-plane write into a live service — it only fires
    when the manifest opts in (`payments.push_payments: true`) or
    --push-payments is passed."""
    return bool((m.get("payments") or {}).get("push_payments")) \
        or args.push_payments


def _calrs_deposit_note(plan):
    """P2-3 second half: the calrs booking deposit reuses the SAME
    provider. One company gateway means one reconciliation trail: calrs
    only ever references Invoice Ninja's per-booking client invoice link;
    it never holds payment keys of its own (docs/payments.md §calrs)."""
    dep = plan["deposit"]
    print(f"[bootstrap] ~ calrs deposits: {dep['percentage']}% "
          f"{dep['currency']} per booking — deposit invoices are created in "
          f"Invoice Ninja and their client link "
          f"({dep['invoice_link_base']}/<invitation_key>) is embedded in "
          f"the booking confirmation; calrs reuses the same "
          f"{plan['provider']} gateway, no keys of its own")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--online", action="store_true",
                    help="execute sogo+idp writes (default: plan only)")
    ap.add_argument("--push-dns", action="store_true",
                    help="publish the SPF/DMARC/DKIM record set to the DNS API "
                         "(same as manifest publish_dns: true; needs "
                         "IONOS_DNS_API_PREFIX/SECRET)")
    ap.add_argument("--push-payments", action="store_true",
                    help="push the Stripe payment credentials into the "
                         "Invoice Ninja payment settings (same as manifest "
                         "payments.push_payments: true; needs "
                         "INVOICENINJA_API_TOKEN + STRIPE_SECRET_KEY/"
                         "STRIPE_PUBLISHABLE_KEY)")
    ap.add_argument("--skip", action="append", default=[],
                    choices=["sogo", "idp", "element", "dns", "payments"],
                    help="skip a step")
    a = ap.parse_args(argv)
    m = load(a.manifest)
    m.setdefault("mail_domain", m["subdomain"] + "." + m.get("tenant_parent", "opensme.graphwiz.ai"))
    m.setdefault("company_domain", m["mail_domain"])

    sql = sogo_sql(m)
    org, users = zitadel_plan(m)
    overlay = tile_overlay(m)
    dns = dns_records(m)
    payments = payments_plan(m)
    plan = {"company": m["company"], "sogo_sql": sql,
            "zitadel": {"org": org, "users": users}, "env_overlay": overlay,
            "element": ["#all", "#it"], "dns": dns, "payments": payments}
    if m.get("website"):
        parent = m["mail_domain"].removeprefix(m["subdomain"] + ".")
        plan["website"] = {
            "vhost": f"www.{m['subdomain']}.{parent}",
            "note": "storefront rides the factory bundle; the www DNS row "
                    "is in the factory DNS plan "
                    "(instance-factory.py --dns-dry-run)",
            "follow_up": "after up, install content pack + CMS logins once: "
                         f"CMS_SEED_ENV_FILE=<tenant_dir>/.env.{m['subdomain']} "
                         "bootstrap/cms-seed.sh",
        }

    if not a.online:
        print(json.dumps(plan, indent=2))
        print("[bootstrap] plan only — rerun with --online after review", file=sys.stderr)
        return 0
    # ── online execution (P1 milestones; each step must be idempotent) ──
    base = _zitadel_base()
    token = _zitadel_token()
    if "idp" not in a.skip:
        org_id = _ensure_zitadel_org(base, token, m)
        _invite_admins(base, token, m, org_id)
        _apply_branding(base, token, m, org_id)
    if "sogo" not in a.skip and sql:
        print(f"[bootstrap] ~ {len(sql)} sogo user statements to apply (sogo6-postgres)")
        # executor: docker exec opensme-sogo6-postgres psql -U sogo -d sogo (reuse activate-script helpers)
    if "element" not in a.skip:
        print("[bootstrap] ! element channels: TODO(P1)", file=sys.stderr)
    # ── P3-1 mail deliverability: render always, publish only when gated ──
    if "dns" not in a.skip:
        print(f"[bootstrap] ~ {len(dns)} DNS records for {m['mail_domain']} "
              f"(SPF/DMARC/DKIM):")
        for row in dns:
            value = row["value"] if not row.get("pending") else "<pending — not published>"
            print(f"[bootstrap]     {row['type']:4} {row['name']}")
            print(f"[bootstrap]         {value}")
        _provision_stalwart_domain_hint(m)
        if _dns_publish_requested(m, a):
            key = _dns_api_key()
            zone = _dns_zone(m["mail_domain"])
            _ensure_dns_records(DNS_API_BASE, key, m, _zone_id(DNS_API_BASE, key, zone))
        else:
            print("[bootstrap] = DNS publish not requested (manifest "
                  "publish_dns: true or --push-dns) — record set above is "
                  "review-ready", file=sys.stderr)
    # ── P2-3 payments: render always, push only when gated ──────────────
    if "payments" not in a.skip:
        print(f"[bootstrap] ~ payments: provider={payments['provider']} "
              f"(Invoice Ninja gateway {payments['gateway_key']}); "
              f"credentials come from {payments['publishable_key_env']} + "
              f"{payments['secret_key_env']} in the operator environment")
        _calrs_deposit_note(payments)
        if _payments_push_requested(m, a):
            _ensure_ninja_gateway(payments["ninja_base"], _ninja_token(), m)
        else:
            print("[bootstrap] = payment push not requested (manifest "
                  "payments.push_payments: true or --push-payments) — "
                  "plan above is review-ready", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
