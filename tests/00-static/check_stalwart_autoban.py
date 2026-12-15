#!/usr/bin/env python3
"""
check_stalwart_autoban.py — regression teeth for the stalwart auto-ban
hardening in mail/stalwart/provision.sh.

2026-12-15 openedusuite.org mail.home 502 outage: stalwart auto-bans source
IPs that trip its scan/auth/abuse thresholds, and bans are PERMANENT by
default (no expiry). Under Docker every proxied connection arrives from the
bridge GATEWAY address, so a single external port-scan ban of the gateway
(172.19.0.1 / 172.18.0.1) took out ALL routing at once — traefik's probes,
SOGo's DAV calls, everything — and mail.home 502'd while stalwart itself was
perfectly healthy (the :8080 listener accepted TCP then closed with zero
bytes, the exact auto-ban signature).

The durable fix lives in provision.sh and has three parts, all pinned here so
a future edit cannot silently drop one:
  1. the Docker bridge gateways are allowlisted (AllowedIp) — never banned;
  2. every ban category gets an expiry (scanBanPeriod/loiterBanPeriod/
     authBanPeriod/abuseBanPeriod) so a false positive self-heals;
  3. the blocked-IP list is reloaded so cleared/allowed entries take effect.

These are static assertions on provision.sh (no stack, no mail server).
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

PROV = ROOT / "mail" / "stalwart" / "provision.sh"


def main() -> int:
    r = Result("stalwart-autoban")
    r.header("Layer 0: stalwart auto-ban hardening (provision.sh)")
    if not PROV.exists():
        r.fail("mail/stalwart/provision.sh missing")
        return 1 if r.summary() else 1
    t = PROV.read_text()

    # 1. bridge gateways allowlisted (AllowedIp create with discovered gateways)
    if re.search(r"x:AllowedIp/set", t) and re.search(r"GW_IPS", t):
        r.ok("provision allowlists the Docker bridge gateways (x:AllowedIp/set "
             "with discovered GW_IPS) — they are never auto-banned")
    else:
        r.fail("provision.sh must allowlist the Docker bridge gateways "
               "(x:AllowedIp/set over discovered gateway IPs); without it a "
               "single port-scan ban of the gateway kills ALL routing (the "
               "2026-12-15 mail.home 502)")

    # 2. ban periods set (all four categories, millisecond durations)
    periods = ["scanBanPeriod", "loiterBanPeriod", "authBanPeriod", "abuseBanPeriod"]
    missing = [p for p in periods if p not in t]
    if not missing and re.search(r"x:Security/set", t):
        r.ok("provision sets ban periods for all four categories (scan/loiter/"
             "auth/abuse) via x:Security/set — bans expire instead of lasting "
             "forever")
    else:
        r.fail(f"provision.sh must set ban periods for {periods} "
               f"(missing: {missing or 'none'}); permanent bans (the default) "
               "turn one false positive into a permanent lockout")

    # the durations must be milliseconds (stalwart Duration), not ISO-8601
    if re.search(r"(scanBanPeriod|authBanPeriod)\W+\d{4,}", t):
        r.ok("ban periods use millisecond integers (stalwart Duration), not "
             "ISO-8601 strings the server rejects")
    else:
        r.fail("ban periods must be millisecond integers (e.g. 3600000), not "
               "ISO-8601 — stalwart's Duration type is ms")

    # 3. blocked-IP list reloaded
    if re.search(r"ReloadBlockedIps|x:Security/set.*singleton.*\{\}", t) or \
       re.search(r"ReloadSettings", t):
        r.ok("provision reloads the blocked-IP/settings list so cleared and "
             "allowed entries take effect without a restart")
    else:
        r.fail("provision.sh must reload the blocked-IP list (ReloadBlockedIps "
               "or an equivalent) after clearing/allowlisting, or the change "
               "does not take effect until the next restart")

    return 0 if r.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
