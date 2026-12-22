#!/usr/bin/env bash
# smoke-mail-auth.sh — LIVE-SMOKE verifier for the P3-1 mail-deliverability contract.
#
# docs/mail-deliverability.md documents the record sheet (SPF / DKIM / DMARC
# / TLSRPT / MTA-STS) and the spam-score rationale: DMARC-less senders score
# as spam (docs/af-int-T3-paperless.txt), so a sender whose DMARC evaluation
# fails gets real invoices filed to "Junk" — the incoming-invoice loop (P2-2)
# misfiles them. Until now the verification was three hand-run `dig` calls
# plus a mail-tester round-trip (doc §"Blockers / follow-ups"). This script
# makes that verification repeatable:
#
#   resolve the published record set, assert each record is PRESENT and
#   WELL-FORMED (SPF authorizes the fleet relay and soft-fails the world,
#   DMARC carries the ramp policy + rua + strict alignment, DKIM carries a
#   real key — never the pending placeholder), then parse the spam verdict
#   for a delivered probe mail (X-Spam-Status/-Score vs threshold +
#   Authentication-Results spf/dkim/dmarc verdicts).
#
# Usage:
#   ./scripts/smoke-mail-auth.sh                      # live: dig + header analysis
#   ./scripts/smoke-mail-auth.sh --dry-run            # print the record set, ZERO network
#   ./scripts/smoke-mail-auth.sh --selftest           # offline fixture journeys
#   ./scripts/smoke-mail-auth.sh --fixture FILE       # offline: JSON {dns: {...}, headers: "..."}
#   ./scripts/smoke-mail-auth.sh --headers FILE       # RFC822 probe mail (spam-half input)
#   ./scripts/smoke-mail-auth.sh --domain D --selector S --threshold N
#
# Configuration (env, with defaults):
#   SMOKE_MAIL_AUTH_DOMAIN       mail domain                (OPENSME_DOMAIN)
#   SMOKE_MAIL_AUTH_SELECTOR     DKIM selector              (v1-rsa-20261201)
#   SMOKE_MAIL_AUTH_SPF_IP       authorized egress ip4      (195.90.216.140)
#   SMOKE_MAIL_AUTH_HEADERS      path to the delivered probe mail (spam half)
#   SMOKE_MAIL_AUTH_SPAM_THRESHOLD  max accepted spam score (5)
#
# The spam half reads the DELIVERED message: run the invoice live-smoke
# (scripts/smoke-invoice-mail.sh), save the delivered copy from the mailbox
# (or the seed/evaluator copy, e.g. mail-tester) and pass it via --headers.
# In fixture mode the headers ride inside the fixture JSON — fully offline.
#
# Exit codes: 0 pass · 1 usage/fixture error · 2 missing prerequisite (dig)
#             3 record set invalid/missing (e.g. no DMARC)
#             4 spam verdict red (score over threshold / auth not aligned)
#
# Contract: docs/mail-deliverability.md §"Live-smoke verification", wired as
# tests/00-static/check_live_smokes.py (dry-run must make NO network call —
# proven with a dig-less PATH — and the fixtures must catch a missing DMARC).

set -euo pipefail

DOMAIN="${SMOKE_MAIL_AUTH_DOMAIN:-${OPENSME_DOMAIN:-home.opensme.graphwiz.ai}}"
SELECTOR="${SMOKE_MAIL_AUTH_SELECTOR:-v1-rsa-20261201}"
SPF_IP="${SMOKE_MAIL_AUTH_SPF_IP:-195.90.216.140}"
THRESHOLD="${SMOKE_MAIL_AUTH_SPAM_THRESHOLD:-5}"
HEADERS="${SMOKE_MAIL_AUTH_HEADERS:-}"

MODE="live"
FIXTURE=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run)  MODE="dry-run" ;;
        --selftest) MODE="selftest" ;;
        --fixture)  shift; MODE="fixture"; FIXTURE="${1:-}" ;;
        --headers)  shift; HEADERS="${1:-}" ;;
        --domain)   shift; DOMAIN="${1:-}" ;;
        --selector) shift; SELECTOR="${1:-}" ;;
        --ip)       shift; SPF_IP="${1:-}" ;;
        --threshold) shift; THRESHOLD="${1:-}" ;;
        -h|--help)  sed -n '2,44p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "smoke-mail-auth: unknown argument: $1 (try --help)" >&2; exit 1 ;;
    esac
    shift
done

