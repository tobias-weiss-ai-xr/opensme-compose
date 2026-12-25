#!/usr/bin/env python3
"""check_status_page.py — Layer 0 gate for the P4-4 status page LIVE wiring.

The status feed engine (scripts/status_page.py → status.json, T-104) was
merged as spec-only: docs said "timer unit documented, not yet installed".
This check pins the LIVE wiring so the doc can never quietly drift back:

  1. Feed engine — `status_page.py --selftest` replays an embedded sample
     through the real pipeline and exits 0 only when the feed contract
     holds (sorted components, vocabulary complete, worst-of-checks).
     `--fixture tests/fixtures/status-sample.json` must render the
     recorded fleet shape (one `down` probe among greens).
  2. Timer — services/status-page.yml declares the systemd
     service+timer pair (x-status-page-systemd): every 5 minutes
     (OnCalendar=*:0/5, Persistent), ExecStart runs status_page.py with
     --out into the publish dir the vhost serves; timer WantedBy=timers.target.
  3. Vhost — services/status-page.yml routes status.<OPENSME_DOMAIN> to
     the read-only publish dir: BACKTICK-QUOTED Host() rule (unquoted
     Host() = permanently disabled router — the sogo6/vc-room incident
     class), websecure+letsencrypt, `traefik.docker.network=opensme-net`,
     service pinned to opensme-net, feed served read-only.
  4. Portal/status tile — docs/README.md's Status Page tile link resolves
     to docs/status-page.md; docs/monitoring.md documents the live
     schedule; docs/VALIDATION.md inventories this check; the check is
     wired into tests/run.py and has a mutation tooth (check_mutations.py
     flips the Host quoting red).
  5. Catalog — contracts/tiles.yml keeps `status-page` on the exclusion
     list so the routed feed host never leaks into the signed-in portal
     grid (check_tiles completeness).

Pure file inspection + two offline subprocess renders — no docker, no
fleet contact, runs on any fresh checkout.

Usage: python3 tests/00-static/check_status_page.py
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

FEED_SCRIPT = ROOT / "scripts" / "status_page.py"
OVERLAY = ROOT / "services" / "status-page.yml"
FIXTURE = ROOT / "tests" / "fixtures" / "status-sample.json"
UNITS_KEY = "x-status-page-systemd"
ROUTER_LABEL = "traefik.http.routers.status.rule"
# BACKTICK-QUOTED on purpose — the unquoted form is parsed by traefik v2 as
# 'not defined' → router created but permanently DISABLED (vhost 404s).
HOST_RULE = "Host(`status.${OPENSME_DOMAIN:-opensme.graphwiz.ai}`)"
UNQUOTED_HOST = "rule=Host(${"
STATUS_VOCAB = {"operational", "degraded", "down"}


def run_feed(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, str(FEED_SCRIPT), *args],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    return proc.returncode, proc.stdout, proc.stderr


def feed_checks(room: Result) -> list[str]:
    """§1 — the engine renders a contract-valid feed, offline."""
    failures: list[str] = []
    if not FEED_SCRIPT.exists():
        failures.append("scripts/status_page.py missing — the feed engine is gone")
        return failures

    rc, out, err = run_feed(["--selftest"])
    if rc != 0:
        failures.append(f"--selftest exited {rc}: {err.strip()[:200]}")
    else:
        room.ok("--selftest: embedded sample renders through the real pipeline")
        try:
            feed = json.loads(out)
        except json.JSONDecodeError as exc:
            failures.append(f"--selftest stdout is not valid JSON: {exc}")
            return failures
        names = [c.get("name") for c in feed.get("components", [])]
        if names != sorted(names) or not names:
            failures.append(f"--selftest components not sorted/empty: {names}")
        seen = {c.get("status") for c in feed.get("components", [])}
        if not seen <= STATUS_VOCAB:
            failures.append(f"--selftest statuses outside vocabulary: {seen}")
        if seen != STATUS_VOCAB:
            failures.append(
                "--selftest sample must exercise operational/degraded/down; "
                f"rendered {sorted(seen)}")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
                            feed.get("generated", "")):
            failures.append(f"--selftest generated not UTC Z: {feed.get('generated')!r}")
        if not failures:
            room.ok("--selftest: sorted components, full vocabulary, UTC generated")

    # recorded fleet shape through --fixture + --out (the path a live run takes)
    with tempfile.TemporaryDirectory(prefix="sme-status-gate-") as tmp:
        out_file = Path(tmp) / "status.json"
        rc, _out, err = run_feed(["--fixture", str(FIXTURE),
                                  "--now", "2026-12-12T06:00:00Z",
                                  "--out", str(out_file)])
        if rc != 0:
            failures.append(f"--fixture render exited {rc}: {err.strip()[:200]}")
        elif not out_file.exists():
            failures.append("--fixture render wrote no status.json (--out broken)")
        else:
            feed = json.loads(out_file.read_text())
            by_name = {c["name"]: c["status"] for c in feed["components"]}
            if by_name.get("notes") != "down":
                failures.append(
                    f"--fixture: 'notes' must render down (probe_success=0), "
                    f"got {by_name.get('notes')!r}")
            if not out_file.read_text().endswith("\n"):
                failures.append("--out feed does not end with a newline")
            if not failures:
                room.ok("--fixture: recorded fleet shape renders to a "
                        "valid status.json (--out)")
    return failures


def overlay_doc() -> dict:
    return yaml.safe_load(OVERLAY.read_text(encoding="utf-8")) or {}


def timer_checks(room: Result, doc: dict) -> list[str]:
    """§2 — the systemd timer pair is declared and correctly wired."""
    failures: list[str] = []
    units = doc.get(UNITS_KEY) or {}
    if not isinstance(units, dict) or not units.get("timer") or not units.get("service"):
        failures.append(
            f"services/status-page.yml lost the {UNITS_KEY} block — the "
            "schedule spec must travel with the stack it feeds")
        return failures
    service_u, timer_u = units["service"], units["timer"]

    if "scripts/status_page.py" not in service_u:
        failures.append("timer service unit does not exec scripts/status_page.py")
    if "--out /var/www/status/status.json" not in service_u:
        failures.append("timer service unit does not publish to "
                        "/var/www/status/status.json (the served path)")
    if "Type=oneshot" not in service_u:
        failures.append("timer service unit is not Type=oneshot (feed = "
                        "periodic render, not a daemon)")
    if not re.search(r"OnCalendar=\*\:0/5", timer_u):
        failures.append("timer unit OnCalendar must be *:0/5 (every 5 min, "
                        "the cadence of the monitor it mirrors)")
    if "Persistent=true" not in timer_u:
        failures.append("timer unit lost Persistent=true (catch-up after downtime)")
    if "Unit=opensme-status-page.service" not in timer_u:
        failures.append("timer unit does not name its service unit")
    if "WantedBy=timers.target" not in timer_u:
        failures.append("timer unit lacks [Install] WantedBy=timers.target")
    if not failures:
        room.ok("systemd pair: oneshot service execs status_page.py → "
                "/var/www/status/status.json; timer *:0/5 + Persistent, "
                "WantedBy=timers.target")

    # the published path and the served path must be THE SAME directory
    svc = (doc.get("services") or {}).get("status-page") or {}
    volumes = svc.get("volumes") or []
    ro_mount = [v for v in volumes
                if str(v).startswith("${STATUS_PUBLISH_DIR:-/var/www/status}")
                and str(v).endswith(":/usr/share/nginx/html:ro")]
    if not ro_mount:
        failures.append(
            "status-page service must mount "
            "${STATUS_PUBLISH_DIR:-/var/www/status}:/usr/share/nginx/html:ro — "
            "the timer's publish dir IS the served dir (read-only)")
    else:
        room.ok("publish dir == served dir: read-only mount of "
                "/var/www/status into the feed vhost docroot")
    return failures


def vhost_checks(room: Result, doc: dict) -> list[str]:
    """§3 — the status vhost is routed, quoted, and on the fleet network."""
    failures: list[str] = []
    svc = (doc.get("services") or {}).get("status-page") or {}
    if not svc:
        failures.append("services/status-page.yml declares no `status-page` service")
        return failures
    labels = svc.get("labels") or []
    if isinstance(labels, dict):
        labels = [f"{k}={v}" for k, v in labels.items()]
    labels = [str(lb) for lb in labels]
    joined = "\n".join(labels)

    if f"{ROUTER_LABEL}={HOST_RULE}" not in joined:
        failures.append(
            f"router rule must be exactly {ROUTER_LABEL}={HOST_RULE} "
            "(backtick-quoted Host() — status.<OPENSME_DOMAIN>)")
    elif UNQUOTED_HOST in joined:
        failures.append("unquoted Host(${...}) form present — traefik v2 "
                        "parses it as 'not defined' and disables the router")
    else:
        room.ok("vhost: Host(`status.${OPENSME_DOMAIN:-…}`) rule is "
                "backtick-quoted (unquoted = permanently disabled router)")

    for must, why in (
        ("traefik.http.routers.status.entrypoints=websecure", "web entrypoint"),
        ("traefik.http.routers.status.tls=true", "TLS"),
        ("traefik.http.routers.status.tls.certresolver=mytlschallenge", "ACME resolver"),
        ("traefik.docker.network=opensme-net", "edge network pin"),
    ):
        if must not in joined:
            failures.append(f"status vhost lost {must} ({why})")
    networks = svc.get("networks") or []
    if "opensme-net" not in [n if isinstance(n, str) else k
                             for n in networks for k in (n if isinstance(n, dict) else [n])]:
        failures.append("status-page service is not attached to opensme-net")
    health = svc.get("healthcheck") or {}
    test = " ".join(str(t) for t in (health.get("test") or []))
    if "status.json" not in test:
        failures.append("healthcheck must probe /status.json itself — an up "
                        "nginx serving nothing is still a broken status host")
    if not failures:
        room.ok("vhost: websecure+letsencrypt, traefik.docker.network="
                "opensme-net, service on opensme-net, healthcheck probes "
                "the feed file")
    return failures


def doc_checks(room: Result) -> list[str]:
    """§4/§5 — tile link, docs, gate wiring, teeth, catalog exclusion."""
    failures: list[str] = []
    readme = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
    tile_link = "[Status Page](status-page.md)"
    if tile_link not in readme:
        failures.append("docs/README.md lost the Status Page tile link "
                        f"({tile_link}) — the portal/status tile must resolve")
    elif not (ROOT / "docs" / "status-page.md").exists():
        failures.append("docs/status-page.md missing — the tile link dangles")
    else:
        room.ok("docs/README.md Status Page tile → docs/status-page.md resolves")

    monitoring = (ROOT / "docs" / "monitoring.md").read_text(encoding="utf-8")
    for needle, why in (
        ("opensme-status-page.timer", "installed timer name"),
        ("OnCalendar=*:0/5", "the 5-minute cadence"),
        ("status_page.py", "the feed script"),
        ("status-page.yml", "where the timer+vhost spec lives"),
    ):
        if needle not in monitoring:
            failures.append(f"docs/monitoring.md lost the live-wiring doc: "
                            f"{needle!r} ({why}) missing")
    if not failures:
        room.ok("docs/monitoring.md documents the live schedule + vhost")

    if "check_status_page.py" not in (ROOT / "tests" / "run.py").read_text():
        failures.append("check_status_page.py not wired into tests/run.py "
                        "Layer 0 — a dead check guards nothing")
    else:
        room.ok("check wired into tests/run.py Layer 0")

    validation = (ROOT / "docs" / "VALIDATION.md").read_text(encoding="utf-8")
    if "check_status_page.py" not in validation:
        failures.append("docs/VALIDATION.md does not inventory "
                        "check_status_page.py")

    mutations = (ROOT / "tests" / "00-static" / "check_mutations.py").read_text(
        encoding="utf-8")
    if "check_status_page.py" not in mutations:
        failures.append("no mutation tooth targets check_status_page.py — "
                        "the Host-quoting invariant would rot silently")

    tiles = yaml.safe_load((ROOT / "contracts" / "tiles.yml").read_text(encoding="utf-8"))
    excluded = {e.get("id") for e in (tiles.get("excluded") or [])}
    if "status-page" not in excluded:
        failures.append("contracts/tiles.yml must keep `status-page` excluded "
                        "— a routed service outside catalog∪excluded breaks "
                        "the catalog completeness contract")
    else:
        room.ok("contracts/tiles.yml: status-page catalog-excluded (feed "
                "host, never a signed-in tile)")

    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for var in ("STATUS_PUBLISH_DIR", "STATUS_PAGE_IMAGE"):
        if not re.search(rf"^{var}=", env_example, re.M):
            failures.append(f".env.example does not document {var}")
    if not failures:
        room.ok(".env.example documents the status-page knobs")
    return failures


def main() -> int:
    room = Result("status-page-live")
    room.header("Layer 0: status page LIVE wiring (P4-4: timer + feed "
                "vhost + tile)")

    if not OVERLAY.exists():
        room.fail("services/status-page.yml missing — the status feed has "
                  "no served path and no schedule")
        return 0 if room.summary() else 1

    try:
        doc = overlay_doc()
    except yaml.YAMLError as exc:
        room.fail(f"services/status-page.yml is not valid YAML: {exc}")
        return 0 if room.summary() else 1

    failures = feed_checks(room) + timer_checks(room, doc) \
        + vhost_checks(room, doc) + doc_checks(room)
    for f in failures:
        room.fail(f)
    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
