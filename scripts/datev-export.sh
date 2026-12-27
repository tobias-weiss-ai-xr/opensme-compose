#!/usr/bin/env bash
# datev-export.sh — P2-4 bookkeeping exit: InvoiceNinja → DATEV-CSV
#                    (+ paperless journal export stub).
#
# WHY: the money loop ends in the Steuerkanzlei. German SMEs hand their
#      bookkeeping to a tax advisor working in DATEV (Kanzlei-Rechnungswesen
#      / DATEV Unternehmen online). The full DATEV connector (Rechnungswesen
#      API, OAuth, automatic posting) is a P6+ stretch — deliberately OUT of
#      scope here. What P2-4 ships is the documented MANUAL-ASSIST exit:
#
#        InvoiceNinja ──(API / JSON)──> scripts/datev-export.sh
#                                          ├─> EXTF_Buchungsstapel_*.csv
#                                          │    (DATEV "Buchungsstapel",
#                                          │     Format 01/1989 — the classic
#                                          │     DATEV-CSV the Kanzlei imports)
#                                          └─> buchungsjournal_*.csv +
#                                              .metadata.json sidecar
#                                              (paperless journal export STUB —
#                                              dropped into the paperless
#                                              consume dir so the GoBD archive
#                                              loop files the journal too)
#
#      The script is a documented manual-assist exporter, not a service: no
#      container runs it. Booking data is mapped from InvoiceNinja's
#      /api/v1/invoices JSON (fetched live with --api, or replayed offline
#      from a saved response with --from-json) into the classic DATEV
#      "Buchungsstapel" CSV: header line "DATEV-Format CSV", 41 data fields,
#      semicolon-separated, every field quoted, decimal COMMA, Windows-1252
#      (ANSI) encoding, CRLF line endings, Belegdatum as DDMM.
#
# Usage:
#   ./scripts/datev-export.sh --api                       # live export (needs token)
#   ./scripts/datev-export.sh --from-json invoices.json   # offline replay
#   cat invoices.json | ./scripts/datev-export.sh --from-json -
#   ./scripts/datev-export.sh --from-json invoices.json \
#        --out ./datev/EXTF_Buchungsstapel.csv \
#        --journal-dir ./services/paperless-consume       # + journal stub
#   ./scripts/datev-export.sh --selftest                  # offline round-trip
#
# Options:
#   --from-json FILE   InvoiceNinja /api/v1/invoices response ('-' = stdin);
#                      offline mode — the only path the static check exercises
#   --api              fetch issued invoices from the running stack instead
#   --out FILE         DATEV CSV target
#                      (default: ./datev/EXTF_Buchungsstapel_<stamp>.csv)
#   --journal-dir DIR  ALSO write the paperless journal stub (CSV + sidecar)
#                      into DIR (unset by default: no journal export)
#   --status LIST      InvoiceNinja status_ids to export (default "2,3,4" =
#                      sent + partial + paid; drafts 1, cancelled 5 and
#                      reversed 6 never leave the stack)
#   --from/--to DATE   YYYY-MM-DD window on the invoice date; also fills the
#                      Stapel header (Datum von/bis)
#   --skr03|--skr04    chart of accounts for the Erlös-Konten (default skr03)
#   --selftest         built-in offline round-trip (fixture → CSV → parse-back)
#
# Configuration (env, with defaults):
#   INVOICENINJA_URL          invoices vhost of this deployment (for --api)
#   INVOICENINJA_API_TOKEN    InvoiceNinja API token (for --api; UI →
#                             Settings → Account Management → API Tokens)
#   DATEV_SKR                 skr03 | skr04 (default skr03; --skr04 also works)
#   DATEV_REVENUE_ACCOUNT     override the Erlös-Gegenkonto for tax rates that
#                             are neither 19% nor 7% (default: the SKR 19% one)
#   DATEV_DEBTOR_BASE         first Debitor-Konto of the placeholder range
#                             (default 10000; DATEV Debitoren span 10000–69999)
#   DATEV_EUR_CURRENCY_IDS    optional InvoiceNinja currency_id allowlist
#                             (comma list). Unset = no currency filter: the
#                             stack books in EUR (company default), the WKZ
#                             column is pinned to EUR, and multi-currency
#                             exports stay out of scope (P6+). Set it once
#                             you know your currencies-table EUR id to make
#                             non-EUR invoices fail loudly instead of silently
#                             mis-posting.
#
# The Debitor-Konto is a DETERMINISTIC PLACEHOLDER derived from the
# InvoiceNinja client id (crc32 → 10000..69999). The mapping is stable, so the
# same client always lands on the same account; the Kanzlei aligns those
# numbers with the DATEV Stammdaten (Debitor) once at the manual import —
# see docs/datev-export.md.
#
# Exit codes: 0 ok · 2 usage/config · 3 fetch/parse failure · 4 validation
set -euo pipefail

