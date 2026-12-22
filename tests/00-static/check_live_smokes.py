#!/usr/bin/env python3
"""
tests/00-static/check_live_smokes.py — live-smoke verifier gate (P2-2/P3-1).

Two open live pilot smokes existed only as hand-runs during a pilot window:
the incoming-invoice chain (invoice mail → Stalwart INvoices mailbox →
scripts/paperless-intake.sh → /consume → paperless index, docs/paperless-
intake.md) and the mail-deliverability record sheet (SPF/DKIM/DMARC +
spam-folder KPI, docs/mail-deliverability.md — DMARC-less senders score as
spam, docs/af-int-T3-paperless.txt). Both are now repeatable scripts, and
THIS gate proves the scripts themselves without a stack:

  R1 — the two scripts exist, are executable, carry the offline modes
       (--dry-run/--selftest/--fixture) and the contract markers: the
       invoice smoke pins the 5-minute SLA (DEADLINE_DEFAULT=300, breach
       exit 3) and guards BOTH network seams (SMTP submission, paperless
       API) behind the mode check; the mail-auth smoke validates the
       P3-1 record set (v=spf1 + egress + ~all-never-+all, DMARC v=DMARC1
       p∈{none,quarantine,reject} + rua + adkim/aspf=s, DKIM v=DKIM1 with
       real key material — never p=pending) and parses the spam verdict.
  R2 — invoice --dry-run is OFFLINE: it renders the plan and exits 0; the
       seam source refuses to dial outside live mode (the "dry-run forbids
       network" guard in smtp_send AND paperless_search).
  R3 — the 5-minute paperless deadline is ENFORCED, offline via JSONL
       transcripts: a never-indexed fixture breaches the SLA (exit 3,
       fake clock — instant), an in-SLA hit is detected (exit 0, PASS),
       and the script selftest pins the 300 s default.
  R4 — mail-auth record validation bites: a good fixture passes; a
       fixture with the DMARC record MISSING goes red (exit 3, named),
       SPF +all goes red, a pending DKIM placeholder goes red, and a
       spammy probe verdict (score over threshold / dmarc=fail) goes red
       (exit 4) — all offline, no dig, no stack.
  R5 — mail-auth --dry-run prints the record set and makes NO network
       call — proven functionally with a dig-less PATH (a live run under
       the same PATH exits 2 "missing prerequisite", so the harness is
       honest), and the DNS seam refuses to dial outside live mode.
  R6 — the docs carry the runbooks: docs/paperless-intake.md documents
       the invoice live smoke (marker → index ≤ 5 min), docs/mail-
       deliverability.md documents the mail-auth smoke, and both docs
       stay indexed in docs/README.md (docs-as-contract).
  R7 — wiring: tests/run.py Layer 0, docs/VALIDATION.md CHECK-INVENTORY
       fence + table row.
  R8 — tooth: a MUTATIONS entry in check_mutations.py flips this gate red
       (the sibling pattern — the SLA constant must be guarded, a
       deadline removed must not pass silently).

Usage:  python3 tests/00-static/check_live_smokes.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

INVOICE = ROOT / "scripts" / "smoke-invoice-mail.sh"
MAIL_AUTH = ROOT / "scripts" / "smoke-mail-auth.sh"
RUNNER = ROOT / "tests" / "run.py"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
DOC_INDEX = ROOT / "docs" / "README.md"
PAPERLESS_DOC = ROOT / "docs" / "paperless-intake.md"
DELIVERABILITY_DOC = ROOT / "docs" / "mail-deliverability.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

SLA_SECONDS = 300  # the 5-minute intake SLA (docs/paperless-intake.md)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def run_script(script: Path, *args, env: dict | None = None):
    """Run one smoke script (bash) and capture (rc, stdout, stderr)."""
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    proc = subprocess.run(["bash", str(script), *args],
                          capture_output=True, text=True, timeout=60,
                          cwd=str(ROOT), env=full_env)
    return proc.returncode, proc.stdout, proc.stderr


def write_jsonl(tmp: Path, name: str, responses: list) -> Path:
    path = tmp / name
    path.write_text("\n".join(json.dumps(r) for r in responses) + "\n",
                    encoding="utf-8")
    return path


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class NoDigSandbox:
    """A PATH with bash/env/python3 but NO dig — if a smoke script tried to
    resolve DNS under it, the run would die with exit 2 (missing
    prerequisite). That is what makes the dry-run no-network claim a
    functional proof instead of a promise."""

    def __init__(self):
        self.bin = None

    def __enter__(self):
        self.bin = Path(tempfile.mkdtemp(prefix="smoke-nodig-bin-"))
        for tool in ("bash", "env", "python3"):
            found = shutil.which(tool)
            if found:
                os.symlink(found, self.bin / tool)
        return self.bin

    def __exit__(self, *exc):
        shutil.rmtree(self.bin, ignore_errors=True)
        return False


def check_invoice(room: Result) -> None:
    """R1–R3: the invoice-mail → paperless smoke."""
    src = read_text(INVOICE)
    room.info("Check 1: invoice smoke exists, executable, SLA + seam pins")
    check = room.ok if INVOICE.exists() and os.access(INVOICE, os.X_OK) else room.fail
    check("scripts/smoke-invoice-mail.sh exists and is executable")
    for needle, why in (
        ("--dry-run", "the invoice smoke has an offline --dry-run mode"),
        ("--selftest", "the invoice smoke has an offline --selftest"),
        ("--fixture", "the invoice smoke has an offline --fixture transcript mode"),
        ("DEADLINE_DEFAULT=300", "the 5-minute SLA is pinned as the deadline "
                                 "default (300 s) in the script"),
        ("return 3", "the SLA breach has its own exit code (3), documented"),
        ("paperless_search", "the paperless API query lives in ONE seam"),
        ("smtp_send", "the SMTP submission lives in ONE seam"),
        # Exact-phrase query: an unquoted marker tokenizes at the hyphens and
        # token-bleeds onto backlog documents (false PASS, live-verified
        # 2026-12-23 — a stale marker matched a fresh-marker run in 1 s).
        (r"' + MARKER + '", "the paperless query is a QUOTED exact phrase "
                       "(token-bleed guard)"),
    ):
        (room.ok if needle in src else room.fail)(f"invoice smoke source: {why}")
    # Both network seams must sit behind the same mode guard — a dry-run
    # that renders the plan but dials anyway is a lie, not a plan.
    (room.ok if src.count("dry-run forbids network") >= 2 else room.fail)(
        "BOTH seams (SMTP + paperless) refuse to dial outside live mode "
        "(the 'dry-run forbids network' guard sits in each seam)")

    room.info("Check 2: invoice --dry-run is offline and renders the plan")
    rc, out, _ = run_script(INVOICE, "--dry-run")
    (room.ok if rc == 0 else room.fail)(f"invoice --dry-run exits 0 (got {rc})")
    (room.ok if "plan" in out and "no network" in out else room.fail)(
        "the dry-run plan prints the SMTP/mailbox/paperless steps and the "
        "no-network promise")
    (room.ok if "300" in out and "5 min" in out else room.fail)(
        "the dry-run plan states the 5-min (300 s) SLA")
    rc, out, _ = run_script(INVOICE, "--selftest")
    (room.ok if rc == 0 else room.fail)(
        f"invoice --selftest passes offline (got rc={rc})")

    room.info("Check 3: the 5-min paperless deadline is enforced (fixtures)")
    with tempfile.TemporaryDirectory(prefix="smoke-invoice-fx-") as tmp:
        tmp = Path(tmp)
        never = write_jsonl(tmp, "never-indexed.jsonl", [
            {"status": 200, "body": {"count": 0, "results": []}},
            {"status": 200, "body": {"count": 0, "results": []}},
        ])
        rc, out, _ = run_script(INVOICE, "--fixture", str(never))
        (room.ok if rc == 3 else room.fail)(
            f"a never-indexed transcript breaches the SLA with exit 3 (got {rc})")
        (room.ok if "did not index" in out else room.fail)(
            "the breach message names the failure (paperless did not index "
            "the smoke invoice within the deadline)")
        hit = write_jsonl(tmp, "in-sla-hit.jsonl", [
            {"status": 200, "body": {"count": 0, "results": []}},
            {"status": 200, "body": {"count": 1, "results": [
                {"id": 4242, "title": "INV-__SMOKE_MARKER__.xml",
                 "tags": ["invoice", "gobd-10y"]},
            ]}},
        ])
        rc, out, _ = run_script(INVOICE, "--fixture", str(hit))
        (room.ok if rc == 0 and "PASS" in out else room.fail)(
            f"an in-SLA hit is detected and passes (got rc={rc})")
        (room.ok if "no network" in out else room.fail)(
            "fixture mode announces its offline-ness (no network)")


def check_mail_auth(room: Result) -> None:
    """R4–R5: the DNS/spam-score smoke."""
    src = read_text(MAIL_AUTH)
    room.info("Check 4: mail-auth smoke exists, executable, record pins")
    check = room.ok if MAIL_AUTH.exists() and os.access(MAIL_AUTH, os.X_OK) else room.fail
    check("scripts/smoke-mail-auth.sh exists and is executable")
    for needle, why in (
        ("--dry-run", "the mail-auth smoke has an offline --dry-run mode"),
        ("--selftest", "the mail-auth smoke has an offline --selftest"),
        ("--fixture", "the mail-auth smoke has an offline --fixture mode"),
        ("--headers", "the mail-auth smoke takes a delivered probe mail for "
                      "the spam half"),
        ('"v=spf1"', "the SPF validator keys on v=spf1"),
        ('"v=DMARC1"', "the DMARC validator keys on v=DMARC1"),
        ('"v=DKIM1"', "the DKIM validator keys on v=DKIM1"),
        ('"+all"', "SPF +all is rejected, never published"),
        ("p=pending", "the DKIM p=pending placeholder is rejected"),
        ("rua=mailto:", "DMARC must carry a report target"),
        ("adkim=s", "DMARC must carry strict alignment"),
        ("X-Spam", "the spam half parses the X-Spam verdict headers"),
        ("Authentication-Results", "the spam half parses the auth verdicts"),
        ("_dmarc.", "the DMARC lookup targets the _dmarc.<domain> label"),
        ("._domainkey.", "the DKIM lookup targets <selector>._domainkey.<domain>"),
    ):
        (room.ok if needle in src else room.fail)(f"mail-auth smoke source: {why}")

    room.info("Check 5: mail-auth fixtures — good passes, missing DMARC bites")
    with tempfile.TemporaryDirectory(prefix="smoke-auth-fx-") as tmp:
        tmp = Path(tmp)
        good = {
            "dns": {
                "spf": ["v=spf1 ip4:195.90.216.140 ~all"],
                "dmarc": ["v=DMARC1; p=none; "
                          "rua=mailto:dmarc-report@home.opensme.graphwiz.ai; "
                          "adkim=s; aspf=s"],
                "dkim": ["v=DKIM1; k=rsa; p=" + "A" * 120],
            },
            "headers": ("Authentication-Results: mx; spf=pass; dkim=pass; "
                        "dmarc=pass header.d=home.opensme.graphwiz.ai\n"
                        "X-Spam-Status: No, score=0.2 required=5.0\n"),
        }
        (tmp / "good.json").write_text(json.dumps(good), encoding="utf-8")
        rc, out, _ = run_script(MAIL_AUTH, "--fixture", str(tmp / "good.json"))
        (room.ok if rc == 0 else room.fail)(
            f"a complete, well-formed record set passes (got rc={rc})")
        (room.ok if "DMARC ok" in out and "SPF ok" in out and "DKIM ok" in out
         else room.fail)("the pass reports all three records")
        (room.ok if "spam score 0.2" in out else room.fail)(
            "the spam half parsed the probe verdict (score 0.2 vs threshold)")

        no_dmarc = json.loads(json.dumps(good))
        no_dmarc["dns"].pop("dmarc")
        (tmp / "no-dmarc.json").write_text(json.dumps(no_dmarc), encoding="utf-8")
        rc, out, _ = run_script(MAIL_AUTH, "--fixture", str(tmp / "no-dmarc.json"))
        (room.ok if rc == 3 else room.fail)(
            f"a MISSING DMARC record goes red with exit 3 (got {rc})")
        (room.ok if "DMARC" in out and "score as spam" in out else room.fail)(
            "the missing-DMARC failure names the Junk-filing failure mode")

        plus_all = json.loads(json.dumps(good))
        plus_all["dns"]["spf"] = ["v=spf1 ip4:195.90.216.140 +all"]
        (tmp / "plus-all.json").write_text(json.dumps(plus_all), encoding="utf-8")
        rc, out, _ = run_script(MAIL_AUTH, "--fixture", str(tmp / "plus-all.json"))
        (room.ok if rc == 3 and "+all" in out else room.fail)(
            "SPF +all is rejected (the world authorized) with exit 3")

        pending = json.loads(json.dumps(good))
        pending["dns"]["dkim"] = ["v=DKIM1; k=rsa; p=pending"]
        (tmp / "pending.json").write_text(json.dumps(pending), encoding="utf-8")
        rc, out, _ = run_script(MAIL_AUTH, "--fixture", str(tmp / "pending.json"))
        (room.ok if rc == 3 and "placeholder" in out else room.fail)(
            "the DKIM p=pending placeholder is rejected with exit 3")

        spammy = json.loads(json.dumps(good))
        spammy["headers"] = ("X-Spam-Status: Yes, score=7.4 required=5.0\n"
                             "Authentication-Results: mx; spf=pass; dkim=pass; "
                             "dmarc=fail\n")
        (tmp / "spammy.json").write_text(json.dumps(spammy), encoding="utf-8")
        rc, out, _ = run_script(MAIL_AUTH, "--fixture", str(tmp / "spammy.json"))
        (room.ok if rc == 4 else room.fail)(
            f"a spammy probe verdict (score 7.4, dmarc=fail) exits 4 (got {rc})")
        (room.ok if "SPF ok" in out else room.fail)(
            "the record half stays green on a spammy verdict")

    room.info("Check 6: mail-auth --dry-run makes NO network call "
              "(dig-less PATH proof)")
    rc, out, _ = run_script(MAIL_AUTH, "--dry-run")
    (room.ok if rc == 0 else room.fail)(f"mail-auth --dry-run exits 0 (got {rc})")
    (room.ok if all(s in out for s in ("SPF", "DMARC", "DKIM", "no DNS query"))
     else room.fail)("the dry-run prints the full record set it WOULD resolve")
    rc, out, _ = run_script(MAIL_AUTH, "--selftest")
    (room.ok if rc == 0 else room.fail)(f"mail-auth --selftest passes offline "
                                        f"(got rc={rc})")
    with NoDigSandbox() as nodig:
        env = {"PATH": str(nodig), "HOME": str(ROOT)}
        rc, _, _ = run_script(MAIL_AUTH, "--dry-run", env=env)
        (room.ok if rc == 0 else room.fail)(
            f"dry-run under a dig-less PATH still exits 0 — no DNS call is "
            f"made (got rc={rc})")
        rc, _, err = run_script(MAIL_AUTH, env=env)
        (room.ok if rc == 2 else room.fail)(
            "the same dig-less PATH makes the LIVE run exit 2 (missing "
            "prerequisite) — the sandbox really removed dig "
            f"(got rc={rc})")


def check_docs(room: Result) -> None:
    """R6: runbooks documented, index intact."""
    room.info("Check 7: docs — runbooks in the two existing docs, index intact")
    paperless = read_text(PAPERLESS_DOC)
    (room.ok if "smoke-invoice-mail.sh" in paperless else room.fail)(
        "docs/paperless-intake.md documents the invoice live smoke")
    (room.ok if "5 min" in paperless or "300" in paperless else room.fail)(
        "the invoice smoke runbook carries the 5-min (300 s) SLA")
    deliverability = read_text(DELIVERABILITY_DOC)
    (room.ok if "smoke-mail-auth.sh" in deliverability else room.fail)(
        "docs/mail-deliverability.md documents the mail-auth live smoke")
    (room.ok if "spam" in deliverability.lower() else room.fail)(
        "the mail-auth runbook keeps the spam-score rationale")
    index = read_text(DOC_INDEX)
    (room.ok if "](paperless-intake.md)" in index else room.fail)(
        "docs/README.md still indexes docs/paperless-intake.md "
        "(docs-as-contract)")
    (room.ok if "](mail-deliverability.md)" in index else room.fail)(
        "docs/README.md still indexes docs/mail-deliverability.md "
        "(docs-as-contract)")


def check_wiring(room: Result) -> None:
    """R7: run.py Layer 0 + VALIDATION row + fence."""
    room.info("Check 8: wiring — run.py Layer 0, VALIDATION row + fence")
    runner = read_text(RUNNER)
    (room.ok if "tests/00-static/check_live_smokes.py" in runner else room.fail)(
        "check_live_smokes.py wired into tests/run.py Layer 0 — a dead "
        "check guards nothing")
    validation = read_text(VALIDATION)
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    (room.ok if "check_live_smokes.py" in fence else room.fail)(
        "docs/VALIDATION.md CHECK-INVENTORY fence lists check_live_smokes.py")
    (room.ok if "check_live_smokes.py" in validation
     and "smoke-invoice-mail.sh" in validation
     and "smoke-mail-auth.sh" in validation else room.fail)(
        "docs/VALIDATION.md has the live-smoke verifiers (P2-2/P3-1) table row")


def check_tooth(room: Result) -> None:
    """R8: mutation tooth (sibling pattern)."""
    room.info("Check 9: mutation tooth — removing the SLA flips this gate red")
    mutations_src = read_text(MUTATIONS)
    (room.ok if "check_live_smokes.py" in mutations_src else room.fail)(
        "a mutation tooth targets check_live_smokes.py — the SLA assertion "
        "would rot silently")
    cm = _load(MUTATIONS, "check_mutations_live_smokes")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_live_smokes.py"]
    (room.ok if len(teeth) >= 2 else room.fail)(
        "two MUTATIONS entries target check_live_smokes.py (SLA deadline + "
        "marker phrase-quote)")
    sla_tooth = [m for m in teeth
                 if m.get("file") == "scripts/smoke-invoice-mail.sh"
                 and "DEADLINE_DEFAULT=300" in m.get("old", "")]
    (room.ok if sla_tooth else room.fail)(
        "a tooth removes the 5-min SLA constant from "
        "scripts/smoke-invoice-mail.sh (DEADLINE_DEFAULT 300 → 0)")
    quote_tooth = [m for m in teeth
                   if m.get("file") == "scripts/smoke-invoice-mail.sh"
                   and "MARKER" in m.get("old", "")
                   and "BROKEN" in m.get("new", "")]
    (room.ok if quote_tooth else room.fail)(
        "a tooth unquotes the paperless marker query (phrase-quote pin)")
    rc, out, _ = run_script(INVOICE, "--selftest")
    (room.ok if rc == 0 else room.fail)(
        "sanity: the unmutated script still passes its selftest here")


def main() -> int:
    room = Result("live-smoke-verifiers")
    room.header("Layer 0: live-smoke verifiers (invoice-mail → paperless "
                "≤ 5 min, mail-auth DNS/spam-score — offline proof)")
    check_invoice(room)
    check_mail_auth(room)
    check_docs(room)
    check_wiring(room)
    check_tooth(room)
    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