if [ "$MODE" = "fixture" ] && [ -z "$FIXTURE" ]; then
    echo "smoke-mail-auth: --fixture needs a JSON file ({dns: {...}, headers: ...})" >&2
    exit 1
fi

command -v python3 >/dev/null 2>&1 || {
    echo "smoke-mail-auth: python3 is required (stdlib only, no deps)" >&2
    exit 2
}

export SMOKE_AUTH_DOMAIN="$DOMAIN" \
       SMOKE_AUTH_SELECTOR="$SELECTOR" \
       SMOKE_AUTH_SPF_IP="$SPF_IP" \
       SMOKE_AUTH_THRESHOLD="$THRESHOLD" \
       SMOKE_AUTH_HEADERS="$HEADERS" \
       SMOKE_AUTH_MODE="$MODE" \
       SMOKE_AUTH_FIXTURE="$FIXTURE"

exec python3 - "$MODE" "$FIXTURE" <<'PY'
import json
import os
import re
import subprocess
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "live"
FIXTURE = sys.argv[2] if len(sys.argv) > 2 else ""


def cfg():
    """Resolved configuration — bash already applied the documented defaults."""
    return {
        "domain": os.environ.get("SMOKE_AUTH_DOMAIN", ""),
        "selector": os.environ.get("SMOKE_AUTH_SELECTOR", ""),
        "spf_ip": os.environ.get("SMOKE_AUTH_SPF_IP", ""),
        "threshold": float(os.environ.get("SMOKE_AUTH_THRESHOLD", "5")),
        "headers": os.environ.get("SMOKE_AUTH_HEADERS", ""),
    }


class NetworkDisabled(RuntimeError):
    """Raised when a resolution seam is touched in a mode that forbids it."""


def _net_forbidden():
    """Every mode except the live run is OFFLINE by contract: --dry-run must
    make no network call (the check proves this with a dig-less PATH) and
    --selftest/--fixture must be reproducible in a hermetic sandbox. The seam
    below enforces that at the single resolution point, so a regression in
    the record/spam paths cannot silently go on the wire."""
    return os.environ.get("SMOKE_AUTH_MODE", "live") != "live"


def dig_txt(name, conf):
    """Transport seam — the ONLY place that touches the network (live DNS).
    Returns the TXT answer strings with the dig quoting stripped; an empty
    list means "no record published" (the NXDOMAIN/no-answer case)."""
    if FIXTURE:
        return fixture_dns(name)
    if _net_forbidden():
        raise NetworkDisabled("dry-run forbids network: no DNS query for " + name)
    import shutil
    if shutil.which("dig") is None:
        print("smoke-mail-auth: dig is not installed — the live record check "
              "needs it (dnsutils); use --dry-run/--fixture for the offline "
              "modes", file=sys.stderr)
        raise SystemExit(2)
    proc = subprocess.run(["dig", "+short", "TXT", name],
                          capture_output=True, text=True, timeout=20)
    out = []
    for line in proc.stdout.splitlines():
        line = line.strip().strip('"')
        if line:
            out.append(line)
    return out


# ── fixture plumbing (offline) ────────────────────────────────────────────

_FIXTURE_CACHE = None


def _fixture():
    global _FIXTURE_CACHE
    if _FIXTURE_CACHE is None:
        try:
            with open(FIXTURE, "r", encoding="utf-8") as handle:
                _FIXTURE_CACHE = json.load(handle)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"smoke-mail-auth: fixture {FIXTURE} unreadable: {exc}")
    return _FIXTURE_CACHE


def fixture_dns(name):
    """Fixtures are keyed by the exact DNS name the live path resolves; the
    logical aliases spf/dmarc/dkim are accepted so a hand-written fixture
    stays domain-independent. dig quoting ('"v=spf1 …"') is stripped here
    too, so a transcribed dig block pastes in verbatim."""
    dns = _fixture().get("dns") or {}
    keys = [name]
    if name == cfg()["domain"]:
        keys.append("spf")
    elif name == "_dmarc." + cfg()["domain"]:
        keys.append("dmarc")
    elif name.endswith("._domainkey." + cfg()["domain"]):
        keys.append("dkim")
    for key in keys:
        if key in dns:
            return [str(v).strip().strip('"') for v in (dns[key] or []) if str(v).strip()]
    return []


def fixture_headers():
    return str((_fixture() or {}).get("headers") or "")


# ── record-set validation ─────────────────────────────────────────────────

