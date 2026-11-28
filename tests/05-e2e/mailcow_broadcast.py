#!/usr/bin/env python3
"""
tests/05-e2e/mailcow_broadcast.py — intercom broadcast on the mailcow backend.

This is the integration journey the portal's backend-aware broadcast mail leg
needs, separate from the delivery round trip:

  MB1  mailcow stack is running (nginx + postfix)
  MB2  opensme-portal is attached to the mailcow network
  MB3  the portal netns can reach postfix-mailcow:25 (portal-web shares it)
  MB4  mailcow REST API provisions a deterministic mailbox
  MB5  scripts/broadcast-fanout.sh delivers a broadcast to that mailbox
  MB6  the mailbox really receives the message over IMAPS
  MB7  if opensme-portal-web is running (web profile), the same fanout runs
       INSIDE the portal-web container with BROADCAST_SMTP_HOST=postfix-mailcow
  MB8  the mailcow REST API remains closed at the edge

The journey uses the rendered mail/mailcow.conf host bindings, so it works on
the official (25/587/993) mailcow stack and on loopback-only test stacks with
remapped ports. It skips cleanly when mailcow or the portal is not provisioned.

Usage:
    python3 tests/05-e2e/mailcow_broadcast.py [domain]
"""

import argparse
import imaplib
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result

import requests
import urllib3

T = 15
LOCALISH_SUFFIXES = (".local", ".localhost", ".test")
REPO = Path(__file__).resolve().parent.parent.parent
CONF = REPO / "mail" / "mailcow.conf"
MAILCOW_DIR = REPO / "mail" / "mailcow-dockerized"
PROJECT = "mailcowdockerized"
NET = f"{PROJECT}_mailcow-network"
PORTAL = "opensme-portal"
PORTAL_WEB = "opensme-portal-web"
BROADCAST_SCRIPT = REPO / "scripts" / "broadcast-fanout.sh"

DOMAIN = "e2ebroadcast.local"
MAILBOX = f"e2ebroadcast@{DOMAIN}"
PASSWORD = "E2e-Broadcast!42"
SUBJECT = "[openSME] Mailcow broadcast probe"
BODY = "If you read this, the intercom broadcast mail leg works."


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


def read_conf() -> dict[str, str]:
    conf: dict[str, str] = {}
    for line in CONF.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            conf[k.strip()] = v.strip()
    return conf


def compose(args: list[str]) -> subprocess.CompletedProcess:
    cmd = ["docker", "compose",
           "--project-directory", str(MAILCOW_DIR),
           "--env-file", str(CONF)] + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=90)


