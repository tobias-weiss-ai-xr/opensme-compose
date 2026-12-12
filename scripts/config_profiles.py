#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""config_profiles.py — P1-3 onboarding: downloadable client profiles.

Given a company manifest (same schema as scripts/company.example.yml) and
the fleet domain, render ready-to-install client profiles into --outdir:

  <subdomain>.mobileconfig                Apple: CalDAV + CardDAV + IMAP/SMTP mail
  <subdomain>-element-config.json         Element desktop homeserver config
  <subdomain>-thunderbird-autoconfig.xml  Thunderbird autoconfig (IMAP/SMTP)

Host mapping is NOT re-implemented here: the tile hosts (portal/mail/chat/
cloud/...) are imported from scripts/bootstrap-company.py, so the bootstrap
entry point and the profile generator cannot drift apart. Per that mapping a
tenant serves every service at <tile>.<subdomain>.<tenant_parent>; the SOGo
DAV tree on the webmail tile host is the fleet calendar/contacts endpoint
(/SOGo/dav/<user>/, Basic auth — app passwords, see
scripts/stalwart-app-password.sh). IMAP/SMTP live on mail.<mail_domain>,
the one hostname the fleet syncs its certificate to (scripts/sync-mail-cert.py).

Usage:
  scripts/config_profiles.py company.yml --domain opensme.graphwiz.ai \
      --outdir ./profiles [--user max@anequado.opensme.graphwiz.ai]

Deterministic output: UUIDs are uuid5-derived and keys sorted, so re-runs
are diffable and CI can pin artifacts. Exit 0 = profiles written.
"""
import argparse
import importlib.util
import json
import plistlib
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

SCRIPTS = Path(__file__).resolve().parent
ORG_DOMAIN = "ai.opensme.profile"

# The single hostname literal this script owns: the mail-server prefix in
# front of the manifest's mail_domain. Everything else (webmail/chat/portal
# tiles) comes from bootstrap-company's tile mapping.
MAIL_HOST_PREFIX = "mail."

# Thunderbird's autoconfig must be published under the company's mail
# domain for the client-side ISPDB lookup to find it:
#   https://<mail_domain>/.well-known/autoconfig/mail/config-v1.1.xml
AUTOCONFIG_WELLKNOWN = ".well-known/autoconfig/mail/config-v1.1.xml"


def _load_bootstrap():
    """Import scripts/bootstrap-company.py (dash-named, hence importlib)."""
    spec = importlib.util.spec_from_file_location(
        "bootstrap_company", str(SCRIPTS / "bootstrap-company.py"))
    if spec is None or spec.loader is None:  # pragma: no cover - layout change
        raise RuntimeError("bootstrap-company.py not found next to config_profiles.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _uuid(name: str) -> str:
    """Deterministic payload UUID — re-runs must produce byte-identical files."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://opensme.ai/{name}"))


def effective_manifest(m: dict, fleet_domain: str | None) -> dict:
    """Apply the --domain override + the same defaults bootstrap-company uses."""
    if fleet_domain:
        m["tenant_parent"] = fleet_domain
    if "tenant_parent" not in m:
        m["tenant_parent"] = "opensme.graphwiz.ai"  # bootstrap-company default
    m.setdefault("mail_domain", m["subdomain"] + "." + m["tenant_parent"])
    m.setdefault("company_domain", m["mail_domain"])
    return m


def tile_hosts(m: dict) -> dict:
    """{PORTAL: host, MAIL: host, CHAT: host, ...} from bootstrap-company.

    tile_overlay() renders the TILE_*_URL env overlay; parsing the https
    hosts back out keeps this script on exactly the same mapping without
    duplicating the tile table.
    """
    hosts = {}
    for kv in _load_bootstrap().tile_overlay(m):
        key, url = kv.split("=", 1)
        hosts[key.removesuffix("_URL")] = urlparse(url).hostname
    return hosts


def mail_host(m: dict) -> str:
    return MAIL_HOST_PREFIX + m["mail_domain"]


