#!/usr/bin/env bash
# smoke-invoice-mail.sh — LIVE-SMOKE verifier for the P2-2 invoice-intake SLA.
#
# docs/paperless-intake.md documents the incoming-invoice loop: invoice mail
# lands in the Stalwart `INvoices` mailbox (sieve fileinto), the read-only
# intake script (scripts/paperless-intake.sh) fetches attachments into
# /consume and the paperless consumer indexes them. During the pilot window
# this chain was verified by ONE hand-run; this script makes that
# verification repeatable:
#
#   send ONE clearly-marked test invoice (XRechnung UBL 2.1 attachment; the
#   marker travels in the invoice cbc:ID, the subject, the Message-ID and
#   the attachment filename, so re-runs never collide), then poll the
#   paperless REST search API (/api/documents/?query=<marker>) until the
#   document is indexed — and FAIL if that takes longer than the 5-minute
#   SLA (breach exit 3).
#
# Usage:
#   ./scripts/smoke-invoice-mail.sh                     # live: submit + poll ≤ 5 min
#   ./scripts/smoke-invoice-mail.sh --dry-run           # print the plan, ZERO network
#   ./scripts/smoke-invoice-mail.sh --selftest          # offline self-verification
#   ./scripts/smoke-invoice-mail.sh --fixture FILE.jsonl    # offline poll-journey replay
#   ./scripts/smoke-invoice-mail.sh --deadline 120      # tighten the SLA
#
# Configuration (env, with defaults):
#   SMOKE_INVOICE_DOMAIN         mail domain                 (OPENSME_DOMAIN)
#   SMOKE_INVOICE_SMTP_HOST      submission host             (127.0.0.1)
#   SMOKE_INVOICE_SMTP_PORT      submission port             (587, STARTTLS)
#   SMOKE_INVOICE_SMTP_USER      optional submission auth    (unset: no AUTH)
#   SMOKE_INVOICE_SMTP_PASS      optional submission auth    (app password —
#                                stalwart :587 requires AUTH when not a
#                                trusted relay net, the live-pilot default)
#   SMOKE_INVOICE_FROM           probe sender                (smoke-invoice@<domain>)
#   SMOKE_INVOICE_TO             finance mailbox address     (invoices@<domain>)
#   SMOKE_INVOICE_MAILBOX        mailbox the sieve files into (INvoices)
#   SMOKE_INVOICE_PAPERLESS_URL  paperless REST base         (PAPERLESS_URL)
#   PAPERLESS_API_TOKEN          paperless REST token (required for the live poll)
#
# Offline testability: --dry-run renders the plan (submission → mailbox →
# paperless query → SLA) without a single packet — both network seams (SMTP
# submission, paperless API) refuse to dial outside live mode; --fixture
# replays JSONL transcripts (one recorded search response per poll, the
# literal __SMOKE_MARKER__ substituted) under a stepped fake clock, so the
# deadline journey is instant and deterministic.
#
# Exit codes: 0 pass (indexed within SLA) · 1 usage/fixture error
#             2 missing prerequisite (python3 / paperless API)
#             3 SLA breach — paperless did not index within the deadline
#             4 SMTP submission failed (probe never reached the mailbox)
#
# Contract: docs/paperless-intake.md §9 (runbook), docs/mail-deliverability.md
# (the Junk-filing failure mode this smoke exposes), wired as
# tests/00-static/check_live_smokes.py (dry-run must make NO network call and
# the 5-minute deadline must be enforced offline via fixture transcripts).

set -euo pipefail

