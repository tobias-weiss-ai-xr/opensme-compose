#!/usr/bin/env python3
"""gdpr-export.py — per-user GDPR export (Art. 15 DSGVO) for the openSME fleet.

One user, one bundle, four systems. The export gathers everything the fleet
holds ABOUT one person and hands it back as a machine-readable JSON bundle
(optionally zipped) they are legally entitled to:

    1. zitadel    profile + org memberships (+ counts of PATs/machine keys,
                  names only — credential MATERIAL is never exported)
    2. postgres   the rows that reference the user, per database/table
    3. paperless  documents tagged `user:<email>` (or owned by the user)
    4. opencloud  the user's drive entries (paths + share metadata)

Modes:
  * --state <fixture.json>  OFFLINE: the fixture IS the fleet state; no
    transport is called, so the bundle is reproducible on a fresh checkout.
  * live (no --state)       the same four sections over the transport seams
    _zitadel_http / _pg_script / _paperless_http / _opencloud_http — the
    single-seam pattern of scripts/bootstrap-company.py (_http), so a test
    can stub every transport and pin the exact call sequence.

Safety rails:
  * every emitted JSON goes through redact() — tokens, PATs, passwords and
    API keys never land in an export bundle (Art. 15 is a right to the
    DATA, not to the fleet's credentials);
  * the bundle records per-section provenance (system + count) so the
    recipient can see the export is complete;
  * --zip packs the JSON next to a human-readable MANIFEST.txt.

Usage:
    scripts/gdpr-export.py jane.doe@testwerk.example --state fixture.json
    scripts/gdpr-export.py jane.doe@testwerk.example --state fixture.json \
        --out bundle.json --zip
"""
import argparse
import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

REDACT_KEY_RE = re.compile(
    r"token|secret|password|passwd|api[_-]?key|credential|authorization|"
    r"private[_-]?key|pat\b",
    re.IGNORECASE,
)
REDACTED = "[REDACTED]"
USER_TAG_PREFIX = "user:"
SECTIONS = ("zitadel", "postgres", "paperless", "opencloud")