def dav_base(m: dict, hosts: dict, user: str) -> tuple[str, str]:
    """(webmail host, SOGo DAV principal path) — the fleet calendar/contacts
    endpoint; DAV accepts Basic auth only (app password, not SSO cookie)."""
    return hosts["MAIL"], f"/SOGo/dav/{user}/"


def build_mobileconfig(m: dict, hosts: dict, user: str) -> bytes:
    sub = m["subdomain"]
    company = m["company"]
    wm_host, dav_path = dav_base(m, hosts, user)
    mh = mail_host(m)
    payloads = [
        {
            "PayloadType": "com.apple.caldav.account",
            "PayloadIdentifier": f"{ORG_DOMAIN}.{sub}.caldav",
            "PayloadUUID": _uuid(f"{sub}-caldav"),
            "PayloadVersion": 1,
            "PayloadOrganization": company,
            "PayloadDisplayName": f"{company} Kalender",
            "CalDAVAccountDescription": f"{company} Kalender (SOGo)",
            "CalDAVHostName": wm_host,
            "CalDAVPort": 443,
            "CalDAVUseSSL": True,
            "CalDAVPrincipalURL": dav_path,
            "CalDAVUsername": user,
        },
        {
            "PayloadType": "com.apple.carddav.account",
            "PayloadIdentifier": f"{ORG_DOMAIN}.{sub}.carddav",
            "PayloadUUID": _uuid(f"{sub}-carddav"),
            "PayloadVersion": 1,
            "PayloadOrganization": company,
            "PayloadDisplayName": f"{company} Kontakte",
            "CardDAVAccountDescription": f"{company} Kontakte (SOGo)",
            "CardDAVHostName": wm_host,
            "CardDAVPort": 443,
            "CardDAVUseSSL": True,
            "CardDAVPrincipalURL": dav_path,
            "CardDAVUsername": user,
        },
        {
            "PayloadType": "com.apple.mail.managed",
            "PayloadIdentifier": f"{ORG_DOMAIN}.{sub}.mail",
            "PayloadUUID": _uuid(f"{sub}-mail"),
            "PayloadVersion": 1,
            "PayloadOrganization": company,
            "PayloadDisplayName": f"{company} Postfach",
            "EmailAccountDescription": f"{company} Postfach ({mh})",
            "EmailAccountName": user,
            "EmailAccountType": "EmailTypeIMAP",
            "EmailAddress": user,
            "PredefinedMailAccountName": f"{company} Postfach",
            "IncomingMailServerAuthentication": "EmailAuthPassword",
            "IncomingMailServerHostName": mh,
            "IncomingMailServerPort": 993,
            "IncomingMailServerUseSSL": True,
            "IncomingMailServerUsername": user,
            "OutgoingMailServerAuthentication": "EmailAuthPassword",
            "OutgoingMailServerHostName": mh,
            "OutgoingMailServerPort": 465,
            "OutgoingMailServerUseSSL": True,
            "OutgoingMailServerUsername": user,
            "OutgoingPasswordSameAsIncomingPassword": True,
        },
    ]
    root = {
        "PayloadType": "Configuration",
        "PayloadIdentifier": f"{ORG_DOMAIN}.{sub}",
        "PayloadUUID": _uuid(f"{sub}-root"),
        "PayloadVersion": 1,
        "PayloadOrganization": company,
        "PayloadDisplayName": f"{company} — Mail, Kontakte & Kalender",
        "PayloadDescription": (
            "openSME Arbeitsplatz-Profil: Firmen-Kalender und -Kontakte (SOGo) "
            "sowie das IMAP/SMTP-Postfach. Anmelden mit dem App-Passwort "
            "(stalwart-app-password.sh), nicht mit dem SSO-Passwort."
        ),
        "PayloadRemovalDisallowed": False,
        "PayloadContent": payloads,
        "ConsentText": {
            "default": f"{company} Arbeitsplatz-Konto auf diesem Gerät einrichten?"
        },
    }
    return plistlib.dumps(root, fmt=plistlib.FMT_XML, sort_keys=True)


