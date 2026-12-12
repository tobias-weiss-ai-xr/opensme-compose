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
  * print the env/tile overlay block (TILE_*_URL additions for company subdomain)

--online execution is deliberately incremental: Zitadel org + admin invite +
branding run first (all via the Zitadel management REST API through the one
_http() transport seam); SOGo users and Element/OpenCloud steps emit TODO
and are wired in the P1 milestone proper. Every step is idempotent: the org
is queried by its domain before it is created (query-then-create), a rerun
skips an existing org and only re-invites admins / re-applies branding.
Branding (P1-4 folded in) is tolerant of 4xx with a clear stderr error —
the org bootstrap must not fail because the label-policy endpoint refused
an optional theme. Exit 0 = executed/plan-only success.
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
]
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
# module-level transport seam. tests/00-static/check_bootstrap.py monkey-
# patches _http into a recording stub to pin the exact call sequence, so
# no other function may talk to the network directly.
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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--online", action="store_true",
                    help="execute sogo+idp writes (default: plan only)")
    ap.add_argument("--skip", action="append", default=[],
                    choices=["sogo", "idp", "element"], help="skip a step")
    a = ap.parse_args(argv)
    m = load(a.manifest)
    m.setdefault("mail_domain", m["subdomain"] + "." + m.get("tenant_parent", "opensme.graphwiz.ai"))
    m.setdefault("company_domain", m["mail_domain"])

    sql = sogo_sql(m)
    org, users = zitadel_plan(m)
    overlay = tile_overlay(m)
    plan = {"company": m["company"], "sogo_sql": sql,
            "zitadel": {"org": org, "users": users}, "env_overlay": overlay,
            "element": ["#all", "#it"]}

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
    return 0


if __name__ == "__main__":
    sys.exit(main())
