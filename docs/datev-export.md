<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# DATEV export — the bookkeeping exit (P2-4)

How an issued InvoiceNinja invoice becomes a booking in the Steuerkanzlei —
as a classic DATEV-CSV the bookkeeper imports by hand, plus a paperless
journal export stub for the GoBD archive.

The **full DATEV connector** (Rechnungswesen/OAuth API, automatic posting,
online return file) is a **P6+ stretch and deliberately out of scope** here.
P2-4 closes the bookkeeping exit with a documented *manual-assist* path:

```
 InvoiceNinja                  scripts/datev-export.sh              Steuerkanzlei
┌────────────────┐   JSON    ┌────────────────────────┐  manual  ┌──────────────┐
│ /api/v1/       ├──────────>│ map → DATEV            │  import  │ Kanzlei-     │
│ invoices       │  --api    │ "Buchungsstapel" CSV   ├─────────>│ Rechnungs-   │
│ (status 2/3/4) │  or       │ EXTF_Buchungsstapel_*  │  (P2-4)  │ wesen / DATEV│
└────────────────┘  --from-  ├────────────────────────┘          │ Unternehmen  │
                             │ journal stub (P6+ wiring)         │ online       │
       paperless consume <───┤ buchungsjournal_*.csv             └──────────────┘
       (GoBD archive loop)   └─ + .metadata.json sidecar (gobd-10y)
```

Pieces:

| Stage | Where | Contract |
|---|---|---|
| source | InvoiceNinja `/api/v1/invoices` (live via `--api`, or a saved response replayed with `--from-json`) | only *issued* invoices: status `2,3,4` (sent + partial + paid) by default; drafts (1), cancelled (5), reversed (6) and zero amounts never leave the stack |
| map | `scripts/datev-export.sh` (embedded stdlib Python — no jq, no DATEV SDK) | DATEV **Buchungsstapel** CSV, Format 01/1989 — see the column contract below |
| import | manual: DATEV Kanzlei-Rechnungswesen / DATEV Unternehmen online (or any tool that reads DATEV-CSV) | the bookkeeper imports the Stapel; §4 walks the path |
| journal | paperless consume dir (`./services/paperless-consume`) | journal CSV + `.metadata.json` sidecar with the `gobd-10y` retention record — a **stub**: the full paperless wiring is P6+ |

## 1. Getting the source data

```sh
# live: pull everything issued from the running stack
export INVOICENINJA_URL="https://invoices.<OPENSME_DOMAIN>"
export INVOICENINJA_API_TOKEN="<token from InvoiceNinja → Settings → Account Management>"
./scripts/datev-export.sh --api --out ./datev/EXTF_Buchungsstapel.csv

# offline: replay a saved API response (also how CI exercises the mapping)
curl -sH "X-API-Token: $INVOICENINJA_API_TOKEN" \
     -H "X-Requested-With: XMLHttpRequest" \
     "$INVOICENINJA_URL/api/v1/invoices?per_page=100" > invoices.json
./scripts/datev-export.sh --from-json invoices.json \
    --out ./datev/EXTF_Buchungsstapel.csv

# offline round-trip without any fixture file
./scripts/datev-export.sh --selftest
```

Useful options: `--from`/`--to YYYY-MM-DD` (invoice-date window; also fills
the Stapel header Datum von/bis), `--status` (override the `2,3,4` window),
`--skr04` (chart of accounts), `--journal-dir` (enable the journal stub).

## 2. The DATEV-CSV column contract

The exporter renders the **classic DATEV "Buchungsstapel"** (DATEV-Format
CSV, Format 01/1989 — the shape every Kanzlei-Rechnungswesen import and most
German tax tools understand). Non-negotiable formatting rules:

- Header line format name **`DATEV-Format CSV`**, Datenart **`Buchungsstapel`**,
  Version `13`, Sachkontenlänge `4`.
- Semicolon (`;`) delimiter, **every field quoted**.
- Amounts with **decimal Komma** (`1190,00`), never a dot.
- Encoding **cp1252** (DATEV "ANSI"/Windows-1252), **not** UTF-8.
- CRLF line endings.
- `Belegdatum` carries **DDMM only** — the year comes from the Stapel window
  in the header (Datum von/bis).

