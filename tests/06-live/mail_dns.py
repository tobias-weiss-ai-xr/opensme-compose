#!/usr/bin/env python3
"""
tests/06-live/mail_dns.py — deliverability contract against the live fleet.

Every assertion here failed at some point during the 2026-12-10 window or was
the thing we wished we had checked afterwards. Runs OUTSIDE-IN (DNS + HTTPS +
Stalwart JMAP API through the edge), so it works from any network that can
reach the public hostnames — no shell on the fleet host required.

Env:
  FLEET_MAIL_DOMAIN      default home.opensme.graphwiz.ai
  FLEET_STALWART_URL     default https://mail.home.opensme.graphwiz.ai
  STALWART_ADMIN / STALWART_ADMIN_PASSWORD  (JMAP read; skips API legs if unset)
  RUN_LIVE=1       required, otherwise SKIP (layer policy)

Exit: 0 pass/skip, 1 failures.
"""
import base64
import json
import os
import re
import subprocess
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conftest import Result  # noqa: E402

DOM = os.environ.get("FLEET_MAIL_DOMAIN", "home.opensme.graphwiz.ai")
STALWART = os.environ.get("FLEET_STALWART_URL", "https://mail." + DOM)


_AUTH_NS = {}


def _auth_ns(zone):
    if zone not in _AUTH_NS:
        out = subprocess.run(["dig", "+short", "NS", zone], capture_output=True,
                             text=True, timeout=10).stdout.split()
        _AUTH_NS[zone] = out[0].rstrip(".") if out else ""
    return _AUTH_NS[zone]


def dig_txt(name):
    """TXT records for `name`, retried briefly against the zone's authoritative
    NS — recursive caches serve the negative answer from before publication."""
    import time
    for attempt in range(6):
        try:
            out = subprocess.run(["dig", "+short", "TXT", name], capture_output=True,
                                 text=True, timeout=10).stdout
            vals = [seg.strip('"') for seg in out.splitlines() if seg.strip()]
            if vals:
                return vals
            zone = ".".join(name.split(".")[-2:])
            ns = _auth_ns(zone)
            if ns:
                out = subprocess.run(["dig", "+short", "TXT", "@" + ns, name],
                                     capture_output=True, text=True, timeout=10).stdout
                vals = [seg.strip('"') for seg in out.splitlines() if seg.strip()]
                if vals:
                    return vals
        except Exception:
            pass
        time.sleep(5 * (attempt + 1) // 2)
    return []


FLEET_SSH = os.environ.get("FLEET_SSH", "root@opensme-vm")


def jmap(url, body, user, pw):
    """Call Stalwart JMAP — through the public edge; on 502 (the host->container
    reply path over docker bridges is lossy on this Virtuozzo kernel) fall back
    to the identical call via docker exec on the fleet host."""
    import ssl
    payload = json.dumps(body).encode()
    try:
        req = urllib.request.Request(
            url.rstrip("/") + "/jmap/", data=payload,
            headers={"Content-Type": "application/json",
                     "Authorization": "Basic " + base64.b64encode(
                         f"{user}:{pw}".encode()).decode()})
        ctx = ssl._create_unverified_context()  # per-boot edge cert is fleet-policy; see provision.sh
        with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code != 502:
            raise
    import subprocess
    b64 = base64.b64encode(payload).decode()
    cmd = ("echo " + b64 + " | base64 -d | docker exec -i opensme-stalwart "
           "sh -c 'curl -s -u admin:$STALWART_ADMIN_PASSWORD "
           '-H "Content-Type: application/json" --data-binary @- '
           "http://127.0.0.1:8080/jmap/'")
    out = subprocess.run(["ssh", "-o", "ControlPath=none", FLEET_SSH, cmd],
                         capture_output=True, text=True, timeout=30)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"edge 502 and ssh fallback failed: {out.stderr[:120]}")
    return json.loads(out.stdout)


def http_get(url):
    import ssl
    ctx = ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(url, timeout=15, context=ctx) as r:
            return r.status, r.read(4096).decode("utf-8", "replace")
    except Exception as e:
        return getattr(e, "code", 0), str(e)


