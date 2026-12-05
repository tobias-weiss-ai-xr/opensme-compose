#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""render-proof.py — the tenant proof page (change agentic-founder-stack-v1, group 4).

Renders docs/proof/{index.html,status.json} EXCLUSIVELY from artefacts the
supply-chain pipeline already commits — nothing here measures live, so the
page can never be fresher than the evidence, and it says so. Redaction is
applied to every emitted string (no RFC1918 addresses, no deployment
hostnames, no credential-shaped runs) because the page is designed to be
publicly reachable.

Self-contained and deterministic: stdlib only, UTC timestamps, fixed sort
order. A staleness budget (--max-age-hours, default 26 = one nightly run +
slack) flips both outputs into an explicit warning state instead of showing
old data as current.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SBOM = ROOT / "docs" / "sbom"

# ── redaction ─────────────────────────────────────────────────────────────
RFC1918 = re.compile(r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2,3}\b")
HOSTS = re.compile(r"\b[\w.-]*\.(?:openedusuite\.org|graphwiz\.ai|local)\b")
CREDENTIALS = re.compile(r"\b[A-Za-z0-9+/]{32,}={0,2}\b")
MASK = "[redacted]"


def scrub(value):
    if isinstance(value, str):
        value = RFC1918.sub(MASK, value)
        value = HOSTS.sub(MASK, value)
        # keep genuine digests (sha256: hex) — they are content addresses,
        # not credentials; only redact base64-ish runs in *name-ish* fields
        return CREDENTIALS.sub(
            lambda m: m.group(0) if re.fullmatch(r"[0-9a-f]{40,}", m.group(0)) else MASK,
            value)
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value


def load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _ts_age(value, now: dt.datetime) -> float | None:
    if not value:
        return None
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (now - t).total_seconds() / 3600.0


def evidence_age_hours(sbom: Path, now: dt.datetime) -> tuple[float, str]:
    """Age of the OLDEST committed evidence, from EMBEDDED UTC timestamps.

    File mtime is not a trustworthy signal: it is ~0 on a fresh checkout (CI,
    agentflow worktrees) and otherwise reflects one machine's history — so a
    page rendered there is neither reproducible nor honest about the CVE
    evidence it actually shows. The scan sidecars, the audit, the VEX report
    and the attestation ledger all carry their own timestamps; use those.
    """
    stamps: list[tuple[float, str]] = []
    for name, key in (("image-security-audit.json", "generated_at"),
                      ("vex-report.json", "generated_at")):
        a = _ts_age((load_json(sbom / name) or {}).get(key), now)
        if a is not None:
            stamps.append((a, name))
    # the real CVE evidence: oldest scan still mapping to a live-inventory image
    inv: set[str] = set()
    inv_file = sbom / "fleet-inventory.tsv"
    if inv_file.exists():
        for line in inv_file.read_text().splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1] and not line.startswith("#"):
                inv.add(parts[1])
    scan_dir = sbom / "artifacts" / "scan"
    if scan_dir.is_dir():
        for m in scan_dir.glob("*.meta.json"):
            d = load_json(m) or {}
            img = d.get("image", "")
            if not img or (img not in inv and img.split("@", 1)[0] not in inv):
                continue  # stale scan for an image that left the inventory
            a = _ts_age(d.get("scanned_at"), now)
            if a is not None:
                stamps.append((a, f"scan:{img}"))
    # attestation ledger capture time
    att = sbom / "fleet-attestations.tsv"
    if att.exists():
        for line in att.read_text().splitlines():
            hit = re.search(r"at=([0-9T:Z.-]+)", line)
            if hit:
                a = _ts_age(hit.group(1), now)
                if a is not None:
                    stamps.append((a, att.name))
                break
    if not stamps:
        return 999999.0, "none"
    return max(stamps)


def build_status(now: dt.datetime, max_age_hours: float,
                 metrics_file: Path | None) -> dict:
    inventory = SBOM / "fleet-inventory.tsv"
    rows = []
    if inventory.exists():
        for line in inventory.read_text().splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) >= 4:
                rows.append({"service": parts[0], "image": parts[1],
                             "digest": parts[2] or None, "source": parts[3]})

    audit = load_json(SBOM / "image-security-audit.json") or {}
    vex = load_json(SBOM / "vex-report.json") or {}
    attested = []
    att_path = SBOM / "fleet-attestations.tsv"
    if att_path.exists():
        for line in att_path.read_text().splitlines():
            if line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 2 and (parts[1].startswith("sha256:")
                                    or parts[1] == "-"):
                attested.append(parts[0])

    audit_images = audit.get("images") or {}

    components = []
    for r in rows:
        entry = audit_images.get(r["image"]) or {}
        tally = entry.get("cve_tally") or {}
        crit = int(tally.get("CRITICAL", 0))
        components.append({
            "service": r["service"], "image": r["image"],
            "critical": crit, "high": int(tally.get("HIGH", 0)),
            "scanned": bool(entry.get("has_scan")),
            "attested_live": r["image"] in attested,
        })

    checks = None
    if metrics_file and metrics_file.exists():
        checks = {}
        for line in metrics_file.read_text().splitlines():
            m = re.match(r"suite_monitor_check_status\{check=\"(C\d+)\"\}\s+([01])",
                         line.strip())
            if m:
                checks[m.group(1)] = "ok" if m.group(2) == "1" else "failing"

    age, oldest = evidence_age_hours(SBOM, now)
    return scrub({
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "evidence_age_hours": round(age, 2),
        "oldest_artefact": oldest,
        "stale": age > max_age_hours,
        "vex_summary": {
            "untriaged_critical_live": int(vex.get("live_blocked_critical", 0) or 0),
            "justified": len((load_json(SBOM / "openvex.json") or {})
                             .get("statements", [])),
        },
        "attested_images": len(set(attested)),
        "components": sorted(components, key=lambda c: c["service"]),
        "self_monitor_checks": checks,
    })


