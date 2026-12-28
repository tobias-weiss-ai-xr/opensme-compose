#!/usr/bin/env python3
"""
tests/05-e2e/storefront.py — the company website renders REAL content
(basic web shop design, 2026-12-26).

The website tier (www profile: cms + cms-rest + opensme-web on
www.<domain>) is the public face of every openSME instance. This
journey proves the content LOOP end to end, not just reachability:

  SF1  the tier is up (web + cms + cms-rest containers) — skips cleanly
  SF2  the homepage renders the chrome (nav, footer, title)
  SF3  listing pages are empty-safe (no products/services yet → still 200)
  SF4  unknown slugs 404 with the storefront template
  SF5  the CMS admin login works through the internal rest gateway
       (credentials from .env: CMS_ADMIN_EMAIL/PASSWORD)
  SF6  admin CAN create content: page + product + service (published)
  SF7  the page renders under /<slug> once the web tier's TTL cache
       (CACHE_TTL_SECS, default 60s) expires — polled, not slept
  SF8  the product appears in /produkte AND its detail page renders
       with the Stripe payment-link buy button
  SF9  the service appears in /leistungen AND its detail page renders
  SF10 the contact page renders the form (incl. the hidden honeypot)
  SF11 a valid inquiry POST redirects to ?sent=1 and renders the
       thank-you banner
  SF12 the inquiry is PERSISTED (visible over the admin rest token)
  SF13 the honeypot swallows: filled `company` field redirects sent=1
       but persists NOTHING (auditor leg)
  SF14 the edge never proxies the rest gateway (/collections/* 404s
       through the public vhost — auditor leg)

Requires: the demo stack with the website tier (scripts/demo.sh default;
cms-seed installed the basic pack so the collections exist). Content is
created under unique per-run slugs and cleaned up best-effort — re-runs
never collide, even when cleanup fails.

API shapes verified from upstream source (verify-before-wire doctrine):
crap-rest github.com/dkluhzeb/crap-rest — POST /auth/users/login →
{token}; POST /collections/{slug} (+ _draft control field);
DELETE /collections/{slug}/{id}?force=true.

Usage:
    python3 tests/05-e2e/storefront.py [domain]   # default: opensme.local
"""

import argparse
import json
import re
import socket
import subprocess
import sys
import time
import urllib3
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result

import requests

T = 20
LOCALISH_SUFFIXES = (".local", ".localhost", ".test")
REPO = Path(__file__).resolve().parent.parent.parent
TIER_CONTAINERS = ("opensme-web", "opensme-cms", "opensme-cms-rest")
# the web tier caches cms reads for CACHE_TTL_SECS (default 60) — fresh
# content becomes visible only after expiry, so poll past one full TTL
CACHE_POLL_SECS = 90
SIDECAR_IMAGE = "curlimages/curl:8.17.0"


def install_dns_fallback() -> None:
    original = socket.getaddrinfo

    def patched(host, *args, **kwargs):
        try:
            return original(host, *args, **kwargs)
        except socket.gaierror:
            if (isinstance(host, str)
                    and re.fullmatch(r"[a-zA-Z0-9.-]+", host)
                    and any(host.endswith(s) for s in LOCALISH_SUFFIXES)):
                return original("127.0.0.1", *args, **kwargs)
            raise

    socket.getaddrinfo = patched


def read_dotenv() -> dict[str, str]:
    """Parse the repo .env (KEY=value, comments skipped)."""
    env: dict[str, str] = {}
    p = REPO / ".env"
    if not p.is_file():
        return env
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    return env


def tier_running() -> bool:
    r = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    names = set(r.stdout.split())
    return all(c in names for c in TIER_CONTAINERS)


