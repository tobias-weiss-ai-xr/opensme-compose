<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# Paperless intake — the incoming-invoice GoBD loop (P2-2)

How an incoming invoice e-mail becomes a tagged, retention-labeled document
in Paperless — without ever writing to the mailbox.

```
 Stalwart                  scripts/paperless-intake.sh            Paperless-ngx
┌──────────────┐  IMAP    ┌──────────────────────────┐  drop   ┌────────────────────┐
│ INvoices     │ read-only│ fetch → CLASSIFY         │  atomic │ consumer polls     │
│ mailbox      ├─────────>│ (CII/UBL parse, PDF      ├────────>│ /consume           │
│ (sieve rule) │  fetch   │  sniff, heuristics)      │ +sidecar│ SUBDIRS_AS_TAGS →  │
└──────────────┘          │ → .metadata.json sidecar │         │ tags = folder name │
                          └──────────────────────────┘         └─────────┬──────────┘
                                                                         │ ingest
                                                                   ┌─────▼──────────┐
                                                                   │ document tagged│
                                                                   │ invoice,       │
                                                                   │ zugferd /      │
                                                                   │ xrechnung,     │
                                                                   │ gobd-10y       │
                                                                   └─────┬──────────┘
                                                                         │ export (read-only volume)
                                                                   ┌─────▼──────────┐
                                                                   │ archive: S3    │
                                                                   │ media + the    │
                                                                   │ paperless-     │
                                                                   │ cloud-sync     │
                                                                   │ WebDAV mirror  │
                                                                   └────────────────┘
```

Pieces:

| Stage | Where | Contract |
|---|---|---|
| mail | Stalwart `INvoices` mailbox (sieve `fileinto`, installed via the admin UI — `./scripts/paperless-intake.sh --print-sieve` prints the rule) | intake is **READ-ONLY**: `select(readonly=True)`, never `\Seen`, never delete — copy semantics by construction |
| classify | `scripts/paperless-intake.sh` (embedded stdlib Python) | detection tiers + metadata fields, below |
| consume | `./services/paperless-consume` on the host = `/consume` in the container (`PAPERLESS_CONSUMPTION_DIR`) | atomic `.part` → rename; sidecar JSON excluded from ingestion |
| archive | paperless media (S3 backend, `PAPERLESS_FILES_BACKEND=s3`) + the opt-in `paperless-cloud-sync` sidecar mirroring the read-only `paperless-export` volume to `cloud:Dokumente/Paperless` (see `check_webdav_archive.py`) | export volume is mounted `:ro` — the archive copy can never be rewritten by the sync |
| retention label | paperless tag `gobd-10y` on every invoice-shaped ingest | GoBD/AO retention record, below |

## 1. Mailbox side (unchanged contract)

Stalwart 0.15 files likely invoices into the dedicated `INvoices` mailbox via
a server-managed sieve rule (no filesystem automount) — `--print-sieve`
prints the rule plus the admin-UI/REST installation recipe. The intake script
then re-scans the whole folder each pass, so misfiled mail that an admin moves
into `INvoices` is picked up late, but never lost. Credentials are the OIDC
directory's app passwords (`scripts/stalwart-app-password.sh`) or a live
XOAUTH2 token file; the in-stack path is the XOAUTH2 sidecar
(`services/paperless.yml`, `docs/mail-deliverability.md`).

## 2. Classification contract

`scripts/paperless-intake.sh` runs a stdlib-only classifier on every
attachment. Three detection tiers, most specific wins:

| Tier | Trigger | Result |
|---|---|---|
| parsed | XML attachment (or XML-looking payload) whose root is a UN/CEFACT `CrossIndustryInvoice` (ZUGFeRD 2.x / Factur-X / XRechnung CII) or an OASIS `Invoice` (XRechnung UBL) — both are what the InvoiceNinja e-invoice generator attaches (`factur-x.xml` / `xrechnung.xml`, see `docs/e-invoice.md`) | `confidence=parsed`, `format=cii` / `ubl`, full metadata |
| sniffed | `.pdf` whose first 1 MiB mentions `factur-x`/`zugferd`/`/zf` (a ZUGFeRD 2.x PDF/A-3 embeds the CII sidecar in the PDF; deep extraction would need a PDF library) | `confidence=sniffed`, `format=pdf-zugferd`, metadata stays empty |
| heuristic | filename matches the invoice hint regex (`rechnung`, `invoice`, `inv-<digits>`, `zugferd`, `gutschrift`, …); a **subject** match counts only for document-like attachments (`.pdf`/`.xml`) — image parts are inline logos in nine of ten invoice mails and must not become invoices | `confidence=heuristic`, metadata stays empty |

Extracted metadata fields (CII/UBL paths in `classify()`):

