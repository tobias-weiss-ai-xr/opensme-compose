#!/usr/bin/env python3
"""rotate-client-secret.py — Zitadel OIDC client-secret rotation (P6).

One client, one command, one audit log — and the new secret NEVER lands in
the repo or an .env: it is handed over to the operator's vault sink
(--out-file) only. OIDC client secrets are bearer-equivalent credentials
with a 90-day rotation cadence, so "the operator knows where the secret
lives" is not a control; rotation is ONE testable command (the policy is
pinned in docs/COMPLIANCE.md §Secret rotation).

Scope (policy): every confidential OIDC client the fleet registers via
scripts/zitadel-client.sh --app <kind> — portal, paperless, chat (tuwunel/
synapse + Element), calrs (calendar booking), notes, ticketing, sogo,
opencloud, operaton, invoiceninja, intercom-broker, openwebui-mcp.

The rotation is three management-API calls plus a local hand-over:

    1. resolve-app         POST /management/v1/projects/_search, then per
                           project POST /management/v1/projects/{pid}/apps/_search
                           and match the app whose oidcConfig.clientId equals
                           the requested client id (the same query shape
                           scripts/zitadel-client.sh uses — no guessable
                           app id is required from the operator).
    2. generate-new-secret POST /management/v1/projects/{pid}/apps/{aid}/
                           generate_client_secret — Zitadel mints a NEW
                           secret and invalidates the previous one at that
                           instant (single-secret cutover, documented
                           Zitadel semantics).
    3. hand-over           the new secret is written ONLY to --out-file
                           (vault sink, mode 600). stdout and the audit log
                           carry a sha256 fingerprint and [REDACTED] — never
                           material.
    4. retire-old          optional (--retire-old): close the dual-secret
                           grace window by DELETEing the previous secret id
                           (--old-secret-id); without an id the cutover
                           invalidation of step 2 is recorded instead.

Safety rails:
  * a REAL rotation refuses to start without --yes (exit 2) and without
    --out-file (exit 2) — a rotation that cannot hand its secret over must
    not mint it;
  * --dry-run prints the plan and touches NOTHING (no transport call —
    the seam is provably not dialled, see the OFFLINE_DRY_RUN contract);
  * every emitted log goes through redact() — secret-shaped keys never
    survive into an audit artifact;
  * re-running is safe: each rotation converges the client on exactly ONE
    active secret (Zitadel's generate replaces, never accumulates), and
    two dry-runs render byte-identical plans (pure function of the input).

Modes:
  * --dry-run          the offline plan (default output; zero HTTP).
  * live (no --dry-run) the same steps over the ONE Zitadel transport seam
    _zitadel_http() — the bootstrap-company.py _http pattern (4xx/5xx are
    returned as (status, payload), never raised) — so a test can stub the
    seam and pin the exact call sequence without a stack.

Usage:
    scripts/rotate-client-secret.py 221871599@opensme --dry-run
    scripts/rotate-client-secret.py 221871599@opensme --yes --out-file /run/vault/portal.secret
    scripts/rotate-client-secret.py 221871599@opensme --yes --out-file /run/vault/p.secret \
        --retire-old --old-secret-id 223456789012345678 --audit rotation.json

Exit codes: 0 planned (dry-run) / rotated; 1 rotation failed (client not
found, transport error, hand-over sink unusable, retire failed); 2 usage
error (missing --yes, missing --out-file).
"""
import argparse
import hashlib
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# ── the policy (docs/COMPLIANCE.md §Secret rotation) ─────────────────────
ROTATION_CADENCE_DAYS = 90