Header line (26 fields, 11–26 empty):

| # | Field | Value |
|---|---|---|
| 1 | Formatname | `DATEV-Format CSV` |
| 2 | Datenart | `Buchungsstapel` |
| 3 | Version des Formatnamens | `13` |
| 4 | Erzeugt am | `TT.MM.JJJJ` |
| 5 | Sachkontenlänge | `4` |
| 6 | Bezeichnung | `openSME Buchungsstapel` |
| 7 | Diktat-/Gruppenkennzeichen | *(empty)* |
| 8 | Buchungswährung (BW) | `EUR` |
| 9–10 | Datum von/bis | `JJJJMMTT` (from `--from`/`--to`, else empty) |

Data line — the classic 41-field Buchungssatz (fields the exporter fills;
everything else stays empty):

| # | Field | Content |
|---|---|---|
| 1 | Umsatz (ohne Soll/Haben-Kz) | gross invoice amount, decimal Komma |
| 2 | Soll/Haben-Kennzeichen | `S` — the Debitor sits in the Soll |
| 3 | WKZ Umsatz | `EUR` (the stack books in EUR; multi-currency is out of scope) |
| 4–6 | Kurs / Basis-Umsatz / WKZ Basis | *(empty)* |
| 7 | Konto | placeholder Debitor-Konto (see §3) |
| 8 | Gegenkonto | Erlös-Konto: SKR03 `4300` / SKR04 `4400` for 19 %, SKR03 `8300` / SKR04 `4300` for 7 % |
| 9 | BU-Schlüssel | `3` = USt 19 %, `2` = USt 7 %; empty + `STEUER PRUEFEN` marker in the text for any other rate |
| 10 | Belegdatum | `DDMM` from the invoice date |
| 11 | Belegfeld 1 | invoice number |
| 12 | Belegfeld 2 | client number (when the client object carries one) |
| 13 | Skonto | *(empty)* |
| 14 | Buchungstext | `Rechnung <number> <client name>` (≤ 60 chars) |
| 15–20 | Postensperre … Beleglink | *(empty)* |
| 21–36 | Beleginfo Art/Inhalt 1–8 | *(empty)* |
| 37–39 | KOST1 / KOST2 / KOST-Menge | *(empty)* (cost accounting is not exported) |
| 40–41 | EU-Mitgliedstaat u. UStID / EU-Steuersatz | *(empty)* (no EU cross-border cases in scope) |

## 3. Mapping rules

- **Bruttomethode.** One booking line per invoice: the gross amount on the
  Debitor against the Erlös-Konto, the BU-Schlüssel makes DATEV book the tax
  automatically (no separate USt split line).
- **Status window.** Default `2,3,4` (sent + partial + paid). Drafts,
  cancelled and reversed invoices are never exported; zero-amount invoices
  are skipped. Every skip is reported on stdout.
- **Placeholder Debitor.** The Konto comes from a deterministic crc32 of the
  InvoiceNinja client id mapped into the DATEV Debitor range 10000–69999.
  The mapping is stable — the same client always lands on the same account —
  but the numbers are NOT the Kanzlei's real Debitoren. Align them once with
  the DATEV **Stammdaten** (Debitor) before the first import, or import into
  a test Stapel first; `DATEV_DEBTOR_BASE` shifts the range if the Kanzlei's
  layout demands it.
- **Tax rates.** 19 % → BU 3 / 4300 (SKR03), 7 % → BU 2 / 8300 (SKR03). Any
  other rate (e.g. steuerfrei) books without a BU key onto the 19 % account
  with a `[STEUER PRUEFEN]` marker in the Buchungstext — resolve those by
  hand before the import. `DATEV_REVENUE_ACCOUNT` overrides the account.
- **Currency.** The WKZ column is pinned to `EUR`. Set
  `DATEV_EUR_CURRENCY_IDS=<id[,id]>` to hard-filter on InvoiceNinja's
  `currency_id` once you know your currencies-table EUR id — non-EUR
  invoices then fail loudly instead of silently mis-posting.