def rest(method: str, path: str, token: str | None = None,
         body: dict | None = None) -> tuple[int, dict | str]:
    """HTTP against the INTERNAL cms-rest gateway via a sidecar on the
    fixed opensme-net (the gateway has no traefik labels — by design).
    The response body goes to STDOUT and the status code is appended as
    the final line — docker's pull progress (stderr) would otherwise
    masquerade as the body on cold CI runners."""
    cmd = [
        "docker", "run", "--rm", "--network", "opensme-net",
        SIDECAR_IMAGE, "-s", "-w", "\n%{http_code}",
        "-X", method, f"http://cms-rest:8080{path}",
        "-H", "Content-Type: application/json",
    ]
    if token:
        cmd += ["-H", f"Authorization: Bearer {token}"]
    if body is not None:
        cmd += ["-d", json.dumps(body)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=T,
                       check=False)
    out = r.stdout.rstrip("\n")
    if "\n" not in out:
        return 0, f"sidecar failed: {r.stderr[-200:]}"
    body_text, status_text = out.rsplit("\n", 1)
    try:
        status = int(status_text.strip())
    except ValueError:
        return 0, f"sidecar failed: {r.stderr[-200:]}"
    try:
        return status, json.loads(body_text)
    except json.JSONDecodeError:
        return status, body_text