DEADLINE_DEFAULT=300   # 5 min — the P2-2 intake SLA (docs/paperless-intake.md)
DOMAIN="${SMOKE_INVOICE_DOMAIN:-${OPENSME_DOMAIN:-home.opensme.graphwiz.ai}}"
SMTP_HOST="${SMOKE_INVOICE_SMTP_HOST:-127.0.0.1}"
SMTP_PORT="${SMOKE_INVOICE_SMTP_PORT:-587}"
MAIL_FROM="${SMOKE_INVOICE_FROM:-smoke-invoice@${DOMAIN}}"
MAIL_TO="${SMOKE_INVOICE_TO:-invoices@${DOMAIN}}"
MAILBOX="${SMOKE_INVOICE_MAILBOX:-INvoices}"
PAPERLESS_URL="${SMOKE_INVOICE_PAPERLESS_URL:-${PAPERLESS_URL:-https://paperless.home.opensme.graphwiz.ai}}"
DEADLINE="$DEADLINE_DEFAULT"

MODE="live"
FIXTURE=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run)  MODE="dry-run" ;;
        --selftest) MODE="selftest" ;;
        --fixture)  shift; MODE="fixture"; FIXTURE="${1:-}" ;;
        --deadline) shift; DEADLINE="${1:-}" ;;
        -h|--help)  sed -n '2,50p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "smoke-invoice-mail: unknown argument: $1 (try --help)" >&2; exit 1 ;;
    esac
    shift
done

case "$DEADLINE" in
    ""|*[!0-9]*)
        echo "smoke-invoice-mail: --deadline needs a positive integer of seconds" >&2
        exit 1 ;;
esac
if [ "$DEADLINE" -lt 1 ]; then
    echo "smoke-invoice-mail: --deadline must be >= 1 — an intake smoke with a " \
         "zeroed deadline can never prove the ≤ 5 min SLA" >&2
    exit 1
fi

if [ "$MODE" = "fixture" ] && [ -z "$FIXTURE" ]; then
    echo "smoke-invoice-mail: --fixture needs a JSONL transcript file " \
         "(one recorded search response per poll)" >&2
    exit 1
fi

command -v python3 >/dev/null 2>&1 || {
    echo "smoke-invoice-mail: python3 is required (stdlib only, no deps)" >&2
    exit 2
}

export SMOKE_INV_DOMAIN="$DOMAIN" \
       SMOKE_INV_SMTP_HOST="$SMTP_HOST" \
       SMOKE_INV_SMTP_PORT="$SMTP_PORT" \
       SMOKE_INV_FROM="$MAIL_FROM" \
       SMOKE_INV_TO="$MAIL_TO" \
       SMOKE_INV_MAILBOX="$MAILBOX" \
       SMOKE_INV_PAPERLESS_URL="$PAPERLESS_URL" \
       SMOKE_INV_TOKEN="${PAPERLESS_API_TOKEN:-}" \
       SMOKE_INV_MODE="$MODE"

exec python3 - "$MODE" "$FIXTURE" "$DEADLINE" <<'PY'
import json
import os
import re
import smtplib
import ssl
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage

MODE = sys.argv[1] if len(sys.argv) > 1 else "live"
FIXTURE = sys.argv[2] if len(sys.argv) > 2 else ""
DEADLINE = int(sys.argv[3]) if len(sys.argv) > 3 else 300
POLL_INTERVAL = 15  # seconds between paperless queries (fake-clock step offline)

# The marker is generated ONCE per run: subject, Message-ID, attachment
# filename and the invoice cbc:ID all carry it, so re-runs never collide and
# the paperless query is exact.
MARKER = ("SMOKE-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime())
          + "-" + os.urandom(2).hex().upper())

_fixture_pos = [0]      # next transcript line the poll loop would consume
_FIXTURE_CACHE = None


class NetworkDisabled(RuntimeError):
    """Raised when a network seam is touched in a mode that forbids it."""


class TranscriptExhausted(RuntimeError):
    """The fixture replay ran out of recorded polls before the SLA elapsed."""


def _net_forbidden():
    """Every mode except the live run is OFFLINE by contract: --dry-run must
    make no network call (the check proves this) and --selftest/--fixture
    must stay hermetic. The two seams below (SMTP submission, paperless API)
    enforce that at the only network points, so a regression in the plan or
    fixture paths cannot silently go on the wire."""
    return os.environ.get("SMOKE_INV_MODE", "live") != "live"


