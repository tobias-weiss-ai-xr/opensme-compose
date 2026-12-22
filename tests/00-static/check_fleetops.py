#!/usr/bin/env python3
"""
tests/00-static/check_fleetops.py — P5-5 fleet-ops gate.

Campaign P5-5 (fleet operations): the fleet is a growing set of
per-customer compose projects (P5-1) whose logs all land in ONE central
Loki, and whose alerts all converge on ONE central Alertmanager. Without
two pinned contracts this collapses:

  1. PER-CUSTOMER org= LOG LABEL: every tenant container's logs carry
     `org=<sub>` — the SAME <sub> the factory uses for the compose
     project / `<sub>-` prefixes. scripts/fleet-labels.py renders the
     per-tenant promtail relabel rules from the instance-factory
     manifests (the factory-dns.py loader seam) into
     monitoring/promtail-config.yml; the promtail role appends them to
     its docker_sd job (the snippet must never be a second scrape job —
     every container would ship its logs twice). A customer-facing
     query is `{service="postgres", org="anequado"}` — without the
     label, triage means guessing by container name.
  2. MAINTENANCE-WINDOW INHIBITION + CENTRAL ESCALATION:
     monitoring/alertmanager.yml (the CENTRAL Alertmanager the fleet VMs
     escalate to) must (a) route everything to the SINGLE `fleet-oncall`
     receiver — per-team fanout routes are how pages get lost — and
     (b) inhibit warning/critical alerts of the SAME org while that
     org's maintenance-window alert (label `maintenance_window` set)
     fires. A customer's planned upgrade must not page on-call with the
     tenant's own alert storm — and must not silence OTHER customers
     (`equal: [org]` scoping).

Both contracts are proven OFFLINE here: the promtail rules are applied to
docker_sd fixture targets, and alertmanager's inhibit semantics are
evaluated over a fixture alert set (window open / other org / fleet /
window closed), so the gate needs neither a stack nor a Loki.

Usage:  python3 tests/00-static/check_fleetops.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

TOOL = ROOT / "scripts" / "fleet-labels.py"
PROMTAIL = ROOT / "monitoring" / "promtail-config.yml"
ALERTMANAGER = ROOT / "monitoring" / "alertmanager.yml"
DOC = ROOT / "docs" / "monitoring.md"
DOC_INDEX = ROOT / "docs" / "README.md"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
RUNNER = ROOT / "tests" / "run.py"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

ORG_LABEL = "org"
SUB_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
BEGIN_MARK = "# --- org=<sub> BEGIN"
END_MARK = "# --- org=<sub> END"
PROJECT_META_LABEL = "__meta_docker_container_label_com_docker_compose_project"
CONTAINER_META_LABEL = "__meta_docker_container_name"

MATCHER_RE = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(!?=~|!=|=)\s*"(.*)"\s*$')


def read_text(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def _matcher_hits(matcher: str, labels: dict) -> bool:
    """One alertmanager matcher (`name op "value"`) against a label set.

    alertmanager regex matchers are FULLY anchored; `=`/`!=` compare the
    literal label value (a missing label is the empty string).
    """
    m = MATCHER_RE.match(matcher)
    if not m:
        return False
    name, op, value = m.group(1), m.group(2), m.group(3)
    actual = labels.get(name, "")
    if op == "=":
        return actual == value
    if op == "!=":
        return actual != value
    if op == "=~":
        return re.fullmatch(value, actual) is not None
    return re.fullmatch(value, actual) is None  # !~


def _matches(matchers: list, labels: dict) -> bool:
    return all(_matcher_hits(str(m), labels) for m in matchers)


def inhibit_inhibited(sources: list[dict], target: dict, rule: dict) -> bool:
    """alertmanager inhibit semantics over ONE parsed rule: a FIRING
    source (any fixture alert matching source_matchers, not the target
    itself) matching target_matchers with EQUAL values on every `equal`
    label inhibits the target."""
    for src in sources:
        if src is target:
            continue  # an alert never inhibits itself
        if not _matches(rule.get("source_matchers", []), src):
            continue
        if not _matches(rule.get("target_matchers", []), target):
            continue
        if all(str(src.get(l, "")) == str(target.get(l, ""))
               for l in rule.get("equal", [])):
            return True
    return False


def _relabel(rules: list, labels: dict) -> dict:
    """promtail relabel semantics (enough for the generated rules): the
    source labels are joined with ';' and the regex is FULLY anchored."""
    out = dict(labels)
    for rule in rules:
        value = ";".join(str(out.get(sl, "")) for sl in rule.get("source_labels", []))
        m = re.fullmatch(str(rule.get("regex", "")), value)
        if m:
            replacement = str(rule.get("replacement", ""))
            out[rule["target_label"]] = re.sub(
                r"\$(\d+)",
                lambda g: m.group(int(g.group(1))) or "",
                replacement,
            )
    return out


def main() -> int:
    room = Result("fleet-ops")

    def check(cond, msg):
        if cond:
            room.ok(msg)
        else:
            room.fail(msg)

    # ── 1. the org= pipeline tool exists and is the committed renderer ──
    tool_text = read_text(TOOL)
    if tool_text:
        check(True, f"scripts/fleet-labels.py exists ({len(tool_text.splitlines())} lines)")
    else:
        room.fail("scripts/fleet-labels.py missing — without the renderer "
                  "every new tenant must be hand-labelled in promtail")
        print(room.summary())
        return 1

    check("ORG_LABEL" in tool_text and "promtail" in tool_text.lower(),
          "fleet-labels.py renders the promtail org= relabel pipeline")

    # ── 2. the committed snippet carries the generated org= pipeline ────
    text = read_text(PROMTAIL)
    if not text:
        room.fail("monitoring/promtail-config.yml missing — no org= label "
                  "pipeline is deployed, per-customer log triage is "
                  "guesswork in the central Loki")
        print(room.summary())
        return 1

    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        room.fail(f"monitoring/promtail-config.yml is not valid YAML: {exc}")
        print(room.summary())
        return 1

    check(isinstance(doc, dict) and doc.get("org_label") == ORG_LABEL,
          "promtail snippet pins the org label contract (org_label: org)")
    check(isinstance(doc, dict) and doc.get("applies_to_job") == "docker",
          "org= rules apply to the promtail docker_sd job (applies_to_job: docker)")
    rules = (doc or {}).get("relabel_configs") or []
    check(bool(rules) and all(r.get("target_label") == ORG_LABEL for r in rules),
          f"every relabel rule stamps {ORG_LABEL}=<sub> ({len(rules)} rules)")
    check(all(SUB_RE.match(str(r.get("replacement", ""))) for r in rules),
          "every org= replacement is a hostname-safe <sub>")
    check(BEGIN_MARK in text and END_MARK in text
          and text.index(BEGIN_MARK) < text.index(END_MARK),
          "the generated region is fenced by the BEGIN/END markers "
          "(hand-edits are overwritten by the next render)")
    check(isinstance(doc, dict) and "scrape_configs" not in doc
          and "job_name" not in doc,
          "the snippet is NOT a second scrape job (the role APPENDS the "
          "rules — a second job would ship every container's logs twice)")

    # The pipeline must bite on docker_sd fixture targets: a tenant
    # container is reachable by BOTH stable identities.
    tenant_by_project = _relabel(rules, {
        PROJECT_META_LABEL: "anequado",
        CONTAINER_META_LABEL: "/anequado-postgres-1",
    })
    check(tenant_by_project.get(ORG_LABEL) == "anequado",
          "fixture: a compose-project container of tenant anequado is "
          "labelled org=anequado")
    tenant_by_name = _relabel(rules, {
        CONTAINER_META_LABEL: "/anequado-paperless-1",
    })
    check(tenant_by_name.get(ORG_LABEL) == "anequado",
          "fixture: an anequado-* container WITHOUT the compose project "
          "label is still labelled org=anequado (name-prefix rule)")
    fleet = _relabel(rules, {
        PROJECT_META_LABEL: "opensme-compose",
        CONTAINER_META_LABEL: "/opensme-compose-postgres-1",
    })
    check(ORG_LABEL not in fleet,
          "fixture: fleet-owned infra gets NO org label (absent means fleet)")
    # A second tenant is not in the committed default render (the snippet
    # renders the committed example manifest) — the TOOL must generalize:
    # a rendered borealis pipeline labels borealis, not a fleet constant.
    spec = importlib.util.spec_from_file_location("fleet_labels_tool", str(TOOL))
    tool_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool_mod)
    borealis_rules = tool_mod.relabel_rules(["borealis"])
    other = _relabel(borealis_rules, {
        PROJECT_META_LABEL: "borealis",
        CONTAINER_META_LABEL: "/borealis-postgres-1",
    })
    check(other.get(ORG_LABEL) == "borealis",
          "fixture: a second tenant renders its OWN org=borealis rules "
          "(per-customer scoping, not a fleet-wide constant)")

    # ── 3. the renderer and the committed snippet agree (drift gate) ────
    proc = subprocess.run([sys.executable, str(TOOL), "--check"],
                          capture_output=True, text=True, timeout=120)
    check(proc.returncode == 0,
          "fleet-labels.py --check: the committed snippet is exactly what "
          "the instance-factory manifests render (drift gate green)")

    # ── 4. the central Alertmanager config ──────────────────────────────
    am_text = read_text(ALERTMANAGER)
    if not am_text:
        room.fail("monitoring/alertmanager.yml missing — no central "
                  "escalation route and no maintenance-window inhibition")
        print(room.summary())
        return 1
    try:
        am = yaml.safe_load(am_text)
    except yaml.YAMLError as exc:
        room.fail(f"monitoring/alertmanager.yml is not valid YAML: {exc}")
        print(room.summary())
        return 1
    check(isinstance(am, dict),
          "monitoring/alertmanager.yml is valid YAML (central Alertmanager config)")

    route = am.get("route") or {}
    receivers = am.get("receivers") or []
    names = {r.get("name") for r in receivers}
    check(bool(route.get("receiver")),
          "the root route escalates to a named central receiver")
    child_names = [c.get("receiver") for c in route.get("routes", [])]
    check(all(n == route.get("receiver") for n in child_names),
          "EVERY route child lands on the SAME receiver — severity tunes "
          "cadence only, the escalation destination stays single")
    check(len(receivers) == 1 and route.get("receiver") in names,
          "exactly ONE receiver is defined (central escalation: a fleet "
          "with per-team fanout routes pages nobody)")
    oncall = receivers[0] if receivers else {}
    email = (oncall.get("email_configs") or [{}])[0]
    check(bool(email.get("to")) and email.get("send_resolved") is True,
          "the on-call receiver delivers resolved+unresolved mail (the "
          "suite-monitor ALERT_TO leg)")

    inhibit_rules = am.get("inhibit_rules") or []
    window_rules = [r for r in inhibit_rules
                    if any("maintenance_window" in str(m)
                           for m in r.get("source_matchers", []))]
    check(bool(window_rules),
          "a maintenance-window inhibit rule exists (source: the "
          "maintenance_window label is SET)")
    rule = window_rules[0] if window_rules else {}
    check(any("severity" in str(m) for m in rule.get("target_matchers", [])),
          "the window rule targets real alerts (severity warning|critical), "
          "not other window alerts")
    check(ORG_LABEL in [str(x) for x in rule.get("equal", [])],
          "the window rule is scoped with equal: [org] — a customer's "
          "maintenance must not silence OTHER customers")

    # ── 5. the window ACTUALLY inhibits (fixture alert set) ─────────────
    if rule:
        window_open = {"alertname": "MaintenanceWindowOpen",
                       "maintenance_window": "2026-12-24-quartalspflege",
                       "org": "anequado", "severity": "none"}
        window_closed = {"alertname": "MaintenanceWindowOpen",
                         "org": "anequado", "severity": "none"}
        tenant_critical = {"alertname": "OpenSMEComponentDown",
                           "org": "anequado", "severity": "critical"}
        tenant_warning = {"alertname": "OpenSMEComponentSlow",
                          "org": "anequado", "severity": "warning"}
        other_org = {"alertname": "OpenSMEComponentDown",
                     "org": "borealis", "severity": "critical"}
        fleet_alert = {"alertname": "SuiteMonitorStale", "severity": "critical"}

        sources = [window_open, window_closed]
        check(inhibit_inhibited(sources, tenant_critical, rule),
              "fixture: with the anequado window OPEN its critical alert is "
              "inhibited (no page for a planned upgrade)")
        check(inhibit_inhibited(sources, tenant_warning, rule),
              "fixture: the anequado warning alert is inhibited too")
        check(inhibit_inhibited(sources, window_open, rule) is False,
              "fixture: the window alert itself is not inhibited by itself")
        check(inhibit_inhibited(sources, other_org, rule) is False,
              "fixture: borealis's critical alert still pages (equal: [org] "
              "scoping — one customer's window never silences another)")
        check(inhibit_inhibited([window_closed], tenant_critical, rule) is False,
              "fixture: with the window CLOSED (label absent) the tenant "
              "alert pages again")
        fleet_window = {"alertname": "MaintenanceWindowOpen",
                        "maintenance_window": "host-upgrade", "severity": "none"}
        check(inhibit_inhibited([fleet_window], fleet_alert, rule) is True,
              "fixture: a FLEET window (no org label) silences fleet-infra "
              "alerts (missing label == empty string on both sides)")

    # ── 6. docs: monitoring.md documents the fleet ops and stays indexed ─
    doc_text = read_text(DOC)
    check(bool(doc_text) and "fleet-labels.py" in doc_text
          and "org=" in doc_text,
          "docs/monitoring.md documents the per-customer org= pipeline "
          "(docs-as-contract)")
    check("alertmanager.yml" in doc_text and "maintenance_window" in doc_text,
          "docs/monitoring.md documents the central escalation + "
          "maintenance-window inhibition")
    check("monitoring.md" in read_text(DOC_INDEX),
          "docs/README.md indexes docs/monitoring.md (docs-as-contract)")
    validation = read_text(VALIDATION)
    check("check_fleetops.py" in validation,
          "docs/VALIDATION.md inventories check_fleetops.py")
    fence = ""
    if IV_START in validation and IV_END in validation:
        fence = validation.split(IV_START, 1)[1].split(IV_END, 1)[0]
    check("check_fleetops.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists check_fleetops.py")
    check("Fleet ops" in validation,
          "docs/VALIDATION.md has the Fleet ops (P5-5) table row")
    runner = read_text(RUNNER)
    check("tests/00-static/check_fleetops.py" in runner,
          "check_fleetops.py wired into tests/run.py Layer 0 — a dead "
          "check guards nothing")
    mutations = read_text(MUTATIONS)
    check("check_fleetops.py" in mutations,
          "a mutation tooth targets check_fleetops.py — the maintenance-"
          "window inhibition would rot silently")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