## 4. Manual import path (the documented exit)

1. Export the month: `./scripts/datev-export.sh --api --out ./datev/EXTF_Buchungsstapel.csv --from 2026-02-01 --to 2026-02-28 --journal-dir ./services/paperless-consume`.
2. Skim the stdout skip-list (drafts/cancellations) and any
   `[STEUER PRUEFEN]` markers — fix the tax rate in InvoiceNinja or book
   those by hand.
3. Align the Debitor-Konten with the Kanzlei Stammdaten (first import only —
   §3).
4. **DATEV Kanzlei-Rechnungswesen** (the bookkeeper does this):
   *Stapel → Buchungssätze importieren* (older versions: *Buchung → Import →
   Buchungsstapel CSV*, Format `DATEV-Format CSV` / Buchungsstapel), pick the
   `EXTF_Buchungsstapel_*.csv`, confirm Sachkontenlänge 4, Buchungswährung
   EUR and the Stapel window, import, then eyeball the Stapel before
   Festschreiben. Menu paths differ slightly between Kanzlei-Rechnungswesen
   releases and DATEV Unternehmen online — the *Buchungsstapel (CSV)* import
   point is the same everywhere.
5. Other tax tools that read DATEV-CSV (Lexware, sevDesk, GnuCash "DATEV"
   import) accept the same file; as a last resort the CSV opens in a
   spreadsheet — the manual fallback is printing it and booking by hand.

Keep the exported CSV with the monthly records: the file itself is part of
the GoBD evidence chain (the journal stub duplicates the bookings into the
paperless archive with sha256 references back to the source invoices).

## 5. Paperless journal export stub

`--journal-dir <dir>` writes, next to the DATEV CSV:

- `buchungsjournal_<stamp>.csv` — one row per booking (belegdatum,
  belegfeld1, konto, gegenkonto, bu, umsatz, buchungstext, quelle_sha256 —
  a sha256 over the source invoice record).
- `buchungsjournal_<stamp>.csv.metadata.json` — sidecar in the same
  convention as `scripts/paperless-intake.sh`: export provenance, the sha256
  of the exported DATEV CSV, booking count and the GoBD retention record
  (`gobd-10y`, `retain_until` = +10 years).

The intended drop dir is the paperless consume dir of this stack
(`./services/paperless-consume`): paperless ingests the journal like any
consumed document, while `PAPERLESS_CONSUMER_IGNORE_PATTERNS` keeps the
sidecar JSON out of the archive — same split as the invoice intake loop.

**This is a stub on purpose.** Wiring the journal into paperless tagging
(correspondent = Kanzlei, document type = Buchungsjournal, retention tag
apply) is P6+ work alongside the full DATEV connector. Until then the files
simply land in the consume dir so the GoBD archive loop picks them up.

## 6. Out of scope (P6+ stretch)

- Full DATEV connector: Rechnungswesen API / OAuth, automatic posting,
  online return file, Belegtransfer.
- Multi-currency exports (WKZ is pinned to EUR).
- Debitoren/Kreditoren Stammdaten sync and real Kontenrahmen alignment.
- KOST (cost accounting) columns.
- Automatic paperless tagging of the journal documents.

## 7. Validation

- `./scripts/datev-export.sh --selftest` — offline round-trip (built-in
  fixture → CSV → parse-back with assertions on amounts, accounts, tax keys,
  dates and the journal sidecar). No stack, no network.
- `tests/00-static/check_datev_export.py` — Layer-0 contract check: pins the
  exporter contract, re-runs the offline round-trip against its own fixture,
  and asserts the compose/doc wiring. Mutation tooth
  `datev-decimal-comma-dropped` (tests/00-static/check_mutations.py) proves
  the decimal-comma assertion bites.
- docs-as-contract: this page is indexed in `docs/README.md`
  (`check_docs_index.py` fails any top-level `docs/*.md` that neither
  `docs/README.md` nor the README Documentation section links).
