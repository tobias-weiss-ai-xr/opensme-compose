#!/usr/bin/env python3
"""gdpr-erase.py — per-user GDPR erase (Art. 17 DSGVO) for the openSME fleet.

One user, one command, one auditable log. The erase is a FIXED CASCADE —
the order is part of the contract, not an implementation detail:

    1. zitadel    delete the user (cascade: auth methods, PATs, machine
                  keys, memberships and Zitadel's own projections die with
                  the account)
    2. postgres   ROW-CHECK: count the rows that still reference the user
                  across the fleet databases. Fail-closed: one remaining
                  row ABORTS the erase before any content system is
                  touched — a half-erased user (identity gone, data left)
                  is the worst possible Art. 17 outcome.
    3. paperless  delete the documents tagged/owned by the user
    4. opencloud  delete the user's drive (files + shares they granted)

Safety rails:
  * a REAL erase refuses to start without --yes (no prompt, no "assume yes
    later");
  * --dry-run lists exactly what WOULD be erased, in cascade order, and
    touches nothing (no transport call, no state write);
  * every emitted JSON (plan, log, bundle) goes through redact() — tokens,
    PATs, passwords and API keys never land in an erase log;
  * the erase log records the cascade order it actually ran, so an auditor
    can diff "what the contract says" against "what happened".

Modes:
  * --state <fixture.json>  OFFLINE: the fixture IS the fleet state. The
    erase mutates an in-memory copy and (real erase only) writes the
    post-erase state to --out-state. No transport is ever called, so the
    whole cascade is provable on a fresh checkout (the fixture schema is
    documented in docs/COMPLIANCE.md §GDPR).
  * live (no --state)       the same cascade over the four transport
    seams _zitadel_http / _pg_script / _paperless_http / _opencloud_http —
    the single seam pattern of scripts/bootstrap-company.py (_http), so a
    test can stub every transport and pin the exact call sequence.

Usage:
    scripts/gdpr-erase.py jane.doe@testwerk.example --dry-run
    scripts/gdpr-erase.py jane.doe@testwerk.example --state fixture.json --dry-run
    scripts/gdpr-erase.py jane.doe@testwerk.example --state fixture.json --yes \
        --log erase.json --out-state erased.json

Exit codes: 0 planned (dry-run) / erased; 1 erase aborted (rows remained,
user not found, transport error); 2 usage error (missing --yes, bad state).
"""
import argparse
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

# ── the contract ─────────────────────────────────────────────────────────
CASCADE_ORDER = ("zitadel", "postgres", "paperless", "opencloud")
# Fail-closed row check: flip this off and an erase with leftover postgres
# rows would sail on into paperless/opencloud — half-erasing the user.
ABORT_ON_REMAINING_ROWS = True

REDACT_KEY_RE = re.compile(
    r"token|secret|password|passwd|api[_-]?key|credential|authorization|"
    r"private[_-]?key|pat\b",
    re.IGNORECASE,
)
REDACTED = "[REDACTED]"

USER_TAG_PREFIX = "user:"  # paperless tag that binds a document to a user


def redact(obj):
    """Recursively drop credential-shaped keys from anything we emit.

    An erase log is an audit artifact that gets attached to tickets and
    e-mails; a PAT in it outlives the user it erased. Key-shaped redaction
    (not value guessing) keeps this deterministic.
    """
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
def _zitadel_http(method, url, body=None, token=None, timeout=30):
    """Zitadel management/v2 REST — same (status, payload) contract as
    bootstrap-company.py's _http: 4xx/5xx are returned, never raised."""
    return _http(method, url, body=body, token=token, timeout=timeout)


def _http(method, url, body=None, token=None, timeout=30):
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