def main():
    r = Result("mail/deliverability live")
    if os.environ.get("RUN_LIVE") != "1":
        r.skip("set RUN_LIVE=1 to verify published DNS + Stalwart state")
        r.summary()
        return 0

    # ── published records ──────────────────────────────────────────────
    spf = [t for t in dig_txt(DOM) if t.startswith("v=spf1")]
    if not spf:
        r.fail(f"no SPF TXT at {DOM}")
    else:
        r.ok(f"SPF: {spf[0][:60]}")
    dmarc = [t for t in dig_txt("_dmarc." + DOM) if t.startswith("v=DMARC1")]
    (r.ok if dmarc else r.fail)("DMARC: " + (dmarc[0][:70] if dmarc else "missing"))
    tlsrpt = [t for t in dig_txt("_smtp._tls." + DOM) if t.startswith("v=TLSRPTv1")]
    (r.ok if tlsrpt else r.fail)("TLS-RPT: " + ("published" if tlsrpt else "missing"))

    # ── MTA-STS: TXT id must be at least as new as the policy file ────
    txts = [t for t in dig_txt("_mta-sts." + DOM) if t.startswith("v=STSv1")]
    code, policy = http_get("https://mta-sts." + DOM + "/.well-known/mta-sts.txt")
    if code == 200 and re.search(r"^mode:\s*(testing|enforce|require)", policy, re.M):
        r.ok("mta-sts policy served: " + re.search(r"mode: \w+", policy).group(0))
    else:
        r.fail(f"mta-sts policy endpoint {code} (TXT present={bool(txts)})")
    if txts:
        r.ok("mta-sts TXT published")
    else:
        r.fail("_mta-sts TXT missing (senders must skip policy fetches)")

    # ── DKIM: every ACTIVE Stalwart selector must have a public TXT ───
    user, pw = os.environ.get("STALWART_ADMIN"), os.environ.get("STALWART_ADMIN_PASSWORD")
    if not user or not pw:
        r.skip("STALWART_ADMIN/_PASSWORD unset — skipping JMAP legs")
    else:
        try:
            d = jmap(STALWART, {"using": ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"],
                                "methodCalls": [["x:DkimSignature/get", {"ids": None}, "s"]]},
                     user, pw)
            sigs = d["methodResponses"][0][1].get("list", [])
            try:
                dd = jmap(STALWART, {"using": ["urn:ietf:params:jmap:core",
                             "urn:stalwart:jmap"],
                             "methodCalls": [["x:Domain/get", {"ids": None}, "d"]]}, user, pw)
                dom_of = {e["id"]: e["name"] for e in dd["methodResponses"][0][1]["list"]}
            except Exception:
                dom_of = {}
            missing = []
            for s in sigs:
                sel = s.get("selector", "")
                dom = dom_of.get(s.get("domainId"), DOM)
                if not dom.endswith(".graphwiz.ai"):
                    continue  # internal-only zone (opensme.local) publishes nothing
                algo = "ed25519" if "Ed25519" in str(s.get("@type")) else "rsa"
                txts = [t for t in dig_txt(f"{sel}.{dom}") if t.startswith("v=DKIM1")]
                key = (s.get("publicKey") or "")[:40]
                if not txts:
                    missing.append(f"{sel}.{dom}({algo})")
                elif algo == "rsa" and not any(key[:20] in t for t in txts):
                    # publicKey is DER-b64; the TXT embeds it verbatim after p=
                    missing.append(f"{sel}.{dom}(key-mismatch?)")
            if missing:
                r.fail("selectors without (matching) DNS TXT: " + ", ".join(missing))
            else:
                r.ok(f"all {len(sigs)} active selectors published and aligned")
        except Exception as e:
            r.fail(f"JMAP x:DkimSignature/get: {e}")

        # report mailboxes referenced by rua= must actually exist
        accounts = []
        try:
            d = jmap(STALWART, {"using": ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"],
                                "methodCalls": [["x:Account/get", {"ids": None}, "a"]]}, user, pw)
            accounts = [e["name"] for e in d["methodResponses"][0][1]["list"]]
        except Exception as e:
            r.fail(f"JMAP x:Account/get: {e}")
        for rua in set(re.findall(r"mailto:([a-z-]+)@", " ".join(dig_txt("_dmarc." + DOM) +
                                                     dig_txt("_smtp._tls." + DOM)))):
            (r.ok if rua in accounts else r.fail)(f"rua mailbox '{rua}' exists on Stalwart")

    return 0 if r.summary() else 1


if __name__ == "__main__":
    _rv = main()
    sys.exit(_rv if isinstance(_rv, int) else (0 if _rv else 1))