def api(conf: dict[str, str], method: str, path: str, payload=None):
    cmd = ["docker", "compose",
           "--project-directory", str(MAILCOW_DIR),
           "--env-file", str(CONF),
           "exec", "-T", "nginx-mailcow", "curl", "-s", "-o", "/dev/stderr",
           "-w", "%{http_code}", "-X", method,
           "-H", f"X-API-Key: {conf['API_KEY']}",
           "-H", "Content-Type: application/json"]
    if payload is not None:
        cmd += ["-d", json.dumps(payload)]
    cmd += [f"http://localhost:{conf.get('HTTP_PORT', '28080')}/api/v1/{path}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    body = r.stderr
    code = (r.stdout or "").strip()
    return (int(code) if code.isdigit() else 0), body


def host_bind(value: str, default_host: str = "127.0.0.1") -> tuple[str, int]:
    """Parse HOST:PORT or a bare port from the rendered mailcow.conf."""
    if ":" in value:
        host, port = value.rsplit(":", 1)
        return host or default_host, int(port)
    return default_host, int(value)


def in_net(name: str) -> bool:
    r = subprocess.run(
        ["docker", "network", "inspect", NET,
         "--format", "{{range .Containers}}{{.Name}} {{end}}"],
        capture_output=True, text=True, timeout=30)
    return name in r.stdout.split()


def container_exists(name: str) -> bool:
    r = subprocess.run(["docker", "inspect", name], capture_output=True,
                       text=True, timeout=30)
    return r.returncode == 0


def run_fanout(env: dict[str, str], command: list[str]) -> tuple[bool, str]:
    full_env = dict(os.environ)
    full_env.update(env)
    r = subprocess.run(command, capture_output=True, text=True, timeout=120,
                       env=full_env)
    out = (r.stdout or "") + (r.stderr or "")
    return r.returncode == 0 and "delivered 1/1" in out, out.strip()


def verify_inbox(imap_host: str, imap_port: int) -> bool:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with imaplib.IMAP4_SSL(imap_host, imap_port, ssl_context=ctx) as im:
                im.login(MAILBOX, PASSWORD)
                im.select("INBOX")
                typ, data = im.search(None, "ALL")
                if typ == "OK" and data and data[0].split():
                    typ, fetched = im.fetch(
                        data[0].split()[-1],
                        "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO)])",
                    )
                    if typ == "OK" and fetched and fetched[0]:
                        headers = fetched[0][1].decode(errors="replace")
                        if SUBJECT in headers and MAILBOX in headers:
                            return True
        except (imaplib.IMAP4.error, imaplib.IMAP4.abort, OSError):
            pass
        time.sleep(5)
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="mailcow broadcast integration journey")
    ap.add_argument("domain", nargs="?", default="opensme.local")
    args = ap.parse_args()

    install_dns_fallback()
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    result = Result("mailcow-broadcast")
    result.header(f"openSME e2e mailcow broadcast journey — domain={args.domain}")

    if not CONF.exists():
        result.skip("mailcow not provisioned (scripts/mailcow.sh up)")
        print()
        ok = result.summary()
        return 0 if ok else 1

    ps = compose(["ps", "--services", "--filter", "status=running"])
    running = set(ps.stdout.split())
    if "nginx-mailcow" not in running or "postfix-mailcow" not in running:
        result.skip("mailcow containers not running")
        print()
        ok = result.summary()
        return 0 if ok else 1

    conf = read_conf()

    # MB1: stack is up
    result.ok("mailcow nginx + postfix are running")

    # MB2: openSME portal is a member of the mailcow bridge
    if not container_exists(PORTAL):
        result.skip("openSME portal container not running")
        print()
        ok = result.summary()
        return 0 if ok else 1
    (result.ok if in_net(PORTAL) else result.fail)(
        "opensme-portal attached to the mailcow network" if in_net(PORTAL)
        else "opensme-portal is NOT attached to the mailcow network"
    )

    # MB3: portal netns resolves/reaches postfix-mailcow:25
    nc = subprocess.run(
        ["docker", "exec", PORTAL, "/busybox", "nc", "-z", "postfix-mailcow", "25"],
        capture_output=True, text=True, timeout=30,
    )
    (result.ok if nc.returncode == 0 else result.fail)(
        "portal netns reaches postfix-mailcow:25" if nc.returncode == 0
        else f"portal netns cannot reach postfix-mailcow:25 (rc={nc.returncode})"
    )

    # MB4: deterministic mailbox provisioning via mailcow REST API
    code, body = api(conf, "POST", "add/domain", {
        "domain": DOMAIN, "description": "e2e broadcast", "aliases": 10,
        "mailboxes": 10, "maxquota": 1024, "quota": 10240, "defquota": 512,
        "restart_sogo": "10", "active": "1",
    })
    domain_ok = code in (200, 201) and ("success" in body or "exists" in body.lower())
    (result.ok if domain_ok else result.fail)(
        "broadcast domain provisioned via REST API" if domain_ok
        else f"domain provisioning failed: HTTP {code} {body[:120]}"
    )

    code, body = api(conf, "POST", "add/mailbox", {
        "local_part": "e2ebroadcast", "domain": DOMAIN,
        "password": PASSWORD, "password2": PASSWORD, "quota": 512,
        "active": "1", "name": "E2E Broadcast Mailbox",
    })
    mailbox_ok = code in (200, 201) and ("success" in body or "exists" in body.lower())
    if mailbox_ok:
        code, body = api(conf, "POST", "edit/mailbox", {
            "items": [MAILBOX], "attr": {"password": PASSWORD, "password2": PASSWORD},
        })
        mailbox_ok = code in (200, 201) and "success" in body
    (result.ok if mailbox_ok else result.fail)(
        "broadcast mailbox provisioned via REST API" if mailbox_ok
        else f"mailbox provisioning failed: HTTP {code} {body[:120]}"
    )

    smtp_host, smtp_port = host_bind(conf.get("SMTP_PORT", "25"))
    imap_host, imap_port = host_bind(conf.get("IMAPS_PORT", "993"))

    # MB5: host-level fanout to the mailcow SMTP listener
    env = {
        "BROADCAST_SMTP_HOST": smtp_host,
        "BROADCAST_SMTP_PORT": str(smtp_port),
        "BROADCAST_MAIL_TO": MAILBOX,
        "BROADCAST_MAIL_FROM": f"broadcast@{DOMAIN}",
        "BROADCAST_SUBJECT": SUBJECT,
        "BROADCAST_BODY": BODY,
    }
    ok, out = run_fanout(env, ["bash", str(BROADCAST_SCRIPT)])
    (result.ok if ok else result.fail)(
        f"broadcast-fanout delivered to mailcow SMTP ({smtp_host}:{smtp_port})"
        if ok else f"broadcast-fanout failed: {out[-200:]}"
    )

    # MB6: the mailbox actually received the broadcast over IMAPS
    (result.ok if verify_inbox(imap_host, imap_port) else result.fail)(
        "broadcast message found in mailbox INBOX over IMAPS"
        if verify_inbox(imap_host, imap_port)
        else "broadcast message NOT found in mailbox INBOX over IMAPS"
    )

    # MB7: container-level proof when portal-web (web profile) is running.
    if container_exists(PORTAL_WEB):
        env_web = {
            "BROADCAST_SMTP_HOST": "postfix-mailcow",
            "BROADCAST_SMTP_PORT": "25",
            "BROADCAST_MAIL_TO": MAILBOX,
            "BROADCAST_MAIL_FROM": f"broadcast@{DOMAIN}",
            "BROADCAST_SUBJECT": SUBJECT,
            "BROADCAST_BODY": BODY,
        }
        ok_web, out_web = run_fanout(
            env_web,
            ["docker", "exec", PORTAL_WEB, "bash", "/app/scripts/broadcast-fanout.sh"],
        )
        (result.ok if ok_web else result.fail)(
            "portal-web fanout reaches postfix-mailcow through the shared netns"
            if ok_web else f"portal-web fanout failed: {out_web[-200:]}"
        )
    else:
        result.skip("portal-web not running (web profile) — container-level leg skipped")

    # MB8: auditor — the REST API must not be served at the public edge
    mail_host = conf.get("MAILCOW_HOSTNAME", f"mail.{args.domain}")
    session = requests.Session()
    session.verify = False
    session.trust_env = False
    try:
        edge = session.get(f"https://{mail_host}/api/v1/status/version", timeout=T)
        (result.ok if edge.status_code in (401, 403, 404) else result.fail)(
            "mailcow REST API correctly not served at the edge"
            if edge.status_code in (401, 403, 404)
            else f"mailcow API exposed at the edge! HTTP {edge.status_code}"
        )
    except requests.RequestException as e:
        result.fail(f"edge API probe failed: {e.__class__.__name__}")

    print()
    ok = result.summary()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
