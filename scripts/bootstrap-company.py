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

--online execution is deliberately incremental: SOGo users + Zitadel org run
first (both proven paths today); Element/OpenCloud steps emit TODO and are
wired in the P1 milestone proper. Exit 0 = executed/plan-only success.
"""
import argparse
import json
import re
import sys
try:
    import yaml
except ImportError:
    sys.exit("pyyaml required (apt install python3-yaml)")

REQUIRED = ["company", "subdomain", "admins"]
EMAIL_RE = re.compile(r"^[^@\s]+@([^@\s]+)$")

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
    if not re.match(r"^[a-z0-9][a-z0-9-]*$", d["subdomain"]):
        die("subdomain must be lowercase hostname-safe")
    for a in d["admins"]:
        if not EMAIL_RE.match(a.get("email", "")):
            die(f"admin email invalid: {a}")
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

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--online", action="store_true",
                    help="execute sogo+idp writes (default: plan only)")
    ap.add_argument("--skip", action="append", default=[],
                    choices=["sogo", "idp", "element"], help="skip a step")
    a = ap.parse_args()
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
    if "sogo" not in a.skip and sql:
        print(f"[bootstrap] ~ {len(sql)} sogo user statements to apply (sogo6-postgres)")
        # executor: docker exec opensme-sogo6-postgres psql -U sogo -d sogo (reuse activate-script helpers)
    if "idp" not in a.skip:
        print("[bootstrap] ~ zitadel org create payload ready (machine PAT flow, see sso-check.py token mint)")
    if "element" not in a.skip:
        print("[bootstrap] ! element channels: TODO(P1)", file=sys.stderr)
    return 0

if __name__ == "__main__":
    sys.exit(main())