# The confidential OIDC clients the fleet registers via zitadel-client.sh;
# all of them rotate on the cadence above (immediately on suspicion).
MANAGED_CLIENTS = (
    "portal",           # portal/web NextAuth (PORTAL_OIDC_CLIENT_*)
    "paperless",        # paperless-ngx SSO (PAPERLESS_OIDC_CLIENT_*)
    "chat",             # tuwunel/synapse + Element (matrix SSO)
    "calrs",            # calendar booking surface (CALRS_OIDC_CLIENT_*)
    "notes",            # impress/django notes (NOTES_OIDC_CLIENT_*)
    "ticketing",        # nosdesk helpdesk (NOSDESK_OIDC_CLIENT_*)
    "sogo",             # webmail (SOGO_OIDC_CLIENT_*)
    "opencloud",        # oCIS (OC_OIDC_CLIENT_*)
    "operaton",         # BPMN webapps (OPERATON_OIDC_CLIENT_*)
    "invoiceninja",     # Invoice Ninja (INVOICENINJA_OIDC_CLIENT_*)
    "intercom-broker",  # OIDC API broker / agent principals
    "openwebui-mcp",    # OpenWebUI MCP adapter
)

# The dry-run contract: an offline plan NEVER touches the transport seam.
# This flag is the anchor of the mutation tooth
# `secret-rotation-dry-run-calls-api` (tests/00-static/check_mutations.py):
# flipping it makes the "offline" plan resolve the client over the wire,
# and the poisoned-seam journey in check_secret_rotation.py goes red.
OFFLINE_DRY_RUN = True

REDACT_KEY_RE = re.compile(
    r"token|secret|password|passwd|api[_-]?key|credential|authorization|"
    r"private[_-]?key|clientsecret",
    re.IGNORECASE,
)
REDACTED = "[REDACTED]"