def poll_until(fn, timeout: int, label: str, result: Result) -> bool:
    """Poll fn() until truthy (web-tier TTL cache expiry), else fail."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(5)
    result.fail(f"{label} not visible after {timeout}s "
                f"(web tier TTL cache should have expired)")
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("domain", nargs="?", default="opensme.local")
    args = ap.parse_args()

    domain = args.domain.strip()
    verify = not domain.endswith(LOCALISH_SUFFIXES)
    if not verify:
        urllib3.disable_warnings()
        install_dns_fallback()
    www = f"https://www.{domain}"
    session = requests.Session()
    session.verify = verify

    result = Result("storefront")
    result.header(f"storefront content journey — www={www}")

    # SF1 — tier guard --------------------------------------------------
    if not tier_running():
        result.skip("website tier not running "
                    "(demo.sh default; services/cms.yml + services/web.yml)")
        return result.summary()

    # SF2 — homepage chrome ----------------------------------------------
    r = session.get(www + "/", timeout=T)
    if r.status_code != 200:
        result.fail(f"homepage: HTTP {r.status_code} (expected 200)")
        return result.summary()
    html = r.text
    chrome_ok = ("<!doctype html" in html.lower()
                 and 'href="/leistungen"' in html
                 and 'href="/produkte"' in html
                 and 'href="/kontakt"' in html
                 and "/impressum" in html and "/datenschutz" in html
                 and "<title>" in html)
    result.ok(chrome_ok and "homepage renders the chrome (nav + footer + title)"
              or "homepage chrome incomplete")
    if not chrome_ok:
        result.fail("homepage chrome incomplete (nav/footer/title missing)")

    # SF3 — listings are empty-safe ---------------------------------------
    for path in ("/produkte", "/leistungen"):
        r = session.get(www + path, timeout=T)
        result.ok(r.status_code == 200 and f"{path} renders (empty-safe)")
        if r.status_code != 200:
            result.fail(f"{path}: HTTP {r.status_code} (empty collections "
                        "must still render 200)")

    # SF4 — unknown slugs 404 ---------------------------------------------
    r = session.get(www + f"/e2e-existiert-nicht-{int(time.time())}",
                    timeout=T)
    result.ok(r.status_code == 404 and "unknown slug 404s with the "
              "storefront template")
    if r.status_code != 404:
        result.fail(f"unknown slug: HTTP {r.status_code} (expected 404)")

    # SF5 — admin login through the internal rest gateway ------------------
    env = read_dotenv()
    admin_email = env.get("CMS_ADMIN_EMAIL", "")
    admin_pw = env.get("CMS_ADMIN_PASSWORD", "")
    if not admin_email or not admin_pw or admin_pw.startswith("CHANGEME"):
        result.skip("CMS_ADMIN_EMAIL/PASSWORD missing in .env — cannot "
                    "drive content (website tier configured?)")
        return result.summary()
    status, body = rest("POST", "/auth/users/login",
                        body={"email": admin_email, "password": admin_pw})
    token = body.get("token", "") if isinstance(body, dict) else ""
    result.ok(status == 200 and bool(token)
              and "SF5 admin login via cms-rest works")
    if status != 200 or not token:
        body_head = json.dumps(body)[:120] if isinstance(body, dict) else str(body)[:120]
        result.fail(f"admin login: HTTP {status}, body: {body_head} — check "
                    "CMS_ADMIN_EMAIL/PASSWORD against the seeded crap-cms logins")
        return result.summary()

    ts = int(time.time())
    marker = f"e2e-{ts}"
    page_slug = f"e2e-seite-{ts}"
    product_slug = f"e2e-produkt-{ts}"
    service_slug = f"e2e-leistung-{ts}"
    created: list[tuple[str, str]] = []

    # SF6 — create content (page + product + service, published) -----------
    docs = [
        ("pages", page_slug, {
            "title": f"E2E Seite {ts}",
            "slug": page_slug,
            "content": f"<p>Inhalt {marker}</p>",
            "published": True,
        }),
        ("products", product_slug, {
            "name": f"E2E Produkt {ts}",
            "slug": product_slug,
            "summary": f"Kurzbeschreibung {marker}",
            "price_hint": "ab 99 €",
            "payment_link_url": f"https://buy.stripe.com/e2e-{ts}",
            "published": True,
        }),
        ("services", service_slug, {
            "title": f"E2E Leistung {ts}",
            "slug": service_slug,
            "summary": f"Leistung {marker}",
            "description": f"<p>Beschreibung {marker}</p>",
            "price_hint": "ab 50 €",
            "published": True,
        }),
    ]
    for slug, key, payload in docs:
        status, body = rest("POST", f"/collections/{slug}", token=token,
                            body=payload)
        doc_id = body.get("id", "") if isinstance(body, dict) else ""
        created.append((slug, doc_id))
        result.ok(status in (200, 201) and doc_id
                  and f"SF6 created {slug}/{key} (published)")
        if status not in (200, 201) or not doc_id:
            result.fail(f"create {slug}/{key}: HTTP {status} — admin write "
                        "path broken (pack installed? bootstrap/cms-seed.sh)")
            return _finish(result, session, www, token, created, marker)

    # SF7 — the page renders once the TTL cache expires --------------------
    def page_visible() -> bool:
        r = session.get(www + f"/{page_slug}", timeout=T)
        return r.status_code == 200 and marker in r.text

    if poll_until(page_visible, CACHE_POLL_SECS,
                  f"SF7 page /{page_slug}", result):
        result.ok(f"SF7 page /{page_slug} renders the content")

    # SF8 — product in listing + detail with buy button --------------------
    def product_visible() -> bool:
        r = session.get(www + "/produkte", timeout=T)
        return r.status_code == 200 and marker in r.text

    if poll_until(product_visible, CACHE_POLL_SECS,
                  "SF8 product in /produkte", result):
        r = session.get(www + f"/produkte/{product_slug}", timeout=T)
        buy_ok = (r.status_code == 200 and marker in r.text
                  and "Jetzt kaufen" in r.text
                  and f"https://buy.stripe.com/e2e-{ts}" in r.text)
        result.ok(buy_ok and "SF8 product detail renders with the "
                  "Stripe buy button")
        if r.status_code != 200 or marker not in r.text:
            result.fail(f"SF8 product detail /produkte/{product_slug}: "
                        f"HTTP {r.status_code} or marker missing")
        elif not ("Jetzt kaufen" in r.text
                  and f"https://buy.stripe.com/e2e-{ts}" in r.text):
            result.fail("SF8 payment_link_url did not render as the buy "
                        "button (payment rail broken)")

    # SF9 — service in listing + detail ------------------------------------
    def service_visible() -> bool:
        r = session.get(www + "/leistungen", timeout=T)
        return r.status_code == 200 and marker in r.text

    if poll_until(service_visible, CACHE_POLL_SECS,
                  "SF9 service in /leistungen", result):
        r = session.get(www + f"/leistungen/{service_slug}", timeout=T)
        result.ok(r.status_code == 200 and marker in r.text
                  and f"SF9 service detail /leistungen/{service_slug} renders")
        if r.status_code != 200 or marker not in r.text:
            result.fail(f"SF9 service detail: HTTP {r.status_code} or "
                        "marker missing")

    # SF10 — contact form renders ------------------------------------------
    r = session.get(www + "/kontakt", timeout=T)
    form_ok = (r.status_code == 200
               and 'name="name"' in r.text
               and 'name="email"' in r.text
               and 'name="message"' in r.text
               and 'name="company"' in r.text)
    result.ok(form_ok and "SF10 contact form renders (incl. honeypot)")
    if not form_ok:
        result.fail("SF10 contact form incomplete (honeypot company field "
                    "must stay in the markup)")

    # SF11 — valid inquiry POST → thank-you ---------------------------------
    email = f"e2e-{ts}@storefront.example"
    r = session.post(www + "/kontakt", timeout=T, allow_redirects=False,
                     data={"name": "E2E Besucher", "email": email,
                           "phone": "+49 000 000",
                           "message": f"Anfrage {marker}",
                           "company": ""})
    redirect_ok = (r.status_code == 303
                   and r.headers.get("Location", "").endswith("?sent=1"))
    result.ok(redirect_ok and "SF11 inquiry POST redirects to ?sent=1")
    if not redirect_ok:
        result.fail(f"SF11 inquiry POST: HTTP {r.status_code} "
                    f"(expected 303 → ?sent=1)")
    else:
        r = session.get(www + "/kontakt?sent=1", timeout=T)
        result.ok(r.status_code == 200 and "Vielen Dank" in r.text
                  and "SF11 thank-you banner renders")

    # SF12 — the inquiry is persisted ---------------------------------------
    def inquiry_persisted() -> bool:
        where = json.dumps({"email": {"equals": email}})
        status, body = rest(
            "GET",
            f"/collections/inquiries?where={requests.utils.quote(where)}",
            token=token)
        docs_list = (body.get("docs") if isinstance(body, dict) else None) or []
        return status == 200 and bool(docs_list)

    if poll_until(inquiry_persisted, 30, "SF12 inquiry persisted", result):
        result.ok("SF12 inquiry found over the admin rest token "
                  "(web tier → cms-rest → inquiries collection)")

    # SF13 — the honeypot swallows ------------------------------------------
    spam_email = f"spam-{ts}@storefront.example"
    r = session.post(www + "/kontakt", timeout=T, allow_redirects=False,
                     data={"name": "Bot", "email": spam_email,
                           "phone": "", "message": "kaufen Sie jetzt",
                           "company": "Bot GmbH"})
    honeypot_redirect = (r.status_code == 303
                         and r.headers.get("Location", "").endswith("?sent=1"))
    where = json.dumps({"email": {"equals": spam_email}})
    status, body = rest(
        "GET",
        f"/collections/inquiries?where={requests.utils.quote(where)}",
        token=token)
    docs_list = (body.get("docs") if isinstance(body, dict) else None) or []
    nothing_stored = status == 200 and not docs_list
    result.ok(honeypot_redirect and nothing_stored
              and "SF13 honeypot: filled company field redirects sent=1 "
              "but persists NOTHING")
    if honeypot_redirect and not nothing_stored:
        result.fail("SF13 honeypot LEAKED: the spam inquiry was persisted")

    # SF14 — the edge never proxies the rest gateway ------------------------
    r = session.get(www + "/collections/pages", timeout=T)
    result.ok(r.status_code != 200 and "SF14 /collections/* 404s through "
              "the public vhost (rest gateway stays internal)")
    if r.status_code == 200:
        result.fail("SF14 the public edge answered a rest-gateway path — "
                    "internal-only boundary broken")

    return _finish(result, session, www, token, created, marker)


def _finish(result: Result, session: requests.Session, www: str,
            token: str, created: list, marker: str) -> int:
    # best-effort cleanup: unique per-run slugs make re-runs safe anyway
    for slug, doc_id in created:
        if doc_id:
            rest("DELETE", f"/collections/{slug}/{doc_id}?force=true",
                 token=token)
    result.ok(f"cleanup done (content tagged {marker})")
    return result.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