def build_element_config(m: dict, hosts: dict) -> bytes:
    chat = hosts["CHAT"]
    config = {
        # Element desktop reads default_server_config to pin the homeserver
        # without showing the welcome sign-in server picker.
        "default_server_config": {
            "m.homeserver": {
                "base_url": f"https://{chat}/",
                "server_name": chat,
            }
        },
        "brand": f"{m['company']} — openSME Chat",
        "room_directory": {"servers": [chat]},
        "default_country_code": "DE",
        "setting_defaults": {"use_system_theme": True},
    }
    return json.dumps(config, indent=2, sort_keys=True, ensure_ascii=False).encode() + b"\n"


def build_autoconfig(m: dict, hosts: dict) -> bytes:
    mh = mail_host(m)
    domains = [m["mail_domain"]]
    if m["company_domain"] not in domains:
        domains.append(m["company_domain"])
    root = ET.Element("clientConfig", {"version": "1.1"})
    provider = ET.SubElement(root, "emailProvider", {"id": m["mail_domain"]})
    for d in domains:
        ET.SubElement(provider, "domain").text = d
    ET.SubElement(provider, "displayName").text = m["company"]
    ET.SubElement(provider, "displayShortName").text = m["company"]
    server_names = {"imap": "incomingServer", "smtp": "outgoingServer"}
    for kind, port in (("imap", 993), ("smtp", 465)):
        server = ET.SubElement(provider, server_names[kind], {"type": kind})
        ET.SubElement(server, "hostname").text = mh
        ET.SubElement(server, "port").text = str(port)
        ET.SubElement(server, "socketType").text = "SSL"
        ET.SubElement(server, "username").text = "%EMAILADDRESS%"
        ET.SubElement(server, "authentication").text = "password-cleartext"
    docs = ET.SubElement(provider, "documentation", {"url": f"https://{hosts['MAIL']}"})
    ET.SubElement(docs, "descr").text = (
        "Direkt-Login mit App-Passwort (stalwart-app-password.sh); "
        "Webmail laeuft ueber SSO."
    )
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True) + b"\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest", help="company YAML (schema: scripts/company.example.yml)")
    ap.add_argument("--domain", default=None, metavar="FLEET_DOMAIN",
                    help="fleet domain (tenant_parent override, e.g. opensme.graphwiz.ai)")
    ap.add_argument("--outdir", required=True, metavar="DIR",
                    help="directory to write the profiles into (created on demand)")
    ap.add_argument("--user", default=None, metavar="EMAIL",
                    help="mailbox/DAV identity (default: first manifest admin)")
    a = ap.parse_args(argv)

    bc = _load_bootstrap()
    m = effective_manifest(bc.load(a.manifest), a.domain)
    if a.user:
        if not bc.EMAIL_RE.match(a.user):
            bc.die(f"user email invalid: {a.user}")
    else:
        a.user = m["admins"][0]["email"]

    hosts = tile_hosts(m)
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    sub = m["subdomain"]
    artifacts = {
        outdir / f"{sub}.mobileconfig": build_mobileconfig(m, hosts, a.user),
        outdir / f"{sub}-element-config.json": build_element_config(m, hosts),
        outdir / f"{sub}-thunderbird-autoconfig.xml": build_autoconfig(m, hosts),
    }
    for path, blob in artifacts.items():
        path.write_bytes(blob)
        print(f"[config-profiles] wrote {path}")
    print(f"[config-profiles] tenant base {sub}.{m['tenant_parent']}, "
          f"mail host {mail_host(m)}, identity {a.user}")
    print(f"[config-profiles] publish the autoconfig as https://"
          f"{m['mail_domain']}/{AUTOCONFIG_WELLKNOWN} for Thunderbird ISPDB lookup")
    return 0


if __name__ == "__main__":
    sys.exit(main())