| Field | CII source | UBL source |
|---|---|---|
| `vendor` | `ram:SellerTradeParty/ram:Name` | `cac:AccountingSupplierParty//cac:PartyName/cbc:Name` |
| `number` | `ram:ExchangedDocument/ram:ID` | `cbc:ID` (root) |
| `date` | `ram:IssueDateTime/udt:DateTimeString` (format `102` → ISO) | `cbc:IssueDate` |
| `amount` | `ram:…MonetarySummation/ram:GrandTotalAmount` | `cac:LegalMonetaryTotal/cbc:PayableAmount` |
| `currency` | `currencyID` attribute of the amount | `currencyID` attribute of the amount |

## 3. The sidecar: `.metadata.json` (GoBD evidence record)

Next to **every** consumed file the script writes `<consumed-name>.metadata.json`
atomically (`.part` → rename), e.g.:

```json
{
 "schema": "opensme.paperless-intake/1",
 "classify_version": 1,
 "source": {
  "mailbox": "INvoices", "uid": "12",
  "message_id": "<...@graphwiz.ai>", "subject": "Ihre Rechnung INV-2026-0042",
  "from": "billing@example.net", "mail_date": "Thu, 15 Jan 2026 09:12:00 +0000"
 },
 "file": {"name": "factur-x.xml", "bytes": 4521, "sha256": "9f2c…"},
 "classification": {
  "invoice": true, "format": "cii", "confidence": "parsed",
  "vendor": "Muster-Grafik GmbH", "number": "INV-2026-0042",
  "date": "2026-01-15", "amount": 1190.0, "currency": "EUR",
  "retention": {"label": "gobd-10y", "years": 10, "retain_until": "2036-01-15"}
 },
 "tags": ["invoice", "zugferd", "gobd-10y"],
 "consumed_as": "invoice/20260115-091301-uid12-factur-x.xml"
}
```

It is the audit trail for the classification decision (mailbox, UID,
Message-ID, SHA-256 of the exact bytes dropped) and the hook for future
enrichment: a follow-up can POST it to the paperless REST API to set
correspondent/title — deliberately NOT done in the drop path, so the loop
keeps working without API credentials.

Paperless must not ingest the sidecar itself:
`services/paperless.yml` sets `PAPERLESS_CONSUMER_IGNORE_PATTERNS` (upstream
defaults plus `[.]metadata[.]json$`) so the JSON is skipped by the consumer
while staying on disk next to the document source.

## 4. Tagging the ingested document

`services/paperless.yml` enables:

- `PAPERLESS_CONSUMER_RECURSIVE: "true"` — the consumer walks `/consume`
  subfolders,
- `PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS: "true"` — the subfolder name becomes a
  tag on the ingested document,
- `PAPERLESS_CONSUMER_POLLING_INTERVAL: "30"` — **the 3.x env name**. The old
  `PAPERLESS_CONSUMER_POLLING` (≤2.x) is silently ignored by paperless-ngx
  3.6: the consumer then falls back to inotify, which never fires across the
  bind mount on Virtuozzo kernels — dropped files sat unconsumed for hours
  (discovered live 2026-12-23). Polling re-scans every 30 s regardless.

Paperless-ngx 3.6 rejects raw XML at both ingestion doors (no parser in the
registry; post_document answers `File type text/xml not supported`), so the
suite ships an XML parser plugin **in the paperless-oidc image**
(`images/paperless-oidc/einvoice-xml-parser/`, registered via the
`paperless_ngx.parsers` entrypoint group): the UBL/CII XML is stored
verbatim as the original and indexed as a searchable element dump
(`Invoice/ID: …`, `PayableAmount: 1190.00`), so smoke markers, invoice
numbers and IBANs stay findable. `check_einvoice_xml_parser.py` pins the
contract.

The intake script therefore drops **invoice-shaped** attachments into
`<consume>/<PAPERLESS_INTAKE_INVOICE_TAG>/` (default `invoice`), which tags
each ingested document `invoice` plus — for parsed/sniffed formats —
`zugferd` or `xrechnung`, and the GoBD retention label `gobd-10y`. Non-invoice
attachments stay in the consume root, untagged (behavior unchanged from the
dumb drop-bridge).

## 5. Retention label (GoBD)

Every invoice-shaped drop gets the retention tag **`gobd-10y`** — the GoBD
10-year retention period for belegrelevante documents (§ 147 AO, § 257 HGB).
The sidecar records the machine-readable form:

```json
"retention": {"label": "gobd-10y", "years": 10, "retain_until": "2036-01-15"}
```

`retain_until` is computed from the parsed issue date (leap-day aware); for
heuristic/sniffed drops without a parsable date it stays `null` and the ten
years count from ingestion — the paperless `created` date. Deletion
discipline of the loop: the mailbox is never modified, the export volume is
read-only, and nothing in the intake path ever deletes a consumed file — a
retention-worthy document cannot be destroyed by the intake loop itself.

## 6. Manual fallback

The loop fails safe, not closed:

- **Unclassified attachment** (`invoice: false`): lands in the consume root,
  no tags, sidecar still written with the mailbox evidence. An admin reviews
  the paperless UI and adds tags by hand.