def _pg_script(script, database, user=None):
    """Run a psql script (stdin) in one database; returns its output lines.
    psql reads PGHOST/PGUSER/PGPASSWORD from the environment — this module
    never passes a password argument, and `user` only feeds the :gdpr_user
    psql variable of the row probe."""
    env = dict(os.environ)
    argv = ["psql", "-X", "-q", "-At", "-F", "|", "-v", "ON_ERROR_STOP=1",
            "-d", database, "-f", "-"]
    if user is not None:
        argv[6:6] = ["-v", f"gdpr_user={user}"]
    proc = subprocess.run(
        argv, input=script, capture_output=True, text=True, timeout=120,
        env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"psql probe failed on {database}: "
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
        raise SystemExit(f"gdpr-erase: state fixture not found: {path}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"gdpr-erase: state fixture is not valid JSON: {e}")


def user_matches(entry, user):
    """A Zitadel entry matches by id, userName or profile e-mail."""
    prof = entry.get("profile") or {}
    return user in (entry.get("id"), entry.get("userName"),
                    prof.get("email"), prof.get("loginName"))


def doc_hits_user(doc, user):
    if doc.get("owner") == user:
        return True
    return any(t == f"{USER_TAG_PREFIX}{user}" for t in doc.get("tags") or [])


# ── cascade steps (fixture mode: pure functions over the state) ──────────
def erase_zitadel(state, user):
    """Step 1 — delete the user; the cascade takes auth methods, PATs,
    machine keys, memberships and Zitadel's own projection rows with it."""
    users = (state.get("zitadel") or {}).get("users") or []
    hits = [u for u in users if user_matches(u, user)]
    if not hits:
        raise LookupError(f"zitadel: user {user!r} not found — refusing to "
                          "erase an unknown principal")
    detail = {"deleted": len(hits)}
    for u in hits:
        detail["user_id"] = u.get("id")
        detail["memberships"] = len(u.get("memberships") or [])
        # count keys avoid credential-shaped words ("token"/"credential")
        # so redact() keeps the COUNTS visible — Art. 15 exports counts,
        # never material.
        detail["pat_count"] = u.get("personalAccessTokens") or 0
        detail["machine_key_count"] = u.get("machineKeys") or 0
    state["zitadel"]["users"] = [u for u in users if u not in hits]
    detail["note"] = ("cascade: auth methods, memberships, PATs, machine "
                      "keys and zitadel-owned projection rows deleted")
    return detail


def check_postgres(state, user):
    """Step 2 — the row-count check. Zitadel-owned tables are marked
    cleared_by_zitadel_cascade (their rows died in step 1); every OTHER
    fleet table must already be at zero rows for the user, or the erase
    aborts BEFORE any content system is touched."""
    detail = {"databases": [], "remaining_rows": 0}
    remaining = []
    for db in (state.get("postgres") or {}).get("databases") or []:
        db_entry = {"database": db.get("name"), "tables": []}
        for t in db.get("tables") or []:
            after = 0 if t.get("cleared_by_zitadel_cascade") else (t.get("rows") or 0)
            db_entry["tables"].append({
                "table": f"{t.get('schema', 'public')}.{t.get('table')}",
                "rows_after_cascade": after,
            })
            if after:
                remaining.append({
                    "database": db.get("name"),
                    "table": f"{t.get('schema', 'public')}.{t.get('table')}",
                    "rows": after,
                })
        detail["databases"].append(db_entry)
    detail["remaining_rows"] = sum(r["rows"] for r in remaining)
    if remaining:
        detail["remaining"] = remaining
    return detail


def erase_paperless(state, user):
    """Step 3 — documents tagged user:<email> (or owned by the user)."""
    docs = (state.get("paperless") or {}).get("documents") or []
    hits = [d for d in docs if doc_hits_user(d, user)]
    state.setdefault("paperless", {})["documents"] = [d for d in docs if d not in hits]
    return {"documents_deleted": [d.get("id") for d in hits],
            "count": len(hits)}


def erase_opencloud(state, user):
    """Step 4 — the user's drive: files and the shares they granted."""
    oc = state.get("opencloud") or {}
    files = oc.get("files") or []
    hits = [f for f in files if f.get("owner") == user]
    oc["files"] = [f for f in files if f not in hits]
    shares = oc.get("shares_granted_by_user") or 0
    oc["shares_granted_by_user"] = 0
    return {"files_deleted": [f.get("path") for f in hits],
            "count": len(hits), "shares_removed": shares}


FIXTURE_STEPS = {
    "zitadel": erase_zitadel,
    "postgres": check_postgres,
    "paperless": erase_paperless,
    "opencloud": erase_opencloud,
}


def run_fixture_cascade(state, user, dry_run):
    """Run (or plan) the cascade against a fixture state.

    Returns (log, exit_code). The state is mutated in place only for a real
    erase; a dry-run copies first so `touches nothing` is literally true.
    """
    work = json.loads(json.dumps(state)) if dry_run else state
    steps = []
    aborted_at = None
    for name in CASCADE_ORDER:
        if aborted_at:
            break
        try:
            detail = FIXTURE_STEPS[name](work, user)
        except LookupError as e:
            steps.append({"step": name, "status": "aborted", "detail": str(e)})
            aborted_at = name
            break
        if name == "postgres":
            if detail["remaining_rows"] and ABORT_ON_REMAINING_ROWS:
                steps.append({"step": name, "status": "aborted",
                              "detail": redact(detail)})
                aborted_at = name
                break
            status = "checked" if not dry_run else "planned"
            steps.append({"step": name, "status": status,
                          "detail": redact(detail)})
            continue
        steps.append({"step": name,
                      "status": "planned" if dry_run else "erased",
                      "detail": redact(detail)})
    log = {
        "tool": "gdpr-erase.py",
        "user": user,
        "dry_run": dry_run,
        "mode": "fixture",
        "started_utc": utcnow(),
        "order": list(CASCADE_ORDER),
        "steps": steps,
        "verdict": "planned" if dry_run else (
            "aborted" if aborted_at else "erased"),
    }
    if aborted_at:
        log["aborted_at"] = aborted_at
    if dry_run:
        # a plan must say whether the real run would go through
        log["would_abort"] = aborted_at is not None
    return log, (0 if dry_run or not aborted_at else 1)


# ── live mode (the same cascade over the transport seams) ────────────────
def _env(name):
    val = os.getenv(name) or ""
    if not val:
        raise RuntimeError(f"live erase needs {name} in the environment "
                           "(fail fast — never guess a provider)")
    return val


def live_zitadel_delete(base, token, user):
    """Search the user, then delete the account. The DELETE is the cascade
    (v2 DeleteUser); a 404 means the account was already gone."""
    status, payload = _zitadel_http(
        "POST", f"{base}/management/v1/users/_search",
        {"queries": [{"userNameQuery": {"userName": user, "method": 1}}]},
        token=token)
    if status != 200:
        raise RuntimeError(f"zitadel user search failed ({status})")
    result = payload.get("result") or []
    if not result:
        raise LookupError(f"zitadel: user {user!r} not found")
    uid = result[0].get("id")
    status, payload = _zitadel_http("DELETE", f"{base}/v2/users/{uid}",
                                    token=token)
    if status not in (200, 201, 404):
        raise RuntimeError(f"zitadel user delete failed ({status}): {payload}")
    return {"user_id": uid, "http_status": status}


# The live row probe: for EVERY text column of EVERY fleet table, count the
# rows that still carry the user identifier. Heavy by design — this is the
# Art. 17 gate, a missed row is a missed erasure. \gexec executes one
# generated count per column; output rows are 'schema.table|count'.
PG_PROBE = """
SELECT format(
         'SELECT %L || ''|'' || count(*) FROM %I.%I WHERE %I::text = %L',
         c.table_schema || '.' || c.table_name,
         c.table_schema, c.table_name, c.column_name, :'gdpr_user')
FROM information_schema.columns c
WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
  AND c.data_type IN ('text', 'character varying', 'citext')
\\gexec
"""


def live_postgres_check(databases, user):
    """Live row-check: probe every database the operator listed. Text
    columns are searched for the user identifier; one hit aborts."""
    detail = {"databases": [], "remaining_rows": 0, "remaining": []}
    for db in databases:
        rows = _pg_script(PG_PROBE, db, user=user)
        hits = []
        for row in rows:
            table, _, count = row.rpartition("|")
            if count.isdigit() and int(count):
                hits.append({"database": db, "table": table,
                             "rows": int(count)})
        detail["databases"].append({"database": db, "tables_checked": len(rows)})
        detail["remaining"].extend(hits)
    detail["remaining_rows"] = sum(h["rows"] for h in detail["remaining"])
    return detail


def live_paperless_delete(base, token, user):
    status, payload = _paperless_http(
        "GET", f"{base}/api/documents/?query={quote(USER_TAG_PREFIX + user)}",
        token=token)
    if status != 200:
        raise RuntimeError(f"paperless document search failed ({status})")
    ids = [d.get("id") for d in (payload.get("results") or [])]
    for doc_id in ids:
        status, _ = _paperless_http("DELETE", f"{base}/api/documents/{doc_id}/",
                                    token=token)
        if status not in (200, 201, 204, 404):
            raise RuntimeError(f"paperless delete of document {doc_id} "
                               f"failed ({status})")
    return {"documents_deleted": ids, "count": len(ids)}


def live_opencloud_delete(base, token, user):
    """openCloud speaks the Microsoft Graph vocabulary: deleting the Graph
    user removes the drive — files AND the shares they granted."""
    status, payload = _opencloud_http(
        "DELETE", f"{base}/graph/v1.0/users/{quote(user)}", token=token)
    if status not in (200, 201, 204, 404):
        raise RuntimeError(f"opencloud drive delete failed ({status}): {payload}")
    return {"drive_deleted": user, "http_status": status}


def run_live_cascade(user, databases):
    """The live cascade. Steps run strictly in CASCADE_ORDER; the postgres
    row-check is fail-closed (ABORT_ON_REMAINING_ROWS)."""
    zbase, ztok = _env("ZITADEL_BASE"), _env("ZITADEL_PAT")
    pbase, ptok = _env("PAPERLESS_BASE"), _env("PAPERLESS_TOKEN")
    obase, otok = _env("OPENCLOUD_BASE"), _env("OPENCLOUD_TOKEN")
    steps = []
    aborted_at = None
    for name in CASCADE_ORDER:
        try:
            if name == "zitadel":
                detail = live_zitadel_delete(zbase, ztok, user)
                status = "erased"
            elif name == "postgres":
                detail = live_postgres_check(databases, user)
                if detail["remaining_rows"] and ABORT_ON_REMAINING_ROWS:
                    steps.append({"step": name, "status": "aborted",
                                  "detail": redact(detail)})
                    aborted_at = name
                    break
                status = "checked"
            elif name == "paperless":
                detail = live_paperless_delete(pbase, ptok, user)
                status = "erased"
            else:
                detail = live_opencloud_delete(obase, otok, user)
                status = "erased"
        except (RuntimeError, LookupError) as e:
            steps.append({"step": name, "status": "aborted", "detail": str(e)})
            aborted_at = name
            break
        steps.append({"step": name, "status": status, "detail": redact(detail)})
    log = {
        "tool": "gdpr-erase.py",
        "user": user,
        "dry_run": False,
        "mode": "live",
        "started_utc": utcnow(),
        "order": list(CASCADE_ORDER),
        "steps": steps,
        "verdict": "aborted" if aborted_at else "erased",
    }
    if aborted_at:
        log["aborted_at"] = aborted_at
    return log, (0 if not aborted_at else 1)


# ── CLI ──────────────────────────────────────────────────────────────────
def build_parser():
    p = argparse.ArgumentParser(
        prog="gdpr-erase.py",
        description="Per-user GDPR erase: zitadel -> postgres row-check -> "
                    "paperless -> opencloud (fixed cascade, fail-closed).")
    p.add_argument("user", help="user id, userName or e-mail")
    p.add_argument("--yes", action="store_true",
                   help="confirm the real erase (REQUIRED without --dry-run)")
    p.add_argument("--dry-run", action="store_true",
                   help="list what WOULD be erased, touch nothing")
    p.add_argument("--state", help="offline fixture state (JSON) instead of "
                                   "the live transports")
    p.add_argument("--out-state", help="write the post-erase state here "
                                       "(fixture mode, real erase only)")
    p.add_argument("--log", help="also write the erase log JSON here")
    p.add_argument("--databases",
                   default=os.getenv("GDPR_DATABASES",
                                     "zitadel,paperless,notes,invoiceninja"),
                   help="live mode: comma-separated database list to row-check")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not args.dry_run and not args.yes:
        print("gdpr-erase: REFUSED — a real erase destroys the user's "
              "identity AND data; pass --yes to confirm.", file=sys.stderr)
        return 2

    databases = [d.strip() for d in args.databases.split(",") if d.strip()]
    if args.state:
        state = load_state(args.state)
        log, code = run_fixture_cascade(state, args.user, args.dry_run)
        if not args.dry_run and args.out_state:
            Path(args.out_state).write_text(
                json.dumps(redact(state), indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
    else:
        if args.dry_run:
            print("gdpr-erase: live --dry-run needs a probe of all four "
                  "systems; use --state for a plan-only offline pass or "
                  "run live without --dry-run.", file=sys.stderr)
            return 2
        log, code = run_live_cascade(args.user, databases)

    payload = json.dumps(redact(log), indent=2, sort_keys=True)
    print(payload)
    if args.log:
        Path(args.log).write_text(payload + "\n", encoding="utf-8")
    verb = {"erased": "erased", "planned": "planned (dry-run)",
            "aborted": "ABORTED"}[log["verdict"]]
    print(f"gdpr-erase: {verb} — user {args.user!r} "
          f"({' -> '.join(CASCADE_ORDER)})", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
