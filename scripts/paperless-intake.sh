#!/usr/bin/env bash
# paperless-intake.sh — invoice attachment intake from Stalwart into Paperless.
#
# WHY: openSME invoices arrive as e-mail attachments. Paperless' consumer
#      watches the host bind ./services/paperless-consume (services/
#      paperless.yml, PAPERLESS_CONSUMPTION_DIR=/consume) and ingests every
#      file dropped there. This script is the mail→consume CLASSIFYING
#      bridge of the P2-2 GoBD intake loop (contract:
#      docs/paperless-intake.md):
#
#        mailbox → classify → consume dir → paperless archive → retention
#
#      For every attachment it (a) detects invoice shape and extracts
#      ZUGFeRD/XRechnung metadata (vendor/number/date/amount/currency —
#      CII or UBL XML parsed with the stdlib, ZUGFeRD-in-PDF/A-3 sniffed,
#      filename/subject heuristics as the last tier), (b) writes a
#      `<file>.metadata.json` sidecar NEXT to the consumed file (the
#      GoBD evidence record; kept out of the archive via
#      PAPERLESS_CONSUMER_IGNORE_PATTERNS) and (c) drops invoice-shaped
#      files into <consume>/<tag>/ so paperless
#      (PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS) tags the ingested document
#      `invoice` + the GoBD retention label `gobd-10y`.
#      Mailbox side stays COPY semantics only — nothing is ever deleted or
#      flagged in the mailbox (READ-ONLY IMAP select).
#
# The SIEVE side (filing invoice mail into the dedicated mailbox) is
# server-managed in Stalwart 0.15 — there is no filesystem automount for
# sieve scripts, so the rule is PRINTED for the admin to install via the
# Stalwart admin UI (or REST):
#
#   ./scripts/paperless-intake.sh --print-sieve
#
# Credentials (IMAP auth against the OIDC-backed directory — regular
# passwords are INERT, see docs/SSO.md):
#   PLAIN    : an app password. Mint once per account with
#              scripts/stalwart-app-password.sh <email> paperless-intake
#              and export PAPERLESS_INTAKE_IMAP_USER / _IMAP_PASSWORD.
#   XOAUTH2  : a live OIDC access token in PAPERLESS_INTAKE_TOKEN_FILE
#              (expires with the webmail session; handy for smoke tests).
#
# Usage:
#   ./scripts/paperless-intake.sh [--once]                  # one poll pass (default)
#   ./scripts/paperless-intake.sh --loop N                  # poll every N seconds
#   ./scripts/paperless-intake.sh --dry-run [--once]        # list, drop nothing
#   ./scripts/paperless-intake.sh --mailbox INvoices        # IMAP folder (default)
#   ./scripts/paperless-intake.sh --print-sieve             # sieve rule + install doc
#   ./scripts/paperless-intake.sh --status                  # state file summary
#
# Configuration (env, with defaults):
#   PAPERLESS_INTAKE_IMAP_HOST     127.0.0.1        (stalwart:143 works inside netns)
#   PAPERLESS_INTAKE_IMAP_PORT     143
#   PAPERLESS_INTAKE_IMAP_USER     (required)       e.g. invoices@opensme.local
#   PAPERLESS_INTAKE_IMAP_PASSWORD (required*)      app password for PLAIN auth
#   PAPERLESS_INTAKE_TOKEN_FILE    (required*)      XOAUTH2 access token file
#                                    *) exactly one auth source must be set
#   PAPERLESS_INTAKE_CONSUME_DIR   /opt/opensme-compose/compose/services/paperless-consume
#   PAPERLESS_INTAKE_STATE_FILE    <repo>/scripts/.paperless-intake.state.json
#                                    (remembers processed UIDs + attachment
#                                     hashes so nothing is re-dropped)
#   PAPERLESS_INTAKE_INVOICE_TAG   invoice            (consume subfolder that
#                                    becomes the paperless tag of every
#                                    invoice-shaped drop; see
#                                    docs/paperless-intake.md)
#
# Exit codes: 0 ok · 2 usage · 3 auth/IMAP failure · 4 consume dir unusable
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

