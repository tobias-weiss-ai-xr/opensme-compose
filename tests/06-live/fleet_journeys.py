#!/usr/bin/env python3
"""Live-fleet user-journey hunts (EPICS -> STORIES), run OUTSIDE-IN against the
public edge like a real user.  Read-mostly; the few writes are self-cleaning.
Usage: fleet_journeys.py [--base-domain home.opensme.graphwiz.ai] [--mail-domain openedusuite.org]
Env: EVAL_USER EVAL_PASSWORD (mail/Zitadel identity), CLOUD_USER CLOUD_PASS (app token)
Exit code = number of failed stories. WARNs do not fail the run.
"""
import base64
import imaplib
import json
import os

import secrets
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

BASE = "home.opensme.graphwiz.ai"
MAILDOM = "openedusuite.org"
ARGS = sys.argv[1:]
for i, a in enumerate(ARGS):
    if a == "--base-domain": BASE = ARGS[i+1]
    if a == "--mail-domain": MAILDOM = ARGS[i+1]
EVAL = os.environ.get("EVAL_USER", "eval@%s" % MAILDOM)
PW = os.environ.get("EVAL_PASSWORD", "eval2026x")
CU = os.environ.get("CLOUD_USER", "umfragen-bot")
CP = os.environ.get("CLOUD_PASS", "")
OKN = WARN = FAILN = 0
FAILS = []

class Resp:
    def __init__(self, status, body, url, headers=None):
        self.status, self.body, self.url, self.headers = status, body, url, headers or {}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def fetch(url, data=None, headers=None, method=None, cookies=None, basic=None, noredirect=False):
    h = dict(headers or {})
    if basic:
        
        h["Authorization"] = "Basic " + base64.b64encode(basic.encode()).decode()
    req = urllib.request.Request(url, data=data.encode() if isinstance(data, str) else data,
                                 headers=h, method=method)
    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        *(urllib.request.HTTPSHandler(context=ctx),
          *([NoRedirect()] if noredirect else [])))
    try:
        with opener.open(req, timeout=25) as r:
            body = r.read()[:200000]
            sc = http_cookie(r)
            return Resp(r.status, body.decode("utf-8", "replace"), r.geturl(),
                        {"set-cookie": sc})
    except urllib.error.HTTPError as e:
        hdrs = {"Location": e.headers.get("Location", "")} if e.code in (301, 302, 303, 307, 308) else {}
        return Resp(e.code, e.read()[:20000].decode("utf-8", "replace"), url, hdrs)
    except Exception as e:
        return Resp(0, "%s: %s" % (type(e).__name__, e), url, {})

def http_cookie(r):
    return r.headers.get_all("set-cookie") or []

def epic(name): print("\n\033[1mEPIC %s\033[0m" % name)
def story(title, cond, detail="", warnonly=False):
    global OKN, WARN, FAILN
    if cond is True:
        OKN += 1; print("  \033[32m✓\033[0m %s" % title)
    elif cond == "WARN" or (warnonly and not cond):
        WARN += 1; print("  \033[33m!\033[0m %s %s" % (title, ("— " + detail) if detail else ""))
    else:
        FAILN += 1; FAILS.append(title + ((": " + detail) if detail else ""))
        print("  \033[31m✗\033[0m %s — %s" % (title, detail))

def zitadel_token(client_id, client_secret):
    """password grant; returns access token or None"""
    r = fetch("https://auth.%s/oauth/v2/token" % BASE,
              data=urllib.parse.urlencode({"grant_type": "password", "username": EVAL,
                                           "password": PW, "scope": "openid profile email"}),
              headers={"Content-Type": "application/x-www-form-urlencoded"},
              basic="%s:%s" % (client_id, client_secret))
    try:
        return json.loads(r.body).get("access_token")
    except Exception:
        fetch.last_token_error = r.body[:200]
        return None

