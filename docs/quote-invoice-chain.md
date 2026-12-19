# Quote → invoice → booking chain (P2-5): Angebot numbering + the customer-org reference

The money loop's front end is a **chain**: a quote (Angebot) is issued,
converts into an invoice, and a confirmed calrs booking bills its deposit
against the same customer org. P2-5 closes that chain with two contracts:

1. **Numbering alignment** — the portal 'Angebot' surface renders its
   numbers in exactly Invoice Ninja's scheme, so a quote converts into an
   invoice without a second numbering universe.
2. **Customer-org reference** — every confirmed calrs booking that bills a
   deposit references the customer org, so the deposit invoice → paid →
   reminder flow works end-to-end through Stalwart.

Both contracts are pinned by `scripts/quote-invoice-chain.sh` and checked
by `tests/00-static/check_quote_chain.py` (Layer 0, offline — no stack, no
Ninja, no Stripe). `contracts/tiles.yml` aligns the surface: the portal
tile is **one** money tile (`invoice` → `invoiceninja-web` behind the
`invoices` router, web catalog copy "Rechnungen & Angebote") — Invoice
Ninja serves quotes and invoices on the same host, and per the launch plan
the fleet route-standin (simple-invoice generator) serves that host until
the full stack is deployed. A second 'Angebot' tile would need a second
portal env + router for the same surface and would split the money trail.

## 1. Numbering scheme (Invoice Ninja alignment)

Invoice Ninja numbers documents from configurable patterns
(Settings → Generated Numbers). The stack pins, for **both** the quote and
the invoice surface:

| Knob                  | Value            | Rendered effect                    |
|-----------------------|------------------|------------------------------------|
| number pattern        | `$year-$counter` | `2026-0042`                        |
| `counter_number_padding` | 4             | `2026-0042`, never `2026-42`       |
| counter reset         | yearly           | first number of a year: `YYYY-0001`|

Quote and invoice counters are **separate per entity** (Ninja keeps one
counter per entity type) but share the pattern — so the surfaces never
collide and never drift:

```
Angebot 2026-0042 ──(customer says yes)──> Rechnung 2026-0043
                                           quote_number: 2026-0042
```

The conversion rule: the invoice keeps its **own** Ninja counter number and
carries the quote number as the `quote_number` reference. The chain is
traceable in both directions; nothing is renumbered.

The next number of an entity is derived, not guessed:

```sh
./scripts/quote-invoice-chain.sh --render quote   --year 2026 --last 2026-0041
# 2026-0042
./scripts/quote-invoice-chain.sh --render invoice --year 2026 --last 2025-0099
# 2026-0001   (yearly reset)
```

Counters beyond the 4-digit contract (`YYYY-9999`) are rejected loudly —
that is ten thousand documents per entity per year, and a silent 5-digit
drift would break every consumer that parses the number shape.

## 2. The customer-org reference (calrs → Ninja client)

The **customer org is the chain's join key**. The quote is issued to a
Ninja client; the invoice bills that client; the calrs booking references
exactly that client:

```json
{
  "year": 2026,
  "quote":   {"number": "2026-0042", "client_id": "Kd7", "total": "1190.00"},
  "invoice": {"number": "2026-0043", "quote_number": "2026-0042",
              "client_id": "Kd7", "total": "1190.00",
              "deposit_percentage": 30, "deposit_amount": "357.00",
              "status_id": "2", "due_date": "2026-03-01"},
  "booking": {"id": "calrs-bk-1042", "source": "calrs", "client_id": "Kd7",
              "deposit_invoice": "2026-0043",
              "event_start": "2026-03-05T10:00:00+01:00"},
  "reminders": {"channel": "stalwart", "ladder_days": [3, 7, 14],
                "sent": []}
}
```

Rules the validator enforces on that document:

- **N** — quote/invoice numbers match the shared `^\d{4}-\d{4}$` shape,
  carry the chain year (yearly reset), the invoice references its quote
  (`quote_number`) and never reuses the quote number.
- **O** — `quote.client_id == invoice.client_id == booking.client_id` (no
  second customer record), `booking.source == calrs` (the P2-3 provenance
  field) and `booking.deposit_invoice == invoice.number` (the booking
  points at **its** deposit invoice).
- **D** — `deposit_percentage` inside the manifest bounds 1–100 and
  `deposit_amount == total × percentage` (the same bounds
  [docs/payments.md](payments.md) pins for the company manifest).
- **R** — `reminders.channel == stalwart`, an escalating
  `ladder_days` schedule, and no reminder once the invoice is paid.

## 3. Deposit → paid → reminder (through Stalwart)

1. **Booking confirmed** → the deposit invoice is created in Invoice Ninja
   for the booking's client org through Ninja's REST API
   (`POST /api/v1/invoices`, auth header `X-API-TOKEN` — the same seam
   `scripts/bootstrap-company.py` uses; calrs holds **no payment keys of
   its own**, the charge rides the P2-3 company Stripe gateway). The
   confirmation mail embeds Ninja's per-booking client invitation link.
2. **Deposit paid** → Ninja flips the invoice to `status_id = 4` (paid);
   the payment lands on the same company money trail as every other
   invoice (one DATEV export, P2-4). The reminder ladder is empty — a paid
   deposit never reminds.
3. **Deposit unpaid past due** (`status_id` 2/3 past `due_date`) → the
   reminder ladder escalates by day offsets (default 3 / 7 / 14 days):
   reminder 1, reminder 2, final notice — each sent through **Stalwart**
   and DKIM-signed per P3-1. Payment or cancellation stops the ladder at
   any rung.

Validate a chain document offline (file or stdin):

```sh
./scripts/quote-invoice-chain.sh --check chain.json
cat chain.json | ./scripts/quote-invoice-chain.sh --check -
./scripts/quote-invoice-chain.sh --selftest   # fixture green, every rule red
```

Exit codes: `0` chain holds · `1` contract violations (named N/O/D/R) ·
`2` usage/config · `3` parse error.

## 4. Where the chain ends

- **Bookkeeping exit**: the paid invoice flows into the DATEV export
  ([docs/datev-export.md](datev-export.md), P2-4).
- **E-Rechnung**: the invoice PDF carries ZUGFeRD/XRechnung when the
  company profile enables it ([docs/e-invoice.md](e-invoice.md), P2-1).
- **Deliverability**: the reminder leg depends on the P3-1 DKIM/SPF/DMARC
  records ([docs/mail-deliverability.md](mail-deliverability.md)).