def cfg():
    """Resolved configuration — bash already applied the documented defaults."""
    return {
        "domain": os.environ.get("SMOKE_INV_DOMAIN", ""),
        "smtp_host": os.environ.get("SMOKE_INV_SMTP_HOST", ""),
        "smtp_port": int(os.environ.get("SMOKE_INV_SMTP_PORT", "587")),
        "mail_from": os.environ.get("SMOKE_INV_FROM", ""),
        "mail_to": os.environ.get("SMOKE_INV_TO", ""),
        "mailbox": os.environ.get("SMOKE_INV_MAILBOX", "INvoices"),
        "paperless_url": os.environ.get("SMOKE_INV_PAPERLESS_URL",
                                        "https://paperless.home.opensme.graphwiz.ai"),
        "token": os.environ.get("SMOKE_INV_TOKEN", ""),
        # Exact PHRASE query (quoted): paperless' Tantivy full-text tokenizes
        # the marker at the hyphens, so an unquoted marker query token-bleeds
        # across runs — any backlog document containing the SMOKE prefix (or
        # an older marker) matches and produces a false PASS. A quoted phrase
        # re-joins the tokens, so only a document whose content contains the
        # exact marker string matches (live-verified 2026-12-23).
        "query": '"' + MARKER + '"',
    }


# ── probe invoice (marker-stamped XRechnung UBL 2.1) ─────────────────────

def build_invoice(conf):
    """The ONE probe mail: plain-text body + the UBL invoice attachment.
    The marker rides in the subject, the Message-ID, the attachment filename
    and the invoice cbc:ID — paperless indexes all of those."""
    ubl = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"\n'
        '         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:'
        'CommonAggregateComponents-2"\n'
        '         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:'
        'CommonBasicComponents-2">\n'
        '  <cbc:CustomizationID>urn:cen.eu:en16931:2017</cbc:CustomizationID>\n'
        f'  <cbc:ID>INV-{MARKER}</cbc:ID>\n'
        '  <cbc:IssueDate>2026-12-22</cbc:IssueDate>\n'
        '  <cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>\n'
        '  <cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode>\n'
        '  <cac:AccountingSupplierParty><cac:Party/></cac:AccountingSupplierParty>\n'
        '  <cac:AccountingCustomerParty><cac:Party/></cac:AccountingCustomerParty>\n'
        '  <cac:LegalMonetaryTotal><cbc:PayableAmount currencyID="EUR">'
        '1190.00</cbc:PayableAmount></cac:LegalMonetaryTotal>\n'
        '</Invoice>\n'
    )
    msg = EmailMessage()
    msg["From"] = conf["mail_from"]
    msg["To"] = conf["mail_to"]
    msg["Subject"] = f"[smoke] XRechnung invoice {MARKER}"
    msg["Message-ID"] = f"<{MARKER}@{conf['domain']}>"
    msg.set_content(f"openSME intake smoke probe {MARKER} — safe to delete.\n")
    msg.add_attachment(ubl.encode("utf-8"), maintype="application",
                       subtype="xml", filename=f"INV-{MARKER}.xml")
    return msg


# ── network seams (exactly two) ───────────────────────────────────────────

def smtp_send(msg, conf):
    """Transport seam — the ONLY place that touches the network for
    submission (smtplib → Stalwart, STARTTLS on 587)."""
    if _net_forbidden():
        raise NetworkDisabled("dry-run forbids network: no SMTP submission "
                              "for " + MARKER)
    host, port = conf["smtp_host"], conf["smtp_port"]
    ctx = None
    if port == 587:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # demo stack: self-signed cert
    with smtplib.SMTP(host, port, timeout=30) as session:
        session.ehlo()
        if port == 587:
            session.starttls(context=ctx)
            session.ehlo()
        smtp_user = os.environ.get("SMOKE_INVOICE_SMTP_USER", "").strip()
        smtp_pass = os.environ.get("SMOKE_INVOICE_SMTP_PASS", "").strip()
        if smtp_user and smtp_pass:
            session.login(smtp_user, smtp_pass)
        session.send_message(msg)