- **Wrongly classified** (heuristic false positive): the document is tagged in
  paperless only — remove the tag in the UI; the sidecar records that the
  decision came from the `heuristic` tier.
- **Re-run after fixing the mailbox**: `--once` re-scans `INvoices`
  completely; the state file dedupes by attachment SHA-256, so an attachment
  that already dropped is not re-dropped. To re-classify an *already
  consumed* file, delete its entry from
  `scripts/.paperless-intake.state.json` (`seen_sha`) and remove it from
  paperless, then re-run — the fresh pass classifies with the current rules.
- **Dry-run first**: `./scripts/paperless-intake.sh --dry-run --once` lists
  every would-be drop with `invoice=… fmt=… tags=…` and writes nothing.

## 7. Operating the loop

```sh
export PAPERLESS_INTAKE_IMAP_USER="invoices@opensme.local"
sudo ./scripts/stalwart-app-password.sh "$PAPERLESS_INTAKE_IMAP_USER" paperless-intake   # once
read -rs PAPERLESS_INTAKE_IMAP_PASSWORD && export PAPERLESS_INTAKE_IMAP_PASSWORD  # paste the app password interactively — never commit it
./scripts/paperless-intake.sh --print-sieve      # install the INvoices sieve rule (once)
sudo ./scripts/paperless-intake.sh --once        # one classify+drop pass
sudo ./scripts/paperless-intake.sh --loop 300    # poll every 5 min
./scripts/paperless-intake.sh --status           # state file summary
```

Nothing appearing in paperless within ~5 min? Work the checklist: message in
Stalwart's **Junk** instead of `INvoices` (DMARC-untrusted sender — see the
sieve notes and the stalwart runbook), consume dir not writable (exit code 4
says so), or paperless' own `ALLOWED_HOSTS`/`PAPERLESS_URL` mismatch making
the container unhealthy (see `services/paperless.yml` comments).

## 8. Verification status

Static gate: `tests/00-static/check_paperless_intake.py` (Layer 0) pins the
classifier, the sidecar, the tagging knobs, the READ-ONLY mailbox contract
and this document — including a mutation tooth
(`paperless-intake-readonly-select-dropped`) that proves the copy-semantics
assertion bites. The **live** leg is the repeatable smoke of section 9:
boot the `paperless` profile, then let
`scripts/smoke-invoice-mail.sh` send the probe and police the SLA
(the XOAUTH2 sidecar smoke, T-102, stays a manual one-off on first boot).

## 9. Live smoke (repeatable): invoice mail → paperless indexed ≤ 5 min

`scripts/smoke-invoice-mail.sh` turns the pilot-window hand-run into a
verifier. It sends ONE clearly-marked test invoice (XRechnung UBL 2.1
attachment; the marker travels in the invoice `cbc:ID`, the subject, the
Message-ID and the attachment filename, so re-runs never collide) to the
finance mailbox, then polls the paperless REST search API
(`/api/documents/?query=<marker>`, `PAPERLESS_API_TOKEN`) until the
document is indexed — and **fails if that takes longer than the 5-minute
SLA** (`DEADLINE_DEFAULT=300`, breach exit 3). Configuration rides on
`SMOKE_INVOICE_*` env vars (domain, SMTP host/port, from/to, mailbox,
paperless URL) — defaults fit the fleet deployment.

```sh
export PAPERLESS_API_TOKEN=…            # paperless REST token
./scripts/smoke-invoice-mail.sh         # live: submit + poll ≤ 5 min
./scripts/smoke-invoice-mail.sh --dry-run   # print the plan, ZERO network
./scripts/smoke-invoice-mail.sh --selftest  # offline self-verification
./scripts/smoke-invoice-mail.sh --fixture transcript.jsonl  # replay a poll journey
./scripts/smoke-invoice-mail.sh --deadline 120              # tighten the SLA
```

Offline testability: `--dry-run` renders the plan (submission → mailbox →
paperless query → SLA) without a single packet — both network seams
(SMTP submission, paperless API) refuse to dial outside live mode;
`--fixture` replays JSONL transcripts (one recorded search response per
poll, the literal `__SMOKE_MARKER__` substituted) under a stepped fake
clock, so the deadline journey is instant and deterministic: a
never-indexed transcript breaches (exit 3), an in-SLA hit passes with the
document id. `tests/00-static/check_live_smokes.py` (Layer 0) pins all of
this offline, and the mutation tooth
`live-smoke-invoice-sla-deadline-removed` proves the SLA assertion bites.

Interpretation: breach usually means the probe landed in **Junk** instead
of `INvoices` (DMARC-untrusted sender — run the mail-auth smoke,
`scripts/smoke-mail-auth.sh`, and `docs/mail-deliverability.md`), the
intake script/timer is not running (`--status`), or the paperless consumer
is stuck (`docker exec opensme-paperless ls /consume`).
