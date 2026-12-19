#!/usr/bin/env bash
# quote-invoice-chain.sh — P2-5 quote→invoice→booking chain contract
# ══════════════════════════════════════════════════════════════════════
# The portal 'Angebot' (quote) surface — the simple-invoice generator
# behind the `invoices` router (fleet route-standin per the launch plan,
# P2-5) — and Invoice Ninja serve the SAME money surface: one tile
# ("Invoice", description "Rechnungen & Angebote"), one host, one customer
# org per deal. This script pins the two contracts that make the chain
# quote → invoice → booking work end-to-end, OFFLINE (no stack, no API):
#
#   1. NUMBERING ALIGNMENT — the Angebot surface renders its numbers in
#      exactly Invoice Ninja's scheme (Settings → Generated Numbers):
#      pattern `$year-$counter`, counter_number_padding 4, the counter
#      resets with the year. A quote and its invoice therefore share the
#      year prefix and never collide (separate counters, same shape):
#
#        Angebot 2026-0042  →(customer says yes)→  Rechnung 2026-0043
#                                                   quote_number: 2026-0042
#
#      The invoice keeps its own Ninja counter number and carries the
#      quote number as the quote reference — the conversion is traceable
#      in both directions without re-numbering anything.
#
#   2. CUSTOMER-ORG REFERENCE — every confirmed calrs booking that bills a
#      deposit references the customer org (the Invoice Ninja client the
#      quote was issued to). The booking never names a second customer
#      record: quote.client_id == invoice.client_id == booking.client_id,
#      booking.source == calrs (the P2-3 manifest field) and
#      booking.deposit_invoice == invoice.number. That is what makes the
#      deposit invoice → paid → reminder flow work: the deposit invoice is
#      created for the org via Ninja's REST API (X-API-TOKEN seam, same as
#      scripts/bootstrap-company.py), the payment lands on that invoice,
#      and unpaid deposits escalate through the reminder ladder via
#      Stalwart (DKIM-signed per P3-1). calrs holds no payment keys of its
#      own (docs/payments.md).
#
# Usage:
#   ./scripts/quote-invoice-chain.sh --check chain.json   # validate a chain
#   cat chain.json | ./scripts/quote-invoice-chain.sh --check -
#   ./scripts/quote-invoice-chain.sh --render quote  --year 2026 --last 2026-0041
#   ./scripts/quote-invoice-chain.sh --render invoice --year 2026
#   ./scripts/quote-invoice-chain.sh --selftest           # offline round-trip
#
# Options:
#   --check FILE      validate the chain document ('-' = stdin); the JSON
#                     shape is documented in docs/quote-invoice-chain.md
#   --render ENTITY   next number for ENTITY = quote | invoice (the two
#                     surfaces share the pattern; counters are per-entity)
#   --year YYYY       the numbering year (mandatory with --render)
#   --last NUMBER     previous number of that entity (default: none → the
#                     first number of the year, YYYY-0001)
#   --selftest        built-in offline round-trip: fixture chain validated,
#                     every contract violation proven red, numbering rollover
#                     (yearly reset, 4-digit padding) proven green
#
# Exit codes: 0 ok · 1 contract violations · 2 usage/config · 3 parse error
#
# The whole contract lives in one stdlib-only python program (no jq — the
# repo baseline is bash + python3). Passed as -c so stdin stays free for
# `--check -`.
set -euo pipefail

CHAIN_PY="$(cat <<'CHAIN_PY_EOF'
import argparse
import contextlib
import io
import json
import re
import sys
from decimal import Decimal, ROUND_HALF_UP

# ── the numbering contract (Invoice Ninja Settings → Generated Numbers) ─────
# The portal Angebot surface renders the SAME scheme Ninja does, so a quote
# converts to an invoice without a second numbering universe.
NINJA_NUMBER_PATTERN = "$year-$counter"   # Ninja invoice/quote number pattern
NINJA_COUNTER_PADDING = 4                 # Ninja counter_number_padding
NINJA_COUNTER_RESET = "yearly"            # the counter resets with $year
NUMBER_RE = re.compile(r"^\d{4}-\d{4}$")  # the rendered form both surfaces share

# ── the customer-org reference contract (docs/quote-invoice-chain.md) ───────
BOOKING_SOURCE = "calrs"                  # P2-3 manifest provenance field
NINJA_API_INVOICES = "/api/v1/invoices"   # deposit-invoice creation endpoint
NINJA_AUTH_HEADER = "X-API-TOKEN"         # Ninja's auth seam (not Bearer)

