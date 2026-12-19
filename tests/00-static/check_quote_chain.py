#!/usr/bin/env python3
"""
tests/00-static/check_quote_chain.py — P2-5 quote→invoice→booking chain.

The campaign's P2-5 closes the money loop's front end: the portal
'Angebot' (quote) surface — the simple-invoice generator behind the
`invoices` router (fleet route-standin per the launch plan) — must render
its numbers in exactly Invoice Ninja's scheme, and every confirmed calrs
booking that bills a deposit must reference the customer org, so the
deposit invoice → paid → reminder e-mail flow works end-to-end through
Stalwart (P3-1 DKIM) on the P2-3 company gateway.

The contract this check pins, offline (no stack, no Ninja, no Stripe):

  1. script   — scripts/quote-invoice-chain.sh exists, is valid shell and
                carries the chain contract: the Ninja number pattern
                ($year-$counter, counter_number_padding 4, yearly reset),
                the quote-reference-on-conversion rule, the calrs
                booking→customer-org reference (client_id join key,
                booking_source calrs, deposit_invoice link), the deposit
                bounds shared with the manifest schema (1–100), the
                reminder channel (Stalwart, ladder, paid stops the ladder)
                and the Ninja REST seam (X-API-TOKEN) calrs asks for the
                deposit invoice through.
  2. offline functional — the script actually RUNS: --selftest proves the
                built-in fixture chain green and every rule group red
                (unaligned numbering, year drift, dropped quote reference,
                broken org reference, wrong booking source, deposit bounds/
                arithmetic, reminder channel, reminder-after-payment) plus
                the numbering rollover (yearly reset, 4-digit padding,
                overflow rejection); a valid chain document validates, a
                broken one exits 1 naming the broken rule; --render derives
                the next number per entity.
  3. wiring   — contracts/tiles.yml aligns the 'Angebot' surface with the
                invoice tile (same service invoiceninja-web + invoices
                router; angebot_tile/number_pattern/number_padding/
                booking_source/chain_doc pinned), docs/quote-invoice-chain.md
                documents numbering scheme, org-reference contract and the
                deposit→paid→reminder flow, and docs/README.md indexes the
                doc (docs-as-contract).

Usage:  python3 tests/00-static/check_quote_chain.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

SCRIPT = ROOT / "scripts" / "quote-invoice-chain.sh"
TILES = ROOT / "contracts" / "tiles.yml"
DOC = ROOT / "docs" / "quote-invoice-chain.md"
DOC_INDEX = ROOT / "docs" / "README.md"

RFC1918 = re.compile(
    r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b")

# The valid offline chain document (docs/quote-invoice-chain.md §Chain doc):
# Angebot 2026-0042 → Rechnung 2026-0043 (30 % deposit, sent) for the org
# the calrs booking references; reminders armed on Stalwart.
VALID_CHAIN = {
    "year": 2026,
    "quote": {"number": "2026-0042", "client_id": "Kd7",
              "total": "1190.00", "valid_until": "2026-03-15"},
    "invoice": {"number": "2026-0043", "quote_number": "2026-0042",
                "client_id": "Kd7", "total": "1190.00",
                "deposit_percentage": 30, "deposit_amount": "357.00",
                "status_id": "2", "due_date": "2026-03-01"},
    "booking": {"id": "calrs-bk-1042", "source": "calrs",
                "client_id": "Kd7", "deposit_invoice": "2026-0043",
                "event_start": "2026-03-05T10:00:00+01:00"},
    "reminders": {"channel": "stalwart", "ladder_days": [3, 7, 14],
                  "sent": []},
}


def run_script(*args, cwd):
    """Run the chain script in a throwaway dir; (rc, stdout+stderr)."""
    proc = subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True, text=True, timeout=120, cwd=str(cwd),
    )
    return proc.returncode, (proc.stdout + proc.stderr)


def main() -> int:
    room = Result("quote-invoice-chain")
    room.header(
        "Layer 0: P2-5 quote→invoice→booking chain (Angebot numbering + "
        "CalRS org reference)")

    script = SCRIPT.read_text() if SCRIPT.exists() else ""

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    check(bool(script), "scripts/quote-invoice-chain.sh exists")

    # ── 1. static contract of the chain script ───────────────────────────
    if script:
        syntax = subprocess.run(["bash", "-n", str(SCRIPT)],
                                capture_output=True, text=True, timeout=60)
        check(syntax.returncode == 0,
              "scripts/quote-invoice-chain.sh passes bash -n"
              + ("" if syntax.returncode == 0 else f": {syntax.stderr.strip()}"))

    check('NINJA_NUMBER_PATTERN = "$year-$counter"' in script,
          'the Invoice Ninja number pattern "$year-$counter" is the pinned '
          'scheme the Angebot surface renders')
    check("NINJA_COUNTER_PADDING = 4" in script,
          "counter_number_padding 4 pinned (2026-0042, not 2026-42)")
    check('NINJA_COUNTER_RESET = "yearly"' in script,
          "the counter resets with the year (2025-0099 → 2026-0001)")
    check(r'NUMBER_RE = re.compile(r"^\d{4}-\d{4}$")' in script,
          "both surfaces share one rendered number shape ^\\d{4}-\\d{4}$")
    check('"invoice", "quote_number"' in script.replace(", ", ", ")
          or '"quote_number"' in script,
          "the invoice carries the quote reference (traceable conversion)")
    check('BOOKING_SOURCE = "calrs"' in script,
          "booking_source pinned to calrs (the P2-3 provenance field)")
    check('NINJA_API_INVOICES = "/api/v1/invoices"' in script
          and 'NINJA_AUTH_HEADER = "X-API-TOKEN"' in script,
          "the deposit invoice is created through Ninja's REST seam "
          "(/api/v1/invoices, X-API-TOKEN — calrs holds no payment keys)")
    check("DEPOSIT_MIN, DEPOSIT_MAX = 1, 100" in script,
          "deposit bounds shared with the company manifest schema (1–100)")
    check('REMINDER_CHANNEL = "stalwart"' in script,
          "reminder e-mails ride Stalwart (DKIM-signed per P3-1)")
    check("REMINDER_DEFAULT_LADDER = [3, 7, 14]" in script,
          "the reminder ladder is an escalating day-offset schedule")
    check('PAID_STATUS = "4"' in script,
          "InvoiceNinja status_id 4 (paid) stops the reminder ladder")
    check(not RFC1918.search(script),
          "no RFC1918 literals in the chain script (not even in comments)")

    # ── 2. offline functional round-trip ─────────────────────────────────
    tmp = Path(tempfile.mkdtemp(prefix="quote-chain-check-"))
    try:
        rc, log = run_script("--selftest", cwd=tmp)
        check(rc == 0,
              "--selftest offline round-trip passes (fixture green, every "
              f"rule red, rollover proven) ({log.strip()[:120]})")

        good = tmp / "chain.json"
        good.write_text(json.dumps(VALID_CHAIN, ensure_ascii=False),
                        encoding="utf-8")
        rc, log = run_script("--check", str(good), cwd=tmp)
        check(rc == 0,
              f"a valid chain document validates ({log.strip()[:120]})")

        proc = subprocess.run(
            ["bash", str(SCRIPT), "--check", "-"],
            input=json.dumps(VALID_CHAIN), capture_output=True,
            text=True, timeout=120, cwd=str(tmp))
        check(proc.returncode == 0,
              "the chain document is readable from stdin (--check -)")

        broken = {
            "quote number unaligned (3-digit counter)":
                (("quote", "number"), "2026-042", "N1"),
            "invoice number year drift":
                (("invoice", "number"), "2025-0007", "N3"),
            "quote reference dropped in conversion":
                (("invoice", "quote_number"), "2026-0041", "N4"),
            "booking references another customer org":
                (("booking", "client_id"), "Kd9", "O1"),
            "booking source not calrs":
                (("booking", "source"), "wiki", "O2"),
            "deposit percentage out of the manifest bounds":
                (("invoice", "deposit_percentage"), 130, "D1"),
            "reminder mail left Stalwart":
                (("reminders", "channel"), "sendgrid", "R1"),
            "reminder sent although the deposit is paid":
                (None, "PAID", "R3"),
        }
        for label, (path, value, rule) in broken.items():
            doc = json.loads(json.dumps(VALID_CHAIN))
            if path is None:
                doc["invoice"]["status_id"] = "4"
                doc["reminders"]["sent"] = [1]
            else:
                doc[path[0]][path[1]] = value
            bad = tmp / "broken.json"
            bad.write_text(json.dumps(doc), encoding="utf-8")
            rc, log = run_script("--check", str(bad), cwd=tmp)
            check(rc == 1 and rule in log,
                  f"{label} → exit 1 naming {rule} ({log.strip()[:90]})")

        renders = [
            (("--render", "invoice", "--year", "2026",
              "--last", "2026-0041"), "2026-0042", "next within the year"),
            (("--render", "quote", "--year", "2026",
              "--last", "2025-0099"), "2026-0001", "yearly reset"),
            (("--render", "quote", "--year", "2026"), "2026-0001",
             "first number of the year"),
            (("--render", "quote", "--year", "2026",
              "--last", "2026-0007"), "2026-0008", "4-digit padding"),
        ]
        for args, want, label in renders:
            rc, log = run_script(*args, cwd=tmp)
            got = log.strip().splitlines()[-1] if log.strip() else ""
            check(rc == 0 and got == want,
                  f"--render {label} → {want} (got {got!r}, rc {rc})")
        for bad_last in ("2026-042", "2026-9999"):
            rc, log = run_script("--render", "quote", "--year", "2026",
                                 "--last", bad_last, cwd=tmp)
            check(rc == 2,
                  f"--render --last {bad_last} is a usage error (rc 2)")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    # ── 3. wiring: tiles.yml alignment + docs ─────────────────────────────
    tiles = yaml.safe_load(TILES.read_text()) if TILES.exists() else {}
    entry = next((e for e in tiles.get("catalog", [])
                  if e.get("id") == "invoice"), None)
    check(entry is not None, "contracts/tiles.yml keeps the invoice tile")
    if entry:
        check(entry.get("service") == "invoiceninja-web"
              and entry.get("router") == "invoices",
              "the Angebot surface rides the invoice tile's service/router "
              "(invoiceninja-web behind the invoices router)")
        check(entry.get("angebot_tile") == "Angebot",
              "the tile is aligned as the 'Angebot' (quote) surface "
              "(angebot_tile: Angebot — one money tile, no second portal env)")
        check(entry.get("number_pattern") == "$year-$counter"
              and int(entry.get("number_padding") or 0) == 4,
              "tiles.yml pins the Ninja numbering contract "
              "($year-$counter, padding 4)")
        check(entry.get("booking_source") == "calrs",
              "tiles.yml pins the calrs booking provenance of the chain")
        check(entry.get("chain_doc") == "docs/quote-invoice-chain.md",
              "the tile links the chain contract doc")

    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/quote-invoice-chain.md exists")
    for token, why in (
        ("$year-$counter", "the doc pins the Invoice Ninja number pattern"),
        ("counter_number_padding", "the doc documents the 4-digit padding"),
        ("yearly", "the doc documents the yearly counter reset"),
        ("Angebot", "the doc names the portal quote surface"),
        ("quote_number", "the doc documents the quote reference on "
                         "conversion"),
        ("client_id", "the doc documents the customer-org join key"),
        ("calrs", "the doc ties bookings to the customer org"),
        ("deposit_invoice", "the doc pins booking → deposit invoice "
                            "reference"),
        ("Stalwart", "the reminder e-mails ride Stalwart"),
        ("DKIM", "reminders are DKIM-signed (P3-1)"),
        ("paid", "the doc walks deposit → paid → reminder"),
        ("ladder", "the doc documents the reminder ladder"),
        ("X-API-TOKEN", "the doc names Ninja's auth seam"),
        ("--selftest", "the doc shows the offline round-trip"),
        ("docs/payments.md", "the doc links the P2-3 gateway reuse"),
        ("datev-export", "the doc links the P2-4 bookkeeping exit"),
    ):
        check(token in doc, f"docs/quote-invoice-chain.md: {why}")
    check(not RFC1918.search(doc),
          "no RFC1918 literals in the chain doc (not even in comments)")

    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("quote-invoice-chain.md" in index,
          "docs/README.md indexes docs/quote-invoice-chain.md "
          "(docs-as-contract)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