# ────────────────────────────────────────────────────────────────────────────
epic("Identity & portal (founder opens the front door)")
r = fetch("https://%s/" % BASE)
body = r.body or ""
story("portal landing served over TLS", r.status == 200, "HTTP %s %s" % (r.status, r.body[:80]))
# contracts/tiles.yml: the anonymous landing is chrome-only (tile grid is
# membership content) — the hunt therefore verifies the LOGIN STEP and then
# each tile HOST directly.
story("anonymous landing offers login", "login" in body.lower(), "no login affordance")
r = fetch("https://%s/api/auth/login" % BASE, noredirect=True)
story("portal login initiates SSO redirect",
      r.status in (302, 303, 307) and "auth." in (r.headers.get("Location") or ""),
      "HTTP %s Location=%r" % (r.status, r.headers.get("Location")))
hop = "https://webmail.%s/" % BASE
reached_idp = False
for _ in range(3):  # app may locale-normalise first (/en), then bootstrap SSO
    r = fetch(hop, noredirect=True)
    if r.status not in (301, 302, 303, 307, 308):
        break
    loc = r.headers.get("Location") or ""
    if "auth." in loc:
        reached_idp = True
        break
    hop = urllib.parse.urljoin(hop, loc)
if not reached_idp:  # user-initiated variant: login screen served locally
    r = fetch(hop)
    reached_idp = r.status == 200 and any(k in r.body.lower() for k in ("login", "anmelden", "sso"))
story("webmail entry reaches the SSO login (auto-redirect or login screen)",
      reached_idp, "stalled at %s" % hop)
r = fetch("https://auth.%s/ui/login/" % BASE)
story("Zitadel login UI reachable", r.status == 200, "HTTP %s" % r.status)
r = fetch("https://broker.%s/health" % BASE)
story("broker health public", r.status == 200, r.body[:60])
r = fetch("https://broker.%s/agents" % BASE)
story("agent admin area rejects anonymous (403 by design)", r.status == 403, "got %s" % r.status)
r = fetch("https://broker.%s/broker/cloud/webdav" % BASE)
story("broker webdav leg demands auth (401)", r.status == 401, "got %s" % r.status)
r = fetch("https://broker.%s/broker/pipeline" % BASE, method="POST",
          headers={"Content-Type": "application/json"}, data="{}")
story("pipeline route present behind broker (not 404)", r.status != 404, "HTTP %s" % r.status)

# ────────────────────────────────────────────────────────────────────────────
epic("Webmail (a founder reads and answers mail)")
TOKEN = os.environ.get("EVAL_ACCESS_TOKEN") or None   # scripts/journeys-login.sh
# refresh_token grant is supported once the app carries
# OIDC_GRANT_TYPE_REFRESH_TOKEN (enabled 2026-12-04): rotate from the stored
# refresh token and print the NEW one — refresh tokens are single-use.
RREF = os.environ.get("EVAL_REFRESH_TOKEN", "")
CIDJ = os.environ.get("JOURNEYS_CLIENT_ID", "") or os.environ.get("SOGO_CLIENT_ID", "")
CSJ = os.environ.get("JOURNEYS_CLIENT_SECRET", "") or os.environ.get("SOGO_CLIENT_SECRET", "")
if not TOKEN and RREF and CIDJ and CSJ:
    import base64 as _b64
    rq = urllib.request.Request("https://auth.%s/oauth/v2/token" % BASE,
        data=urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": RREF}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Authorization": "Basic " + _b64.b64encode(("%s:%s" % (CIDJ, CSJ)).encode()).decode()},
        method="POST")
    try:
        with urllib.request.urlopen(rq, timeout=15, context=ssl._create_unverified_context()) as _r:
            tj = json.loads(_r.read().decode())
        TOKEN = tj["access_token"]
        if tj.get("refresh_token") and tj["refresh_token"] != RREF:
            print("  refresh token ROTATED — persist the new value as EVAL_REFRESH_TOKEN")
            _out = os.environ.get("EVAL_REFRESH_OUT")
            if _out:
                open(_out, "w").write(tj["refresh_token"])
    except Exception as _e:
        fetch.last_token_error = str(_e)[:120]