def find_record(lines, prefix):
    """The TXT record with the given tag (v=spf1 / v=DMARC1 / v=DKIM1)."""
    for line in lines:
        if line.startswith(prefix):
            return line
    return ""


def validate_spf(conf, records):
    """SPF must authorize the fleet relay egress and soft-fail the world —
    +all authorizes the ENTIRE internet to send as the domain."""
    spf = find_record(records, "v=spf1")
    if not spf:
        return False, "SPF: no v=spf1 TXT published on " + conf["domain"]
    if "+all" in spf:
        return False, "SPF: +all authorizes the world (never publish +all): " + spf
    if not (spf.endswith("~all") or spf.endswith("-all")):
        return False, "SPF: must end in ~all (softfail) or -all (hardfail): " + spf
    if f"ip4:{conf['spf_ip']}" not in spf and "include:" not in spf:
        return False, (f"SPF: neither ip4:{conf['spf_ip']} (fleet relay egress) "
                       f"nor an include: mechanism present: {spf}")
    return True, "SPF ok (v=spf1, egress authorized, world soft-failed): " + spf


def validate_dmarc(conf, records):
    """DMARC must be present and carry the ramp policy + report target +
    strict alignment. A MISSING DMARC is the exact live failure from
    docs/af-int-T3-paperless.txt: DMARC-less senders score as spam."""
    dmarc = find_record(records, "v=DMARC1")
    if not dmarc:
        return False, ("DMARC: no v=DMARC1 TXT on _dmarc." + conf["domain"]
                       + " — DMARC-less senders score as spam (the Junk-filing "
                         "failure mode, docs/af-int-T3-paperless.txt)")
    policy = re.search(r"\bp=(none|quarantine|reject)\b", dmarc)
    if not policy:
        return False, "DMARC: no valid p= policy (none|quarantine|reject): " + dmarc
    if "rua=mailto:" not in dmarc:
        return False, "DMARC: no rua=mailto: report target: " + dmarc
    if "adkim=s" not in dmarc or "aspf=s" not in dmarc:
        return False, "DMARC: strict alignment (adkim=s; aspf=s) missing: " + dmarc
    return True, f"DMARC ok (p={policy.group(1)}, rua, strict alignment): " + dmarc


def validate_dkim(conf, records):
    """DKIM must carry a REAL public key — the pending placeholder the
    bootstrap refuses to publish would hard-fail every signature."""
    dkim = find_record(records, "v=DKIM1") or find_record(records, "k=rsa")
    name = conf["selector"] + "._domainkey." + conf["domain"]
    if not dkim:
        return False, "DKIM: no v=DKIM1 TXT on " + name
    if "p=pending" in dkim or not re.search(r"\bp=([A-Za-z0-9+/=]{40,})", dkim):
        return False, ("DKIM: placeholder/empty key material (the bootstrap "
                       "refuses to publish a pending TXT): " + name)
    return True, "DKIM ok (real key material published): " + name


def record_findings(conf, resolve):
    """All three P3-1 records, resolved through `resolve(name)` (the seam)."""
    d = conf["domain"]
    findings = []
    ok, msg = validate_spf(conf, resolve(d))
    findings.append((ok, msg))
    ok, msg = validate_dmarc(conf, resolve("_dmarc." + d))
    findings.append((ok, msg))
    ok, msg = validate_dkim(conf, resolve(conf["selector"] + "._domainkey." + d))
    findings.append((ok, msg))
    return findings


# ── spam-score half (header analysis) ─────────────────────────────────────

def parse_verdicts(headers_text):
    """From an RFC822 header block: the Authentication-Results verdicts
    (spf/dkim/dmarc) and the spam score (X-Spam-Score / score= inside
    X-Spam-Status, the Stalwart/Rspamd/SpamAssassin header shapes)."""
    verdicts = {}
    for header in re.findall(r"(?im)^authentication-results:(.*)$", headers_text):
        for key in ("spf", "dkim", "dmarc"):
            match = re.search(r"\b" + key + r"=(pass|fail|softfail|none|neutral"
                              r"|temperror|permerror|quarantine|reject)\b", header)
            if match:
                verdicts.setdefault(key, []).append(match.group(1))
    score = None
    match = re.search(r"(?im)^x-spam-score:\s*([0-9]+(?:\.[0-9]+)?)", headers_text)
    if match:
        score = float(match.group(1))
    status = re.search(r"(?im)^x-spam-status:\s*(yes|no)\b(?:.*?\bscore=(-?[0-9]+(?:\.[0-9]+)?))?",
                       headers_text)
    if status:
        if status.group(2) is not None:
            score = float(status.group(2))
        verdicts["_spam_flag"] = status.group(1)
    return verdicts, score