# ── deposit + reminder flow (docs/payments.md §calrs, P2-5) ─────────────────
DEPOSIT_MIN, DEPOSIT_MAX = 1, 100         # same bounds as the manifest schema
PAID_STATUS = "4"                         # InvoiceNinja status_id: paid
UNPAID_STATUSES = ("2", "3")              # sent / partial — reminder-eligible
REMINDER_CHANNEL = "stalwart"             # reminder mails ride Stalwart (DKIM)
REMINDER_DEFAULT_LADDER = [3, 7, 14]      # days past due → reminder1/2/final

STATUS_LABELS = {"1": "draft", "2": "sent", "3": "partial", "4": "paid",
                 "5": "cancelled", "6": "reversed"}


def die(code, msg):
    print(f"quote-invoice-chain: {msg}", file=sys.stderr)
    sys.exit(code)


def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="quote-invoice-chain.sh",
        description="P2-5 quote→invoice→booking chain: Angebot numbering "
                    "aligned with Invoice Ninja + calrs booking→customer-org "
                    "reference (offline validator)")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", metavar="FILE",
                      help="validate the chain document ('-' = stdin)")
    mode.add_argument("--render", metavar="ENTITY", choices=["quote", "invoice"],
                      help="render the next number for quote|invoice")
    mode.add_argument("--selftest", action="store_true",
                      help="offline round-trip (fixture + every violation red)")
    p.add_argument("--year", metavar="YYYY", type=int, default=None,
                   help="numbering year (required with --render)")
    p.add_argument("--last", metavar="NUMBER", default=None,
                   help="previous number of that entity (default: none)")
    args = p.parse_args(argv)
    if args.render and not args.year:
        p.print_usage(sys.stderr)
        die(2, "--render needs --year YYYY")
    return args


# ── numbering ────────────────────────────────────────────────────────────────
def split_number(number):
    """'2026-0042' → (2026, 42) or die(2)."""
    m = NUMBER_RE.match(str(number or "").strip())
    if not m:
        die(2, f"{number!r} is not a {NINJA_NUMBER_PATTERN} number "
               f"({NINJA_COUNTER_PADDING}-digit counter)")
    year, counter = number.split("-", 1)
    return int(year), int(counter)


def render(entity, year, last):
    """Next number of the entity: yearly reset + zero-padded counter."""
    if last:
        last_year, counter = split_number(last)
        if last_year > year:
            die(2, f"--last {last} is after the numbering year {year}")
        if last_year < year:
            counter = 0            # yearly reset — the counter starts over
    else:
        counter = 0                # first number of the year
    nxt = counter + 1
    if nxt > 10 ** NINJA_COUNTER_PADDING - 1:
        die(2, f"counter overflow for {year}: the {NINJA_COUNTER_PADDING}-digit "
               "contract holds to 9999 documents per year and entity")
    return f"{year}-{nxt:0{NINJA_COUNTER_PADDING}d}"


# ── chain document ───────────────────────────────────────────────────────────
def load_chain(path):
    try:
        raw = sys.stdin.read() if path == "-" else open(
            path, encoding="utf-8-sig").read()
    except OSError as e:
        die(3, f"cannot read {path}: {e}")
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as e:
        die(3, f"{path} is not valid JSON: {e}")
    if not isinstance(doc, dict):
        die(3, "the chain document is a JSON object")
    return doc


def _str(doc, *path):
    """Dotted lookup returning a stripped string ('' when absent)."""
    node = doc
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
        if node is None:
            return ""
    return str(node).strip()


def _money(value):
    """Parse a decimal amount string → Decimal or None."""
    try:
        return Decimal(str(value))
    except Exception:
        return None