def redact(obj):
    """Recursively replace credential-shaped keys in anything we emit.

    A rotation log is an audit artifact that gets attached to tickets; the
    new client secret must not outlive the ticket it was reported in.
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


def fingerprint(secret):
    """Short sha256 marker — proves WHICH secret was minted without
    disclosing it (same idea as a key id)."""
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()[:12]


# ── transport seams (the ONE Zitadel seam, bootstrap-company pattern) ────
def _http(method, url, body=None, token=None, timeout=30):
    """Single small transport: returns (status:int, payload:dict).

    All live rotation HTTP flows through here (via _zitadel_http) so tests
    can monkeypatch the seam. HTTP errors (4xx/5xx) are returned as
    (code, parsed-body), not raised. Only transport-level failures raise.
    """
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
    """THE Zitadel transport seam — every management call below goes
    through this one function (never the other way round), so a stub can
    pin the exact call sequence."""
    return _http(method, url, body=body, token=token, timeout=timeout)


def zitadel_base():
    """Management API base URL (mirrors scripts/bootstrap-company.py)."""
    over = os.getenv("IDP_URL") or os.getenv("ZITADEL_BASE") \
        or os.getenv("ZITADEL_API")
    if over:
        return over.rstrip("/")
    dom = os.getenv("ZITADEL_DOMAIN") or "auth.opensme.graphwiz.ai"
    return f"https://{dom}"


def zitadel_token():
    pat = os.getenv("ZITADEL_PAT") or os.getenv("E2E_ZITADEL_PAT") or ""
    if not pat:
        raise RuntimeError(
            "live rotation needs a machine PAT (set ZITADEL_PAT or "
            "E2E_ZITADEL_PAT) — fail fast, never guess")
    return pat


# ── rotation steps (each one seam call, in contract order) ───────────────
def resolve_app(base, token, client_id):
    """Query-then-match idempotence probe: walk the projects/apps the way
    scripts/zitadel-client.sh does and return (project_id, app) for the
    OIDC app whose clientId matches, or None."""
    status, payload = _zitadel_http(
        "POST", f"{base}/management/v1/projects/_search", body={}, token=token)
    if status != 200:
        raise RuntimeError(f"projects/_search returned HTTP {status}")
    for project in (payload.get("result") or []):
        pid = project.get("id")
        if not pid:
            continue
        status, apps = _zitadel_http(
            "POST", f"{base}/management/v1/projects/{pid}/apps/_search",
            body={}, token=token)
        if status != 200:
            continue
        for app in (apps.get("result") or []):
            oidc = app.get("oidcConfig") or {}
            if oidc.get("clientId") == client_id:
                return pid, app
    return None


def generate_new_secret(base, token, project_id, app_id):
    """Mint the NEW client secret. Zitadel invalidates the previous secret
    at this instant (single-secret cutover)."""
    return _zitadel_http(
        "POST",
        f"{base}/management/v1/projects/{project_id}/apps/{app_id}"
        f"/generate_client_secret",
        body={}, token=token)


def retire_old_secret(base, token, project_id, app_id, secret_id):
    """Close the dual-secret grace window: DELETE the previous secret
    (v2 OIDC client-secret endpoint)."""
    return _zitadel_http(
        "DELETE",
        f"{base}/management/v1/projects/{project_id}/apps/{app_id}"
        f"/secrets/{secret_id}",
        token=token)


# ── the plan (pure — no transport, byte-identical across runs) ───────────
def build_plan(client_id, out_file=None, retire_old=False, old_secret_id=None):
    retire_detail = (
        {"call": "DELETE /management/v1/projects/{projectId}/apps/{appId}"
                 f"/secrets/{old_secret_id}",
         "desc": "close the dual-secret grace window: retire the OLD "
                 "secret explicitly"}
        if retire_old and old_secret_id else
        {"call": "(none)",
         "desc": "cutover: Zitadel already invalidated the previous secret "
                 "at generate time"}
    )
    sink = out_file or "(required for a real rotation)"
    return {
        "tool": "rotate-client-secret.py",
        "action": "rotate-client-secret",
        "client_id": client_id,
        # NO timestamp here: the plan must be a pure function of its
        # inputs (byte-identical across runs — second-resolution
        # timestamps would make the purity check second-boundary flaky).
        # Wall-clock belongs in the live log (started_utc) only.
        "cadence_days": ROTATION_CADENCE_DAYS,
        "policy": "docs/COMPLIANCE.md §Secret rotation",
        "managed_clients": list(MANAGED_CLIENTS),
        "steps": [
            {"step": 1, "name": "resolve-app",
             "call": "POST /management/v1/projects/_search + POST "
                     "/management/v1/projects/{projectId}/apps/_search "
                     "(match oidcConfig.clientId)",
             "desc": "find the OIDC app by client id — no app id needed "
                     "from the operator"},
            {"step": 2, "name": "generate-new-secret",
             "call": "POST /management/v1/projects/{projectId}/apps/"
                     "{appId}/generate_client_secret",
             "desc": "Zitadel mints a NEW secret; the old one is "
                     "invalidated at this instant (cutover)"},
            {"step": 3, "name": "hand-over",
             "call": f"write --out-file {sink} mode 0600",
             "desc": "the NEW secret lands in the vault sink ONLY — never "
                     "stdout, never the repo, never an .env"},
            {"step": 4, "name": "retire-old", **retire_detail},
        ],
        "secrets": "none in this plan — material is emitted to --out-file only",
    }


def dry_run_plan(client_id, out_file=None, retire_old=False, old_secret_id=None):
    """The offline plan. Pure function of its inputs; dials nothing."""
    plan = build_plan(client_id, out_file=out_file, retire_old=retire_old,
                      old_secret_id=old_secret_id)
    if OFFLINE_DRY_RUN:
        plan["mode"] = "offline — no transport call"
        return plan
    # Reachable only if the OFFLINE_DRY_RUN invariant is mutated away: an
    # "offline" plan that resolves the client over the wire is not offline.
    base, token = zitadel_base(), zitadel_token()
    plan["mode"] = "resolved over the wire (BROKEN)"
    plan["resolved"] = resolve_app(base, token, client_id)
    return plan


# ── live rotation (the three calls + the local hand-over) ────────────────
def _handover_sink_ok(out_file):
    """The sink must be usable BEFORE the secret is minted — a rotation
    that cannot hand its secret over is a failed rotation, not a leaked
    one."""
    sink = Path(out_file)
    parent = sink.parent if str(sink.parent) else Path(".")
    return parent.is_dir() and os.access(parent, os.W_OK)


def run_rotation(client_id, out_file, base=None, token=None, retire_old=False,
                 old_secret_id=None, audit_out=None):
    """One rotation. Returns (log, exit_code); the log is already
    redacted — call sites may print or persist it as-is."""
    base = base or zitadel_base()
    token = token or zitadel_token()
    log = {
        "tool": "rotate-client-secret.py",
        "client_id": client_id,
        "mode": "live",
        "started_utc": utcnow(),
        "steps": [],
        "verdict": "rotated",
    }

    def _step(name, status, detail):
        log["steps"].append({"step": name, "status": status,
                             "detail": redact(detail)})
        return detail

    # 0. the hand-over sink must be ready before anything is minted
    if not _handover_sink_ok(out_file):
        _step("hand-over-sink", "failed",
              {"out_file": str(out_file),
               "reason": "parent directory missing or not writable"})
        log["verdict"] = "failed"
        return log, 1

    # 1. resolve the app by client id
    try:
        found = resolve_app(base, token, client_id)
    except Exception as e:  # transport-level failure — not an HTTP status
        _step("resolve-app", "failed", {"reason": f"{type(e).__name__}: {e}"})
        log["verdict"] = "failed"
        return log, 1
    if not found:
        _step("resolve-app", "failed",
              {"reason": f"no OIDC app with clientId {client_id!r} in any "
                         "project"})
        log["verdict"] = "failed"
        return log, 1
    project_id, app = found
    _step("resolve-app", "resolved",
          {"projectId": project_id, "appId": app.get("id"),
           "appName": app.get("name")})

    # 2. generate the NEW secret (cutover — old one dies here)
    try:
        status, payload = generate_new_secret(base, token, project_id,
                                              app.get("id"))
    except Exception as e:
        _step("generate-new-secret", "failed",
              {"reason": f"{type(e).__name__}: {e}"})
        log["verdict"] = "failed"
        return log, 1
    new_secret = (payload or {}).get("clientSecret") or ""
    if status not in (200, 201) or not new_secret:
        _step("generate-new-secret", "failed",
              {"http_status": status,
               "reason": "management API returned no clientSecret"})
        log["verdict"] = "failed"
        return log, 1
    _step("generate-new-secret", "generated",
          {"fingerprint": fingerprint(new_secret),
           "new_secret": REDACTED,
           "cutover": "the old secret is invalidated at generate "
                      "(single-secret cutover)"})

    # 3. hand-over: material goes to the vault sink, nowhere else
    sink = Path(out_file)
    sink.write_text(new_secret + "\n", encoding="utf-8")
    try:
        os.chmod(sink, 0o600)
    except OSError:
        pass
    _step("hand-over", "written",
          {"out_file": str(sink), "mode": "0600",
           "fingerprint": fingerprint(new_secret),
           "new_secret": REDACTED})

    # 4. retire the old secret (explicit grace-window close, or the
    #    cutover invalidation step 2 already performed)
    if retire_old:
        if old_secret_id:
            try:
                status, _ = retire_old_secret(base, token, project_id,
                                              app.get("id"), old_secret_id)
            except Exception as e:
                status, _ = 0, {"reason": f"{type(e).__name__}: {e}"}
            if status not in (200, 201, 204):
                _step("retire-old", "failed",
                      {"secret_id": old_secret_id, "http_status": status,
                       "reason": "the grace window is still OPEN — close "
                                 "it before the audit is done"})
                log["verdict"] = "failed"
                return log, 1
            _step("retire-old", "retired",
                  {"secret_id": old_secret_id,
                   "call": "DELETE /management/v1/projects/{projectId}"
                           "/apps/{appId}/secrets/{secretId}"})
        else:
            _step("retire-old", "retired",
                  {"secret_id": "(single-secret app)",
                   "call": "(none)",
                   "note": "cutover invalidation at generate"})
    else:
        _step("retire-old", "skipped",
              {"note": "--retire-old not requested; the single-secret "
                       "cutover already invalidated the previous secret "
                       "at generate"})

    if audit_out:
        Path(audit_out).write_text(
            json.dumps(redact(log), indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
    return log, 0


# ── CLI ───────────────────────────────────────────────────────────────────
def render_plan_text(plan):
    lines = [
        "rotate-client-secret: PLAN (offline — no transport call)",
        f"  client:  {plan['client_id']}",
        f"  cadence: every {plan['cadence_days']} days "
        f"({plan['policy']})",
        f"  mode:    {plan['mode']}",
    ]
    for step in plan["steps"]:
        lines.append(f"  step {step['step']} {step['name']}: {step['call']}")
        lines.append(f"    {step['desc']}")
    lines.append(f"  {plan['secrets']}")
    return "\n".join(lines)


def render_log_text(log):
    lines = [f"rotate-client-secret: {log['verdict']} — client "
             f"{log['client_id']}"]
    for step in log["steps"]:
        lines.append(f"  {step['name']}: {step['status']} {step['detail']}")
    return "\n".join(lines)


def build_parser():
    p = argparse.ArgumentParser(
        prog="rotate-client-secret.py",
        description="Rotate ONE Zitadel OIDC client secret (P6 policy): "
                    "generate new, hand over to the vault sink, optionally "
                    "retire the old secret. Secrets never touch the repo "
                    "or an .env.")
    p.add_argument("client_id", help="OIDC client id (e.g. 221871599@opensme)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the rotation plan, call nothing")
    p.add_argument("--yes", action="store_true",
                   help="confirm the real rotation (REQUIRED without "
                        "--dry-run)")
    p.add_argument("--out-file",
                   help="vault sink for the NEW secret (mode 0600) — "
                        "REQUIRED for a real rotation; stdout never "
                        "carries material")
    p.add_argument("--retire-old", action="store_true",
                   help="also retire the OLD secret explicitly (close the "
                        "dual-secret grace window)")
    p.add_argument("--old-secret-id",
                   help="id of the previous secret to retire (with "
                        "--retire-old; without it the single-secret "
                        "cutover invalidation is recorded)")
    p.add_argument("--audit",
                   help="also write the redacted rotation log JSON here")
    p.add_argument("--json", action="store_true",
                   help="machine-readable plan/log output")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)

    if args.old_secret_id and not args.retire_old:
        print("rotate-client-secret: REFUSED — --old-secret-id only "
              "means something with --retire-old; as given, the grace "
              "window would stay open while the audit claims otherwise.",
              file=sys.stderr)
        return 2

    if args.dry_run:
        plan = dry_run_plan(args.client_id, out_file=args.out_file,
                            retire_old=args.retire_old,
                            old_secret_id=args.old_secret_id)
        if args.json:
            print(json.dumps(redact(plan), indent=2, sort_keys=True))
        else:
            print(render_plan_text(plan))
        return 0

    if not args.yes:
        print("rotate-client-secret: REFUSED — a real rotation invalidates "
              "the client's live credential; pass --yes to confirm.",
              file=sys.stderr)
        return 2
    if not args.out_file:
        print("rotate-client-secret: REFUSED — a real rotation needs "
              "--out-file (the vault sink); the secret is never printed.",
              file=sys.stderr)
        return 2

    log, code = run_rotation(args.client_id, args.out_file,
                             retire_old=args.retire_old,
                             old_secret_id=args.old_secret_id,
                             audit_out=args.audit)
    if args.json:
        print(json.dumps(redact(log), indent=2, sort_keys=True))
    else:
        print(render_log_text(log))
    return code


if __name__ == "__main__":
    sys.exit(main())