def spam_findings(conf, headers_text):
    """The delivered-probe verdict: aligned auth + score under threshold.
    Returns (findings, ran) — ran=False when there was nothing to parse."""
    if not headers_text.strip():
        return [("skip", "spam half: no probe headers given (pass --headers "
                         "FILE, or ride them in the fixture JSON)")], False
    verdicts, score = parse_verdicts(headers_text)
    findings = []
    if "_spam_flag" in verdicts:
        flagged = verdicts["_spam_flag"] == "yes"
        findings.append((not flagged,
                         "X-Spam-Status says " + verdicts["_spam_flag"]
                         + (" — the probe mail LANDED IN SPAM" if flagged
                            else " — probe delivered to the inbox")))
    if score is not None:
        findings.append((score <= conf["threshold"],
                         f"spam score {score} vs threshold {conf['threshold']}"
                         + ("" if score <= conf["threshold"]
                            else " — OVER the KPI budget (P3: <5% spam-folder)")))
    for key in ("spf", "dkim", "dmarc"):
        results = verdicts.get(key)
        if results is None:
            continue  # no Authentication-Results header — nothing to judge
        findings.append(("pass" in results and "fail" not in results,
                         f"Authentication-Results {key}: " + ",".join(results)))
    if not findings:
        return [("skip", "spam half: headers carried no X-Spam-*/"
                         "Authentication-Results verdicts")], False
    return findings, True


def load_headers(conf):
    """Spam-half input: fixture JSON (offline) or an RFC822 file (live)."""
    if FIXTURE:
        return fixture_headers()
    path = conf["headers"]
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError as exc:
        raise SystemExit(f"smoke-mail-auth: --headers {path} unreadable: {exc}")


# ── presentation ──────────────────────────────────────────────────────────

def print_record_set(conf):
    """--dry-run plan: the exact record set that WOULD be resolved, with the
    well-formedness contract per record — no DNS query is made."""
    d = conf["domain"]
    print("smoke-mail-auth — plan (dry-run, no network call made)")
    print(f"  1. SPF   TXT {d}")
    print(f"       expect  v=spf1 … ip4:{conf['spf_ip']} … ~all (never +all)")
    print(f"  2. DMARC TXT _dmarc.{d}")
    print("       expect  v=DMARC1; p=none|quarantine|reject; rua=mailto:…;"
          " adkim=s; aspf=s")
    print(f"  3. DKIM TXT {conf['selector']}._domainkey.{d}")
    print("       expect  v=DKIM1; k=rsa; p=<real key> (never p=pending)")
    print(f"  4. spam  verdict: score <= {conf['threshold']} and "
          "Authentication-Results spf/dkim/dmarc=pass")
    print("       input   : "
          + (conf["headers"] or "no probe headers given (spam half skipped)"))
    print("dry-run: no DNS query, no SMTP, no evaluator call")


def report(mode_label, findings_lists, conf):
    """Print all findings, keep the worst failure class, return the exit code
    (0 pass · 3 record red · 4 spam red; skip findings never fail)."""
    code = 0
    for label, findings in findings_lists:
        for status, msg in findings:
            if status == "skip":
                print(f"  SKIP {msg}")
            elif status:
                print(f"  ok   {msg}")
            else:
                print(f"  FAIL {msg}")
                code = 3 if label == "records" else 4
    if code == 0:
        print(f"smoke-mail-auth {mode_label}: PASS")
    else:
        print(f"smoke-mail-auth {mode_label}: FAIL (exit {code})")
    return code


# ── offline selftest ──────────────────────────────────────────────────────

