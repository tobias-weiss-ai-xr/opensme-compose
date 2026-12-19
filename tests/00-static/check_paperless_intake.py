#!/usr/bin/env python3
"""
tests/00-static/check_paperless_intake.py — GoBD intake loop contract (P2-2).

scripts/paperless-intake.sh is the mail→classify→consume bridge of the
incoming-invoice loop: it fetches attachments from the Stalwart INvoices
mailbox (READ-ONLY IMAP select — copy semantics, nothing deleted or flagged),
classifies them (ZUGFeRD/XRechnung CII/UBL XML parse, ZUGFeRD-in-PDF/A-3
sniff, filename/subject heuristics), writes a `.metadata.json` sidecar next
to every consumed file and drops invoice-shaped attachments into the tag
subfolder of the consume dir — where paperless
(PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS) turns the folder name into tags
(invoice + the GoBD retention label gobd-10y) on the ingested document.

This check pins that loop statically:

  1. script  — the classifier exists (CII + UBL roots, PDF sniff, hint
               heuristics), the sidecar is emitted next to the consumed
               file with the retention record, and the tag subfolder is
               env-overridable.
  2. mailbox — the READ-ONLY IMAP contract survives: select(readonly=True)
               is present and no store/expunge/flag mutation exists.
  3. consume — services/paperless.yml enables recursive consumption +
               subdir-as-tags and keeps the sidecar JSON itself out of the
               document archive (PAPERLESS_CONSUMER_IGNORE_PATTERNS).
  4. GoBD    — docs/paperless-intake.md documents the full loop
               (mail → classify → consume → archive → retention label),
               the ZUGFeRD metadata fields, the retention label and the
               manual fallback.

Usage:  python3 tests/00-static/check_paperless_intake.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

INTAKE = ROOT / "scripts" / "paperless-intake.sh"
COMPOSE = ROOT / "services" / "paperless.yml"
DOC = ROOT / "docs" / "paperless-intake.md"

# IMAP mutations the read-only contract forbids in the intake script.
FORBIDDEN_IMAP = (".store(", ".expunge(", 'uid("store"', 'uid("delete"',
                  "readonly=False")


def main() -> int:
    room = Result("paperless-intake")
    room.header("Layer 0: paperless invoice GoBD intake loop (classify → archive)")

    intake = INTAKE.read_text() if INTAKE.exists() else ""
    compose = COMPOSE.read_text() if COMPOSE.exists() else ""
    doc = DOC.read_text() if DOC.exists() else ""

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    check(bool(intake), "scripts/paperless-intake.sh exists")

    # ── 1. classification + sidecar hooks in the intake script ──────────
    check("def classify(" in intake,
          "script carries the classification step (classify())")
    check("CrossIndustryInvoice" in intake,
          "classifier parses ZUGFeRD/Factur-X/XRechnung CII (CrossIndustryInvoice root)")
    check('"Invoice-2"' in intake or "Invoice-2" in intake,
          "classifier parses XRechnung UBL (OASIS Invoice-2 root)")
    check("pdf-zugferd" in intake and "factur-x" in intake.lower(),
          "classifier sniffs ZUGFeRD-in-PDF/A-3 (factur-x embedded-file marker)")
    check("INVOICE_HINT_RE" in intake,
          "filename/subject heuristic tier exists (INVOICE_HINT_RE)")
    check('SIDECAR_SUFFIX = ".metadata.json"' in intake
          and "write_sidecar(" in intake,
          "a .metadata.json sidecar is emitted next to every consumed file")
    for field in ("vendor", "number", "date", "amount", "currency"):
        check(f'"{field}"' in intake.split("def classify(")[-1],
              f"classification metadata carries the ZUGFeRD field '{field}'")
    check('RETENTION_TAG = "gobd-10y"' in intake and "RETENTION_YEARS = 10" in intake,
          "GoBD retention label gobd-10y (10 years) is part of the classification")
    check("retain_until" in intake,
          "sidecar records the computed retain_until date")
    check('"sha256": sha' in intake and "os.replace(tmp, final + SIDECAR_SUFFIX)" in intake,
          "sidecar records the SHA-256 evidence and is written atomically")
    check("PAPERLESS_INTAKE_INVOICE_TAG" in intake,
          "tag subfolder is env-overridable (PAPERLESS_INTAKE_INVOICE_TAG)")
    check("os.makedirs(target_dir" in intake,
          "invoice drops land in the tag subfolder (SUBDIRS_AS_TAGS contract)")

    # ── 2. READ-ONLY IMAP contract (copy semantics) ──────────────────────
    check("m.select(mailbox, readonly=True)" in intake,
          "mailbox is selected READ-ONLY (copy semantics by construction)")
    check("READ-ONLY" in intake,
          "the read-only mailbox contract is documented in the script itself")
    bad = [b for b in FORBIDDEN_IMAP if b in intake]
    check(not bad,
          f"no mailbox mutation in the intake script (store/expunge/flags): "
          f"{bad or 'none found'}")

    # ── 3. consume-side wiring in services/paperless.yml ─────────────────
    check(bool(compose), "services/paperless.yml exists")
    check("PAPERLESS_CONSUMER_RECURSIVE" in compose,
          "consumer walks the consume dir recursively (PAPERLESS_CONSUMER_RECURSIVE)")
    check("PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS" in compose,
          "consume subfolders become document tags (PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS)")
    check("[.]metadata[.]json$" in compose,
          "the sidecar JSON is excluded from ingestion (PAPERLESS_CONSUMER_IGNORE_PATTERNS)")
    check("scripts/paperless-intake.sh" in compose,
          "the consume knobs reference the intake loop they exist for")

    # ── 4. GoBD loop documentation ───────────────────────────────────────
    check(bool(doc), "docs/paperless-intake.md exists")
    for token, why in (
        ("classify", "the doc walks the classify stage"),
        ("consume", "the doc walks the consume stage"),
        ("archive", "the doc walks the archive stage"),
        ("retention", "the doc documents the retention label stage"),
        ("gobd-10y", "the doc pins the gobd-10y retention label"),
        (".metadata.json", "the doc documents the sidecar metadata JSON"),
        ("PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS", "the doc explains the tagging mechanism"),
        ("fallback", "the doc documents the manual fallback"),
        ("GrandTotalAmount", "the doc maps the CII amount field"),
        ("PayableAmount", "the doc maps the UBL amount field"),
    ):
        check(token in doc, f"docs/paperless-intake.md: {why}")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