IMAP_HOST="${PAPERLESS_INTAKE_IMAP_HOST:-127.0.0.1}"
IMAP_PORT="${PAPERLESS_INTAKE_IMAP_PORT:-143}"
IMAP_USER="${PAPERLESS_INTAKE_IMAP_USER:-}"
IMAP_PASSWORD="${PAPERLESS_INTAKE_IMAP_PASSWORD:-}"
TOKEN_FILE="${PAPERLESS_INTAKE_TOKEN_FILE:-}"
CONSUME_DIR="${PAPERLESS_INTAKE_CONSUME_DIR:-/opt/opensme-compose/compose/services/paperless-consume}"
# state lives under scripts/ (not data/ — repo has no data/ scope) and is
# gitignored; override via PAPERLESS_INTAKE_STATE_FILE
STATE_FILE="${PAPERLESS_INTAKE_STATE_FILE:-${REPO_ROOT}/scripts/.paperless-intake.state.json}"
# classification loop (docs/paperless-intake.md): invoice-shaped drops land in
# this subfolder of the consume dir; PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS in
# services/paperless.yml turns the folder name into tags on the ingested
# document. Filesystem-safe slug enforced in the python stage.
INVOICE_TAG="${PAPERLESS_INTAKE_INVOICE_TAG:-invoice}"

MAILBOX="INvoices"
MODE="once"
LOOP_SECS=0
DRY_RUN=false
PRINT_SIEVE=false

usage() { grep '^#   \./scripts/paperless-intake' "${BASH_SOURCE[0]}" | sed 's/^# *//'; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --once)      MODE="once"; shift ;;
        --loop)      MODE="loop"; LOOP_SECS="${2:?--loop N needs an interval}"; shift 2 ;;
        --dry-run)   DRY_RUN=true; shift ;;
        --mailbox)   MAILBOX="${2:?--mailbox NAME needs a folder name}"; shift 2 ;;
        --print-sieve|--sieve) PRINT_SIEVE=true; shift ;;
        --status)    MODE="status"; shift ;;
        -h|--help)   usage; exit 0 ;;
        *) echo "paperless-intake: unknown option: $1" >&2; usage; exit 2 ;;
    esac
done

# ── sieve side ────────────────────────────────────────────────────────────────
print_sieve() {
    cat <<'SIEVE'

────────────────────────────────────────────────────────────────────────────
 Stalwart sieve rule — file invoice mail into the dedicated mailbox
 (install via Stalwart admin UI → account → Sieve Scripts; server-managed
  sieve, no filesystem automount available in Stalwart 0.15)

 Account : the invoice recipient (e.g. invoices@opensme.local)
 Mailbox : INvoices  ← scripts/paperless-intake.sh fetches attachments here
────────────────────────────────────────────────────────────────────────────

require ["fileinto", "mailbox"];

# openSME invoice intake — file likely invoices into "INvoices"
# (scripts/paperless-intake.sh picks the attachments up from there).
if anyof (
    header :contains "Subject" ["invoice", "Invoice", "INVOICE",
                                "Rechnung", "INV-"],
    header :is "X-Invoice" ["1", "true", "yes"],
    address :domain :is ["from"] "graphwiz.ai"
) {
    fileinto :create "INvoices";
    stop;
}

────────────────────────────────────────────────────────────────────────────
 Notes for the admin:
 • Stalwart matches BEFORE its spam heuristics only if you also disable
   spam filing for trusted senders — trusted invoices@graphwiz.ai may
   otherwise land in "Junk Mail" (DMARC-less senders do today). Whitelist
   the sender in the Stalwart admin UI (Settings → Spam) or move misfiled
   mail into INvoices once; the intake script re-scans the whole folder.
 • App passwords (what paperless-intake.sh uses) are minted self-service:
   sudo ./scripts/stalwart-app-password.sh <email> paperless-intake
 • REST alternative to the admin UI (admin session):
     PUT /api/principal/<account>/script/<name>   (Content-Type: application/sieve)
   then activate the script for the account.
────────────────────────────────────────────────────────────────────────────
SIEVE
}

if $PRINT_SIEVE; then
    print_sieve
    exit 0
fi

# ── status ────────────────────────────────────────────────────────────────────
if [[ "$MODE" == "status" ]]; then
    if [[ ! -f "$STATE_FILE" ]]; then
        echo "paperless-intake: no state file at $STATE_FILE (nothing processed yet)"
    else
        python3 - "$STATE_FILE" <<'PY'
