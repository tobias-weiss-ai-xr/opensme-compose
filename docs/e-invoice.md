<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# e_invoice

E-Rechnung (electronic invoicing) on the openSME stack: InvoiceNinja's
built-in e-invoice generator produces EN 16931-conformant invoices as
**XRechnung** (UN/CEFACT CII) or **ZUGFeRD 2.x / Factur-X** (CII embedded in
a PDF/A-3), attached to the invoice email or downloadable per invoice.

> Fork facts (verified live on `opensme-vm`, 2026-12-12): `invoiceninja-pg:5`
> is the locally built [`services/invoice-ninja/Dockerfile`](../services/invoice-ninja/Dockerfile)
> on top of `invoiceninja/invoiceninja:5` — **app v5.13.54** with
> `horstoeko/zugferd 1.0.135` (ZUGFeRD/Factur-X + XRechnung profiles),
> `invoiceninja/einvoice`, `beganovich/snappdf` and chromium at
> `/usr/bin/chromium-browser`. The e-invoice code paths used below are the
> upstream v5.13.54 sources (`app/Jobs/EDocument/CreateEDocument.php`,
> `app/Services/EDocument/Standards/ZugferdEDocument.php`,
> `app/Services/EDocument/ZugferdPdfMerger.php`) — nothing e-invoice-related
> is patched in the fork.

Served at `https://invoices.<OPENSME_DOMAIN>` (compose:
[`services/invoice-ninja.yml`](../services/invoice-ninja.yml), profile
`invoice`).

## Standards & profiles

InvoiceNinja stores one profile per company (overridable per client) in the
company settings key `e_invoice_type`. The `XInvoice_*` names are **KoSIT
XRechnung versions**, not ZUGFeRD releases:

| UI value (`e_invoice_type`) | Standard produced | PDF attachment name |
|---|---|---|
| `EN16931` (default) | ZUGFeRD 2.x / Factur-X **EN 16931 (COMFORT)** profile, CII | `factur-x.xml` |
| `XInvoice_3_0` | **XRechnung 3.0** (KoSIT CIUS, CII) | `xrechnung.xml` |
| `XInvoice_2_3` / `_2_2` / `_2_1` / `_2_0` / `_1_0` | XRechnung 2.3 / 2.2 / 2.1 / 2.0 / 1.0 | `xrechnung.xml` |
| `XInvoice-Extended` / `-BasicWL` / `-Basic` | ZUGFeRD 2.x EXTENDED / BASIC WL / BASIC | `factur-x.xml` |
| `FatturaPA`, `Facturae_3.2*`, `FACT1` | Italy / Spain / Romania national formats | — |

Delivery modes (both driven by the same profile):

- **Merged** (`merge_e_invoice_to_pdf` on): the invoice PDF becomes a
  PDF/A-3 with the e-invoice XML embedded as attachments (human- and
  machine-readable in one file) — the recommended mode.
- **Separate** (merge off): the plain PDF goes out plus a
  `<invoice-number>-e_invoice.xml` attachment on the invoice email.

`PEPPOL` (Storecove relay) is **not** part of the openSME enablement: the
self-hosted UI only offers it with a white-label licence, and no Storecove
credentials are provisioned.

## Enablement

### Deployment level (compose)

Already pinned in [`services/invoice-ninja.yml`](../services/invoice-ninja.yml)
— the e-invoice XML is embedded into a PDF that is rendered **strictly
locally** (chromium via snappdf); the hosted/PhantomJS engines stay off so
invoice content never leaves the stack:

| `.env` variable | Default | Effect |
|---|---|---|
| `INVOICENINJA_SNAPPDF_CHROMIUM_PATH` | `/usr/bin/chromium-browser` | chromium binary snappdf uses for the embedding PDF; override if a rebuilt base image moves it |
| `INVOICENINJA_HOSTED_PDF` | `false` | Invoice-Ninja-cloud PDF generation (`NINJA_HOSTED_PDF`) — must stay off |
| `INVOICENINJA_PHANTOMJS_PDF_GENERATION` | `false` | deprecated PhantomJS engine — must stay off |

The flags apply to **both** `invoiceninja` (fpm, downloads/UI) and
`invoiceninja-worker` (renders the emailed PDFs and performs the ZUGFeRD
PDF/A-3 merge). They are folded into Laravel's config cache on every
container start (entrypoint runs `config:cache`), so `docker compose up -d`
picks up changes — no rebuild needed. Resource limits and healthchecks are
untouched by this enablement.