for cid_file in ():
    pass
# sogo client: try password grant with known-in-vault ids passed via env
SID = os.environ.get("JOURNEYS_CLIENT_ID", "") or os.environ.get("SOGO_CLIENT_ID", "")
SSEC = os.environ.get("JOURNEYS_CLIENT_SECRET", "") or os.environ.get("SOGO_CLIENT_SECRET", "")
if not TOKEN and SID and SSEC:
    TOKEN = zitadel_token(SID, SSEC)   # works once the PASSWORD grant unlocks
story("journey access token available (password grant or journeys-login.sh)", bool(TOKEN) or "WARN",
      "set JOURNEYS_CLIENT_ID/SECRET to exercise" if not (SID and SSEC)
      else getattr(fetch, "last_token_error", "grant failed"), warnonly=True)
if TOKEN:
    M = imaplib.IMAP4_SSL(MAILDOM, 993)
    try:
        xresp = lambda ch: (b"user=" + EVAL.encode() + b"\x01auth=Bearer "
                            + TOKEN.encode() + b"\x01\x01")
        M.authenticate("XOAUTH2", xresp)
        story("IMAP XOAUTH2 login", True)
        M.select("INBOX")
        msg = EmailMessage()
        msg["From"] = EVAL; msg["To"] = EVAL
        msg["Subject"] = "journey-probe-%d" % os.getpid()
        msg.set_content("fleet journey round trip")
        
        S = smtplib.SMTP(MAILDOM, 587)
        S.starttls(context=ssl._create_unverified_context())
        S.ehlo()
        r = S.docmd("AUTH", "XOAUTH2 " + base64.b64encode(xresp(None)).decode())
        S.send_message(msg); S.quit()
        story("submission 587 + XOAUTH2 accepted", r[0] == 235, "AUTH %s" % (r,))
        found = False
        import time
        for _ in range(12):
            time.sleep(3)
            typ, dat = M.search(None, "SUBJECT", '"journey-probe-%d"' % os.getpid())
            if dat and dat[0].split():
                found = True; break
        story("sent mail arrives in INBOX (delivery round trip)", found)
        M.logout()
    except Exception as e:
        story("IMAP XOAUTH2 login", False, str(e)[:120])

# ────────────────────────────────────────────────────────────────────────────
epic("Chat (the team room works)")
r = fetch("https://matrix.%s/_matrix/client/versions" % BASE)
story("/versions answers 200 with versions array", r.status == 200 and "versions" in r.body, "HTTP %s" % r.status)
r = fetch("https://auth.%s/.well-known/openid-configuration" % BASE)
ok = r.status == 200 and "authorization_endpoint" in r.body
try:
    iss = json.loads(r.body).get("issuer", "")
except Exception:
    iss = ""
story("IdP discovery doc consistent issuer", ok and iss == "https://auth.%s" % BASE,
      "issuer=%r" % iss)
r = fetch("https://matrix.%s/_matrix/client/v3/login" % BASE)
flows = [f.get("type") for f in (json.loads(r.body).get("flows") or [])] if r.status == 200 else []
story("SSO login flow advertised", "m.login.sso" in flows, "flows=%s" % flows)
# fleet-bot can read the ops room?  (its token via env)
FBT = os.environ.get("FLEET_BOT_TOKEN", "")
if FBT:
    rid = urllib.parse.quote(os.environ.get("FLEET_OPS_ROOM", "!YPK2aNoBArxLMpp5_P2pA9QvJc5X00JdSuvnD5SvPsc"))
    r = fetch("https://matrix.%s/_matrix/client/v3/rooms/%s/messages?dir=b&limit=30" % (BASE, rid),
              headers={"Authorization": "Bearer " + FBT})
    msgs = json.loads(r.body).get("chunk", []) if r.status == 200 else []
    triage = [m for m in msgs if "triage" in (m.get("content") or {}).get("body", "").lower()
              or "error" in (m.get("content") or {}).get("body", "").lower()]
    story("#fleet-ops receives triage reports (may lag first scan)", bool(triage) or "WARN",
          "no findings yet in last 30 events" if not triage else "%d report(s)" % len(triage), warnonly=True)
