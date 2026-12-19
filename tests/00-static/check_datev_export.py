#!/usr/bin/env python3
"""
tests/00-static/check_datev_export.py — P2-4 DATEV-CSV bookkeeping exit.

scripts/datev-export.sh is the manual-assist export path from InvoiceNinja
into the Steuerkanzlei: it maps issued invoices (live via the
/api/v1/invoices JSON, or replayed offline with --from-json) into the classic
DATEV "Buchungsstapel" CSV (Format 01/1989 — header line "DATEV-Format CSV",
41 data fields, semicolon delimiter, every field quoted, decimal COMMA,
Windows-1252/ANSI payload, CRLF, Belegdatum DDMM) and drops the paperless
journal export STUB (Buchungsjournal CSV + .metadata.json sidecar with the
gobd-10y retention record) into the paperless consume dir. The full DATEV
connector is a P6+ stretch and deliberately out of scope; the manual import
path into Kanzlei-Rechnungswesen is documented in docs/datev-export.md.

This check pins that exit statically AND offline-functionally (no stack, no
network — the exporter runs against a built-in fixture in a throwaway dir):

  1. script   — the exporter exists, is valid shell, and carries the DATEV
                contract (header, 41 fields, decimal comma, cp1252, S/H,
                BU keys, SKR03/04 accounts, placeholder Debitor range,
                read-only API headers, default status window, journal
                sidecar with the retention record).
  2. round-trip — the script actually RUNS offline: a fixture InvoiceNinja
                response is exported and the rendered CSV is parsed back;
                the header/field/amount/account/tax-key/date mapping is
                asserted per booking. Journal stub + sidecar asserted too.
  3. wiring   — services/invoice-ninja.yml points at the exporter (the
                bookkeeping exit is documented where the service lives),
                and docs/datev-export.md documents the manual import path,
                the column contract and the P6+ boundary.

Usage:  python3 tests/00-static/check_datev_export.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import csv
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

SCRIPT = ROOT / "scripts" / "datev-export.sh"
COMPOSE = ROOT / "services" / "invoice-ninja.yml"
DOC = ROOT / "docs" / "datev-export.md"

# ── offline fixture: an InvoiceNinja /api/v1/invoices response ──────────────
# 2 exportable bookings (19% paid with client object, 7% partial) + 3 that
# must be filtered out (draft, cancelled, zero amount).
FIXTURE = {
    "meta": {"pagination": {"current_page": 1, "last_page": 1, "total": 5}},
    "data": [
        {"id": "In1", "number": "2026-0042", "date": "2026-02-15",
         "amount": "1190.00", "balance": "0.00", "status_id": "4",
         "currency_id": "1", "client_id": "Kd7",
         "client": {"display_name": "Müller & Söhne GmbH", "number": "K-1042"},
         "line_items": [{"cost": "1000", "quantity": "1",
                         "tax_name1": "USt 19%", "tax_rate1": "19",
                         "tax_amount": "190.00"}]},
        {"id": "In2", "number": "2026-0043", "date": "2026-02-18",
         "amount": "107.00", "status_id": "3", "currency_id": "1",
         "client_id": "Kd9", "client": {"display_name": "Muster KG"},
         "line_items": [{"cost": "100", "quantity": "1",
                         "tax_name1": "USt 7%", "tax_rate1": "7",
                         "tax_amount": "7.00"}]},
        {"id": "In3", "number": "2026-0044", "date": "2026-02-20",
         "amount": "500.00", "status_id": "1", "currency_id": "1",
         "client_id": "Kd9", "line_items": []},
        {"id": "In4", "number": "2026-0045", "date": "2026-02-22",
         "amount": "250.00", "status_id": "5", "currency_id": "1",
         "client_id": "Kd9",
         "line_items": [{"cost": "250", "quantity": "1", "tax_rate1": "19"}]},
        {"id": "In5", "number": "2026-0046", "date": "2026-02-23",
         "amount": "0.00", "status_id": "2", "currency_id": "1",
         "client_id": "Kd9", "line_items": []},
    ],
}

RFC1918 = re.compile(
    r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b")


def run_script(*args, cwd):
    """Run scripts/datev-export.sh in a throwaway dir; (rc, stdout+stderr)."""
    proc = subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True, text=True, timeout=120, cwd=str(cwd),
    )
    return proc.returncode, (proc.stdout + proc.stderr)


def main() -> int:
    room = Result("datev-export")
    room.header("Layer 0: P2-4 DATEV-CSV bookkeeping exit (InvoiceNinja → Kanzlei)")

    script = SCRIPT.read_text() if SCRIPT.exists() else ""
    compose = COMPOSE.read_text() if COMPOSE.exists() else ""
    doc = DOC.read_text() if DOC.exists() else ""

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    check(bool(script), "scripts/datev-export.sh exists")

    # ── 1. static contract of the exporter ───────────────────────────────
    if script:
        syntax = subprocess.run(["bash", "-n", str(SCRIPT)],
                                capture_output=True, text=True, timeout=60)
        check(syntax.returncode == 0,
              "scripts/datev-export.sh passes bash -n"
              + ("" if syntax.returncode == 0 else f": {syntax.stderr.strip()}"))

    check('"DATEV-Format CSV"' in script,
          'header format name "DATEV-Format CSV" is part of the contract')
    check('"Buchungsstapel"' in script,
          'Datenart "Buchungsstapel" (Format 01/1989 classic DATEV-CSV)')
    check("FIELD_COUNT = 41" in script,
          "the classic 41-field Buchungssatz width is pinned as a constant")
    check('replace(".", ",")' in script,
          "amounts are rendered with the DATEV decimal COMMA")
    check('ENCODING = "cp1252"' in script,
          'payload encoding is DATEV "ANSI" (Windows-1252), not UTF-8')
    check('lineterminator=LINETERM' in script and '"\\r\\n"' in script,
          "CRLF line endings (Windows tooling contract)")
    check('quoting=csv.QUOTE_ALL' in script and 'delimiter=";"' in script,
          "semicolon delimiter, every field quoted (DATEV-CSV shape)")
    check('row[1] = "S"' in script,
          'Soll/Haben-Kennzeichen pinned (Debitor im Soll = "S")')
    check('BU_19 = "3"' in script and 'BU_7 = "2"' in script,
          "DATEV BU-Schlüssel mapping: 3 = USt 19 %, 2 = USt 7 %")
    check('"skr03": {"rev19": "4300", "rev7": "8300"}' in script
          and '"skr04": {"rev19": "4400", "rev7": "4300"}' in script,
          "Erlös-Gegenkonten for SKR03 (4300/8300) and SKR04 (4400/4300)")
    check('DATEV_DEBTOR_BASE", "10000"' in script and "69999" in script,
          "placeholder Debitor-Konto inside the DATEV range 10000–69999")
    check("crc32" in script,
          "the Debitor mapping is deterministic (crc32 of the client id)")
    check('"X-API-Token"' in script and '"X-Requested-With"' in script,
          "the live --api path uses the InvoiceNinja auth headers")
    check('STATUS_DEFAULT = "2,3,4"' in script,
          "default status window is sent+partial+paid (draft/cancelled/reversed never leave)")
    check('RETENTION_TAG = "gobd-10y"' in script and "retain_until" in script,
          "the journal sidecar carries the GoBD retention record (gobd-10y)")
    check('SIDECAR_SUFFIX = ".metadata.json"' in script,
          "the journal stub uses the paperless-intake sidecar convention")
    check("record_sha(" in script and "sha256:" in script,
          "the journal carries a sha256 evidence hash per source invoice")
    check("def validate(" in script,
          "the exporter parse-back-validates its own CSV before shipping")
    check(not RFC1918.search(script),
          "no RFC1918 literals in the exporter (not even in comments)")

    # ── 2. offline functional round-trip ─────────────────────────────────
    tmp = Path(tempfile.mkdtemp(prefix="datev-check-"))
    try:
        fixture = tmp / "invoices.json"
        fixture.write_text(json.dumps(FIXTURE, ensure_ascii=False),
                           encoding="utf-8")
        out_csv = tmp / "EXTF_Buchungsstapel.csv"
        rc, log = run_script("--from-json", str(fixture),
                             "--out", str(out_csv),
                             "--journal-dir", str(tmp / "consume"),
                             cwd=tmp)
        check(rc == 0, f"--from-json export exits 0 ({log.strip()[:160]})")
        if rc == 0 and out_csv.exists():
            text = out_csv.read_bytes().decode("cp1252")
            table = list(csv.reader(io.StringIO(text), delimiter=";"))
            header, rows = table[0], table[1:]
            check(header[0] == "DATEV-Format CSV"
                  and header[1] == "Buchungsstapel"
                  and header[2] == "13",
                  f"rendered header is DATEV-Format CSV/Buchungsstapel v13 "
                  f"({header[:3]})")
            check(len(rows) == 2,
                  f"draft/cancelled/zero invoices are filtered "
                  f"({len(rows)} of {len(FIXTURE['data'])} fixtures exported)")
            for line in rows:
                check(len(line) == 41,
                      "every booking line carries the 41 DATEV fields")
            if len(rows) == 2:
                first, second = rows
                check(first[0] == "1190,00" and "," in first[0]
                      and "." not in first[0],
                      f"Umsatz is the gross amount with decimal comma "
                      f"({first[0]})")
                check(first[1] == "S", "Soll/Haben-Kennzeichen = S")
                check(first[2] == "EUR", "WKZ Umsatz = EUR")
                check(first[6].isdigit() and 10000 <= int(first[6]) <= 69999,
                      f"Konto is a placeholder Debitor-Konto in 10000–69999 "
                      f"({first[6]})")
                check(first[7] == "4300" and first[8] == "3",
                      "19% booking → SKR03 Erlöse 4300 + BU-Schlüssel 3")
                check(first[9] == "1502",
                      "Belegdatum is DDMM derived from the invoice date "
                      f"({first[9]})")
                check(first[10] == "2026-0042",
                      "Belegfeld 1 carries the invoice number")
                check(first[11] == "K-1042",
                      "Belegfeld 2 carries the client number when present")
                check("2026-0042" in first[13] and "Müller" in first[13],
                      "Buchungstext references invoice + client (cp1252-safe)")
                check(second[7] == "8300" and second[8] == "2"
                      and second[0] == "107,00",
                      "7% booking → SKR03 Erlöse 8300 + BU-Schlüssel 2, "
                      "decimal comma")
                debtors = {first[6], second[6]}
                check(len(debtors) == 2,
                      "distinct clients map to distinct Debitor-Konten")

        journal = sorted((tmp / "consume").glob("buchungsjournal_*.csv"))
        check(bool(journal), "the paperless journal stub CSV is written")
        sidecars = sorted((tmp / "consume").glob("*.metadata.json"))
        check(bool(sidecars),
              "the journal stub writes a .metadata.json sidecar "
              "(paperless-intake convention)")
        if journal and sidecars:
            jrows = list(csv.reader(io.StringIO(
                journal[0].read_bytes().decode("cp1252")), delimiter=";"))
            check(jrows[0] == ["belegdatum", "belegfeld1", "konto",
                               "gegenkonto", "bu", "umsatz", "buchungstext",
                               "quelle_sha256"],
                  "journal columns mirror the DATEV booking + evidence hash")
            check(len(jrows) == 3,
                  "one journal row per exported booking")
            meta = json.loads(sidecars[0].read_text(encoding="utf-8"))
            check(meta.get("retention", {}).get("label") == "gobd-10y"
                  and str(meta.get("retention", {}).get("retain_until", ""))
                  .startswith("20"),
                  "sidecar records the gobd-10y retention + retain_until")
            check(str(meta.get("csv_sha256", "")).startswith("sha256:"),
                  "sidecar carries the sha256 of the exported DATEV CSV")
            check(meta.get("bookings") == 2
                  and meta.get("source") == "invoiceninja",
                  "sidecar records the export provenance + booking count")

        rc_bad, log_bad = run_script("--from-json", str(fixture), "--from",
                                     "2026-99-99", cwd=tmp)
        check(rc_bad == 2,
              f"an invalid --from/--to window is a usage error (exit 2, no "
              f"traceback) ({log_bad.strip()[:120]})")
        bom = tmp / "invoices-bom.json"
        bom.write_bytes(b"\xef\xbb\xbf"
                        + json.dumps(FIXTURE, ensure_ascii=False)
                        .encode("utf-8"))
        rc_bom, log_bom = run_script("--from-json", str(bom),
                                     "--out", str(tmp / "bom.csv"), cwd=tmp)
        check(rc_bom == 0,
              f"a BOM-prefixed saved API response still exports "
              f"({log_bom.strip()[:120]})")

        rc2, log2 = run_script("--selftest", cwd=tmp)
        check(rc2 == 0,
              "--selftest offline round-trip passes "
              f"({log2.strip()[:160]})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # ── 3. service-side wiring ────────────────────────────────────────────
    check(bool(compose), "services/invoice-ninja.yml exists")
    check("scripts/datev-export.sh" in compose,
          "services/invoice-ninja.yml documents the DATEV export path "
          "(the bookkeeping exit is documented where the service lives)")
    check("docs/datev-export.md" in compose,
          "the compose note links the DATEV export contract doc")

    # ── 4. manual-import documentation ────────────────────────────────────
    check(bool(doc), "docs/datev-export.md exists")
    for token, why in (
        ("Buchungsstapel", "the doc names the Datenart being imported"),
        ("DATEV-Format CSV", "the doc pins the header format name"),
        ("Belegfeld 1", "the doc documents the column contract"),
        ("BU-Schlüssel", "the doc explains the tax key column"),
        ("Gegenkonto", "the doc explains the revenue account column"),
        ("Soll/Haben", "the doc explains the S/H flag"),
        ("Komma", "the doc documents the decimal-comma rule"),
        ("cp1252", "the doc documents the Windows-1252/ANSI encoding"),
        ("Debitor", "the doc explains the placeholder Debitor mapping"),
        ("Stammdaten", "the doc ties the placeholder accounts to the "
                       "Kanzlei Stammdaten alignment"),
        ("importieren", "the doc walks the manual import path"),
        ("journal", "the doc documents the paperless journal stub"),
        ("gobd-10y", "the doc pins the GoBD retention label"),
        ("P6+", "the doc states the full-DATEV-connector boundary"),
        ("--selftest", "the doc shows the offline round-trip"),
        ("paperless-consume", "the doc names the default journal drop dir"),
    ):
        check(token in doc, f"docs/datev-export.md: {why}")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
