# Payments (P2-3): Stripe → Invoice Ninja, reused by the calrs deposit flow

The "money loop" has exactly **one provider configuration per company**: the
Stripe credentials are declared with the company bootstrap, pushed **once**
into Invoice Ninja's payment settings, and everything downstream — invoice
"Pay Now" buttons **and** the calrs booking-deposit links — reuses that same
company gateway. A second Stripe account per service would split the money
trail and break the GoBD/DATEV reconciliation story, so calrs holds no
payment keys of its own and no per-service Stripe account is ever created.

```
company manifest (payments:)          operator environment
        │  provider / deposit %            │  STRIPE_SECRET_KEY
        ▼                                  │  STRIPE_PUBLISHABLE_KEY
scripts/bootstrap-company.py --online --push-payments
        │  auth header: X-API-TOKEN ← INVOICENINJA_API_TOKEN
        ▼
Invoice Ninja company gateway (Settings → Online Payments, DB row)
        │                              │
        ▼                              ▼
invoice "Pay Now" (Stripe Checkout)   calrs booking deposit
                                      (Ninja deposit invoice per booking,
                                       client link in the confirmation mail)
```

## 1. Manifest fields

```yaml
# company-<name>.yml — payments block (all keys optional except provider)
payments:
  provider: stripe            # stripe (SEPA-SSP later); unknown provider dies
  deposit_percentage: 30      # calrs deposit share of the booking price, 1-100
  deposit_currency: EUR       # ISO-4217, three capital letters
  push_payments: true         # opt-in push during --online (CLI: --push-payments)
```

Unknown `payments:` subkeys fail fast — a typo'd field must never silently
change the money loop. The block is rendered into the plan on every run
(`--dry-run` prints it too); rendering is always side-effect free and
carries **only the env var names, never the credential values**.

## 2. Credentials (operator environment, never the manifest)

The Stripe credentials never travel in the manifest: a repo-tracked YAML is
not a secret store (same rule as `MAIL_DKIM_TXT` and `ZITADEL_PAT`). Export
them in the operator shell that runs the bootstrap:

```sh
export STRIPE_SECRET_KEY=…        # sk_test… first, sk_live… only when the
export STRIPE_PUBLISHABLE_KEY=…   # pk_test…/pk_live… account is reconciled
export INVOICENINJA_API_TOKEN=…   # Ninja → Settings → Account Management → API Tokens
```

Missing keys or a missing API token **fail fast** with a message naming the
variable — a silent skip would leave the company believing payments are
wired. Start in Stripe test mode (`sk_test…`/`pk_test…`), verify a deposit
end-to-end, then rotate to the live pair: rotation is just a rerun, the push
converges the existing gateway in place. Stripe webhook signing secrets
(`whsec…`) are configured in the Ninja UI once the Stripe webhook endpoint
is added there (Settings → Webhooks) — the bootstrap does not guess it.

`INVOICENINJA_URL` overrides the Ninja REST base when the deployment serves
a different vhost than `invoices.<tenant_parent>`; `OPENSME_DOMAIN` covers
the same default the invoice tile overlay uses.

## 3. The push: idempotent, query-then-create

```sh
python3 scripts/bootstrap-company.py company.yml --online --push-payments
# or gate it in the manifest (payments.push_payments: true) and just:
python3 scripts/bootstrap-company.py company.yml --online
```

The push talks to the Invoice Ninja v5 REST API through its own transport
seam (`_ninja_http`, `X-API-TOKEN` auth — Ninja is neither a Bearer-token
nor an `X-API-Key` provider). It is idempotent with the same discipline as
the Zitadel org (P1-1) and the DNS records (P3-1):

1. `GET /api/v1/gateways?gateway_key=<key>` — the company gateway is found
   by its **provider key** (`gateway_key`, Ninja's gateway registry id for
   Stripe, pinned in `NINJA_GATEWAY_KEYS`), never by name.
2. Equal credentials → **skip** (`= already configured`).
3. Drifted credentials (key rotation) → **PUT** on the existing row — no
   duplicate gateway is created, so no second payment widget can appear.
4. Missing → **POST** `gateway_key` + credential `config`
   (`stripe_publishable_key`, `stripe_api_key`) + accepted card brands.

A plain `--online` without the gate renders the payments plan and performs
**zero** Ninja writes; `--skip payments` bypasses the step entirely.
Credential values are never printed back.

## 4. calrs deposit flow: invoice link per booking

calrs (booking calendar) charges a deposit per booking — the share and
currency come from the same manifest block (`deposit_percentage`,
`deposit_currency`). The loop:

1. A confirmed booking creates a **deposit invoice in Invoice Ninja** via
   the REST API, using the company's own tax/client data and the **same
   Stripe company gateway** the bootstrap pushed (step 3).
2. Ninja returns the per-booking client invitation link
   (`https://invoices.<tenant>/client/invoice/<invitation_key>`); calrs
   embeds exactly this link into the booking-confirmation mail (SMTP via
   Stalwart, DKIM-signed per P3-1).
3. The guest pays through Ninja's Stripe Checkout; the payment lands on the
   deposit invoice and reconciles with every other company invoice — one
   money trail, one DATEV export (P2-4).

Contract: **calrs never holds payment keys of its own** — no `STRIPE_*`
variable in its environment, no second gateway row, no direct Stripe API
call. Services that need "a payment link" ask Invoice Ninja for an invoice
link instead. Accordingly, `services/invoice-ninja.yml` declares no
`STRIPE_*` env (Ninja keeps gateway settings per company in its database;
a compose-level Stripe variable would be dead config suggesting otherwise).

The deposit reminder path (unpaid deposit → reminder mails through
Stalwart) is P2-5 and reuses the same gateway lookup — it needs no extra
configuration.

## 5. Verification

`tests/00-static/check_payments.py` pins the contract offline (both
transports stubbed — no stack, no Stripe, no Ninja): manifest schema +
fail-fast values, secret-free plan, the query-then-create gateway journey
(create / skip / drift-converge via PUT, X-API-TOKEN on every call),
gate-closed inertness, missing-credential fail-fast, and the calrs reuse
pins (booking_source, invoice-link base, docs). The mutation tooth
`payments-ninja-gateway-idempotence-guard` proves the query-then-create
guard bites: deleting it makes every rerun stack a duplicate gateway and
the check goes red.

```sh
python3 tests/00-static/check_payments.py   # offline
python3 tests/run.py --layer 0              # the full static gate
```

## 6. SEPA-SSP later

SEPA direct debit (SEPA-SSP) joins the same loop as a second provider:
extend `NINJA_GATEWAY_KEYS` with the Ninja SEPA gateway key, accept
`provider: sepa_ssp` in the manifest loader, and push `config.iban`/
`config.mandate_reference` instead of the card keys. The calrs deposit flow
does not change — it keeps asking Invoice Ninja for the invoice link, and
Ninja routes the debit through whichever gateway the company configured.