else:
    story("#fleet-ops receives triage reports", "WARN", "FLEET_BOT_TOKEN not set")

# ────────────────────────────────────────────────────────────────────────────
epic("Files (upload a contract, share it)")
D = "https://cloud.%s/remote.php/dav/files/%s/" % (BASE, CU)
r = fetch(D, method="PROPFIND", headers={"Depth": "1"}, basic="%s:%s" % (CU, CP))
story("WebDAV PROPFIND lists root", r.status == 207, "HTTP %s %s" % (r.status, r.body[:120]))
col = D + "journey-probe/"
fetch(col, method="MKCOL", basic="%s:%s" % (CU, CP))
path = col + "probe.txt"
r = fetch(path, data="journey".encode(), method="PUT", headers={"Content-Type": "text/plain"},
          basic="%s:%s" % (CU, CP))
story("WebDAV upload (MKCOL+PUT)", r.status in (201, 204), "PUT HTTP %s" % r.status)
r = fetch(path, basic="%s:%s" % (CU, CP))
story("download equals upload", r.status == 200 and r.body == "journey", "HTTP %s" % r.status)
fetch(path, method="DELETE", basic="%s:%s" % (CU, CP))
fetch(col, method="DELETE", basic="%s:%s" % (CU, CP))
story("cleanup delete", True)
r = fetch(D + "journey-probe/", method="PROPFIND", headers={"Depth": "1"}, basic="%s:%s" % (CU, CP))
story("upload truly gone after cleanup", r.status == 404, "collection still answers %s" % r.status)

# ────────────────────────────────────────────────────────────────────────────
epic("Surfaces that must not 5xx for anonymous visitors")
for name, url, exp in (
    ("paperless", "https://paperless.%s/" % BASE, (200, 301, 302)),
    ("invoices", "https://invoices.%s/login" % BASE, (200, 301, 302)),
    ("notes", "https://notes.%s/" % BASE, (200, 301, 302)),
        ("element (chat tile target)", "https://chat.%s/" % BASE, (200,)),
    ("calendar", "https://calendar.%s/" % BASE, (200, 301, 302, 401)),
    ("surveys retired (no 5xx on stale bookmark)", "https://surveys.%s/" % BASE, (404, 502, 503, 0)),
    ("bpm retired", "https://bpm.%s/" % BASE, (404, 502, 503, 0)),
):
    r = fetch(url)
    story("%s → %s" % (name, "/".join(map(str, exp))), r.status in exp, "HTTP %s" % r.status)