import json, sys
st = json.load(open(sys.argv[1]))
done = st.get("done", {})
print("state file:", sys.argv[1])
for box, uids in sorted(done.items()):
    print(f"  {box}: {len(uids)} message(s) processed")
print("  distinct attachment hashes seen:", len(st.get("seen_sha", [])))
PY
    fi
    exit 0
fi

# ── preflight ─────────────────────────────────────────────────────────────────
if [[ -z "$IMAP_USER" ]]; then
    echo "paperless-intake: PAPERLESS_INTAKE_IMAP_USER is not set" >&2
    exit 2
fi
if [[ -n "$TOKEN_FILE" && -n "$IMAP_PASSWORD" ]]; then
    echo "paperless-intake: set either PAPERLESS_INTAKE_TOKEN_FILE (XOAUTH2) or PAPERLESS_INTAKE_IMAP_PASSWORD (PLAIN), not both" >&2
    exit 2
fi
if [[ -z "$TOKEN_FILE" && -z "$IMAP_PASSWORD" ]]; then
    echo "paperless-intake: no auth source — set PAPERLESS_INTAKE_IMAP_PASSWORD (app password) or PAPERLESS_INTAKE_TOKEN_FILE (XOAUTH2)" >&2
    exit 2
fi
if [[ -n "$TOKEN_FILE" && ! -f "$TOKEN_FILE" ]]; then
    echo "paperless-intake: token file not found: $TOKEN_FILE" >&2
    exit 2
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "paperless-intake: python3 is required (host has it; netns variants too)" >&2
    exit 2
fi

