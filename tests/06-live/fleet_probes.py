#!/usr/bin/env python3
"""Layer 9 (live): probe-layer contract adopted from openEduSuite observability.

The fleet's monitoring stack (deployed by ansible-private roles/monitoring,
enabled per host via `monitoring_blackbox_enabled`) must actually PROBE, ALERT
and SELF-MONITOR. This is the outside-in gate for that claim — run it after any
change to blackbox modules, probe variables, rule groups or the node_exporter
heartbeat:

    RUN_LIVE=1 python3 tests/run.py --live-mail     # layer 9 runs both files

Checks (all read-only, via ssh to FLEET_SSH, default root@opensme-vm):
  1. blackbox exporter is healthy and every configured vhost/mail probe
     currently reports success (`probe_success` all 1);
  2. the suite-probes alert group is loaded in Prometheus (5 alerts);
  3. the smoke-test heartbeat (suite-monitor -> textfile collector) is young
     and the self-watcher's own staleness rule exists (watcher watched);
  4. the Suite Probes dashboard is provisioned in Grafana (file provider).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result

FLEET_SSH = os.environ.get("FLEET_SSH", "root@opensme-vm")
EXPECTED_PROBES = int(os.environ.get("EXPECTED_PROBES", "12"))  # 7 vhosts + 5 mail
MIN_PROBES = max(1, EXPECTED_PROBES - 2)  # allow trimming, never a silently empty job set
ALERTS = ["SuiteProbeDown", "SuiteProbeHTTP5xx", "SuiteMailProbeDown",
          "SuiteSSLCertExpiringSoon", "SuiteSSLCertExpiryCritical"]


def prom(ssh, query):
    out = ssh(f"curl -s --get --data-urlencode 'query={query}' "
              "http://127.0.0.1:9090/api/v1/query")
    try:
        return json.loads(out).get("data", {}).get("result", [])
    except (ValueError, AttributeError):
        return None


def main():
    if os.environ.get("RUN_LIVE") != "1":
        print("RUN_LIVE=1 not set — skipping fleet probe-layer contract")
        return 0
    r = Result("fleet-probes")
    r.header("Layer 9: probe layer (blackbox + rules + heartbeat)")

    def ssh(cmd):
        p = subprocess.run(["ssh", "-o", "ControlPath=none", FLEET_SSH, cmd],
                           capture_output=True, text=True, timeout=45)
        return p.stdout

    alive = ssh("curl -s -m5 -o /dev/null -w '%{http_code}' "
                "http://127.0.0.1:9115/-/healthy")
    if alive.strip() != "200":
        r.fail(f"blackbox exporter on {FLEET_SSH} not healthy (got {alive.strip()!r})")
        return r.summary()
    r.ok("blackbox exporter answers /-/healthy")

    res = prom(ssh, "probe_success")
    if res is None:
        r.fail("prometheus /api/v1/query unreachable on the fleet host")
    else:
        red = [m["metric"].get("instance", "?") for m in res
               if m["value"][1] != "1"]
        if len(res) >= MIN_PROBES and not red:
            r.ok(f"all {len(res)} configured probes succeed "
                 "(vhosts accept 2xx/3xx/401/403; mail via banner/STARTTLS/TLS)")
        else:
            r.fail(f"{len(res)} probes, red: {red}")

    # TLS probes must expose the cert horizon the expiry alerts page on
    days = prom(ssh, "(min(probe_ssl_earliest_cert_expiry) - time())/86400")
    if days and len(days[0]["value"]) > 1:
        d = float(days[0]["value"][1])
        note = f"earliest probed cert expires in {d:.0f} days"
        (r.warn if d < 30 else r.ok)(note + (
            " — renewal overdue: SuiteSSLCertExpiringSoon must be firing"
            if d < 30 else ""))
    else:
        r.warn("no probe_ssl_earliest_cert_expiry series yet (fresh exporter?)")

    am = ssh("curl -s http://127.0.0.1:9090/api/v1/alertmanagers")
    try:
        active = json.loads(am)["data"]["activeAlertmanagers"]
    except (ValueError, KeyError):
        active = []
    if active:
        r.ok(f"alerts have a delivery path: {active[0]['url']}")
    else:
        r.fail("prometheus has NO active alertmanager — every alert on this "
               "fleet silently decays (this is how numiptent rode the ceiling "
               "for weeks unnoticed)")

    rules = json.loads(ssh("curl -s http://127.0.0.1:9090/api/v1/rules"))

    def _walk(node):
        if isinstance(node, dict):
            if "name" in node and node.get("type") == "alerting":
                yield node["name"]
            for v in node.values():
                yield from _walk(v)
        elif isinstance(node, list):
            for v in node:
                yield from _walk(v)

    loaded = set(_walk(rules))
    missing = [a for a in ALERTS if a not in loaded]
    (r.fail(f"alert rules not loaded in prometheus: {missing}") if missing
     else r.ok(f"all {len(ALERTS)} suite-probes alert rules loaded"))

    hb = prom(ssh, "time() - suite_monitor_last_run_timestamp_seconds")
    if not hb:
        r.fail("no smoke-heartbeat series — suite-monitor textfile not scraped")
    else:
        age = float(hb[0]["value"][1])
        (r.ok(f"suite-monitor heartbeat age {age/60:.1f}min")
         if age < 40 * 60
         else r.fail(f"suite-monitor heartbeat stale: {age/60:.0f}min "
                     "(SuiteMonitorStale pages at 30+10)"))
    if "SuiteMonitorStale" in loaded:
        r.ok("the watcher itself is watched (SuiteMonitorStale rule present)")
    else:
        r.fail("SuiteMonitorStale rule missing — heartbeat without a watcher")

    graf = ssh("PW=$(sed -n 's/.*GF_SECURITY_ADMIN_PASSWORD: \"\\(.*\\)\".*/\\1/p' "
               "/home/weiss/monitoring/docker-compose.yml); "
               "curl -s -u admin:$PW 'http://localhost:3200/api/search?query=Suite+Probes'")
    try:
        hits = json.loads(graf)
        found = any(h.get("uid") == "opensme-suite-probes" for h in hits)
    except ValueError:
        found = False
    (r.ok("Suite Probes dashboard provisioned") if found
     else r.fail("Suite Probes dashboard missing from Grafana provisioning"))

    return r.summary()


if __name__ == "__main__":
    _rv = main()
    sys.exit(_rv if isinstance(_rv, int) else (0 if _rv else 1))