CSS = """
:root{--dark:#070c14;--card:#0c1626;--text:#e3ecff;--muted:#9fb4d8;--blue:#55a3fb;--teal:#2dd4bf;--red:#fb7185;--amber:#fbbf24}
*{margin:0;padding:0;box-sizing:border-box}body{font-family:system-ui,sans-serif;background:var(--dark);color:var(--text);line-height:1.6;padding:2rem}
main{max-width:68rem;margin:0 auto}h1{font-size:1.6rem;letter-spacing:-.5px;margin-bottom:.25rem}h1 span{color:var(--teal)}
.meta{color:var(--muted);font-size:.85rem;margin-bottom:1.25rem}.banner{padding:.75rem 1rem;border-radius:.5rem;margin-bottom:1rem;font-size:.9rem}
.stale{background:rgba(251,191,36,.12);border:1px solid var(--amber);color:var(--amber)}.green{color:var(--teal)}.bad{color:var(--red)}
table{width:100%;border-collapse:collapse;font-size:.88rem;background:var(--card);border-radius:.6rem;overflow:hidden}
th,td{text-align:left;padding:.5rem .75rem;border-bottom:1px solid rgba(85,163,251,.08)}th{color:var(--blue);font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums}.pill{display:inline-block;min-width:2.2rem;text-align:center;padding:.05rem .5rem;border-radius:99px;font-size:.75rem}
.p-ok{background:rgba(45,212,191,.15);color:var(--teal)}.p-warn{background:rgba(251,191,36,.15);color:var(--amber)}.p-bad{background:rgba(251,113,133,.15);color:var(--red)}
code{font-size:.8rem;color:var(--muted);word-break:break-all}
"""


def render_html(status: dict) -> str:
    stale = status["stale"]
    banner = (f'<div class="banner stale">⚠ Evidence is {status["evidence_age_hours"]}h old '
              f'(oldest artefact: {html.escape(status["oldest_artefact"])}) — figures may not '
              f'reflect the latest nightly run.</div>') if stale else ""
    checks = status.get("self_monitor_checks")
    check_html = ""
    if checks:
        pills = "".join(
            f'<span class="pill {"p-ok" if v == "ok" else "p-bad"}">{k}</span> '
            for k, v in sorted(checks.items()))
        check_html = f"<p style='margin-bottom:1rem'>Self-monitor: {pills}</p>"
    rows = []
    for c in status["components"]:
        # The live pill is built as a plain string, not inside the f-string:
        # backslash-escaped quotes in an f-string expression are Python 3.12+
        # and SyntaxError on CI (3.11).
        pill = '<span class="pill p-ok">live</span>' if c["attested_live"] else ""
        rows.append(
            f"<tr><td>{html.escape(c['service'])}</td>"
            f"<td><code>{html.escape(c['image'])}</code></td>"
            f"<td class='num'>{c['critical']}</td>"
            f"<td class='num'>{c['high']}</td>"
            f"<td>{pill}</td></tr>")
    rows = "".join(rows)
    vex = status["vex_summary"]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Supply-chain proof — openSME</title>
<meta name="description" content="Deployed components, vulnerability posture and attestation provenance, rendered from pipeline evidence.">
<style>{CSS}</style></head><body><main>
<h1>Supply-chain <span>proof</span></h1>
<p class="meta">generated {status["generated_at"]} · {len(status["components"])} components ·
{status["attested_images"]} digests attested on the live host ·
un-triaged criticals on running images: <strong class="{'bad' if vex['untriaged_critical_live'] else 'green'}">{vex["untriaged_critical_live"]}</strong> ·
VEX statements: {vex["justified"]}</p>
{banner}{check_html}
<table><thead><tr><th>Service</th><th>Image</th><th>C</th><th>H</th><th></th></tr></thead>
<tbody>{rows}</tbody></table>
<p class="meta" style="margin-top:1rem">This page is generated exclusively from committed pipeline
artefacts (SBOM, scan, VEX, attestations). Its own truthfulness is bounded by the timestamp above.</p>
</main></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", default=str(ROOT / "docs" / "proof"))
    ap.add_argument("--max-age-hours", type=float, default=26.0)
    ap.add_argument("--metrics", default="",
                    help="optional Prometheus textfile with suite_monitor_check_status")
    ap.add_argument("--now", default="", help="ISO override for determinism/tests")
    args = ap.parse_args()
    now = (dt.datetime.fromisoformat(args.now.replace("Z", "+00:00"))
           if args.now else dt.datetime.now(dt.timezone.utc))
    status = build_status(now, args.max_age_hours,
                          Path(args.metrics) if args.metrics else None)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "status.json").write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
    (out / "index.html").write_text(render_html(status))
    print(f"proof: {len(status['components'])} components, "
          f"age {status['evidence_age_hours']}h, stale={status['stale']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