# ── one poll pass ─────────────────────────────────────────────────────────────
run_pass() {
    local pi_dry=0
    [[ $DRY_RUN == true ]] && pi_dry=1
    export PI_HOST="$IMAP_HOST" PI_PORT="$IMAP_PORT" PI_USER="$IMAP_USER" \
           PI_MAILBOX="$MAILBOX" PI_CONSUME_DIR="$CONSUME_DIR" \
           PI_STATE_FILE="$STATE_FILE" PI_DRY_RUN="$pi_dry" \
           PI_INVOICE_TAG="$INVOICE_TAG"
    if [[ -n "$TOKEN_FILE" ]]; then
        local pi_token
        pi_token="$(cat "$TOKEN_FILE")"
        export PI_TOKEN="$pi_token"
    else
        export PI_TOKEN=""
        export PI_PASSWORD="$IMAP_PASSWORD"
    fi

    python3 <<'PY'
import email, hashlib, imaplib, json, os, re, sys, time
import xml.etree.ElementTree as ET
from email.header import decode_header

def die(code, msg):
    print(f"paperless-intake: {msg}", file=sys.stderr)
    sys.exit(code)

host, port = os.environ["PI_HOST"], int(os.environ["PI_PORT"])
user, mailbox = os.environ["PI_USER"], os.environ["PI_MAILBOX"]
consume, statef = os.environ["PI_CONSUME_DIR"], os.environ["PI_STATE_FILE"]
dry = os.environ["PI_DRY_RUN"] == "1"
token, password = os.environ.get("PI_TOKEN", ""), os.environ.get("PI_PASSWORD", "")

# ── classification — P2-2 GoBD intake loop (docs/paperless-intake.md) ──────
# Invoice-shape detection + ZUGFeRD/XRechnung metadata extraction, stdlib
# only. Tiers: (1) parsed CII/UBL e-invoice XML, (2) ZUGFeRD-in-PDF/A-3
# byte sniff, (3) filename/subject heuristics. Every drop gets a sidecar;
# invoice-shaped drops also land in the tag subfolder.
RETENTION_TAG = "gobd-10y"         # GoBD retention label (10 years, §147 AO)
RETENTION_YEARS = 10
SIDECAR_SUFFIX = ".metadata.json"  # excluded from consumption via
                                   # PAPERLESS_CONSUMER_IGNORE_PATTERNS
INVOICE_TAG_SLUG = re.sub(r"[^A-Za-z0-9._-]", "-",
                          os.environ.get("PI_INVOICE_TAG", "invoice")) \
                   or "invoice"
INVOICE_HINT_RE = re.compile(
    r"(rechnung|invoice|inv[-_ ]?[0-9]|factur[-_]?x|zugferd|e[-_]?rechnung"
    r"|gutschrift|credit[-_ ]?note)", re.IGNORECASE)
FORMAT_TAGS = {"cii": "zugferd", "ubl": "xrechnung", "pdf-zugferd": "zugferd"}


def _local(tag):
    """namespace-free local name of an ElementTree tag."""
    return tag.rsplit("}", 1)[-1]


def _descendant(el, name):
    """first descendant with the given LOCAL tag name (depth-first)."""
    for child in el.iter():
        if child is not el and _local(child.tag) == name:
            return child
    return None


def _child(el, name):
    if el is None:
        return None
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _text(el):
    return el.text.strip() if el is not None and el.text else None


def _amount(el):
    """(float, currencyID) of a CII/UBL amount element."""
    if el is None:
        return None, None
    cur = next((v for k, v in el.attrib.items() if _local(k) == "currencyID"),
               None)
    txt = _text(el)
    try:
        return (float(txt.replace(",", ".")) if txt else None), cur
    except ValueError:
        return None, cur


def _iso_date(txt):
    """normalize CII format-102 (YYYYMMDD) or UBL (YYYY-MM-DD) to ISO."""
    if not txt:
        return None
    t = txt.strip()
    if re.fullmatch(r"[0-9]{8}", t):
        return f"{t[0:4]}-{t[4:6]}-{t[6:8]}"
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", t):
        return t
    return None


def _cii_meta(root):
    """UN/CEFACT CII: ZUGFeRD 2.x / Factur-X and XRechnung-CII payloads."""
    m = {}
    seller = _descendant(root, "SellerTradeParty")
    if seller is not None:
        m["vendor"] = _text(_descendant(seller, "Name"))
    doc = _descendant(root, "ExchangedDocument")
    if doc is not None:
        m["number"] = _text(_child(doc, "ID"))
        m["date"] = _iso_date(_text(_descendant(doc, "DateTimeString")))
    sums = _descendant(root, "SpecifiedTradeSettlementHeaderMonetarySummation")
    if sums is not None:
        m["amount"], m["currency"] = _amount(
            _child(sums, "GrandTotalAmount"))
    return m


def _ubl_meta(root):
    """OASIS UBL Invoice-2 (XRechnung UBL CIUS)."""
    m = {}
    supplier = _descendant(root, "AccountingSupplierParty")
    if supplier is not None:
        m["vendor"] = _text(_descendant(supplier, "Name"))
    m["number"] = _text(_child(root, "ID"))
    m["date"] = _iso_date(_text(_descendant(root, "IssueDate")))
    totals = _descendant(root, "LegalMonetaryTotal")
    if totals is not None:
        m["amount"], m["currency"] = _amount(_child(totals, "PayableAmount"))
    return m


def _retention(iso_date):
    """GoBD retention record: 10 years from the document (issue) date."""
    rec = {"label": RETENTION_TAG, "years": RETENTION_YEARS,
           "retain_until": None}
    if iso_date:
        try:
            y, mo, d = (int(p) for p in iso_date.split("-"))
            ry = y + RETENTION_YEARS
            if (mo, d) == (2, 29) and not (
                    ry % 4 == 0 and (ry % 100 != 0 or ry % 400 == 0)):
                d = 28
            rec["retain_until"] = f"{ry:04d}-{mo:02d}-{d:02d}"
        except ValueError:
            pass
    return rec


def classify(filename, subject, payload):
    """Invoice-shape + e-invoice metadata for one attachment (stdlib only).

    Returns the dict stored under `classification` in the sidecar JSON —
    the schema contract is docs/paperless-intake.md.
    """
    name = (filename or "").lower()
    subj = subject or ""
    meta = {"invoice": False, "format": None, "confidence": "none",
            "vendor": None, "number": None, "date": None, "amount": None,
            "currency": None}
    root = None
    probe = payload[:1048576]
    looks_xml = (name.endswith(".xml") or probe.lstrip()[:5] == b"<?xml"
                 or b"<CrossIndustryInvoice" in probe or b"<Invoice" in probe)
    if looks_xml and len(payload) <= 8 * 1024 * 1024:
        try:
            root = ET.fromstring(payload)
        except ET.ParseError:
            root = None
    if root is not None and _local(root.tag) == "CrossIndustryInvoice":
        meta.update(_cii_meta(root))
        meta["format"], meta["confidence"] = "cii", "parsed"
    elif root is not None and _local(root.tag) == "Invoice":
        meta.update(_ubl_meta(root))
        meta["format"], meta["confidence"] = "ubl", "parsed"
    else:
        blob = probe.lower()
        if name.endswith(".pdf") and (b"factur-x" in blob or b"zugferd" in blob
                                      or b"/zf" in blob):
            # ZUGFeRD 2.x embeds the CII sidecar (factur-x.xml) in a PDF/A-3;
            # deep extraction would need a PDF lib — sniff + document it.
            meta["format"], meta["confidence"] = "pdf-zugferd", "sniffed"
        else:
            hinted_name = bool(INVOICE_HINT_RE.search(name))
            # the SUBJECT tier only counts for document-like attachments:
            # image parts are inline logos in nine of ten invoice mails —
            # tagging every PNG of an invoice mail as an invoice would
            # pollute the archive (found in the offline e2e rig).
            doc_like = name.endswith((".pdf", ".xml"))
            if hinted_name or (doc_like and INVOICE_HINT_RE.search(subj)):
                meta["confidence"] = "heuristic"
    meta["invoice"] = meta["format"] is not None \
        or meta["confidence"] == "heuristic"
    if meta["invoice"]:
        meta["retention"] = _retention(meta["date"])
    return meta


def tags_for(meta):
    """paperless tags for a classified drop (folder name = tag upstream)."""
    if not meta.get("invoice"):
        return []
    tags = [INVOICE_TAG_SLUG]
    fmt = FORMAT_TAGS.get(meta.get("format"))
    if fmt:
        tags.append(fmt)
    tags.append(RETENTION_TAG)
    return tags


def _decode_hdr(value):
    if not value:
        return ""
    out = []
    for chunk, enc in decode_header(str(value)):
        out.append(chunk.decode(enc or "utf-8", "replace")
                   if isinstance(chunk, bytes) else chunk)
    return "".join(out).strip()


def write_sidecar(final, mailbox, uid, msg, fn, payload, sha, meta, tags,
                  consume):
    """drop the GoBD evidence record NEXT to the consumed file (atomic)."""
    sidecar = {
        "schema": "opensme.paperless-intake/1",
        "classify_version": 1,
        "source": {
            "mailbox": mailbox,
            "uid": uid,
            "message_id": _decode_hdr(msg.get("Message-ID")),
            "subject": _decode_hdr(msg.get("Subject")),
            "from": _decode_hdr(msg.get("From")),
            "mail_date": _decode_hdr(msg.get("Date")),
        },
        "file": {"name": fn, "bytes": len(payload), "sha256": sha},
        "classification": meta,
        "tags": tags,
        "consumed_as": os.path.relpath(final, consume),
    }
    tmp = final + SIDECAR_SUFFIX + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(sidecar, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, final + SIDECAR_SUFFIX)


try:
    m = imaplib.IMAP4(host, port, timeout=30)
except Exception as e:
    die(3, f"cannot reach IMAP {host}:{port} — {e}")

try:
    if token:  # XOAUTH2 (live OIDC access token)
        m.authenticate("XOAUTH2",
                       lambda _: f"user={user}\x01auth=Bearer {token}\x01\x01".encode())
    else:      # PLAIN with an app password (see stalwart-app-password.sh)
        m.login(user, password)
except Exception as e:
    die(3, f"auth failed for {user} on {host}:{port} — {e}")

# READ-ONLY select: the consumer never marks mail \Seen, never deletes —
# copy semantics by construction.
typ, data = m.select(mailbox, readonly=True)
if typ != "OK":
    boxes = b", ".join(m.list()[1]).decode(errors="replace")
    m.logout()
    die(3, f"cannot select mailbox '{mailbox}' — try one of: {boxes}")

uidvalidity = None
typ, data = m.status(mailbox, "(UIDVALIDITY)")
if typ == "OK":
    mv = re.search(r"UIDVALIDITY (\d+)", data[0].decode(errors="replace"))
    uidvalidity = mv.group(1) if mv else None

typ, data = m.uid("search", None, "ALL")
uids = data[0].split() if typ == "OK" else []
uids = [u.decode() for u in uids]

os.makedirs(os.path.dirname(statef), exist_ok=True)
state = {"uidvalidity": {}, "done": {}, "seen_sha": []}
if os.path.exists(statef):
    try:
        state = json.load(open(statef))
    except Exception:
        pass  # corrupt state → start over (hash dedupe below still guards)
if uidvalidity:
    prev = state["uidvalidity"].get(mailbox)
    if prev and prev != uidvalidity:
        print(f"paperless-intake: UIDVALIDITY for {mailbox} changed "
              f"({prev} -> {uidvalidity}) — forgetting per-UID history")
        state["done"][mailbox] = []
state["uidvalidity"][mailbox] = uidvalidity or ""
done = set(state["done"].get(mailbox, []))
seen_sha = set(state["seen_sha"])

dropped, skipped = 0, 0
classified = 0
for uid in uids:
    if uid in done:
        skipped += 1
        continue
    typ, data = m.uid("fetch", uid, "(RFC822)")
    if typ != "OK" or not data or not data[0]:
        print(f"paperless-intake: fetch failed for uid {uid} — skipping")
        continue
    msg = email.message_from_bytes(data[0][1])
    subject = _decode_hdr(msg.get("Subject"))
    for part in msg.walk():
        fn = part.get_filename()
        if not fn or part.get_content_maintype() == "multipart":
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        sha = hashlib.sha256(payload).hexdigest()
        if sha in seen_sha:
            print(f"  uid {uid}: {fn} — already dropped earlier (hash match)")
            continue
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", fn).lstrip(".") or "attachment.bin"
        ts = time.strftime("%Y%m%d-%H%M%S")
        meta = classify(fn, subject, payload)
        tags = tags_for(meta)
        # invoice-shaped drops land in the tag subfolder — paperless' mode
        # PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS (services/paperless.yml) turns
        # the folder name into tags on the ingested document. Everything else
        # stays in the consume root, untagged (behavior unchanged).
        target_dir = os.path.join(consume, INVOICE_TAG_SLUG) \
            if meta["invoice"] else consume
        final = os.path.join(target_dir, f"{ts}-uid{uid}-{safe}")
        if dry:
            print(f"  [dry-run] would drop uid {uid}: {fn} "
                  f"({len(payload)} bytes) -> {final} "
                  f"[invoice={meta['invoice']} fmt={meta['format']} "
                  f"tags={','.join(tags) or '-'}]")
            continue
        os.makedirs(target_dir, exist_ok=True)
        tmp = final + ".part"
        with open(tmp, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, final)  # atomic: paperless never sees a partial file
        write_sidecar(final, mailbox, uid, msg, fn, payload, sha, meta, tags,
                      consume)
        seen_sha.add(sha)
        dropped += 1
        if meta["invoice"]:
            classified += 1
        print(f"  uid {uid}: dropped {fn} ({len(payload)} bytes) -> {final} "
              f"tags={','.join(tags) or '-'} sidecar={fn}.metadata.json")
    if not dry:
        done.add(uid)

if not dry:
    state["done"][mailbox] = sorted(done)
    state["seen_sha"] = sorted(seen_sha)
    tmpf = statef + ".part"
    with open(tmpf, "w") as fh:
        json.dump(state, fh, indent=1)
    os.replace(tmpf, statef)

m.logout()
print(f"paperless-intake: {mailbox}@{user} — {len(uids)} message(s), "
      f"{skipped} already handled, {dropped} attachment(s) "
      f"{'would be dropped' if dry else 'dropped'} "
      f"({classified} invoice-shaped → {INVOICE_TAG_SLUG}/, "
      f"{'sidecars planned' if dry else 'sidecars written'})"
      f"{' [dry-run]' if dry else ''}")
PY
}

# ── consume dir sanity (fail fast, before any IMAP chatter) ───────────────────
if [[ ! -d "$CONSUME_DIR" ]]; then
    echo "paperless-intake: consume dir does not exist (or is not accessible): $CONSUME_DIR" >&2
    echo "  (deployed stack: ./services/paperless-consume next to docker-compose.yml;" >&2
    echo "   /opt paths are root-owned — run this script via sudo)" >&2
    exit 4
fi
if [[ $DRY_RUN == false && ! -w "$CONSUME_DIR" ]]; then
    echo "paperless-intake: consume dir not writable: $CONSUME_DIR" >&2
    exit 4
fi

if [[ "$MODE" == "loop" ]]; then
    trap 'echo "paperless-intake: loop stopped"; exit 0' INT TERM
    while true; do
        run_pass
        sleep "$LOOP_SECS"
    done
else
    run_pass
fi
