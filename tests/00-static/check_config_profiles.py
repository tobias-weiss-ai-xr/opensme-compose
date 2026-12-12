#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""
tests/00-static/check_config_profiles.py — Layer 0 pins for the P1-3
config-profile generator (campaign P1-3 onboarding).

scripts/config_profiles.py renders downloadable client profiles from a
company manifest: an Apple .mobileconfig (CalDAV + CardDAV + IMAP/SMTP
mail), an Element desktop config.json and a Thunderbird autoconfig XML.
This check generates from a small inline fixture manifest (same schema as
scripts/company.example.yml) and asserts that

  1. the generator exits 0 and emits all three artifacts,
  2. EVERY artifact parses with the stdlib parser for its format
     (xml.etree for both XMLs, plistlib for the plist, json for Element),
  3. the host mapping matches scripts/bootstrap-company.py exactly:
     tile hosts <tile>.<subdomain>.<tenant_parent> (webmail = SOGo DAV =
     fleet calendar/contacts endpoint, chat = Element homeserver) and
     mail.<mail_domain> for IMAP/SMTP (the fleet mail-cert hostname),
  4. the mail profile carries the fleet ports (993 IMAP / 465 SMTP SSL)
     and the fixture identity, and the autoconfig uses %EMAILADDRESS%.

The mutation tooth "config-profiles-mail-host-flip" in check_mutations.py
flips the MAIL_HOST_PREFIX literal in scripts/config_profiles.py and
requires this check to go red — proving the host asserts actually bite.

Usage:  python3 tests/00-static/check_config_profiles.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""
import json
import plistlib
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

GENERATOR = ROOT / "scripts" / "config_profiles.py"

# Same schema as scripts/company.example.yml: company + subdomain +
# tenant_parent + admins (required), optional users/mail_domain.
FIXTURE_MANIFEST = """\
company: Fixturwerk GmbH
subdomain: fixturwerk
tenant_parent: opensme.graphwiz.ai
admins:
  - email: admin@fixturwerk.opensme.graphwiz.ai
users:
  - email: max@fixturwerk.opensme.graphwiz.ai
    cn: Max Fixtur
"""

SUB_BASE = "fixturwerk.opensme.graphwiz.ai"
WEBMAIL = "webmail." + SUB_BASE   # bootstrap tile MAIL -> webmail host
CHAT = "chat." + SUB_BASE         # bootstrap tile CHAT -> homeserver host
MAILHOST = "mail." + SUB_BASE     # mail.<mail_domain> (IMAP/SMTP)
USER = "admin@fixturwerk.opensme.graphwiz.ai"
DOMAIN_ARG = "opensme.graphwiz.ai"  # --domain override equals tenant_parent