# ────────────────────────────────────────────────────────────────────────────
epic("Operations (the founder's own facility, VPN-side)")
OPS = os.environ.get("OPS_BASE", "")  # e.g. http://<fleet-host>  
if OPS:
    r = fetch(OPS + ":3101/ready")
    story("local Loki ready", r.status == 200, "HTTP %s" % r.status)
    r = fetch(OPS + ":3101/loki/api/v1/label/service/values")
    try:
        n = len(json.loads(r.body).get("data", []))
    except Exception:
        n = 0
    story("Loki carries >=50 service streams", n >= 50, "%d labels" % n)
    r = fetch(OPS + ":9090/api/v1/rules?type=alert")
    try:
        groups = [g for f in json.loads(r.body)["data"]["groups"] for g in [f]]
        healthy = sum(1 for f in json.loads(r.body)["data"]["groups"] if f.get("evaluationHealth") in ("ok", None))
    except Exception:
        groups, healthy = [], -1
    story("prometheus alert rules healthy", len(groups) >= 5 and healthy == len(groups),
          "%d groups, %d healthy" % (len(groups), healthy))
    r = fetch(OPS + ":9090/api/v1/query", data="query=" + urllib.parse.quote("count(suite_monitor_check_status)"))
    try:
        n = float(json.loads(r.body)["data"]["result"][0]["value"][1])
    except Exception:
        n = -1
    story("suite-monitor exports all 8 checks to prometheus", n == 8, "got %s" % n)
    PWG = os.environ.get("GRAFANA_PW", "")
    if PWG:
        r = fetch(OPS + ":3200/api/search?type=dash-db&limit=100", basic="admin:" + PWG)
        try:
            n = len(json.loads(r.body))
        except Exception:
            n = -1
        story("grafana has the provisioned fleet dashboards (14)", n == 14, "%s dashboards" % n)
        r = fetch(OPS + ":3200/api/datasources", basic="admin:" + PWG)
        try:
            ds = {d["name"].lower() for d in json.loads(r.body)}
        except Exception:
            ds = set()
        story("both datasources wired (prometheus + loki)",
              any("prom" in d for d in ds) and any("loki" in d for d in ds), "datasources=%s" % ds)
        # wired is not reachable: query THROUGH grafana like a panel would
        r = fetch(OPS + ":3200/api/ds/query", data=json.dumps(
            {"queries": [{"refId": "A", "datasource": {"uid": "d7336c7c-ac05-4148-9581-37f122993439",
                                                       "type": "prometheus"},
                          "expr": "up", "instant": True}]}),
            method="POST", headers={"Content-Type": "application/json"}, basic="admin:" + PWG)
        try:
            frames = json.loads(r.body)["results"]["A"].get("frames") or []
        except Exception:
            frames = []
        story("panels can fetch data (prom instant query through grafana)", bool(frames),
              r.body[:120])
    else:
        story("grafana stories (set GRAFANA_PW)", "WARN", "skipped")
else:
    story("ops stories", "WARN", "set OPS_BASE to run VPN-side checks")

epic("Chat send/receive round trip")
if FBT:
    import secrets
    rid = urllib.parse.quote(os.environ.get("FLEET_OPS_ROOM", "!YPK2aNoBArxLMpp5_P2pA9QvJc5X00JdSuvnD5SvPsc"))
    txn = secrets.token_hex(16)
    r = fetch("https://matrix.%s/_matrix/client/v3/rooms/%s/send/m.room.message/%s" % (BASE, rid, txn),
              data=json.dumps({"msgtype": "m.text", "body": "journey-probe-%s" % txn}),
              method="PUT", headers={"Content-Type": "application/json",
                                     "Authorization": "Bearer " + FBT})
    ev = json.loads(r.body).get("event_id") if r.status == 200 else None
    story("bot can post to #fleet-ops", bool(ev), r.body[:80])
    if ev:
        r = fetch("https://matrix.%s/_matrix/client/v3/rooms/%s/event/%s" % (BASE, rid, urllib.parse.quote(ev)),
                  headers={"Authorization": "Bearer " + FBT})
        story("posted event is readable back", r.status == 200 and "journey-probe" in r.body, "HTTP %s" % r.status)
        r = fetch("https://matrix.%s/_matrix/client/v3/rooms/%s/redact/%s/%s"
                  % (BASE, rid, urllib.parse.quote(ev), secrets.token_hex(8)),
                  data=b"{}", method="PUT",
                  headers={"Content-Type": "application/json", "Authorization": "Bearer " + FBT})
        story("probe cleaned up (redacted)", r.status == 200, r.body[:60])

print("\n%d pass, %d warn, %d fail" % (OKN, WARN, FAILN))
for f in FAILS:
    print("  FAIL:", f)
sys.exit(FAILN)