# (repo root intentionally not needed — the script is path-independent and
# reads only its arguments + stdin)

# The whole mapping lives in one stdlib-only python program (no jq, no DATEV
# SDK, no third-party dependency — the repo baseline is bash + python3).
# Passed as -c so stdin stays free for `--from-json -`.
DATEV_PY="$(cat <<'DATEV_PY_EOF'
import argparse
import csv
import datetime
import hashlib
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
import zlib

# ── DATEV "Buchungsstapel" contract (Format 01/1989, classic DATEV-CSV) ─────
# Header line: format name, Datenart, version, Sachkontenlänge, …, Stapel
# window. Data lines: the classic 41-field Buchungssatz. Semicolon delimiter,
# every field quoted, decimal comma, Windows-1252 (ANSI) payload, CRLF.
HEADER_FORMAT = "DATEV-Format CSV"
HEADER_DATENART = "Buchungsstapel"
HEADER_VERSION = "13"           # Version des Formatnamens (Buchungsstapel)
SACHKONTENLAENGE = "4"          # 4-stellige Sachkonten (SKR03/04)
CURRENCY = "EUR"                # the stack books in EUR (WKZ column pinned)
FIELD_COUNT = 41                # classic Buchungssatz field count
ENCODING = "cp1252"             # DATEV "ANSI" — the classic import is NOT UTF-8
LINETERM = "\r\n"

BU_19 = "3"                     # DATEV BU-Schlüssel: 3 = Umsatzsteuer 19 %
BU_7 = "2"                      #                          2 = Umsatzsteuer 7 %
SKR_ACCOUNTS = {
    "skr03": {"rev19": "4300", "rev7": "8300"},   # Erlöse 19% / 7% Vorsteuerabzug
    "skr04": {"rev19": "4400", "rev7": "4300"},
}
DEBTOR_BASE = int(os.environ.get("DATEV_DEBTOR_BASE", "10000"))
DEBTOR_SPAN = 60000             # DATEV Debitor-Kontenrahmen 10000–69999
EUR_IDS = {s.strip() for s in
           os.environ.get("DATEV_EUR_CURRENCY_IDS", "").split(",")
           if s.strip()}

STATUS_DEFAULT = "2,3,4"        # sent + partial + paid
STATUS_LABELS = {"1": "draft", "2": "sent", "3": "partial", "4": "paid",
                 "5": "cancelled", "6": "reversed"}
TEXT_MAX = 60                   # DATEV Buchungstext width
SIDECAR_SUFFIX = ".metadata.json"
RETENTION_TAG = "gobd-10y"      # same GoBD retention label as paperless-intake
RETENTION_YEARS = 10
JOURNAL_COLUMNS = ["belegdatum", "belegfeld1", "konto", "gegenkonto", "bu",
                   "umsatz", "buchungstext", "quelle_sha256"]


def die(code, msg):
    print(f"datev-export: {msg}", file=sys.stderr)
    sys.exit(code)


def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="datev-export.sh",
        description="InvoiceNinja → DATEV Buchungsstapel CSV + paperless "
                    "journal stub (P2-4 bookkeeping exit, manual import)")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--from-json", metavar="FILE",
                     help="InvoiceNinja /api/v1/invoices JSON ('-' = stdin)")
    src.add_argument("--api", action="store_true",
                     help="fetch issued invoices from the running stack")
    src.add_argument("--selftest", action="store_true",
                     help="offline round-trip against a built-in fixture")
    p.add_argument("--out", metavar="FILE", default=None,
                   help="DATEV CSV target "
                        "(default ./datev/EXTF_Buchungsstapel_<stamp>.csv)")
    p.add_argument("--journal-dir", metavar="DIR", default=None,
                   help="also write the paperless journal stub (CSV + sidecar)")
    p.add_argument("--status", metavar="LIST", default=STATUS_DEFAULT,
                   help="status_ids to export (default %(default)s)")
    p.add_argument("--from", dest="date_from", metavar="YYYY-MM-DD",
                   default=None)
    p.add_argument("--to", dest="date_to", metavar="YYYY-MM-DD", default=None)
    p.add_argument("--skr03", action="store_true", default=True)
    p.add_argument("--skr04", dest="skr03", action="store_false")
    args = p.parse_args(argv)
    if not (args.from_json or args.api or args.selftest):
        p.print_usage(sys.stderr)
        die(2, "choose a source: --from-json FILE, --api or --selftest")
    return args