def paperless_search(query, conf):
    """Read seam — the ONLY place that queries the paperless REST API
    (GET /api/documents/?query=<marker>). Returns the parsed JSON body."""
    if FIXTURE:
        return fixture_next_response()
    if _net_forbidden():
        raise NetworkDisabled("dry-run forbids network: no paperless API call "
                              "for query=" + query)
    if not conf["token"]:
        raise SystemExit("smoke-invoice-mail: PAPERLESS_API_TOKEN is required "
                         "for the live poll (export the paperless REST token)")
    url = (conf["paperless_url"].rstrip("/")
           + "/api/documents/?query=" + urllib.parse.quote(query))
    request = urllib.request.Request(url)
    request.add_header("Authorization", "Token " + conf["token"])
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"smoke-invoice-mail: paperless API call failed: {exc}")


# ── fixture plumbing (offline transcript replay) ──────────────────────────

def _load_fixture():
    """JSONL transcript: one recorded search response per poll, each
    {"status": 200, "body": {...}}. The literal __SMOKE_MARKER__ is
    substituted with this run's marker, so a recorded journey stays
    reproducible verbatim."""
    global _FIXTURE_CACHE
    if _FIXTURE_CACHE is None:
        try:
            with open(FIXTURE, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except OSError as exc:
            raise SystemExit(f"smoke-invoice-mail: fixture {FIXTURE} "
                             f"unreadable: {exc}")
        raw = raw.replace("__SMOKE_MARKER__", MARKER)
        lines = []
        for lineno, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            try:
                lines.append(json.loads(line))
            except ValueError as exc:
                raise SystemExit(f"smoke-invoice-mail: fixture line {lineno} "
                                 f"is not valid JSON: {exc}")
        _FIXTURE_CACHE = lines
    return _FIXTURE_CACHE


def fixture_next_response():
    """Pop the next recorded response; running out before the SLA elapsed is
    exactly the breach case (paperless never indexed the probe)."""
    lines = _load_fixture()
    pos = _fixture_pos[0]
    if pos >= len(lines):
        raise TranscriptExhausted(
            f"fixture transcript exhausted after {pos} recorded poll(s)")
    _fixture_pos[0] = pos + 1
    response = lines[pos]
    if response.get("status") != 200:
        raise SystemExit(f"smoke-invoice-mail: fixture poll {pos + 1} records "
                         f"HTTP {response.get('status')} — a failing API "
                         "response cannot prove indexing")
    return response.get("body") or {}


class Clock:
    """Wall clock live, stepped clock offline: --fixture advances
    POLL_INTERVAL per sleep, so a 5-minute deadline journey replays instantly
    and deterministically."""

    def __init__(self, fake):
        self.fake = fake
        self.t = 0.0

    def now(self):
        return self.t if self.fake else time.monotonic()

    def sleep(self, seconds):
        if self.fake:
            self.t += seconds
        else:
            time.sleep(seconds)


def poll_until_indexed(conf, deadline, clock):
    """Poll the search seam until the marker is indexed or the SLA runs out.
    Returns (document|None, elapsed_seconds) — document None means breach
    (the caller exits 3)."""
    start = clock.now()
    while True:
        try:
            body = paperless_search(conf["query"], conf)
        except TranscriptExhausted:
            return None, clock.now() - start
        results = body.get("results") or []
        if body.get("count", 0) > 0 and results:
            return results[0], clock.now() - start
        if clock.now() - start >= deadline:
            return None, clock.now() - start
        clock.sleep(POLL_INTERVAL)


# ── presentation ──────────────────────────────────────────────────────────

def print_plan(conf):
    """--dry-run plan: every step the live run would take, with ZERO packets."""
    print("smoke-invoice-mail — plan (dry-run, no network, nothing is sent)")
    print(f"  marker   {MARKER} — travels in subject, Message-ID, attachment "
          "filename and invoice cbc:ID (re-runs never collide)")
    print(f"  1. build   XRechnung UBL 2.1 invoice attachment INV-{MARKER}.xml")
    print(f"  2. submit  SMTP {conf['smtp_host']}:{conf['smtp_port']} STARTTLS  "
          f"{conf['mail_from']} -> {conf['mail_to']}")
    print(f"  3. intake  scripts/paperless-intake.sh fetches mailbox "
          f"{conf['mailbox']} read-only -> /consume -> paperless consumer "
          "indexes")
    print(f"  4. verify  GET {conf['paperless_url']}/api/documents/"
          f"?query={MARKER} every {POLL_INTERVAL}s until indexed")
    print(f"  5. SLA     deadline {DEADLINE}s (5 min) — breach exits 3, "
          "indexed-in-time exits 0 with the document id")
    print("dry-run: no network — no SMTP submission, no paperless API call")
    return 0


# ── offline selftest ──────────────────────────────────────────────────────

def selftest(conf):
    """Offline proof: the marker stamps every documented surface, the UBL
    attachment is a real UBL Invoice-2 document, the 300 s default SLA is
    pinned, the fixture journeys decide PASS vs breach instantly, a ZEROED
    deadline breaches even an in-SLA hit (the SLA assertion bites) and BOTH
    seams refuse to dial outside live mode."""
    global FIXTURE, _FIXTURE_CACHE
    checks = []

    def check(cond, msg):
        checks.append((bool(cond), msg))

    check(re.fullmatch(r"SMOKE-[0-9T]{15}-[0-9A-F]{4}", MARKER) is not None,
          f"marker {MARKER} is filename/Message-ID safe "
          "(SMOKE-<utcstamp>-<hex>)")
    check(DEADLINE == 300,
          f"the default deadline is the 300 s SLA (5 min), got {DEADLINE}")

    msg = build_invoice(conf)
    check(MARKER in str(msg["Subject"]), "the subject carries the marker")
    check(MARKER in str(msg["Message-ID"]), "the Message-ID carries the marker")
    attachments = list(msg.iter_attachments())
    check(len(attachments) == 1
          and attachments[0].get_filename() == f"INV-{MARKER}.xml",
          "exactly one XML attachment whose filename carries the marker")
    ubl = attachments[0].get_content().decode("utf-8") \
        if attachments else ""
    check(f"<cbc:ID>INV-{MARKER}</cbc:ID>" in ubl,
          "the invoice cbc:ID carries the marker")
    check("urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" in ubl,
          "the attachment is a UBL Invoice-2 document")

    never = [
        {"status": 200, "body": {"count": 0, "results": []}},
        {"status": 200, "body": {"count": 0, "results": []}},
    ]
    hit = [
        {"status": 200, "body": {"count": 0, "results": []}},
        {"status": 200, "body": {"count": 1, "results": [
            {"id": 4242, "title": f"INV-{MARKER}.xml",
             "tags": ["invoice", "gobd-10y"]},
        ]}},
    ]

    def journey(lines, deadline):
        global FIXTURE, _FIXTURE_CACHE
        FIXTURE = "__selftest__"
        _FIXTURE_CACHE = lines
        _fixture_pos[0] = 0
        try:
            return poll_until_indexed(conf, deadline, Clock(fake=True))
        finally:
            FIXTURE = ""
            _FIXTURE_CACHE = None
            _fixture_pos[0] = 0

    doc, _ = journey(never, 300)
    check(doc is None,
          "a never-indexed transcript breaches (paperless did not index)")
    doc, elapsed = journey(hit, 300)
    check(doc is not None and doc.get("id") == 4242
          and elapsed == POLL_INTERVAL,
          "an in-SLA hit returns the document (one 15 s fake step, instant)")
    doc0, _ = journey(hit, 0)
    check(doc0 is None,
          "a ZEROED deadline breaches even an in-SLA hit — the SLA "
          "assertion bites")

    with tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                     delete=False) as handle:
        handle.write(json.dumps({"status": 200, "body": {"count": 1, "results": [
            {"id": 7, "title": "INV-__SMOKE_MARKER__.xml"}]}}) + "\n")
        path = handle.name
    FIXTURE = path
    _FIXTURE_CACHE = None
    lines = _load_fixture()
    title = str(lines[0]["body"]["results"][0]["title"])
    check(MARKER in title and "__SMOKE_MARKER__" not in title,
          "the transcript's literal __SMOKE_MARKER__ is substituted with "
          "the run marker")
    FIXTURE = ""
    _FIXTURE_CACHE = None
    os.unlink(path)

    os.environ["SMOKE_INV_MODE"] = "dry-run"
    raised_smtp = raised_api = False
    try:
        smtp_send(build_invoice(conf), conf)
    except NetworkDisabled:
        raised_smtp = True
    try:
        paperless_search(conf["query"], conf)
    except NetworkDisabled:
        raised_api = True
    os.environ["SMOKE_INV_MODE"] = "selftest"
    check(raised_smtp and raised_api,
          "BOTH seams (SMTP submission + paperless API) refuse to dial "
          "outside live mode")

    failed = [msg for ok, msg in checks if not ok]
    for ok, msg in checks:
        print(f"  {'ok  ' if ok else 'FAIL'} {msg}")
    if failed:
        print(f"smoke-invoice-mail selftest: {len(failed)} failure(s)")
        return 1
    print(f"smoke-invoice-mail selftest: {len(checks)} checks passed (offline)")
    return 0


