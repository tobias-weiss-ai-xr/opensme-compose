#!/usr/bin/env python3
"""
tests/00-static/check_gdpr_erase.py — P6 GDPR per-user export+erase gate.

Campaign P6 (trust/compliance): GDPR is a RIGHT with a deadline (Art. 12(3)
DSGVO: one month), so "the operator knows the SQL" is not a control — the
export+erase must be ONE command per data subject, testable offline, with
the cascade order as part of the contract:

    1. zitadel    DeleteUser — the cascade takes auth methods, PATs,
                  machine keys, memberships and Zitadel's own projections
                  with the account
    2. postgres   ROW-CHECK, fail-closed: if ANY fleet row still
                  references the user, the erase ABORTS BEFORE any content
                  system is touched — a half-erased subject (identity
                  gone, data left) is the worst Art. 17 outcome, so erring
                  towards abort is the only safe direction
    3. paperless  documents tagged `user:<email>` / owned by the subject
    4. opencloud  the subject's drive (files + the shares they granted)

What this gate proves, offline (no stack, no Zitadel/paperless/openCloud):

  R1 — both scripts exist and are executable; the cascade order constant
       is exactly zitadel -> postgres -> paperless -> opencloud.
  R2 — --dry-run touches NOTHING: the fixture state is byte-identical
       after the run, --out-state is refused in dry-run, and the transport
       seams (_zitadel_http / _pg_script / _paperless_http /
       _opencloud_http) are poisoned with tripwires that explode on any
       call (same seam pattern as bootstrap-company.py's _http).
  R3 — the postgres row-check is FAIL-CLOSED: a fixture where fleet rows
       remain aborts the erase at step 2, and paperless/opencloud NEVER
       execute; this is the assertion the mutation tooth flips red.
  R4 — a real erase (--yes) against a clean fixture actually erases: the
       subject leaves zitadel, their paperless docs and opencloud files
       are gone, their shares are revoked, and the post-erase state lands
       in --out-state for the auditor.
  R5 — a real erase REFUSES to start without --yes (exit 2, state
       untouched) and an unknown principal aborts at zitadel (exit 1).
  R6 — export (Art. 15): one JSON/zip bundle covering all four sections
       with provenance counts; the zip carries gdpr-export.json +
       MANIFEST.txt.
  R7 — no credential material in ANY emitted artifact: the fixture plants
       secret values under credential-shaped keys; none may appear in
       stdout, bundles, erase logs or the post-erase state, while
       [REDACTED] in the bundle proves redaction engaged.
  R8 — wiring: tests/run.py Layer 0, docs/VALIDATION.md row + fence,
       docs/COMPLIANCE.md §GDPR (still indexed in docs/README.md), and a
       MUTATIONS tooth that flips the fail-closed row-check red.

Usage:  python3 tests/00-static/check_gdpr_erase.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import contextlib
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

ERASE = ROOT / "scripts" / "gdpr-erase.py"
EXPORT = ROOT / "scripts" / "gdpr-export.py"
RUNNER = ROOT / "tests" / "run.py"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
COMPLIANCE = ROOT / "docs" / "COMPLIANCE.md"
DOC_INDEX = ROOT / "docs" / "README.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

USER = "jane.doe@testwerk.example"
OTHER = "bob.muster@testwerk.example"  # must survive every journey intact
GHOST = "ghost@testwerk.example"  # unknown principal
ORDER = ("zitadel", "postgres", "paperless", "opencloud")

# Credential MATERIAL planted in the fixture — must never surface in any
# emitted artifact (stdout, bundle, erase log, post-erase state).
PLANTED_SECRETS = (
    "zitadel-profile-secret-fixture-must-not-leak",
    "paperless-doc-api-key-fixture-must-not-leak",
)

# Provider env knobs the LIVE mode reads — scrubbed around every CLI
# journey so an operator shell cannot flip a fixture-mode assertion.
PROVIDER_KNOBS = (
    "ZITADEL_BASE", "ZITADEL_PAT",
    "PAPERLESS_BASE", "PAPERLESS_TOKEN",
    "OPENCLOUD_BASE", "OPENCLOUD_TOKEN",
    "GDPR_DATABASES",
)


# ── offline fleet fixtures (the schema docs/COMPLIANCE.md §GDPR pins) ────

def base_fleet():
    """The offline fleet state, WITH rows that still reference the user.

    Schema: zitadel.users[] (id/userName/profile/memberships + PAT and
    machine-key COUNTS — material never); postgres.databases[].tables[]
    where `rows` is the row count REFERENCING the subject (what the live
    information_schema probe returns), `cleared_by_zitadel_cascade` marks
    zitadel-owned tables whose rows died in cascade step 1, and `samples`
    are the exportable row payloads; paperless.documents[] bound to the
    subject by the `user:<email>` tag (or owner); opencloud drive files by
    owner + the share count the subject granted.
    """
    return {
        "zitadel": {"users": [
            {"id": "u-jane-1001", "userName": "jane.doe",
             "profile": {"email": USER, "loginName": USER,
                         "secret": PLANTED_SECRETS[0]},
             "memberships": [{"orgId": "org-24", "role": "ORG_OWNER"},
                             {"orgId": "org-7", "role": "ORG_USER"}],
             "personalAccessTokens": 2, "machineKeys": 1},
            {"id": "u-bob-1002", "userName": "bob.muster",
             "profile": {"email": OTHER, "loginName": OTHER},
             "memberships": [], "personalAccessTokens": 0,
             "machineKeys": 0},
        ]},
        "postgres": {"databases": [
            {"name": "zitadel", "tables": [
                {"schema": "projections", "table": "users", "rows": 3,
                 "cleared_by_zitadel_cascade": True}]},
            {"name": "notes", "tables": [
                {"schema": "public", "table": "notes_note", "rows": 2,
                 "samples": [{"title": "Mandantenvertrag 2026",
                              "author": USER}]},
                {"schema": "public", "table": "notes_share", "rows": 0}]},
            {"name": "paperless", "tables": [
                {"schema": "public", "table": "documents_document",
                 "rows": 0}]},
        ]},
        "paperless": {"documents": [
            {"id": 4711, "title": "Mandantenvertrag",
             "owner": USER,
             "tags": ["user:" + USER, "vertrag"],
             "api_key": PLANTED_SECRETS[1]},
            {"id": 4712, "title": "Fremdbelege 2025",
             "owner": OTHER, "tags": []},
        ]},
        "opencloud": {
            "files": [
                {"path": "jane/Angebote/angebot-2026-041.pdf",
                 "owner": USER},
                {"path": "bob/README.txt", "owner": OTHER},
            ],
            "shares_granted_by_user": 3,
        },
    }


def clean_fleet():
    """The same fleet after an external row cleanup: NO application row
    references the subject any more (only zitadel-owned rows remain, and
    those die in cascade step 1)."""
    state = base_fleet()
    for db in state["postgres"]["databases"]:
        for t in db["tables"]:
            if not t.get("cleared_by_zitadel_cascade"):
                t["rows"] = 0
                t.pop("samples", None)
    return state


# ── module loading / seam tripwires / CLI helper ───────────────────────────

def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _poison_transports(mod):
    """Fixture mode must NEVER touch a transport: every seam becomes a
    tripwire that fails the journey loudly (this is how R2 proves a
    dry-run — and a fixture erase — is offline)."""
    def _boom(*_a, **_k):
        raise AssertionError("fixture mode called a transport seam — the "
                             "offline path is not offline")
    for seam in ("_http", "_zitadel_http", "_pg_script",
                 "_paperless_http", "_opencloud_http"):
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


def run_cli(script: Path, *args):
    with sanitized_env():
        proc = subprocess.run([sys.executable, str(script), *args],
                              capture_output=True, text=True, timeout=120,
                              cwd=str(ROOT))
    return proc.returncode, proc.stdout, proc.stderr


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ── the gate ────────────────────────────────────────────────────────────────

def main() -> int:
    room = Result("gdpr-erase")
    room.header("Layer 0: P6 GDPR gate (per-user Art. 15 export + Art. 17 "
                "erase: zitadel -> postgres row-check -> paperless -> "
                "opencloud, offline)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    if not ERASE.exists() or not EXPORT.exists():
        room.fail("scripts/gdpr-erase.py / scripts/gdpr-export.py missing "
                  "(P6 GDPR export+erase)")
        return 0 if room.summary() else 1

    # ── 1. the scripts exist, are executable, and pin the cascade ──────
    room.info("Check 1: scripts present, executable, cascade pinned")
    for path in (ERASE, EXPORT):
        check(path.exists() and os.access(path, os.X_OK),
              f"{path.relative_to(ROOT)} exists and is executable "
              "(GDPR tooling that needs a chmod first never runs at 3am)")
    erase_mod = _load(ERASE, "gdpr_erase_gate")
    check(tuple(getattr(erase_mod, "CASCADE_ORDER", ())) == ORDER,
          "CASCADE_ORDER is exactly zitadel -> postgres -> paperless -> "
          "opencloud (the cascade order is the contract)")
    check(getattr(erase_mod, "ABORT_ON_REMAINING_ROWS", False) is True,
          "the postgres row-check is fail-closed by default "
          "(ABORT_ON_REMAINING_ROWS)")
    export_mod = _load(EXPORT, "gdpr_export_gate")
    check(tuple(getattr(export_mod, "SECTIONS", ())) == ORDER,
          "export covers the same four systems in the same order")

    blob: list[str] = []  # every output byte, for the R7 secret sweep

    # ── 2. dry-run: plans the full cascade, touches nothing ────────────
    room.info("Check 2: --dry-run plans zitadel->postgres->paperless->"
              "opencloud and touches nothing")
    _poison_transports(erase_mod)
    _poison_transports(export_mod)
    try:
        state = clean_fleet()
        log, code = erase_mod.run_fixture_cascade(state, USER, dry_run=True)
        check(code == 0 and log["verdict"] == "planned",
              "dry-run exits 0 with verdict 'planned'")
        check(log["order"] == list(ORDER),
              "the plan records the contract cascade order")
        steps = {s["step"]: s["status"] for s in log["steps"]}
        check(steps == {name: "planned" for name in ORDER},
              "all four steps are planned, in order, none executed")
        check(log.get("would_abort") is False,
              "the plan says the real erase would NOT abort")
        check(json.dumps(state, sort_keys=True)
              == json.dumps(clean_fleet(), sort_keys=True),
              "dry-run left the fleet state untouched (byte-equal)")
        check(steps.get("postgres") == "planned",
              "the postgres row-check is planned as its own step")
        # and the plan WARNS when the real run would abort (rows remain)
        dirty, _code = erase_mod.run_fixture_cascade(base_fleet(), USER,
                                                     dry_run=True)
        check(dirty.get("would_abort") is True,
              "the dry-run plan warns would_abort=true when fleet rows "
              "still reference the subject")
    except Exception as e:  # noqa: BLE001 — a broken journey is a red gate
        room.fail(f"dry-run journey crashed: {type(e).__name__}: {e}")

    # ── 3. the fail-closed postgres row-check (mutation tooth target) ──
    room.info("Check 3: row-check aborts BEFORE paperless/opencloud when "
              "fleet rows remain")
    try:
        state = base_fleet()
        log, code = erase_mod.run_fixture_cascade(state, USER, dry_run=False)
        check(code == 1 and log["verdict"] == "aborted",
              "erase with remaining rows exits 1 and verdict 'aborted'")
        check(log.get("aborted_at") == "postgres",
              "the erase aborted AT the postgres row-check step")
        ran = [s["step"] for s in log["steps"]]
        check(ran[:2] == ["zitadel", "postgres"],
              "zitadel ran first, postgres second (contract order prefix)")
        check("paperless" not in ran and "opencloud" not in ran,
              "NO content system was touched after the row-check aborted "
              "(a half-erased subject is the worst Art. 17 outcome)")
        remaining = (log["steps"][1].get("detail") or {}).get("remaining")
        check(isinstance(remaining, list) and any(
            r.get("table") == "public.notes_note" and r.get("rows") == 2
            for r in remaining),
            "the abort names the exact table+rowcount that blocked it "
            "(public.notes_note x2)")
        check(log["order"] == list(ORDER),
              "even the aborted log records the contract cascade order")
    except Exception as e:  # noqa: BLE001
        room.fail(f"row-check journey crashed: {type(e).__name__}: {e}")

    # ── 4. a real erase removes the subject everywhere ─────────────────
    room.info("Check 4: real erase (--yes fixture) wipes the subject in "
              "cascade order")
    try:
        state = clean_fleet()
        log, code = erase_mod.run_fixture_cascade(state, USER, dry_run=False)
        check(code == 0 and log["verdict"] == "erased",
              "clean erase exits 0 with verdict 'erased'")
        check([s["status"] for s in log["steps"]]
              == ["erased", "checked", "erased", "erased"],
              "cascade statuses: erased / checked / erased / erased "
              "(postgres is a check, not a delete)")
        check(not any(u.get("id") == "u-jane-1001"
                      for u in state["zitadel"]["users"]),
              "zitadel: the subject is gone (cascade took memberships, "
              "PATs and machine keys with the account)")
        check([d["id"] for d in state["paperless"]["documents"]] == [4712],
              "paperless: only the OTHER user's document survives")
        check([f["path"] for f in state["opencloud"]["files"]]
              == ["bob/README.txt"],
              "opencloud: only the OTHER user's file survives")
        check(state["opencloud"]["shares_granted_by_user"] == 0,
              "opencloud: the shares the subject granted are revoked")
    except Exception as e:  # noqa: BLE001
        room.fail(f"clean-erase journey crashed: {type(e).__name__}: {e}")

    # ── 5. unknown principal aborts at zitadel ─────────────────────────
    room.info("Check 5: unknown principal aborts at zitadel")
    try:
        state = clean_fleet()
        log, code = erase_mod.run_fixture_cascade(state, GHOST,
                                                  dry_run=False)
        check(code == 1 and log.get("aborted_at") == "zitadel",
              "unknown user: exit 1, aborted at step 1 (never guessed)")
        check(len(log["steps"]) == 1,
              "no step after zitadel ran for an unknown principal")
    except Exception as e:  # noqa: BLE001
        room.fail(f"ghost-user journey crashed: {type(e).__name__}: {e}")

    with tempfile.TemporaryDirectory(prefix="opensme-gdpr-") as td:
        tdir = Path(td)
        fx = tdir / "fleet.json"
        fx.write_text(json.dumps(base_fleet(), indent=2), encoding="utf-8")
        fx_before = sha256_text(fx.read_text(encoding="utf-8"))

        # ── 6. CLI: dry-run refuses to mutate anything ─────────────────
        room.info("Check 6: CLI dry-run — exit 0, fixture byte-identical, "
                  "no out-state even if requested")
        out_state = tdir / "unused-after.json"
        rc, out, err = run_cli(
            ERASE, USER, "--state", str(fx), "--dry-run",
            "--out-state", str(out_state))
        blob += [out, err]
        check(rc == 0, "gdpr-erase --dry-run exits 0")
        check(sha256_text(fx.read_text(encoding="utf-8")) == fx_before,
              "the fixture file is byte-identical after the dry-run")
        check(not out_state.exists(),
              "--out-state is IGNORED in dry-run (a plan writes no state)")
        try:
            log = json.loads(out)
            check(log.get("dry_run") is True and log["order"] == list(ORDER)
                  and log["verdict"] == "planned",
                  "stdout is the erase log JSON: dry_run=true, contract "
                  "order, verdict planned")
        except json.JSONDecodeError:
            room.fail("gdpr-erase --dry-run did not emit a JSON log on "
                      "stdout")

        # ── 7. CLI: the --yes gate ─────────────────────────────────────
        room.info("Check 7: a real erase REFUSES without --yes")
        rc, out, err = run_cli(ERASE, USER, "--state", str(fx))
        blob += [out, err]
        check(rc == 2, "real erase without --yes exits 2 (usage error)")
        check("REFUSED" in (out + err).upper(),
              "the refusal message says REFUSED (no silent no-op)")
        check(sha256_text(fx.read_text(encoding="utf-8")) == fx_before,
              "the refused erase left the fixture untouched")

        # ── 8. CLI: the fail-closed abort, end to end ──────────────────
        room.info("Check 8: CLI real erase with rows remaining aborts at "
                  "postgres (exit 1)")
        log_path = tdir / "aborted-erase.json"
        rc, out, err = run_cli(ERASE, USER, "--state", str(fx), "--yes",
                               "--log", str(log_path))
        blob += [out, err]
        check(rc == 1, "erase with remaining rows exits 1")
        try:
            log = json.loads(out)
            check(log.get("verdict") == "aborted"
                  and log.get("aborted_at") == "postgres",
                  "the CLI erase log pins aborted_at=postgres")
            ran = [s["step"] for s in log["steps"]]
            check("paperless" not in ran and "opencloud" not in ran,
                  "the CLI abort happened before any content system")
            check(log["order"] == list(ORDER),
                  "the CLI log records the contract cascade order")
        except json.JSONDecodeError:
            room.fail("the aborted erase did not emit a JSON log")
        check(log_path.exists(),
              "--log wrote the erase log (the audit artifact exists)")

        # ── 9. CLI: clean real erase mutates out-state ─────────────────
        room.info("Check 9: CLI real erase (--yes) on a clean fixture "
                  "erases and writes the post-erase state")
        fx_clean = tdir / "fleet-clean.json"
        fx_clean.write_text(json.dumps(clean_fleet(), indent=2),
                            encoding="utf-8")
        out_state = tdir / "fleet-after.json"
        rc, out, err = run_cli(ERASE, USER, "--state", str(fx_clean),
                               "--yes", "--out-state", str(out_state))
        blob += [out, err]
        check(rc == 0, "clean erase exits 0")
        check(out_state.exists(),
              "--out-state wrote the post-erase state (auditable)")
        try:
            after = json.loads(out_state.read_text(encoding="utf-8"))
            ids = [u.get("id") for u in after["zitadel"]["users"]]
            check(ids == ["u-bob-1002"],
                  "post-erase state: the subject left zitadel")
            check([d["id"] for d in after["paperless"]["documents"]]
                  == [4712],
                  "post-erase state: paperless keeps only the other user")
            check([f["path"] for f in after["opencloud"]["files"]]
                  == ["bob/README.txt"],
                  "post-erase state: opencloud keeps only the other user")
        except (json.JSONDecodeError, KeyError) as e:
            room.fail(f"post-erase state unreadable: {e}")

        # ── 10. export: Art. 15 bundle (JSON + zip) ────────────────────
        room.info("Check 10: gdpr-export builds the four-section bundle "
                  "(JSON and zip)")
        bundle_path = tdir / "bundle.json"
        rc, out, err = run_cli(EXPORT, USER, "--state", str(fx),
                               "--out", str(bundle_path))
        blob += [out, err]
        check(rc == 0 and bundle_path.exists(),
              "gdpr-export --out wrote the JSON bundle")
        bundle = {}
        try:
            bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
            check(bundle.get("provenance")
                  == {"zitadel": 1, "postgres": 1, "paperless": 1,
                      "opencloud": 1},
                  "the bundle's provenance counts all four sections")
            secs = bundle.get("sections") or {}
            check(secs.get("zitadel", {}).get("count") == 1,
                  "zitadel section: exactly the subject's identity")
            check(secs.get("postgres", {}).get("count") == 1,
                  "postgres section: the row(s) referencing the subject")
            check(secs.get("paperless", {}).get("count") == 1,
                  "paperless section: the subject's tagged document")
            check(secs.get("opencloud", {}).get("count") == 1,
                  "opencloud section: the subject's drive entries")
        except json.JSONDecodeError:
            room.fail("the export bundle is not valid JSON")
        blob.append(bundle_path.read_text(encoding="utf-8"))

        zip_path = tdir / "bundle.zip"
        rc, out, err = run_cli(EXPORT, USER, "--state", str(fx),
                               "--out", str(zip_path), "--zip")
        blob += [out, err]
        check(rc == 0 and zip_path.exists(),
              "gdpr-export --zip wrote the zip bundle")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = sorted(zf.namelist())
                check(names == ["MANIFEST.txt", "gdpr-export.json"],
                      "the zip carries gdpr-export.json + MANIFEST.txt")
                inner = json.loads(zf.read("gdpr-export.json"))
                check(inner.get("user") == USER
                      and inner.get("provenance", {}).get("paperless") == 1,
                      "the zipped bundle is the same Art. 15 export")
                blob.append(zf.read("gdpr-export.json").decode("utf-8"))
                blob.append(zf.read("MANIFEST.txt").decode("utf-8"))
        except (zipfile.BadZipFile, KeyError) as e:
            room.fail(f"the export zip is broken: {e}")

        # ── 11. no credential material in any emitted artifact ─────────
        room.info("Check 11: redaction — planted secrets never surface")
        everything = "\n".join(blob)
        for secret in PLANTED_SECRETS:
            check(secret not in everything,
                  f"planted secret {secret[:24]}… never appears in any "
                  "output (logs, bundles, post-erase state)")
        check("[REDACTED]" in bundle_path.read_text(encoding="utf-8"),
              "the bundle shows [REDACTED] — redaction demonstrably "
              "engaged (not a silent field drop)")

    # ── 12. wiring: runner, VALIDATION row+fence, COMPLIANCE, tooth ────
    room.info("Check 12: wiring — run.py Layer 0, VALIDATION row+fence, "
              "COMPLIANCE §GDPR, mutation tooth")
    runner = read_text(RUNNER)
    check("tests/00-static/check_gdpr_erase.py" in runner,
          "check_gdpr_erase.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing")
    validation = read_text(VALIDATION)
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_gdpr_erase.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_gdpr_erase.py")
    check("GDPR" in validation and "check_gdpr_erase.py" in validation,
          "docs/VALIDATION.md has the GDPR (P6) table row")
    compliance = read_text(COMPLIANCE)
    for token, why in (
        ("scripts/gdpr-erase.py", "COMPLIANCE.md names the erase script"),
        ("scripts/gdpr-export.py", "COMPLIANCE.md names the export script"),
        ("Art. 17", "COMPLIANCE.md pins the erase legal basis"),
        ("Art. 15", "COMPLIANCE.md pins the export legal basis"),
        ("--dry-run", "COMPLIANCE.md documents the plan-only mode"),
        ("--yes", "COMPLIANCE.md documents the confirmation gate"),
        ("postgres", "COMPLIANCE.md documents the row-check step"),
        ("cleared_by_zitadel_cascade", "COMPLIANCE.md documents the "
         "fixture schema marker"),
        ("user:", "COMPLIANCE.md documents the paperless tag binding"),
        ("check_gdpr_erase.py", "COMPLIANCE.md names the gate"),
        ("gdpr-erase-row-check-disabled", "COMPLIANCE.md names the "
         "mutation tooth"),
    ):
        check(token in compliance, f"docs/COMPLIANCE.md: {why}")
    index = read_text(DOC_INDEX)
    check("COMPLIANCE.md" in index,
          "docs/README.md still indexes docs/COMPLIANCE.md "
          "(docs-as-contract)")
    mutations = read_text(MUTATIONS)
    check("check_gdpr_erase.py" in mutations,
          "a mutation tooth targets check_gdpr_erase.py — the fail-closed "
          "row-check would rot silently")
    cm = _load(MUTATIONS, "check_mutations_gdpr_gate")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_gdpr_erase.py"]
    check(len(teeth) == 1,
          "exactly one MUTATIONS entry targets check_gdpr_erase.py")
    if teeth:
        tooth = teeth[0]
        check(tooth.get("file") == "scripts/gdpr-erase.py"
              and "ABORT_ON_REMAINING_ROWS" in tooth.get("old", ""),
              "the tooth flips the fail-closed row-check flag in "
              "scripts/gdpr-erase.py (erase skips the postgres check)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