# ── source ───────────────────────────────────────────────────────────────────
def payload_list(payload):
    """InvoiceNinja wraps collections in {"data": [...], "meta": …}."""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):          # single-invoice show response
            return [data]
        if isinstance(data, list):
            return data
        die(3, "JSON has no 'data' invoice collection — is this a "
               "/api/v1/invoices response?")
    if isinstance(payload, list):
        return payload
    die(3, "unsupported JSON shape (need the /api/v1/invoices response)")


def load_from_json(path):
    try:
        # utf-8-sig: tolerate a BOM from Windows-exported/saved API responses
        raw = sys.stdin.read() if path == "-" else open(
            path, encoding="utf-8-sig").read()
    except OSError as e:
        die(3, f"cannot read {path}: {e}")
    try:
        return payload_list(json.loads(raw))
    except json.JSONDecodeError as e:
        die(3, f"{path} is not valid JSON: {e}")


def load_from_api():
    base = os.environ.get("INVOICENINJA_URL", "").rstrip("/")
    token = os.environ.get("INVOICENINJA_API_TOKEN", "")
    if not base or not token:
        die(2, "--api needs INVOICENINJA_URL and INVOICENINJA_API_TOKEN "
               "(InvoiceNinja UI → Settings → Account Management)")
    invoices, page = [], 1
    while True:
        req = urllib.request.Request(
            f"{base}/api/v1/invoices?per_page=100&page={page}",
            headers={"X-API-Token": token,
                     "X-Requested-With": "XMLHttpRequest",
                     "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.load(resp)
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            die(3, f"API fetch failed ({base}): {e}")
        invoices += payload_list(payload)
        pagination = ((payload.get("meta") or {}).get("pagination") or {})
        last = int(pagination.get("last_page") or 1)
        if page >= last:
            return invoices
        page += 1


# ── mapping InvoiceNinja invoice → DATEV Buchungssatz ────────────────────────
def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def client_name(inv):
    client = inv.get("client") or {}
    for key in ("display_name", "name", "company1"):
        if client.get(key):
            return str(client[key])
    return f"Kunde {inv.get('client_id') or 'unbekannt'}"


def debtor_account(inv):
    """Deterministic placeholder Debitor-Konto out of the DATEV range.

    DATEV personal accounts span 10000–69999 (Debitoren). The crc32 of the
    InvoiceNinja client id is stable, so a client always maps to the same
    account — the Kanzlei aligns these numbers with the DATEV Stammdaten
    once during the manual import (docs/datev-export.md).
    """
    seed = str(inv.get("client_id") or client_name(inv))
    crc = zlib.crc32(seed.encode("utf-8")) & 0xFFFFFFFF
    return str(DEBTOR_BASE + (crc % DEBTOR_SPAN))


def revenue_for(inv, skr):
    """(BU-Schlüssel, Gegenkonto, Zusatz) from the line-item tax rates.

    Bruttomethode: the GROSS amount goes onto the Debitor against the Erlös-
    Konto; the BU-Schlüssel makes Kanzlei-Rechnungswesen book the tax
    automatically. 19% → BU 3, 7% → BU 2, anything else → no BU key and a
    'STEUER PRUEFEN' marker in the Buchungstext (manual review).
    """
    rates = []
    for item in inv.get("line_items") or []:
        for key in ("tax_rate1", "tax_rate2", "tax_rate3"):
            rate = _f(item.get(key))
            if rate:
                rates.append(rate)
    accounts = SKR_ACCOUNTS[skr]
    override = os.environ.get("DATEV_REVENUE_ACCOUNT", "")
    if any(abs(r - 19.0) < 0.005 for r in rates):
        return BU_19, override or accounts["rev19"], ""
    if any(abs(r - 7.0) < 0.005 for r in rates):
        return BU_7, override or accounts["rev7"], ""
    return "", override or accounts["rev19"], " [STEUER PRUEFEN]"


def _iso(inv):
    """invoice issue date (InvoiceNinja 'date') as datetime.date or None."""
    raw = str(inv.get("date") or "").strip()
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        return None


def select(invoices, statuses, date_from, date_to):
    """Exportable invoices: dated, amount > 0, in the status/currency window."""
    keep, skipped = [], []
    for inv in invoices:
        num = str(inv.get("number") or f"oid-{inv.get('id', '?')}")
        why = None
        if str(inv.get("status_id")) not in statuses:
            why = ("status " + STATUS_LABELS.get(str(inv.get("status_id")),
                                                 str(inv.get("status_id"))))
        elif (_f(inv.get("amount")) or 0.0) <= 0.0:
            why = "zero amount"
        elif _iso(inv) is None:
            why = "no/invalid invoice date"
        elif EUR_IDS and str(inv.get("currency_id")) not in EUR_IDS:
            why = "non-EUR currency_id"
        elif date_from and _iso(inv) < date_from:
            why = "before --from"
        elif date_to and _iso(inv) > date_to:
            why = "after --to"
        if why:
            skipped.append(f"{num}: {why}")
        else:
            keep.append(inv)
    keep.sort(key=lambda i: (_iso(i), str(i.get("number") or "")))
    return keep, skipped


def booking_row(inv, skr):
    """One classic 41-field DATEV Buchungssatz (strings, quoted later).

      1 Umsatz (ohne S/H-Kz)   2 Soll/Haben-Kz  3 WKZ        4 Kurs
      5 Basis-Umsatz           6 WKZ Basis      7 Konto      8 Gegenkonto
      9 BU-Schlüssel          10 Belegdatum    11 Belegfeld 1
     12 Belegfeld 2           13 Skonto        14 Buchungstext
     15 Postensperre … 20 Beleglink, 21–36 Beleginfo Art/Inhalt 1–8,
     37 KOST1, 38 KOST2, 39 KOST-Menge, 40 EU-Mitgliedstaat u. UStID,
     41 EU-Steuersatz
    """
    gross = _f(inv.get("amount"))
    dec = f"{gross:.2f}".replace(".", ",")     # DATEV wants decimal COMMA
    d = _iso(inv)
    bu, gegenkonto, taxmark = revenue_for(inv, skr)
    text = f"Rechnung {inv.get('number')} {client_name(inv)}{taxmark}"
    row = [""] * FIELD_COUNT
    row[0] = dec                    # 1 Umsatz (Brutto)
    row[1] = "S"                    # 2 Soll/Haben: Debitor im Soll
    row[2] = CURRENCY               # 3 WKZ Umsatz
    row[6] = debtor_account(inv)    # 7 Konto (Debitor, placeholder range)
    row[7] = gegenkonto             # 8 Gegenkonto (Erlös, SKR03/04)
    row[8] = bu                     # 9 BU-Schlüssel (3=19%, 2=7%)
    row[9] = d.strftime("%d%m")     # 10 Belegdatum (DDMM only)
    row[10] = str(inv.get("number") or "")          # 11 Belegfeld 1
    row[11] = str((inv.get("client") or {}).get("number") or "")  # 12 Belegfeld 2
    row[13] = text[:TEXT_MAX]       # 14 Buchungstext
    return row


def header_row(date_from, date_to, produced):
    """26-field DATEV export header (fields beyond 10 stay empty)."""
    row = [""] * 26
    row[0] = HEADER_FORMAT
    row[1] = HEADER_DATENART
    row[2] = HEADER_VERSION
    row[3] = produced.strftime("%d.%m.%Y")   # erzeugt am
    row[4] = SACHKONTENLAENGE
    row[5] = "openSME Buchungsstapel"        # Bezeichnung
    row[7] = CURRENCY                        # Buchungswährung (BW)
    row[8] = date_from.strftime("%Y%m%d") if date_from else ""
    row[9] = date_to.strftime("%Y%m%d") if date_to else ""
    return row


def render_csv(header, rows):
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_ALL,
                        lineterminator=LINETERM)
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    # DATEV "ANSI": Windows-1252. Unmappable glyphs (emoji in notes) become
    # '?' instead of killing the whole export.
    return buf.getvalue().encode(ENCODING, errors="replace")


def validate(data, expected_rows):
    """Parse-back gate: the exporter only ships what it can re-read."""
    text = data.decode(ENCODING)
    table = list(csv.reader(io.StringIO(text), delimiter=";"))
    if not table:
        die(4, "rendered CSV is empty")
    head, body = table[0], table[1:]
    if head[0] != HEADER_FORMAT or head[1] != HEADER_DATENART:
        die(4, f"header is not {HEADER_FORMAT}/{HEADER_DATENART}: {head[:3]}")
    if len(body) != expected_rows:
        die(4, f"expected {expected_rows} booking line(s), rendered {len(body)}")
    for line in body:
        if len(line) != FIELD_COUNT:
            die(4, f"booking line has {len(line)} fields, expected {FIELD_COUNT}")
        if not re.fullmatch(r"[0-9]+,[0-9]{2}", line[0]):
            die(4, f"Umsatz is not a decimal-comma amount: {line[0]!r}")
        if line[1] not in ("S", "H"):
            die(4, f"Soll/Haben-Kennzeichen must be S or H: {line[1]!r}")
        if not line[6] or not line[7]:
            die(4, "Konto and Gegenkonto must both be set")
        if not re.fullmatch(r"[0-9]{4}", line[9]):
            die(4, f"Belegdatum must be DDMM: {line[9]!r}")
        if not line[10]:
            die(4, "Belegfeld 1 (Rechnungsnummer) must be set")
    return len(body)


def record_sha(inv):
    """Evidence hash of the source invoice record (GoBD journal sidecar)."""
    canonical = json.dumps(inv, sort_keys=True, ensure_ascii=True)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_journal(journal_dir, rows, invoices, produced, csv_name, csv_text):
    """Paperless journal export STUB (P2-4).

    Writes the Buchungsjournal as CSV plus a `.metadata.json` sidecar (same
    convention as scripts/paperless-intake.sh: paperless keeps the sidecar
    out of the archive via PAPERLESS_CONSUMER_IGNORE_PATTERNS; the retention
    record is the GoBD label). A STUB on purpose: wiring the journal into
    the paperless tagging/correspondent pipeline is P6+ work — for now the
    files simply land in the consume dir so the GoBD archive picks them up
    like any other consumed document.
    """
    os.makedirs(journal_dir, exist_ok=True)
    stamp = produced.strftime("%Y%m%d-%H%M%S")
    journal_path = os.path.join(journal_dir, f"buchungsjournal_{stamp}.csv")
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_ALL,
                        lineterminator=LINETERM)
    writer.writerow(JOURNAL_COLUMNS)
    for inv, row in zip(invoices, rows):
        writer.writerow([row[9], row[10], row[6], row[7], row[8],
                         row[0], row[13], record_sha(inv)])
    payload = buf.getvalue().encode(ENCODING, errors="replace")
    with open(journal_path, "wb") as fh:
        fh.write(payload)
    sidecar = {
        "export": "datev-buchungsstapel",
        "generated": produced.isoformat(),
        "source": "invoiceninja",
        "csv": csv_name,
        "csv_sha256": "sha256:" + hashlib.sha256(
            csv_text.encode("utf-8")).hexdigest(),
        "bookings": len(rows),
        "retention": {"label": RETENTION_TAG, "years": RETENTION_YEARS,
                      "retain_until": f"{produced.year + RETENTION_YEARS}"
                                      f"{produced.strftime('-%m-%d')}"},
        "note": "paperless journal export stub — full DATEV connector is P6+",
    }
    with open(journal_path + SIDECAR_SUFFIX, "w", encoding="utf-8") as fh:
        json.dump(sidecar, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return journal_path, sidecar


# ── built-in offline fixture (--selftest) ────────────────────────────────────
SELFTEST_FIXTURE = {
    "data": [
        {"id": "fixture1", "number": "2026-0011", "date": "2026-02-15",
         "amount": "238.00", "balance": "0.00", "status_id": "4",
         "currency_id": "1", "client_id": "cliA",
         "client": {"display_name": "Beispielbau GmbH", "number": "K-0007"},
         "line_items": [{"cost": "200", "quantity": "1",
                         "tax_name1": "USt 19%", "tax_rate1": "19",
                         "tax_amount": "38.00"}]},
        {"id": "fixture2", "number": "2026-0012", "date": "2026-02-20",
         "amount": "107.00", "status_id": "2", "currency_id": "1",
         "client_id": "cliB", "client": {"display_name": "Muster KG"},
         "line_items": [{"cost": "100", "quantity": "1",
                         "tax_name1": "USt 7%", "tax_rate1": "7",
                         "tax_amount": "7.00"}]},
        {"id": "fixture3", "number": "2026-0013", "date": "2026-02-21",
         "amount": "0.00", "status_id": "1", "currency_id": "1",
         "client_id": "cliB", "line_items": []},
    ]
}


def selftest():
    """Offline round-trip: fixture → CSV → parse-back → assertions."""
    import tempfile
    produced = datetime.datetime(2026, 3, 2, 9, 0, 0)
    invoices, _ = select(payload_list(SELFTEST_FIXTURE), {"2", "3", "4"},
                         None, None)
    if len(invoices) != 2:
        die(4, f"selftest filter kept {len(invoices)} invoices, expected 2")
    rows = [booking_row(inv, "skr03") for inv in invoices]
    data = render_csv(header_row(None, None, produced), rows)
    n = validate(data, 2)
    table = list(csv.reader(io.StringIO(data.decode(ENCODING)),
                            delimiter=";"))
    first, second = table[1], table[2]
    assert first[0] == "238,00" and first[1] == "S", first[:3]
    assert first[8] == BU_19 and first[7] == "4300", first[7:10]
    assert first[9] == "1502" and first[10] == "2026-0011", first[9:12]
    assert second[0] == "107,00" and second[8] == BU_7 \
        and second[7] == "8300", second[:9]
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "EXTF_Buchungsstapel_selftest.csv")
        with open(out, "wb") as fh:
            fh.write(data)
        jpath, sidecar = write_journal(tmp, rows, invoices, produced,
                                       os.path.basename(out), data.decode(ENCODING))
        with open(jpath, encoding=ENCODING) as fh:
            jrow = next(csv.reader(fh, delimiter=";"))
        assert jrow == JOURNAL_COLUMNS, jrow
        meta = json.load(open(jpath + SIDECAR_SUFFIX, encoding="utf-8"))
        assert meta["retention"]["label"] == RETENTION_TAG \
            and meta["bookings"] == 2, meta
    print(f"datev-export: selftest OK — {n} Buchungssatz/Buchungssätze, "
          f"header {HEADER_FORMAT}/{HEADER_DATENART} v{HEADER_VERSION}, "
          f"journal sidecar {RETENTION_TAG}")