def main():
    conf = cfg()
    if MODE == "selftest":
        return selftest(conf)
    if MODE == "dry-run":
        return print_plan(conf)

    clock = Clock(MODE == "fixture")
    if MODE == "fixture":
        print(f"smoke-invoice-mail: fixture replay of the poll journey "
              f"(offline: transcript {FIXTURE}, fake clock, no network)")
        _load_fixture()  # fail fast on an unreadable/invalid transcript
    else:
        print(f"smoke-invoice-mail: marker {MARKER} deadline {DEADLINE}s "
              f"(mailbox {conf['mailbox']}, paperless {conf['paperless_url']})")

    message = build_invoice(conf)
    if MODE == "live":
        try:
            smtp_send(message, conf)
        except (OSError, smtplib.SMTPException) as exc:
            print(f"FAIL SMTP submission failed — the probe never reached the "
                  f"finance mailbox ({exc})", file=sys.stderr)
            return 4
        print(f"  submitted: {conf['mail_from']} -> {conf['mail_to']} "
              f"(sieve files it into {conf['mailbox']})")
    else:
        print("  submit: skipped (fixture replay — no network)")

    doc, elapsed = poll_until_indexed(conf, DEADLINE, clock)
    if doc is None:
        print(f"FAIL paperless did not index the smoke invoice {MARKER} "
              f"within {DEADLINE}s (SLA breach, journey ended after "
              f"{elapsed:.0f}s without a hit)")
        print("     usual causes: the probe landed in Junk instead of "
              f"{conf['mailbox']} (DMARC-untrusted sender — run "
              "scripts/smoke-mail-auth.sh), the intake script/timer is not "
              "running (paperless-intake.sh --status), or the paperless "
              "consumer is stuck (/consume)")
        return 3
    print(f"PASS paperless indexed the smoke invoice in {elapsed:.0f}s "
          f"(SLA {DEADLINE}s): document id {doc.get('id')} "
          f"title {doc.get('title')!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
PY