def selftest():
    """Offline proof: every validator accepts a good fixture and REJECTS a
    broken one (missing DMARC, +all, pending DKIM, spammy verdict); the
    seam refuses to dial outside live mode."""
    conf = cfg()
    checks = []

    def check(cond, msg):
        checks.append((bool(cond), msg))

    good_dns = {
        "dns": {
            "spf": ["v=spf1 ip4:" + conf["spf_ip"] + " ~all"],
            "dmarc": ["v=DMARC1; p=none; rua=mailto:dmarc-report@" + conf["domain"]
                      + "; adkim=s; aspf=s"],
            "dkim": ["v=DKIM1; k=rsa; p=" + "A" * 120],
        },
        "headers": ("Authentication-Results: mx.example.org; spf=pass; dkim=pass; "
                    "dmarc=pass header.d=" + conf["domain"] + "\n"
                    "X-Spam-Status: No, score=0.2 required=5.0\n"),
    }

    def journey(fx):
        global FIXTURE, _FIXTURE_CACHE
        FIXTURE = "__selftest__"
        _FIXTURE_CACHE = fx
        resolve = lambda name: fixture_dns(name)  # noqa: E731 — seam stub
        rec = record_findings(conf, resolve)
        sp, ran = spam_findings(conf, fx.get("headers") or "")
        _FIXTURE_CACHE = None
        FIXTURE = ""
        return rec, sp, ran

    rec, sp, ran = journey(good_dns)
    check(all(ok for ok, _ in rec), "good fixture: all three records validate")
    check(ran and all(ok for ok, _ in sp), "good fixture: spam verdict passes (score 0.2, aligned)")

    no_dmarc = {"dns": {k: v for k, v in good_dns["dns"].items() if k != "dmarc"}}
    rec, sp, ran = journey(no_dmarc)
    check(any(not ok and "DMARC" in msg for ok, msg in rec),
          "missing DMARC is caught and named (the Junk-filing failure mode)")

    plus_all = {"dns": {"spf": ["v=spf1 ip4:" + conf["spf_ip"] + " +all"],
                        "dmarc": good_dns["dns"]["dmarc"],
                        "dkim": good_dns["dns"]["dkim"]}}
    rec, _, _ = journey(plus_all)
    check(any(not ok and "+all" in msg for ok, msg in rec),
          "SPF +all is rejected (the world authorized)")

    pending = {"dns": {"spf": good_dns["dns"]["spf"], "dmarc": good_dns["dns"]["dmarc"],
                       "dkim": ["v=DKIM1; k=rsa; p=pending"]}}
    rec, _, _ = journey(pending)
    check(any(not ok and "placeholder" in msg for ok, msg in rec),
          "DKIM p=pending placeholder is rejected")

    spammy = {"dns": good_dns["dns"],
              "headers": "X-Spam-Status: Yes, score=7.4 required=5.0\n"
                         "Authentication-Results: mx; spf=pass; dkim=pass; dmarc=fail\n"}
    rec, sp, ran = journey(spammy)
    check(ran and any(not ok for ok, _ in sp),
          "spammy verdict (score 7.4 + dmarc=fail) is rejected")
    check(all(ok for ok, _ in rec), "record half stays green on a spammy verdict")

    loose = {"dns": good_dns["dns"],
             "headers": "X-Spam-Status: No, score=1.2 required=5.0\n"}
    _, sp, ran = journey(loose)
    check(ran and all(ok for ok, _ in sp),
          "no Authentication-Results header does not fail the spam half")

    check(conf["threshold"] == 5.0, "default spam threshold is 5")

    # The seam bites: outside live mode a resolution attempt must raise.
    os.environ["SMOKE_AUTH_MODE"] = "dry-run"
    try:
        dig_txt(conf["domain"], conf)
        raised = False
    except NetworkDisabled:
        raised = True
    os.environ["SMOKE_AUTH_MODE"] = "selftest"
    check(raised, "the DNS seam refuses to dial in dry-run/selftest mode")

    failed = [msg for ok, msg in checks if not ok]
    for ok, msg in checks:
        print(f"  {'ok  ' if ok else 'FAIL'} {msg}")
    if failed:
        print(f"smoke-mail-auth selftest: {len(failed)} failure(s)")
        return 1
    print(f"smoke-mail-auth selftest: {len(checks)} checks passed (offline)")
    return 0


def main():
    conf = cfg()
    if MODE == "selftest":
        return selftest()
    if MODE == "dry-run":
        print_record_set(conf)
        return 0
    findings = record_findings(conf, lambda name: dig_txt(name, conf))
    headers_text = load_headers(conf)
    spam, ran = spam_findings(conf, headers_text)
    print(f"smoke-mail-auth: domain {conf['domain']} selector "
          f"{conf['selector']} (mode {MODE}"
          + (", fixture (offline)" if FIXTURE else "") + ")")
    code = report("records+spam", [("records", findings), ("spam", spam)], conf)
    if not ran and code == 0:
        print("smoke-mail-auth: NOTE the spam half was skipped — pass a "
              "delivered probe via --headers for the full P3-1 KPI check")
    return code


if __name__ == "__main__":
    sys.exit(main())
PY
