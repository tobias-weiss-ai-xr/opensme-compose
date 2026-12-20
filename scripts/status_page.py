#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""status_page.py — customer-facing status page feed (P4-4).

Renders the honest, machine-readable half of the status page: one
status.json that reports what the fleet MEASURES, not what a dashboard
hopes. Every number in it is something Prometheus already holds; the
script adds no opinion beyond the two thresholds it documents.

Inputs (Prometheus instant queries, GET <prom>/api/v1/query):

  probe_success               one series per blackbox vhost
                              (monitoring/blackbox/blueprint.yml rendered by
                              generate-scrape.py). The `instance` label is the
                              probed URL; probes of one service group into one
                              component.
  suite_monitor_check_status  the cron monitor's own C1–C9 verdicts
                              (scripts/suite-monitor.sh → node_exporter
                              textfile → central Prometheus)
  iptables_numiptent_held     OpenVZ iptables-entry budget — the
                              OpenVzIptablesEntriesHigh class. The CT is
                              pinned at 2000 entries and the alert fires at
                              85% = 1700 (docs/superpowers/plans/
                              2026-12-09-netns-reduction.md); the feed shows
                              the same headroom so "tight" never looks "fine".
  up{job="node"}              node_exporter reachability of the host(s)

Output (deterministic: sorted components/checks, sorted keys, indent 2, UTC):

  {"components": [{"name": "notes", "status": "down", "checks": [...]}, ...],
   "generated": "2026-12-12T06:00:00Z"}

Status vocabulary and when it applies:

  operational  every check of the component is green
  degraded     reachable but not healthy: a monitor check is red, the host
               budget is tight, or telemetry is missing (no data is never
               rendered as green)
  down         a public probe failed (probe_success == 0) or the host itself
               is unreachable (up{job="node"} == 0)

Planned maintenance is NEVER expressed in this feed: it reports measured
state only. A maintenance window is announced next to the feed, not faked
as "down" — see docs/status-page.md (honesty rules).

Offline mode: --fixture replays a recorded Prometheus answer (verbatim
/api/v1/query response shapes, see tests/fixtures/status-sample.json) so
the feed and the page that renders it can be built and tested without a
live fleet.

Component naming: the component name is the service sub-domain of the
probed vhost — `notes` in https://notes.opensme.graphwiz.ai/, the same
label the blackbox inventory calls `sub:`. (The task brief calls this
"the second-last DNS label"; under every domain scheme this stack actually
deploys — <service>.<zone>, optionally behind the `home.` sub_base, see
.env.example and monitoring/blackbox/blueprint.yml — that arithmetic lands
on the zone, e.g. `graphwiz`, so the label OUTSIDE the shared zone is used
instead. Bare host:port TCP probes group under their host label (`mail` from
`mail.opensme.graphwiz.ai:993`).)