def redact(obj):
    """Recursively drop credential-shaped keys — same rule as gdpr-erase.py
    (one redaction contract for every GDPR artifact)."""
    if isinstance(obj, dict):
        return {
            k: (REDACTED if REDACT_KEY_RE.search(str(k)) else redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── transport seams (live mode only; the ONE seam per provider) ──────────
def _http(method, url, body=None, token=None, timeout=30):
    import ssl
    import urllib.error
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(
                req, timeout=timeout,
                context=ssl._create_unverified_context()) as resp:
            raw = resp.read()
        return getattr(resp, "status", 200), (json.loads(raw or b"{}") if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw or b"{}")
        except Exception:
            payload = {"message": raw.decode(errors="replace")}
        return e.code, payload


def _zitadel_http(method, url, body=None, token=None, timeout=30):
    return _http(method, url, body=body, token=token, timeout=timeout)


def _pg_script(script, database, user=None):
    env = dict(os.environ)
    argv = ["psql", "-X", "-q", "-At", "-F", "|", "-v", "ON_ERROR_STOP=1",
            "-d", database, "-f", "-"]
    if user is not None:
        argv[6:6] = ["-v", f"gdpr_user={user}"]
    proc = subprocess.run(argv, input=script, capture_output=True, text=True,
                          timeout=120, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"psql export failed on {database}: "
                           f"{(proc.stderr or '').strip()[:200]}")
    return [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]


def _paperless_http(method, url, body=None, token=None, timeout=30):
    return _http(method, url, body=body, token=token, timeout=timeout)


def _opencloud_http(method, url, body=None, token=None, timeout=30):
    return _http(method, url, body=body, token=token, timeout=timeout)


# ── fixture state (offline mode) ─────────────────────────────────────────
def load_state(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"gdpr-export: state fixture not found: {path}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"gdpr-export: state fixture is not valid JSON: {e}")


def user_matches(entry, user):
    prof = entry.get("profile") or {}
    return user in (entry.get("id"), entry.get("userName"),
                    prof.get("email"), prof.get("loginName"))


def doc_hits_user(doc, user):
    if doc.get("owner") == user:
        return True
    return any(t == f"{USER_TAG_PREFIX}{user}" for t in doc.get("tags") or [])


# ── sections (fixture mode: pure functions over the state) ───────────────
def export_zitadel(state, user):
    users = (state.get("zitadel") or {}).get("users") or []
    hits = [u for u in users if user_matches(u, user)]
    if not hits:
        raise LookupError(f"zitadel: user {user!r} not found")
    out = []
    for u in hits:
        out.append({
            "id": u.get("id"),
            "userName": u.get("userName"),
            "profile": redact(u.get("profile") or {}),
            "org_memberships": u.get("memberships") or [],
            # count keys avoid credential-shaped words ("token"/"credential")
            # so redact() keeps the COUNTS visible — Art. 15 exports counts,
            # never material.
            "pat_count": u.get("personalAccessTokens") or 0,
            "machine_key_count": u.get("machineKeys") or 0,
            "material_note": "PAT/key COUNTS only — credential material "
                             "is never exported",
        })
    return {"source": "zitadel", "users": out, "count": len(out)}


def export_postgres(state, user):
    """Rows that reference the user, per database/table (row payloads, not
    schema). Zitadel-owned rows are exported from the zitadel section —
    here we export the APPLICATION rows."""
    out = []
    for db in (state.get("postgres") or {}).get("databases") or []:
        for t in db.get("tables") or []:
            if t.get("cleared_by_zitadel_cascade"):
                continue  # zitadel's own tables: covered by the identity export
            rows = t.get("rows") or 0
            if not rows:
                continue
            out.append({
                "database": db.get("name"),
                "table": f"{t.get('schema', 'public')}.{t.get('table')}",
                "rows": t.get("samples") or [],
                "row_count": rows,
            })
    return {"source": "postgres", "rows": out, "count": len(out)}


def export_paperless(state, user):
    docs = (state.get("paperless") or {}).get("documents") or []
    hits = [d for d in docs if doc_hits_user(d, user)]
    return {"source": "paperless", "documents": hits, "count": len(hits)}


def export_opencloud(state, user):
    oc = state.get("opencloud") or {}
    files = [f for f in (oc.get("files") or []) if f.get("owner") == user]
    return {"source": "opencloud", "files": files,
            "shares_granted_by_user": oc.get("shares_granted_by_user") or 0,
            "count": len(files)}


FIXTURE_SECTIONS = {
    "zitadel": export_zitadel,
    "postgres": export_postgres,
    "paperless": export_paperless,
    "opencloud": export_opencloud,
}


def build_bundle(state, user):
    sections = {}
    for name in SECTIONS:
        sections[name] = FIXTURE_SECTIONS[name](state, user)
    return {
        "tool": "gdpr-export.py",
        "user": user,
        "generated_utc": utcnow(),
        "legal_basis": "Art. 15 DSGVO — right of access by the data subject",
        "sections": sections,
        "provenance": {name: sections[name].get("count", 0)
                       for name in SECTIONS},
    }


# ── live mode (the same sections over the transport seams) ───────────────
def _env(name):
    val = os.getenv(name) or ""
    if not val:
        raise RuntimeError(f"live export needs {name} in the environment "
                           "(fail fast — never guess a provider)")
    return val


def live_zitadel(base, token, user):
    status, payload = _zitadel_http(
        "POST", f"{base}/management/v1/users/_search",
        {"queries": [{"userNameQuery": {"userName": user, "method": 1}}]},
        token=token)
    if status != 200:
        raise RuntimeError(f"zitadel user search failed ({status})")
    users = []
    for u in payload.get("result") or []:
        users.append({
            "id": u.get("id"),
            "userName": u.get("userName") or u.get("preferredLoginName"),
            "profile": redact(u.get("profile") or u),
            "org_memberships": u.get("memberships") or [],
        })
    if not users:
        raise LookupError(f"zitadel: user {user!r} not found")
    return {"source": "zitadel", "users": users, "count": len(users)}


PG_EXPORT = """
SELECT format(
         'SELECT row_to_json(t) FROM (SELECT * FROM %I.%I WHERE %I::text = %L) t',
         c.table_schema, c.table_name, c.column_name, :'gdpr_user')
FROM information_schema.columns c
WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
  AND c.data_type IN ('text', 'character varying', 'citext')
\\gexec
"""


def live_postgres(databases, user):
    rows = []
    for db in databases:
        for ln in _pg_script(PG_EXPORT, db, user=user):
            try:
                rows.append({"database": db, "row": json.loads(ln)})
            except json.JSONDecodeError:
                rows.append({"database": db, "row": ln})
    return {"source": "postgres", "rows": rows, "count": len(rows)}


def live_paperless(base, token, user):
    status, payload = _paperless_http(
        "GET", f"{base}/api/documents/?query={quote(USER_TAG_PREFIX + user)}",
        token=token)
    if status != 200:
        raise RuntimeError(f"paperless document search failed ({status})")
    docs = payload.get("results") or []
    return {"source": "paperless", "documents": docs, "count": len(docs)}


def live_opencloud(base, token, user):
    status, payload = _opencloud_http(
        "GET", f"{base}/graph/v1.0/users/{quote(user)}/drive/root/delta",
        token=token)
    if status != 200:
        raise RuntimeError(f"opencloud drive listing failed ({status})")
    files = [v for v in (payload.get("value") or []) if not v.get("deleted")]
    return {"source": "opencloud", "files": files, "count": len(files)}


LIVE_SECTIONS = {
    "zitadel": lambda user, ctx: live_zitadel(ctx["zbase"], ctx["ztok"], user),
    "postgres": lambda user, ctx: live_postgres(ctx["databases"], user),
    "paperless": lambda user, ctx: live_paperless(ctx["pbase"], ctx["ptok"], user),
    "opencloud": lambda user, ctx: live_opencloud(ctx["obase"], ctx["otok"], user),
}


def run_live_export(user, databases):
    ctx = {
        "zbase": _env("ZITADEL_BASE"), "ztok": _env("ZITADEL_PAT"),
        "pbase": _env("PAPERLESS_BASE"), "ptok": _env("PAPERLESS_TOKEN"),
        "obase": _env("OPENCLOUD_BASE"), "otok": _env("OPENCLOUD_TOKEN"),
        "databases": databases,
    }
    sections = {}
    for name in SECTIONS:
        sections[name] = LIVE_SECTIONS[name](user, ctx)
    return {
        "tool": "gdpr-export.py",
        "user": user,
        "generated_utc": utcnow(),
        "legal_basis": "Art. 15 DSGVO — right of access by the data subject",
        "sections": sections,
        "provenance": {name: sections[name].get("count", 0)
                       for name in SECTIONS},
    }


# ── CLI ──────────────────────────────────────────────────────────────────
def build_parser():
    p = argparse.ArgumentParser(
        prog="gdpr-export.py",
        description="Per-user GDPR export (Art. 15): zitadel + postgres + "
                    "paperless + opencloud -> one JSON/zip bundle.")
    p.add_argument("user", help="user id, userName or e-mail")
    p.add_argument("--state", help="offline fixture state (JSON) instead of "
                                   "the live transports")
    p.add_argument("--out", help="write the bundle here (default: stdout)")
    p.add_argument("--zip", action="store_true",
                   help="pack the bundle as a .zip (with MANIFEST.txt) — "
                        "needs --out")
    p.add_argument("--databases",
                   default=os.getenv("GDPR_DATABASES",
                                     "zitadel,paperless,notes,invoiceninja"),
                   help="live mode: comma-separated database list to export from")
    return p


def manifest_text(bundle):
    lines = [
        f"GDPR export (Art. 15 DSGVO) — {bundle['user']}",
        f"generated: {bundle['generated_utc']}",
        "",
    ]
    for name in SECTIONS:
        sec = bundle["sections"][name]
        lines.append(f"  {name}: {sec.get('count', 0)} entr(ies)")
    lines += ["", "Credential material is never exported (count metadata "
              "only)."]
    return "\n".join(lines) + "\n"


def write_bundle(bundle, out, as_zip):
    path = Path(out)
    if as_zip:
        if path.suffix.lower() != ".zip":
            path = path.with_suffix(".zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("gdpr-export.json",
                        json.dumps(bundle, indent=2, sort_keys=True))
            zf.writestr("MANIFEST.txt", manifest_text(bundle))
        return path
    path.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.zip and not args.out:
        print("gdpr-export: --zip needs --out", file=sys.stderr)
        return 2
    databases = [d.strip() for d in args.databases.split(",") if d.strip()]
    try:
        if args.state:
            bundle = build_bundle(load_state(args.state), args.user)
        else:
            bundle = run_live_export(args.user, databases)
    except LookupError as e:
        # unknown principal: a clean operator error, not a traceback
        print(f"gdpr-export: {e}", file=sys.stderr)
        return 1
    except RuntimeError as e:
        print(f"gdpr-export: {e}", file=sys.stderr)
        return 1
    bundle = redact(bundle)
    if args.out:
        path = write_bundle(bundle, args.out, args.zip)
        print(json.dumps({"bundle": str(path), "zip": args.zip,
                          "provenance": bundle["provenance"],
                          "user": bundle["user"]}, indent=2))
    else:
        print(json.dumps(bundle, indent=2, sort_keys=True))
    print(f"gdpr-export: bundle for {args.user!r} — "
          + ", ".join(f"{k}={v}" for k, v in bundle["provenance"].items()),
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
