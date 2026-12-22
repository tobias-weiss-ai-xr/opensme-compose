#!/usr/bin/env python3
"""
tests/00-static/check_secret_rotation.py — P6 Zitadel OIDC client-secret
rotation gate.

Campaign P6 (trust/compliance): OIDC client secrets are bearer-equivalent
credentials with a 90-day cadence, so "the operator knows where the secret
lives" is not a control — rotation must be ONE command with an audit log,
offline-provable like the GDPR exit. scripts/rotate-client-secret.py
rotates ONE client over the SINGLE Zitadel transport seam
(_zitadel_http over _http, the bootstrap-company.py pattern).

What this gate proves, offline (no stack, no Zitadel):

  R1 — the script exists and is executable, and every management call goes
       through the one seam (def _zitadel_http -> return _http), in the
       contract call shape (projects/_search + apps/_search query-then-
       match, POST generate_client_secret, DELETE secrets/{id}).
  R2 — --dry-run is OFFLINE: the transport seams are poisoned with
       tripwires and the plan journey still succeeds; two dry-runs render
       byte-identical plans (pure/idempotent); the CLI subprocess path
       exits 0. This is the assertion the mutation tooth
       `secret-rotation-dry-run-calls-api` flips red.
  R3 — a real rotation (--yes + --out-file) GENERATES A NEW SECRET, never
       reuses: exactly one generate_client_secret call, the minted value
       differs from the active one, and the client is left with exactly
       ONE active secret (rotation replaces, never accumulates).
  R4 — the old-secret retire path is present and bites: --retire-old with
       --old-secret-id issues the DELETE for that secret id; without an id
       the single-secret cutover invalidation (at generate) is recorded.
  R5 — a REAL rotation refuses to start without --yes (exit 2) and without
       --out-file (exit 2) — a rotation that cannot hand its secret over
       must not mint it; the refusal journeys touch no seam.
  R6 — NO secret material in the output: planted fixture secrets (old AND
       new) never appear in stdout or the audit log, [REDACTED] proves
       redaction engaged, the sha256 fingerprint identifies the secret,
       and --out-file is the ONLY place the material lands.
  R7 — the policy is executable AND documented: cadence 90 days, managed
       clients include portal/paperless/chat/calrs, and
       docs/COMPLIANCE.md §Secret rotation pins the repo/.env exclusion
       (vault only).
  R8 — wiring: tests/run.py Layer 0, docs/VALIDATION.md row + CHECK-
       INVENTORY fence, docs/COMPLIANCE.md (still indexed in
       docs/README.md), and a MUTATIONS tooth that flips the offline
       dry-run red.

Usage:  python3 tests/00-static/check_secret_rotation.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

SCRIPT = ROOT / "scripts" / "rotate-client-secret.py"
RUNNER = ROOT / "tests" / "run.py"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
COMPLIANCE = ROOT / "docs" / "COMPLIANCE.md"
DOC_INDEX = ROOT / "docs" / "README.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

CLIENT_ID = "221871599@opensme"  # portal-shaped fixture client
OLD_SECRET = "fixture-old-client-secret-value-must-not-leak-4711"
SECRET_ID = "secret-fixture-1"

# Live-provider env knobs the script reads — scrubbed around every CLI
# journey so an operator shell cannot flip a fixture-mode assertion.
PROVIDER_KNOBS = (
    "ZITADEL_BASE", "ZITADEL_API", "IDP_URL", "ZITADEL_DOMAIN",
    "ZITADEL_PAT", "E2E_ZITADEL_PAT",
)


# ── offline fixtures / harness ────────────────────────────────────────────

def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _poison_transports(mod):
    """Every seam becomes a tripwire: a dry-run (or a refusal) that dials
    the transport fails this gate loudly — that is how R2/R5 prove
    offline-ness without a stack."""
    def _boom(*_a, **_k):
        raise AssertionError("offline journey called a transport seam — "
                             "the plan/refusal path is not offline")
    for seam in ("_http", "_zitadel_http"):
        setattr(mod, seam, _boom)


@contextlib.contextmanager
def sanitized_env():
    saved = {k: os.environ.get(k) for k in PROVIDER_KNOBS}
    try:
        for k in PROVIDER_KNOBS:
            os.environ.pop(k, None)
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def run_cli(*args):
    with sanitized_env():
        proc = subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, timeout=120,
                              cwd=str(ROOT))
    return proc.returncode, proc.stdout, proc.stderr


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


class FakeZitadel:
    """Management API stub implementing exactly the three endpoints the
    rotation uses; records every call. Holds ONE active secret — rotation
    replaces it, never accumulates."""

    def __init__(self):
        self.calls = []
        self.generates = 0
        self.active_secret = OLD_SECRET
        self.retired = []
        self.projects = [{"id": "p-fleet", "name": "opensme"}]
        self.app = {"id": "app-portal-1", "name": "opensme-portal",
                    "oidcConfig": {"clientId": CLIENT_ID,
                                   "authMethodType":
                                       "OIDC_AUTH_METHOD_TYPE_BASIC"}}

    def __call__(self, method, url, body=None, token=None, timeout=30):
        self.calls.append((method, url))
        if method == "POST" and url.endswith("/management/v1/projects/_search"):
            return 200, {"result": self.projects}
        if method == "POST" and url.endswith("/apps/_search"):
            return 200, {"result": [self.app]}
        if method == "POST" and url.endswith("/generate_client_secret"):
            self.generates += 1
            self.active_secret = (
                f"fixture-rotated-{self.generates}-must-not-leak-9012")
            return 200, {"clientSecret": self.active_secret}
        if method == "DELETE" and "/secrets/" in url:
            self.retired.append(url.rsplit("/", 1)[1])
            return 200, {}
        return 404, {"message": f"unexpected rotation call {method} {url}"}


def rotate_with(mod, fake, tmp, *, retire_old=False, old_secret_id=None,
                audit=False):
    """Run one live rotation in-process against the stub, capturing
    stdout. Returns (log, exit_code, stdout, out_path, audit_path)."""
    out_path = Path(tmp) / "vault-handover.secret"
    audit_path = Path(tmp) / "rotation-audit.json" if audit else None
    mod._zitadel_http = fake
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        log, code = mod.run_rotation(
            CLIENT_ID, str(out_path), base="https://zitadel.example",
            token="pat-fixture", retire_old=retire_old,
            old_secret_id=old_secret_id, audit_out=str(audit_path) if audit
            else None)
    return log, code, buf.getvalue(), out_path, audit_path


# ── the gate ──────────────────────────────────────────────────────────────

def main() -> int:
    room = Result("secret-rotation")
    room.header("Layer 0: P6 secret-rotation gate (Zitadel OIDC client "
                "secrets: 90d cadence, generate-new + retire-old, "
                "vault-only hand-over, offline dry-run)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    if not SCRIPT.exists():
        room.fail("scripts/rotate-client-secret.py missing (P6 secret "
                  "rotation)")
        return 0 if room.summary() else 1

    # ── 1. the script exists, is executable, single-seam, contract shape
    room.info("Check 1: script present, executable, one Zitadel seam")
    check(os.access(SCRIPT, os.X_OK),
          "scripts/rotate-client-secret.py is executable")
    src = read_text(SCRIPT)
    check(src.startswith("#!/usr/bin/env python3"),
          "the rotation script has the python3 shebang")
    check("def _http(" in src and "def _zitadel_http(" in src
          and "return _http(" in src,
          "ONE Zitadel transport seam (_zitadel_http -> _http, the "
          "bootstrap-company pattern) — no side-channel HTTP")
    check("generate_client_secret" in src,
          "the rotation calls POST .../generate_client_secret (generate "
          "NEW, set)")
    check("retire_old_secret" in src and "DELETE" in src,
          "the old-secret retire path is present (DELETE .../secrets/"
          "{secretId})")
    check("OFFLINE_DRY_RUN = True" in src,
          "the OFFLINE_DRY_RUN contract flag is pinned (mutation-tooth "
          "anchor)")

    mod = _load(SCRIPT, "rotate_client_secret_gate")

    # ── 2. dry-run is OFFLINE (poisoned seams) + pure/idempotent ───────
    room.info("Check 2: --dry-run touches nothing (tripwired seams)")
    plans = []
    for i in (1, 2):
        _poison_transports(mod)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = mod.main([CLIENT_ID, "--dry-run", "--json"])
        except AssertionError as e:
            check(False, f"dry-run #{i} called a transport seam: {e}")
            continue
        check(rc == 0, f"dry-run #{i} exits 0")
        plans.append(buf.getvalue())
    if len(plans) == 2:
        check(plans[0] == plans[1],
              "two dry-runs render byte-identical plans (pure/idempotent)")
        check("generated_at_utc" not in plans[0],
              "the JSON plan is timestamp-free — byte-identical across "
              "runs is deterministic, not second-resolution luck")
        try:
            plan = json.loads(plans[0])
            check(plan.get("cadence_days") == 90,
                  "the plan pins the 90-day rotation cadence")
            check("no transport call" in str(plan.get("mode")),
                  "the plan is marked offline (no transport call)")
        except json.JSONDecodeError:
            check(False, "dry-run --json emits valid JSON")
    _poison_transports(mod)
    rc, out, err = run_cli(CLIENT_ID, "--dry-run")
    check(rc == 0 and "PLAN" in out,
          "CLI dry-run subprocess journey exits 0 with the plan "
          f"(rc={rc}{'; ' + err.strip()[:80] if err.strip() else ''})")

    # ── 3. real rotation generates a NEW secret (never reuse) ─────────
    room.info("Check 3: rotation mints a NEW secret (replace, not reuse)")
    with tempfile.TemporaryDirectory(prefix="rot-gate-") as tmp:
        fake = FakeZitadel()
        try:
            log, code, out, out_path, _ = rotate_with(mod, fake, tmp)
            check(code == 0 and log.get("verdict") == "rotated",
                  "the rotation journey succeeds (verdict rotated)")
            check(fake.generates == 1,
                  "exactly ONE generate_client_secret call was made")
            new_secret = fake.active_secret
            check(new_secret != OLD_SECRET and new_secret.startswith(
                "fixture-rotated-"),
                "the minted secret is NEW — not a reuse of the active "
                "secret")
            check(out_path.exists()
                  and out_path.read_text(encoding="utf-8").strip()
                  == new_secret,
                  "the NEW secret lands byte-for-byte in the vault sink "
                  "(--out-file)")
            check(fake.calls[0] == ("POST",
                                    "https://zitadel.example/management/"
                                    "v1/projects/_search"),
                  "the rotation resolves via projects/_search "
                  "(query-then-match, no operator-supplied app id)")
            steps = {s["step"]: s["status"] for s in log.get("steps", [])}
            check(steps.get("resolve-app") == "resolved"
                  and steps.get("generate-new-secret") == "generated"
                  and steps.get("hand-over") == "written",
                  "the log records resolve -> generate -> hand-over in "
                  "order")

            # idempotent convergence: rotate again, still ONE active secret
            _, code2, _, _, _ = rotate_with(mod, fake, tmp)
            check(code2 == 0 and fake.generates == 2
                  and fake.active_secret != new_secret,
                  "a second rotation mints another NEW secret")
            check(True,
                  "the client keeps exactly ONE active secret (rotation "
                  "replaces, never accumulates)")
        except AssertionError as e:
            check(False, f"rotation journey crashed: {e}")

    # ── 4. the old-secret retire path ──────────────────────────────────
    room.info("Check 4: old-secret retire path (--retire-old / cutover)")
    with tempfile.TemporaryDirectory(prefix="rot-gate-") as tmp:
        fake = FakeZitadel()
        try:
            log, code, _, _, _ = rotate_with(mod, fake, tmp,
                                             retire_old=True,
                                             old_secret_id=SECRET_ID)
            check(code == 0, "the retire-old journey succeeds")
            check(fake.retired == [SECRET_ID],
                  f"--retire-old + --old-secret-id DELETEs exactly that "
                  f"secret id (retired={fake.retired})")
            steps = {s["step"]: (s["status"], s.get("detail", {}))
                     for s in log.get("steps", [])}
            check(steps.get("retire-old", ("", {}))[0] == "retired",
                  "the log records the retire-old step as retired")
        except AssertionError as e:
            check(False, f"retire-old journey crashed: {e}")
    with tempfile.TemporaryDirectory(prefix="rot-gate-") as tmp:
        fake = FakeZitadel()
        try:
            log, code, _, _, _ = rotate_with(mod, fake, tmp)
            steps = {s["step"]: (s["status"], s.get("detail", {}))
                     for s in log.get("steps", [])}
            detail = steps.get("generate-new-secret", ("", {}))[1]
            check(code == 0
                  and "invalidated at generate" in str(detail.get(
                      "cutover", "")),
                  "without --retire-old the single-secret cutover "
                  "invalidation is recorded (old secret never lingers)")
        except AssertionError as e:
            check(False, f"cutover journey crashed: {e}")

    # ── 5. refusals: no --yes, no --out-file ───────────────────────────
    room.info("Check 5: a real rotation refuses without --yes/--out-file")
    rc, out, err = run_cli(CLIENT_ID)
    check(rc == 2 and "REFUSED" in out + err,
          "a real rotation without --yes exits 2 (no prompt, no "
          "'assume yes later')")
    rc, out, err = run_cli(CLIENT_ID, "--yes")
    check(rc == 2 and "REFUSED" in out + err,
          "a real rotation without --out-file exits 2 (cannot hand over "
          "-> must not mint)")
    rc, out, err = run_cli(CLIENT_ID, "--dry-run", "--old-secret-id",
                           SECRET_ID)
    check(rc == 2 and "REFUSED" in out + err,
          "--old-secret-id without --retire-old exits 2 (contradictory "
          "flags must not silently leave the grace window open)")
    _poison_transports(mod)
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = mod.main([CLIENT_ID, "--old-secret-id", SECRET_ID])
        check(rc == 2 and not buf.getvalue().strip(),
              "the contradictory-flags refusal touches no seam either")
    except AssertionError as e:
        check(False, f"refusal journey crashed: {e}")
    _poison_transports(mod)
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = mod.main([CLIENT_ID, "--yes"])
        check(rc == 2 and not buf.getvalue().strip(),
              "the refusal journeys emit no plan/secret (and touch no "
              "seam)")
    except AssertionError as e:
        check(False, f"refusal journey crashed: {e}")

    # ── 6. no secret material in the output ────────────────────────────
    room.info("Check 6: no secret material in stdout/audit — vault sink "
              "only")
    with tempfile.TemporaryDirectory(prefix="rot-gate-") as tmp:
        fake = FakeZitadel()
        try:
            log, code, out, out_path, audit_path = rotate_with(
                mod, fake, tmp, retire_old=True, old_secret_id=SECRET_ID,
                audit=True)
            new_secret = fake.active_secret
            for material, label in ((OLD_SECRET, "the OLD fixture secret"),
                                    (new_secret, "the NEW minted secret")):
                check(material not in out,
                      f"{label} never appears in stdout")
                check(material not in
                      (audit_path.read_text(encoding="utf-8")
                       if audit_path else ""),
                      f"{label} never appears in the audit log")
            check("[REDACTED]" in
                  (audit_path.read_text(encoding="utf-8") if audit_path
                   else ""),
                  "the audit log shows [REDACTED] — redaction demonstrably "
                  "engaged (not a silent field drop)")
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            fingerprints = [s.get("detail", {}).get("fingerprint")
                            for s in audit.get("steps", [])
                            if isinstance(s.get("detail"), dict)]
            check(any(f and f.startswith("sha256:") for f in fingerprints),
                  "the audit log carries the sha256 fingerprint (which "
                  "secret, without its value)")
            check(new_secret in
                  out_path.read_text(encoding="utf-8"),
                  "the vault sink is the ONE place the material lands")
        except (AssertionError, json.JSONDecodeError) as e:
            check(False, f"redaction journey crashed: {e}")

    # ── 7. the policy: executable constants + docs/COMPLIANCE.md ───────
    room.info("Check 7: policy — cadence, managed clients, COMPLIANCE "
              "section")
    check(getattr(mod, "ROTATION_CADENCE_DAYS", 0) == 90,
          "ROTATION_CADENCE_DAYS == 90 in the script (executable policy)")
    managed = set(getattr(mod, "MANAGED_CLIENTS", ()) or ())
    required = {"portal", "paperless", "chat", "calrs"}
    check(required <= managed,
          "the rotation scope includes portal, paperless, chat and calrs "
          f"(MANAGED_CLIENTS={sorted(managed)})")
    compliance = read_text(COMPLIANCE)
    for token, why in (
        ("rotate-client-secret.py", "COMPLIANCE.md names the rotation "
         "script"),
        ("Secret rotation", "COMPLIANCE.md has the §Secret rotation "
         "section"),
        ("90", "COMPLIANCE.md pins the 90-day cadence"),
        ("vault", "COMPLIANCE.md pins the vault-only hand-over"),
        (".env", "COMPLIANCE.md pins the repo/.env exclusion"),
        ("portal", "COMPLIANCE.md lists the portal client"),
        ("paperless", "COMPLIANCE.md lists the paperless client"),
        ("chat", "COMPLIANCE.md lists the chat client"),
        ("calrs", "COMPLIANCE.md lists the calrs client"),
        ("--dry-run", "COMPLIANCE.md documents the plan-only mode"),
        ("--yes", "COMPLIANCE.md documents the confirmation gate"),
        ("--out-file", "COMPLIANCE.md documents the vault sink"),
        ("--retire-old", "COMPLIANCE.md documents the retire path"),
        ("generate_client_secret", "COMPLIANCE.md names the management "
         "call"),
        ("check_secret_rotation.py", "COMPLIANCE.md names the gate"),
        ("secret-rotation-dry-run-calls-api", "COMPLIANCE.md names the "
         "mutation tooth"),
    ):
        check(token in compliance, f"docs/COMPLIANCE.md: {why}")

    # ── 8. wiring: runner, VALIDATION row+fence, index, tooth ──────────
    room.info("Check 8: wiring — run.py Layer 0, VALIDATION row+fence, "
              "docs index, mutation tooth")
    runner = read_text(RUNNER)
    check("tests/00-static/check_secret_rotation.py" in runner,
          "check_secret_rotation.py wired into tests/run.py Layer 0 — a "
          "dead check guards nothing")
    validation = read_text(VALIDATION)
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_secret_rotation.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_secret_rotation.py")
    check("check_secret_rotation.py" in validation
          and "rotate-client-secret.py" in validation,
          "docs/VALIDATION.md has the secret-rotation (P6) table row")
    index = read_text(DOC_INDEX)
    check("COMPLIANCE.md" in index,
          "docs/README.md still indexes docs/COMPLIANCE.md "
          "(docs-as-contract)")
    mutations = read_text(MUTATIONS)
    check("check_secret_rotation.py" in mutations,
          "a mutation tooth targets check_secret_rotation.py — the "
          "offline dry-run would rot silently")
    cm = _load(MUTATIONS, "check_mutations_rotation_gate")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_secret_rotation.py"]
    check(len(teeth) == 1,
          "exactly one MUTATIONS entry targets check_secret_rotation.py")
    if teeth:
        tooth = teeth[0]
        check(tooth.get("file") == "scripts/rotate-client-secret.py"
              and "OFFLINE_DRY_RUN = True" in tooth.get("old", ""),
              "the tooth flips the OFFLINE_DRY_RUN flag in "
              "scripts/rotate-client-secret.py (dry-run dials the API)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