Exit codes: 0 = feed rendered (a red component is CONTENT, not an error —
alerting stays the monitor's job); 1 = inputs unusable, nothing written,
so a cronned run leaves the last good status.json in place.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

# Central Prometheus of the fleet (docs/monitoring.md: the VM evaluates
# rules locally, the central host scrapes and stores).
PROM_DEFAULT = "http://contextual-intelligence.graphwiz.ai:9090"

# Blackbox jobs are named `opensme-blackbox[-<module>]`
# (monitoring/blackbox/generate-scrape.py); the suffix is the probe module
# and is the readable half of a check name.
JOB_PREFIX = "opensme-blackbox"

# OpenVZ iptables budget: the CT is pinned at 2000 entries and
# OpenVzIptablesEntriesHigh fires at 85% (1700). Same line here.
NUMIPTENT_DEFAULT_LIMIT = 2000.0
NUMIPTENT_WARN_FRACTION = 0.85

# Feed queries: fixture key → PromQL (fixtures store answers under the key).
QUERIES: dict[str, str] = {
    "probes": "probe_success",
    "monitor": "suite_monitor_check_status",
    "numiptent_held": "max by (instance) (iptables_numiptent_held)",
    "numiptent_limit": "max by (instance) (iptables_numiptent_limit)",
    "node_up": 'up{job="node"}',
}

# One line each for the cron monitor's checks (header of
# scripts/suite-monitor.sh). Unknown ids simply render without a note.
MONITOR_CHECK_DETAILS = {
    "C1": "core containers Up (healthy)",
    "C2": "edge latency — page loads / IdP discovery",
    "C3": "Zitadel OIDC access tokens are JWT, not opaque",
    "C4": "opencloud auth-error log scan (opaque-token signature)",
    "C5": "traefik edge slow-request scan",
    "C6": "intercom-broker health + IdP redirect",
    "C7": "chat homeserver client API + login flows",
    "C8": "central Loki coverage of the inventoried log sources",
    "C9": "mail-journey refresh chain",
}

STATUS_RANK = {"operational": 0, "degraded": 1, "down": 2}

# --selftest renders with this fixed timestamp, so the selftest output is
# byte-deterministic (diff-able, greppable in gate logs).
SELFTEST_NOW = "2026-12-12T06:00:00Z"

# Embedded offline sample for --selftest: verbatim /api/v1/query response
# shapes (same contract as tests/fixtures/status-sample.json), shrunk to
# one series per response class. It deliberately contains all three
# statuses — a down public probe (notes), a red monitor check (C8) and the
# iptables budget at the alert line, everything else green — so the
# selftest proves the full vocabulary renders, not just the happy path.
SELFTEST_FIXTURE: dict[str, dict] = {
    "probes": {
        "status": "success",
        "data": {"result": [
            {"metric": {"instance": "https://notes.opensme.graphwiz.ai/",
                        "job": "opensme-blackbox-http_fleet"},
             "value": [1765519200, "0"]},
            {"metric": {"instance": "https://www.opensme.graphwiz.ai/",
                        "job": "opensme-blackbox-http_fleet"},
             "value": [1765519200, "1"]},
            {"metric": {"instance": "mail.opensme.graphwiz.ai:993",
                        "job": "opensme-blackbox-imap"},
             "value": [1765519200, "1"]},
        ]},
    },
    "monitor": {
        "status": "success",
        "data": {"result": [
            {"metric": {"check": "C1"}, "value": [1765519200, "1"]},
            {"metric": {"check": "C8"}, "value": [1765519200, "0"]},
        ]},
    },
    "numiptent_held": {
        "status": "success",
        "data": {"result": [
            {"metric": {"instance": "opensme-vm:9100"},
             "value": [1765519200, "1747"]},
        ]},
    },
    "numiptent_limit": {
        "status": "success",
        "data": {"result": [
            {"metric": {"instance": "opensme-vm:9100"},
             "value": [1765519200, "2000"]},
        ]},
    },
    "node_up": {
        "status": "success",
        "data": {"result": [
            {"metric": {"instance": "opensme-vm:9100", "job": "node"},
             "value": [1765519200, "1"]},
        ]},
    },
}


# ── inputs ────────────────────────────────────────────────────────────────
def query_prom(base: str, query: str, timeout: float) -> dict:
    """One instant query against <base>/api/v1/query."""
    url = f"{base.rstrip('/')}/api/v1/query?{urllib.parse.urlencode({'query': query})}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("status") != "success":
        raise RuntimeError(f"prometheus answered {payload.get('status')}: "
                           f"{payload.get('error', 'no error text')}")
    return payload


def collect_data(args: argparse.Namespace) -> dict[str, dict]:
    """Query key → raw /api/v1/query response body, live or replayed."""
    if args.fixture:
        canned = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
        answers = canned.get("queries", canned)
        for key in QUERIES:
            if key not in answers:
                print(f"status_page: WARNING fixture lacks query {key!r} "
                      f"(treated as empty)", file=sys.stderr)
        return {key: answers.get(key) or {} for key in QUERIES}
    data: dict[str, dict] = {}
    for key, query in QUERIES.items():
        try:
            data[key] = query_prom(args.prom, query, args.timeout)
        except (OSError, ValueError, RuntimeError) as exc:
            raise SystemExit(f"status_page: query {key!r} against {args.prom} "
                             f"failed: {exc}") from exc
    return data


# ── response parsing ──────────────────────────────────────────────────────
def series_list(payload: dict) -> list[dict]:
    """result[] of an instant-vector response ([] for anything else)."""
    data = payload.get("data") or {}
    return data.get("result") or []


def sample_value(series: dict) -> float | None:
    """Value of an instant-vector sample ([unix_ts, "value"])."""
    value = series.get("value") or []
    if len(value) < 2:
        return None
    try:
        return float(value[1])
    except (TypeError, ValueError):
        return None


def host_of_instance(instance: str) -> tuple[str, str]:
    """(hostname, location) of a probe `instance` label.

    Blackbox http probes carry a full URL; tcp probes a bare host:port.
    A bare host:port must NOT go through urlsplit: its grammar would read
    `mail.opensme.graphwiz.ai` as a URL *scheme*.
    """
    if "://" in instance:
        parts = urllib.parse.urlsplit(instance)
        return (parts.hostname or "").lower(), (parts.path or "/")
    host, _, port = instance.rpartition(":")
    if not host or not port.isdigit():
        return instance.lower(), "/"
    return host.lower().strip("[]"), f":{port}"


def service_from_vhost(host: str) -> str:
    """Component name for a probed vhost: its service sub-domain label.

    IP literals (a probe straight at an address, rare) would collapse to
    their first octet — name those after the address instead.
    """
    labels = [label for label in host.split(".") if label]
    if not labels:
        return "unknown"
    return host if labels[0].isdigit() else labels[0]


def probe_module(metric: dict) -> str:
    job = metric.get("job") or ""
    return job.removeprefix(f"{JOB_PREFIX}-") or "probe"


# ── checks ────────────────────────────────────────────────────────────────
def probe_check(series: dict) -> tuple[str, dict] | None:
    """One public probe → (component name, check entry)."""
    metric = series.get("metric") or {}
    instance = metric.get("instance") or ""
    host, where = host_of_instance(instance)
    value = sample_value(series)
    if value == 1:
        status, note = "operational", None
    elif value == 0:
        status = "down"
        note = ("probe_success=0 — the vhost did not answer with a valid "
                "status (2xx/3xx/401); router, edge or backend failure "
                "(docs/monitoring.md)")
    else:
        status, note = "degraded", "no sample — probe data missing"
    check = {
        "name": f"{probe_module(metric)} {where}",
        "status": status,
        "value": value,
        "target": instance,
    }
    if note:
        check["detail"] = note
    return service_from_vhost(host), check


def monitor_checks(payload: dict) -> list[dict]:
    """suite_monitor_check_status series → the cron monitor's own checks."""
    checks: list[dict] = []
    rows = sorted(series_list(payload),
                  key=lambda s: (s.get("metric") or {}).get("check", ""))
    for series in rows:
        cid = (series.get("metric") or {}).get("check") or "unknown"
        value = sample_value(series)
        description = MONITOR_CHECK_DETAILS.get(cid)
        if value == 1:
            status, note = "operational", description
        elif value is None:
            status, note = "degraded", "no sample — monitor data missing"
        else:
            status = "degraded"
            note = f"{description or 'check'} — RED on the last monitor run"
        check = {"name": f"suite-monitor {cid}", "status": status, "value": value}
        if note:
            check["detail"] = note
        checks.append(check)
    if not checks:
        # The monitor being silent is itself news: never render its absence
        # as green.
        checks.append({
            "name": "suite-monitor heartbeat",
            "status": "degraded",
            "detail": ("no suite_monitor_check_status series — the cron "
                       "monitor has not reported; the page is unverified"),
        })
    return checks


def host_components(held: dict, limit: dict, node_up: dict) -> dict[str, list[dict]]:
    """Host telemetry → one component per scraped node_exporter target."""
    components: dict[str, list[dict]] = {}
    limits = {((s.get("metric") or {}).get("instance") or "unknown"): sample_value(s)
              for s in series_list(limit)}

    def bucket(instance: str) -> str:
        return service_from_vhost(instance.split(":")[0].strip("[]"))

    up_series = series_list(node_up)
    for series in up_series:
        instance = (series.get("metric") or {}).get("instance") or "unknown"
        value = sample_value(series)
        if value == 1:
            status, note = "operational", None
        elif value == 0:
            status = "down"
            note = ("up=0 — node_exporter unreachable; the host is not "
                    "answering its metrics scrape")
        else:
            status, note = "degraded", "no sample — host telemetry missing"
        check: dict = {"name": "node_exporter up", "status": status,
                       "value": value, "target": instance}
        if note:
            check["detail"] = note
        components.setdefault(bucket(instance), []).append(check)

    for series in sorted(series_list(held),
                         key=lambda s: (s.get("metric") or {}).get("instance", "")):
        instance = (series.get("metric") or {}).get("instance") or "unknown"
        entries = sample_value(series)
        ceiling = limits.get(instance)
        check = {"name": "iptables budget (numiptent)", "value": entries,
                 "target": instance}
        if entries is None:
            check["status"] = "degraded"
            check["detail"] = "no sample — host telemetry missing"
        elif not ceiling:
            check["status"] = "degraded"
            check["detail"] = ("numiptent held without a limit series — "
                               "headroom unknown")
        else:
            fraction = entries / ceiling
            check["limit"] = ceiling
            if fraction >= 1.0:
                check["status"] = "down"
                check["detail"] = (f"{entries:.0f}/{ceiling:.0f} entries — "
                                   "budget exhausted, new connections and "
                                   "namespaces will fail")
            elif fraction >= NUMIPTENT_WARN_FRACTION:
                check["status"] = "degraded"
                check["detail"] = (f"{entries:.0f}/{ceiling:.0f} entries — "
                                   "at the OpenVzIptablesEntriesHigh line "
                                   "(85% of the CT budget)")
            else:
                check["status"] = "operational"
                check["detail"] = f"{entries:.0f}/{ceiling:.0f} entries"
        components.setdefault(bucket(instance), []).append(check)

    if not up_series:
        # No up{job="node"} at all: either the component exists with only
        # budget data, or nothing is measured — both must stay visible.
        for name, checks in components.items():
            if not any(c["name"] == "node_exporter up" for c in checks):
                checks.append({
                    "name": "node_exporter up",
                    "status": "degraded",
                    "detail": 'no up{job="node"} series — host reachability '
                              "unmeasured",
                })
        if not components:
            components["host"] = [{
                "name": "host telemetry",
                "status": "degraded",
                "detail": 'no up{job="node"} series — the host is unmeasured, '
                          "which is not the same as healthy",
            }]
    return components


def worst(checks: list[dict]) -> str:
    """Component status = the worst of its checks."""
    return max((c["status"] for c in checks), key=lambda s: STATUS_RANK[s])


# ── assembly ──────────────────────────────────────────────────────────────
def build_feed(data: dict[str, dict], now: dt.datetime) -> dict:
    components: dict[str, list[dict]] = {}

    def add(name: str, check: dict) -> None:
        components.setdefault(name, []).append(check)

    probes = series_list(data.get("probes") or {})
    if not probes:
        raise SystemExit("status_page: no probe_success series — refusing to "
                         "render a status page without probe data (source "
                         "broken, not the fleet)")
    for series in probes:
        entry = probe_check(series)
        if entry:
            add(*entry)

    for check in monitor_checks(data.get("monitor") or {}):
        add("suite-monitor", check)

    hosts = host_components(data.get("numiptent_held") or {},
                            data.get("numiptent_limit") or {},
                            data.get("node_up") or {})
    for name, checks in hosts.items():
        for check in checks:
            add(name, check)

    feed_components = []
    for name in sorted(components):
        checks = sorted(components[name], key=lambda c: c["name"])
        feed_components.append({"name": name, "status": worst(checks),
                                "checks": checks})
    return {
        "components": feed_components,
        "generated": now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def summarize(feed: dict) -> str:
    counts = Counter(c["status"] for c in feed["components"])
    return (f"{len(feed['components'])} components — "
            f"{counts.get('operational', 0)} operational, "
            f"{counts.get('degraded', 0)} degraded, "
            f"{counts.get('down', 0)} down")


# ── entry point ───────────────────────────────────────────────────────────
def parse_now(raw: str) -> dt.datetime:
    """--now override (ISO-8601, Z suffix fine); naive input reads as UTC."""
    if not raw:
        return dt.datetime.now(dt.timezone.utc)
    moment = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment


# ── selftest ──────────────────────────────────────────────────────────────
def validate_feed(feed: dict) -> list[str]:
    """Contract checks the renderer promises — violations mean a broken
    feed would have been published (that is what exit 1 must prevent)."""
    problems: list[str] = []
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
                        feed.get("generated", "")):
        problems.append(f"generated not UTC ISO-8601 Z: {feed.get('generated')!r}")
    names = [c.get("name") for c in feed.get("components", [])]
    if names != sorted(names):
        problems.append(f"components not sorted by name: {names}")
    if not names:
        problems.append("no components rendered — an empty feed would read "
                        "as 'everything fine'")
    seen: set[str] = set()
    for comp in feed.get("components", []):
        status = comp.get("status")
        if status not in STATUS_RANK:
            problems.append(f"component {comp.get('name')!r}: status "
                            f"{status!r} outside the vocabulary")
        else:
            seen.add(status)
        check_names = [c.get("name") for c in comp.get("checks", [])]
        if check_names != sorted(check_names):
            problems.append(f"component {comp.get('name')!r}: checks not sorted")
        for chk in comp.get("checks", []):
            if chk.get("status") not in STATUS_RANK:
                problems.append(f"component {comp.get('name')!r}: check "
                                f"{chk.get('name')!r} status "
                                f"{chk.get('status')!r} outside vocabulary")
        if comp.get("checks"):
            if comp.get("status") != worst(comp["checks"]):
                problems.append(f"component {comp.get('name')!r}: status is "
                                "not the worst of its checks")
    if seen != set(STATUS_RANK):
        problems.append("selftest sample must exercise the full vocabulary "
                        f"(operational/degraded/down); rendered only {sorted(seen)}")
    return problems


def run_selftest() -> int:
    """--selftest: replay the embedded sample through the REAL pipeline
    (collect → build → validate) and exit 0 only if the feed contract
    holds. The wiring gate (tests/00-static/check_status_page.py) runs
    this before trusting anything else."""
    data = {key: SELFTEST_FIXTURE.get(key) or {} for key in QUERIES}
    try:
        feed = build_feed(data, parse_now(SELFTEST_NOW))
    except SystemExit as exc:
        print(f"status_page selftest: pipeline refused the sample: {exc}",
              file=sys.stderr)
        return 1
    text = json.dumps(feed, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    problems = validate_feed(feed)
    if problems:
        for problem in problems:
            print(f"status_page selftest: FAIL {problem}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    print(f"status_page selftest: OK — {summarize(feed)}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prom", default=PROM_DEFAULT,
                    help="Prometheus base URL to query (default: %(default)s)")
    ap.add_argument("--fixture",
                    help="replay a recorded Prometheus answer (JSON, see "
                         "tests/fixtures/status-sample.json) instead of "
                         "querying --prom")
    ap.add_argument("--selftest", action="store_true",
                    help="replay the embedded offline sample through the "
                         "real pipeline and exit 0 only if the feed "
                         "contract holds (no fleet contact — the wiring "
                         "gate runs this first)")
    ap.add_argument("--out", help="write status.json here (default: stdout)")
    ap.add_argument("--timeout", type=float, default=10.0,
                    help="per-query HTTP timeout in seconds (default: %(default)s)")
    ap.add_argument("--now", default="",
                    help="ISO-8601 override of the generation timestamp "
                         "(deterministic output for tests)")
    args = ap.parse_args(argv)

    if args.selftest:
        rc = run_selftest()
        if rc == 0 and args.out:
            # same atomic-ish write path as a live run, so the gate can
            # exercise --out without touching a fleet
            feed = build_feed({k: SELFTEST_FIXTURE.get(k) or {} for k in QUERIES},
                              parse_now(SELFTEST_NOW))
            target = Path(args.out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(feed, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                encoding="utf-8")
        return rc

    feed = build_feed(collect_data(args), parse_now(args.now))
    text = json.dumps(feed, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        print(f"status page: {summarize(feed)} → {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
        print(f"status page: {summarize(feed)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