def main(argv):
    args = parse_args(argv)
    if args.selftest:
        selftest()
        return 0
    skr = "skr03" if args.skr03 else "skr04"
    invoices = (load_from_json(args.from_json) if args.from_json
                else load_from_api())
    statuses = {s.strip() for s in args.status.split(",") if s.strip()}
    try:
        window_from = (datetime.date.fromisoformat(args.date_from)
                       if args.date_from else None)
        window_to = (datetime.date.fromisoformat(args.date_to)
                     if args.date_to else None)
    except ValueError as e:
        die(2, f"--from/--to need YYYY-MM-DD: {e}")
    keep, skipped = select(invoices, statuses, window_from, window_to)
    if not keep:
        die(3, "nothing to export — every invoice was filtered out: "
               + ("; ".join(skipped) or "empty source"))
    produced = datetime.datetime.now()
    rows = [booking_row(inv, skr) for inv in keep]
    data = render_csv(header_row(window_from, window_to, produced), rows)
    count = validate(data, len(rows))

    out = args.out or os.path.join(
        "datev",
        f"EXTF_Buchungsstapel_{produced.strftime('%Y%m%d-%H%M%S')}.csv")
    out_dir = os.path.dirname(os.path.abspath(out))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(out, "wb") as fh:
        fh.write(data)

    journal_note = ""
    if args.journal_dir:
        jpath, sidecar = write_journal(args.journal_dir, rows, keep,
                                       produced, os.path.basename(out),
                                       data.decode(ENCODING))
        journal_note = (f" | Journal-Stub → {jpath} (+{SIDECAR_SUFFIX}, "
                        f"{sidecar['retention']['label']})")
    total = sum(_f(i.get("amount")) or 0.0 for i in keep)
    print(f"datev-export: {count} Buchungssatz/Buchungssätze → {out} "
          f"(SKR {'03' if skr == 'skr03' else '04'}, "
          f"{total:.2f} {CURRENCY}, "
          f"{len(skipped)} übersprungen){journal_note}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
DATEV_PY_EOF
)"

exec python3 -c "$DATEV_PY" "$@"