### Company level (Settings → E-Invoicing)

E-invoicing is a **company setting** in the `companies.settings` JSON — it is
activated per tenant, not by env. For a company admin (OIDC SSO login):

1. Open `https://invoices.<OPENSME_DOMAIN>` → **Settings** →
   **E-Invoicing** (German locale: *E-Rechnungen*; route `/settings/e_invoice`).
2. **E-Invoice Type**: pick the profile — `EN16931` (ZUGFeRD/Factur-X, the
   default) or `XInvoice_3.0` for XRechnung 3.0; use an older
   `XInvoice_2.x` only when the recipient (Kunde/Behörde) demands that CIUS
   version.
3. Toggle **Enable E-Invoice** (`enable_e_invoice`).
4. Toggle **Merge e-invoice into PDF** (`merge_e_invoice_to_pdf`) — keeps
   the exchange to one PDF/A-3 file.
5. Optionally upload a signing certificate (`.p12/.pfx/…`) if recipients
   require a signed XML.
6. **Save** (persisted via `POST /api/v1/companies/:id`).

Scripted equivalent for provisioning the pilot tenant:

```sh
curl -X PUT "https://invoices.<OPENSME_DOMAIN>/api/v1/companies/$COMPANY_ID" \
  -H "X-API-TOKEN: $INVOICENINJA_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"settings": {"enable_e_invoice": true, "e_invoice_type": "XInvoice_3_0", "merge_e_invoice_to_pdf": true}}'
```

Per-client overrides: the same three keys exist in the **client settings**
(Client → Settings → E-Invoicing); InvoiceNinja reads the client-level
`e_invoice_type` when generating, so one company can serve several profiles.

Prerequisites for valid exports (both validators check them): complete
seller record — legal name, address, **USt-ID (VAT)**, IBAN/payment means —
in *Settings → Company Details*, and a client record with full EU address +
VAT ID.

## Validation

### Get an export

- **UI**: open the invoice → the `⋮` actions menu → **Download E-Invoice**
  (appears only when `enable_e_invoice` is on). With merge on, the regular
  PDF download already carries the embedded XML.
- **API**: `GET /api/v1/invoice/{invitation_key}/download_e_invoice`
  (generates on the fly, nothing queued).
- **From a merged PDF**: `pdfdetach -save all -out out invoice.pdf` →
  `factur-x.xml` / `xrechnung.xml`.

### Validate against the official EN 16931 validator (KoSIT)

The KoSIT validator is the reference implementation used by the German
e-receipt test infrastructure (checked with v1.6.3, 2026-12-12). For
XRechnung exports use the official CIUS configuration; for ZUGFeRD EN16931
use Mustang (below):

```sh
mkdir -p /tmp/xr && cd /tmp/xr
# KoSIT validator engine
curl -LO https://github.com/itplr-kosit/validator/releases/download/v1.6.3/validator-1.6.3-standalone.jar
# official XRechnung 3.0.2 validator configuration (contains scenarios.xml
# and the EN16931 schematron it builds on)
curl -LO https://github.com/itplr-kosit/validator-configuration-xrechnung/releases/download/v2026-08-31/xrechnung-3.0.2-validator-configuration-2026-08-31.zip
unzip -q xrechnung-3.0.2-validator-configuration-2026-08-31.zip -d xr-config

java -jar validator-1.6.3-standalone.jar -r xr-config -s xr-config/scenarios.xml \
     -p xrechnung.xml
```

Report lines to expect on a clean export:

```
|File                                |Schema |Schematron|Acceptance|Error/Description |
|xrechnung.xml                       |   Y   |    Y     |ACCEPTABLE|                  |
------------------------------------------------------------------------------------------------
Acceptable:  1  Rejected:  0

##############################
#   Validation successful!   #
##############################
```

`Schema N` / `Schematron N` → the document fails the XSD or the EN 16931 +
XRechnung business rules (BR-* / BR-DE-*); the failing rule ID appears in
the `Error/Description` column and must be fixed in the invoice record
(typically missing BT-* fields: delivery date, VAT ID, payment means).

### Mustang (ZUGFeRD/Factur-X reference tool)