def main() -> int:
    room = Result("config-profiles")
    room.header("Layer 0: config-profile generator (P1-3 onboarding)")

    with tempfile.TemporaryDirectory(prefix="opensme-profiles-") as td:
        manifest = Path(td) / "company-fixture.yml"
        manifest.write_text(FIXTURE_MANIFEST, encoding="utf-8")
        outdir = Path(td) / "out"

        proc = subprocess.run(
            [sys.executable, str(GENERATOR), str(manifest),
             "--domain", DOMAIN_ARG, "--outdir", str(outdir)],
            capture_output=True, text=True, timeout=60,
        )
        (room.ok if proc.returncode == 0 else room.fail)(
            f"generator exits 0 on the fixture manifest (rc={proc.returncode})"
        )
        if proc.returncode != 0:
            room.fail(f"generator stderr: {proc.stderr.strip()[:400]}")

        mc_path = outdir / "fixturwerk.mobileconfig"
        el_path = outdir / "fixturwerk-element-config.json"
        tb_path = outdir / "fixturwerk-thunderbird-autoconfig.xml"
        for p in (mc_path, el_path, tb_path):
            (room.ok if p.exists() else room.fail)(f"artifact emitted: {p.name}")

        mc_bytes = mc_path.read_bytes() if mc_path.exists() else b""
        el_bytes = el_path.read_bytes() if el_path.exists() else b""
        tb_bytes = tb_path.read_bytes() if tb_path.exists() else b""

        # ── 1. every artifact parses with its stdlib parser ─────────────
        mc = {}
        try:
            mc = plistlib.loads(mc_bytes)          # plist semantics
            ET.fromstring(mc_bytes)                # and plain-XML well-formedness
            room.ok("mobileconfig parses (plistlib + xml.etree)")
        except Exception as e:
            room.fail(f"mobileconfig does not parse: {e}")
        try:
            element = json.loads(el_bytes)
            room.ok("element-config parses (json)")
        except Exception as e:
            element = {}
            room.fail(f"element-config does not parse: {e}")
        try:
            autoconf = ET.fromstring(tb_bytes)
            room.ok("thunderbird autoconfig parses (xml.etree)")
        except Exception as e:
            autoconf = None
            room.fail(f"thunderbird autoconfig does not parse: {e}")

        # ── 2. mobileconfig payload contract ────────────────────────────
        room.info("mobileconfig: CalDAV + CardDAV + mail payload contract")
        if mc:
            (room.ok if mc.get("PayloadType") == "Configuration" else room.fail)(
                "mobileconfig is a Configuration profile"
            )
            payloads = mc.get("PayloadContent") or []
            types = {p.get("PayloadType") for p in payloads}
            for expected in ("com.apple.caldav.account", "com.apple.carddav.account",
                             "com.apple.mail.managed"):
                (room.ok if expected in types else room.fail)(
                    f"payload present: {expected}"
                )
            by_type = {p.get("PayloadType"): p for p in payloads}
            cal = by_type.get("com.apple.caldav.account", {})
            card = by_type.get("com.apple.carddav.account", {})
            mail = by_type.get("com.apple.mail.managed", {})
            (room.ok if cal.get("CalDAVHostName") == WEBMAIL else room.fail)(
                f"CalDAV host is the SOGo tile host {WEBMAIL} "
                f"(got {cal.get('CalDAVHostName')})"
            )
            (room.ok if card.get("CardDAVHostName") == WEBMAIL else room.fail)(
                f"CardDAV host is the SOGo tile host {WEBMAIL} "
                f"(got {card.get('CardDAVHostName')})"
            )
            (room.ok if cal.get("CalDAVPrincipalURL") == f"/SOGo/dav/{USER}/"
             else room.fail)(
                "CalDAV principal URL is the fleet calendar endpoint "
                f"/SOGo/dav/{USER}/ (got {cal.get('CalDAVPrincipalURL')})"
            )
            (room.ok if mail.get("IncomingMailServerHostName") == MAILHOST
             else room.fail)(
                f"mail profile IMAP host is mail.<mail_domain> = {MAILHOST} "
                f"(got {mail.get('IncomingMailServerHostName')})"
            )
            (room.ok if mail.get("OutgoingMailServerHostName") == MAILHOST
             else room.fail)(
                f"mail profile SMTP host is {MAILHOST}"
            )
            (room.ok if mail.get("IncomingMailServerPort") == 993
             and mail.get("OutgoingMailServerPort") == 465 else room.fail)(
                "mail profile ports are 993 (IMAP SSL) / 465 (SMTP SSL)"
            )
            (room.ok if mail.get("EmailAddress") == USER else room.fail)(
                f"mail identity is the first manifest admin {USER}"
            )
        else:
            room.fail("mobileconfig payload contract skipped (unparseable)")

        # ── 3. element desktop homeserver ───────────────────────────────
        room.info("element-config: homeserver pin")
        homeserver = (element.get("default_server_config") or {}).get(
            "m.homeserver") or {}
        (room.ok if homeserver.get("base_url") == f"https://{CHAT}/" else room.fail)(
            f"element base_url pins the chat tile host https://{CHAT}/ "
            f"(got {homeserver.get('base_url')})"
        )
        (room.ok if homeserver.get("server_name") == CHAT else room.fail)(
            f"element server_name is {CHAT}"
        )

        # ── 4. thunderbird autoconfig ───────────────────────────────────
        room.info("autoconfig: IMAP/SMTP contract")
        if autoconf is not None:
            (room.ok if autoconf.tag == "clientConfig" else room.fail)(
                "autoconfig root is <clientConfig>"
            )
            imap = autoconf.find("./emailProvider/incomingServer[@type='imap']")
            smtp = autoconf.find("./emailProvider/outgoingServer[@type='smtp']")
            ih = imap.findtext("hostname") if imap is not None else None
            sh = smtp.findtext("hostname") if smtp is not None else None
            (room.ok if ih == MAILHOST else room.fail)(
                f"autoconfig IMAP hostname is {MAILHOST} (got {ih})"
            )
            (room.ok if sh == MAILHOST else room.fail)(
                f"autoconfig SMTP hostname is {MAILHOST} (got {sh})"
            )
            (room.ok if imap is not None and imap.findtext("port") == "993"
             else room.fail)("autoconfig IMAP port 993")
            (room.ok if smtp is not None and smtp.findtext("port") == "465"
             else room.fail)("autoconfig SMTP port 465")
            (room.ok if imap is not None
             and imap.findtext("username") == "%EMAILADDRESS%" else room.fail)(
                "autoconfig username placeholder %EMAILADDRESS% (per-user)"
            )
            dom = autoconf.findtext("./emailProvider/domain")
            (room.ok if dom == SUB_BASE else room.fail)(
                f"autoconfig <domain> is the company mail domain {SUB_BASE} "
                f"(got {dom})"
            )
        else:
            room.fail("autoconfig contract skipped (unparseable)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