def validate(doc):
    """Return the list of contract violations (empty = chain holds)."""
    bad = []

    year_raw = _str(doc, "year")
    if not year_raw.isdigit() or len(year_raw) != 4:
        bad.append(f"N0 year must be a 4-digit numbering year, got {year_raw!r}")
        return bad
    year = int(year_raw)

    # ── numbering alignment (N) ──────────────────────────────────────────
    q_num, i_num = _str(doc, "quote", "number"), _str(doc, "invoice", "number")
    for label, num in (("N1 quote.number", q_num), ("N2 invoice.number", i_num)):
        if not NUMBER_RE.match(num):
            bad.append(f"{label} {num!r} is not a {NINJA_NUMBER_PATTERN} "
                       f"number (padding {NINJA_COUNTER_PADDING}) — the "
                       "Angebot surface must render Ninja's scheme")
    if bad:
        return bad                       # the rules below need parseable numbers
    if int(q_num[:4]) != year or int(i_num[:4]) != year:
        bad.append(f"N3 numbering year drift: quote {q_num} / invoice {i_num} "
                   f"must carry the chain year {year} ({NINJA_COUNTER_RESET} "
                   "reset)")
    if _str(doc, "invoice", "quote_number") != q_num:
        bad.append(f"N4 the invoice must carry the quote reference "
                   f"quote_number={q_num!r} (traceable quote→invoice "
                   "conversion), got "
                   f"{_str(doc, 'invoice', 'quote_number')!r}")
    if i_num == q_num:
        bad.append(f"N5 the invoice reuses the quote number {q_num} — "
                   "quote and invoice counters are separate per entity")

    # ── customer-org reference (O) ───────────────────────────────────────
    q_client, i_client, b_client = (_str(doc, "quote", "client_id"),
                                    _str(doc, "invoice", "client_id"),
                                    _str(doc, "booking", "client_id"))
    if not (q_client and i_client and b_client):
        bad.append("O0 quote/invoice/booking each need a client_id — the "
                   "customer org is the chain's join key")
    elif not (q_client == i_client == b_client):
        bad.append(f"O1 the calrs booking must reference the customer org: "
                   f"quote {q_client} / invoice {i_client} / booking "
                   f"{b_client} disagree — no second customer record")
    if _str(doc, "booking", "source") != BOOKING_SOURCE:
        bad.append(f"O2 booking.source must be {BOOKING_SOURCE!r} (the "
                   "P2-3 provenance field), got "
                   f"{_str(doc, 'booking', 'source')!r}")
    if _str(doc, "booking", "deposit_invoice") != i_num:
        bad.append(f"O3 booking.deposit_invoice must reference the deposit "
                   f"invoice {i_num!r}, got "
                   f"{_str(doc, 'booking', 'deposit_invoice')!r}")

    # ── deposit (D) ──────────────────────────────────────────────────────
    pct_raw = _str(doc, "invoice", "deposit_percentage")
    if not pct_raw.lstrip("-").isdigit():
        bad.append(f"D0 deposit_percentage must be an integer, got {pct_raw!r}")
    else:
        pct = int(pct_raw)
        if not (DEPOSIT_MIN <= pct <= DEPOSIT_MAX):
            bad.append(f"D1 deposit_percentage must be {DEPOSIT_MIN}–"
                       f"{DEPOSIT_MAX} (the manifest schema), got {pct}")
        total = _money(_str(doc, "invoice", "total"))
        dep = _money(_str(doc, "invoice", "deposit_amount"))
        if total is None or dep is None:
            bad.append("D0 invoice.total / invoice.deposit_amount must be "
                       "decimal amounts")
        elif total > 0:
            want = (total * pct / Decimal(100)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
            if dep != want:
                bad.append(f"D2 deposit_amount {dep} != "
                           f"{pct}% of {total} (= {want})")

    # ── deposit → paid → reminder flow (R) ───────────────────────────────
    rem = doc.get("reminders") or {}
    if _str(rem, "channel") != REMINDER_CHANNEL:
        bad.append(f"R1 reminders.channel must be {REMINDER_CHANNEL!r} "
                   "(reminder e-mails ride Stalwart, DKIM-signed per P3-1), "
                   f"got {_str(rem, 'channel')!r}")
    ladder = rem.get("ladder_days")
    if (not isinstance(ladder, list) or not ladder
            or not all(isinstance(d, int) and d > 0 for d in ladder)
            or ladder != sorted(set(ladder))):
        bad.append(f"R2 reminders.ladder_days must be strictly increasing "
                   f"positive day offsets (e.g. {REMINDER_DEFAULT_LADDER}), "
                   f"got {ladder!r}")
        ladder = None
    status = _str(doc, "invoice", "status_id")
    if status not in STATUS_LABELS:
        bad.append(f"R0 invoice.status_id must be one of "
                   f"{sorted(STATUS_LABELS)}, got {status!r}")
    elif status == PAID_STATUS:
        sent = rem.get("sent")
        if sent:
            bad.append(f"R3 the deposit is PAID (status_id 4) — the reminder "
                       f"ladder must be empty, got {sent!r}")
    elif status in UNPAID_STATUSES:
        if not _str(doc, "invoice", "due_date"):
            bad.append("R4 an unpaid deposit invoice needs a due_date — the "
                       "reminder ladder keys off it")
        sent = rem.get("sent") or []
        if ladder and (not all(isinstance(s, int) for s in sent)
                       or any(s < 1 or s > len(ladder) for s in sent)):
            bad.append(f"R5 reminders.sent must index the ladder 1.."
                       f"{len(ladder)}, got {sent!r}")
    return bad


def selftest():
    """Offline round-trip: valid chain green, every rule group red, the
    numbering rollover (yearly reset + padding) proven. Any surprise → rc 1."""
    fixture = {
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
    failures = []

    def expect_ok(label, doc):
        bad = validate(doc)
        if bad:
            failures.append(f"{label}: expected GREEN, got red: {bad}")

    def expect_red(label, doc, needle):
        bad = validate(doc)
        if not bad:
            failures.append(f"{label}: expected RED, got green")
        elif not any(needle in b for b in bad):
            failures.append(f"{label}: red but wrong rule: {bad}")

    import copy

    expect_ok("fixture chain", fixture)

    m = copy.deepcopy(fixture)
    m["quote"]["number"] = "2026-042"          # 3-digit counter
    expect_red("N1 unaligned quote number", m, "N1")

    m = copy.deepcopy(fixture)
    m["invoice"]["number"] = "2025-0007"       # drifted year prefix
    expect_red("N3 numbering year drift", m, "N3")

    m = copy.deepcopy(fixture)
    m["invoice"]["quote_number"] = "2026-0041"  # reference lost in conversion
    expect_red("N4 quote reference dropped", m, "N4")

    m = copy.deepcopy(fixture)
    m["booking"]["client_id"] = "Kd9"          # booking points at another org
    expect_red("O1 booking↔org reference broken", m, "O1")

    m = copy.deepcopy(fixture)
    m["booking"]["source"] = "wiki"            # not the calrs provenance
    expect_red("O2 booking source", m, "O2")

    m = copy.deepcopy(fixture)
    m["booking"]["deposit_invoice"] = "2026-9999"
    expect_red("O3 deposit invoice reference", m, "O3")

    m = copy.deepcopy(fixture)
    m["invoice"]["deposit_percentage"] = 130   # outside the manifest bounds
    expect_red("D1 deposit percentage bounds", m, "D1")

    m = copy.deepcopy(fixture)
    m["invoice"]["deposit_amount"] = "300.00"  # arithmetic drift
    expect_red("D2 deposit arithmetic", m, "D2")

    m = copy.deepcopy(fixture)
    m["reminders"]["channel"] = "sendgrid"     # reminder mail left Stalwart
    expect_red("R1 reminder channel", m, "R1")

    m = copy.deepcopy(fixture)
    m["invoice"]["status_id"] = "4"            # paid, but reminders sent
    m["reminders"]["sent"] = [1]
    expect_red("R3 reminder after payment", m, "R3")

    # numbering rollover: yearly reset, first-of-year, padding, overflow
    cases = [
        (("quote", 2026, "2026-0041"), "2026-0042", "next within the year"),
        (("invoice", 2026, "2025-0099"), "2026-0001", "yearly reset"),
        (("quote", 2026, None), "2026-0001", "first number of the year"),
        (("quote", 2026, "2026-0007"), "2026-0008", "4-digit padding"),
    ]
    for (entity, yr, last), want, label in cases:
        got = render(entity, yr, last)
        if got != want:
            failures.append(f"render {label}: expected {want}, got {got}")
    for bad_last in ("2026-042", "2026-9999", "2026-10000"):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                render("quote", 2026, bad_last)
                failures.append(f"render --last {bad_last}: expected a usage error")
            except SystemExit as e:
                if e.code != 2:
                    failures.append(f"render --last {bad_last}: exit {e.code}, "
                                    "expected 2")

    if failures:
        for f in failures:
            print(f"selftest FAIL: {f}", file=sys.stderr)
        die(1, f"{len(failures)} selftest assertion(s) failed")
    print("selftest: chain contract green (1 valid fixture, 10 red rules, "
          "4 render + 3 reject cases)")
    return 0


def main(argv):
    args = parse_args(argv)
    if args.selftest:
        return selftest()
    if args.render:
        print(render(args.render, args.year, args.last))
        return 0
    bad = validate(load_chain(args.check))
    if bad:
        for b in bad:
            print(f"quote-invoice-chain: contract violation: {b}",
                  file=sys.stderr)
        die(1, f"{len(bad)} contract violation(s) in the chain document")
    print("quote-invoice-chain: chain document satisfies the contract "
          "(numbering aligned, org referenced, deposit + reminders sane)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
CHAIN_PY_EOF
)"

python3 -c "$CHAIN_PY" "$@"