Mustangproject validates **both** raw CII and merged PDFs (it extracts the
embedded attachment first) and adds an arithmetic recalculation check — use
it for the `EN16931`/ZUGFeRD profile (checked with 2.27.0, 2026-12-12):

```sh
curl -LO https://github.com/ZUGFeRD/mustangproject/releases/download/core-2.27.0/Mustang-CLI-2.27.0.jar
java -jar Mustang-CLI-2.27.0.jar --action validate --source invoice.pdf
```

A clean run ends in `<summary status="valid"/>` (and exit code 0); the XML
report lists violated BR-* rules as `<notice>` entries. The pure-EN16931
schematron bundle for custom pipelines lives at
`ConnectingEurope/eInvoicing-EN16931` (`validation-1.3.17`).

### Live smoke checklist (pilot company)

Run once after enabling, and after every InvoiceNinja image rebuild:

1. `docker compose --profile invoice up -d` → `opensme-invoiceninja`,
   `opensme-invoiceninja-worker`, `opensme-invoiceninja-web`, and
   `opensme-invoiceninja-db` all `healthy`.
2. `curl -fsS https://invoices.<OPENSME_DOMAIN>/health` → `200`.
3. Seller data complete (name, address, USt-ID, IBAN in
   *Settings → Company Details*); test client with EU address + VAT ID.
4. Activate the profile via *Settings → E-Invoicing* (§Enablement) and save.
5. Create a test invoice, mark it **Sent**, then `⋮` → **Download
   E-Invoice** — a non-empty CII file comes back
   (`head -2` shows `<CrossIndustryInvoice`).
6. Validate the export with KoSIT (XRechnung) and Mustang (merged PDF) —
   both report clean.
7. Email the invoice to a real mailbox: the attachment opens, and
   `pdfdetach -list` on the attached PDF shows the embedded XML (merge mode).
8. `docker logs opensme-invoiceninja-worker --since 10m` shows no failed
   queue jobs for the e-document render.
9. Negative check: the *E-Invoicing* page shows no Peppol/Storecove
   onboarding (self-hosted, no white-label licence).

## Gotchas

- **The profile is not env-switchable.** `enable_e_invoice`,
  `e_invoice_type`, `merge_e_invoice_to_pdf` live in the companies table's
  settings JSON; compose only pins the PDF pipeline. There is no
  `NINJA_ENABLE_E_INVOICE` flag upstream — anything claiming otherwise is
  about the hosted service.
- **`XInvoice_2_1` is XRechnung 2.1, not ZUGFeRD 2.1.** The names come from
  the old `xinvoice` Ruby tool and InvoiceNinja maps them onto horstoeko
  XRechnung profiles; plain ZUGFeRD profiles are `XInvoice-Basic`,
  `-BasicWL`, `-Extended`, and the modern default is `EN16931`.
- **XRechnung 3.0 vs 3.0.2.** The generator emits context URN
  `…xeinkauf.de:kosit:xrechnung_3.0`; the KoSIT 3.0.2 configuration
  validates it (the 3.0.x family shares the context), so a failed lookup of
  "3.0.2 profile" in the app is expected and harmless.
- **Per-client profile wins.** Generation reads `client→getSetting('e_invoice_type')`;
  a stray client-level override silently produces a different standard than
  the company setting suggests.
- **Old invoices keep the old profile.** Changing `e_invoice_type` only
  affects invoices generated afterwards; already-sent exports are not
  rewritten.
- **Merge mode suppresses the XML attachment.** With
  `merge_e_invoice_to_pdf` on, the email carries only the hybrid PDF
  (`EmailDefaults` attaches `-e_invoice.xml` exclusively when merge is off);
  recipients needing raw XML use the Download action instead.
- **Worker memory ceiling.** `invoiceninja-worker` runs at 128 MiB with a
  chromium child for every emailed PDF; merged e-invoice PDFs push it
  further (job dies with exit 137 and the queue retries). If the pilot hits
  that, raise the worker's `memory` limit deliberately — it was left
  untouched by this enablement.
- **Config cache.** The entrypoint bakes `.env` into the container layer on
  first boot and runs `config:cache` on every start — after changing the
  env flags run `docker compose up -d` (recreate), and never rely on a
  stale `docker compose restart` for image-level changes.
