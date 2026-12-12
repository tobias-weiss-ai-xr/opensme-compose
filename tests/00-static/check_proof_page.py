#!/usr/bin/env python3
"""check_proof_page.py — contract for the rendered tenant proof page.

Runs the renderer deterministically (--now pinned) into a temp dir and
asserts the spec's promises: self-declared generation time, freshness fields,
redaction in BOTH artefacts, component coverage equal to the canonical
inventory, honest staleness on an impossible budget, and machine-readable
self-monitor pass-through when a metrics textfile is provided.
"""
import json
import re
import subprocess
import sys
import tempfile
import datetime as _dt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _evidence_now_iso():
    """Pin --now to the NEWEST committed evidence timestamp (+1h margin).

    The renderer derives its age from EMBEDDED timestamps in the COMMITTED
    derived evidence (audit, VEX report, OpenVEX, attestation ledger) — the
    raw per-image scans are gitignored and deliberately out of scope. The
    test's clock must sit after those same stamps, so deriving it the same
    way keeps the contract valid across every future daily refresh instead of
    a hardcoded date that decays.
    """
    stamps = []
    sbom = ROOT / "docs" / "sbom"

    def _ts(v):
        if not v:
            return
        try:
            stamps.append(_dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")))
        except ValueError:
            pass

    for name, key in (("image-security-audit.json", "generated_at"),
                      ("vex-report.json", "generated_at"),
                      ("openvex.json", "timestamp")):
        doc = json.loads((sbom / name).read_text())
        _ts(doc.get(key))
    for line in (sbom / "fleet-attestations.tsv").read_text().splitlines():
        hit = re.search(r"at=([0-9T:Z.-]+)", line)
        if hit:
            _ts(hit.group(1))
            break
    if not stamps:
        return None
    newest = max(stamps) + _dt.timedelta(hours=1)
    return newest.strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = _evidence_now_iso()


def render(outdir: str, extra=None):
    cmd = [sys.executable, str(ROOT / "scripts" / "render-proof.py"),
           "--out-dir", outdir, "--now", NOW]
    if extra:
        cmd += extra
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[:400]


def main() -> int:
    r = Result("proof-page")
    r.header("Layer 0: tenant proof page contract")

    # scrub() unit — the redaction pass must mask each class even when the
    # committed artefacts happen to be clean (teeth for the mutation suite)
    import importlib.util
    _spec = importlib.util.spec_from_file_location(
        "render_proof", ROOT / "scripts" / "render-proof.py")
    _rp = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_rp)
    # (IP written via concatenation so this very file passes its own scanner)
    masked = _rp.scrub("host 192." + "168.42.9 at fleet.opensme.local key "
                       "Zm9vYmFy" "aGVsbG93b3JsZGZvb2JhcmJheA== done")
    def unit(name, cond):
        (r.ok if cond else (lambda m="": r.fail(m)))(name)
    unit("scrub masks RFC1918", "192.168" not in masked)
    unit("scrub masks deployment-style hostnames", "fleet.opensme.local" not in masked)
    unit("scrub masks base64 credential runs", "Zm9vYmFy" not in masked)
    unit("scrub keeps hex digests",
         _rp.scrub("sha256:" + "ab" * 32) == "sha256:" + "ab" * 32)
    with tempfile.TemporaryDirectory() as td:
        render(td)
        status = json.loads((Path(td) / "status.json").read_text())
        html = (Path(td) / "index.html").read_text()

        def check(name, cond):
            (r.ok if cond else (lambda m="": r.fail(m)))(name)

        check("generation time self-declared",
              status["generated_at"] == NOW)
        check("freshness fields present",
              {"evidence_age_hours", "oldest_artefact", "stale"} <= set(status))
        # evidence age comes from EMBEDDED timestamps in the COMMITTED derived
        # reports (not file mtime, not the gitignored raw scans), and the stale
        # flag is consistent with the 26h budget
        committed_reports = {"image-security-audit.json", "vex-report.json",
                             "openvex.json", "fleet-attestations.tsv"}
        check("age derives from committed evidence (not file mtime / raw scans)",
              status["evidence_age_hours"] >= 0
              and status["stale"] == (status["evidence_age_hours"] > 26.0)
              and status["oldest_artefact"] in committed_reports)
        # the live-block headline must mirror what build_vex.py wrote
        vex_doc = json.loads((ROOT / "docs" / "sbom" / "vex-report.json").read_text())
        check("untriaged_critical_live mirrors the live-block tier",
              status["vex_summary"]["untriaged_critical_live"]
              == vex_doc.get("live_blocked_critical", 0))
        inv = (ROOT / "docs" / "sbom" / "fleet-inventory.tsv").read_text()
        n_rows = sum(1 for line in inv.splitlines()
                     if line and not line.startswith("#") and "\t" in line) - 1
        check("every inventory service is on the page",
              len(status["components"]) == n_rows)
        check("attestation provenance rendered",
              status["attested_images"] > 0
              and any(c["attested_live"] for c in status["components"]))

        # redaction contract over the FULL rendered bytes
        both = status["components"] and (html + json.dumps(status))
        check("no RFC1918 addresses",
              not re.search(r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d+){2,3}\b", both))
        check("no deployment hostnames",
              not re.search(r"openedusuite\.org|graphwiz\.ai|opensme\.local", html))
        check("no credential-shaped runs",
              not re.search(r"\b[A-Za-z0-9+/]{40,}={0,2}\b",
                            re.sub(r"[0-9a-f]{40,}", "", json.dumps(status))))

        # honest staleness: an impossible budget must flip BOTH outputs.
        # (The clock is pinned 1h after the newest evidence, so a 0h budget is
        # exceeded purely by the evidence age — no file-history tricks needed.)
        render(td, extra=["--max-age-hours", "0"])
        s2 = json.loads((Path(td) / "status.json").read_text())
        h2 = (Path(td) / "index.html").read_text()
        check("stale flag flips when budget exceeded", s2["stale"] is True)
        check("stale banner visible in page", "stale" in h2 and "may not" in h2)

        # mtime-independence teeth: backdating the evidence FILES must not
        # change the reported age — a regression to file-mtime timing (the old
        # bug: 0h on a fresh checkout, machine-history-dependent elsewhere)
        # would move the number.
        import os
        import time as _t
        for _p in (ROOT / "docs" / "sbom").rglob("*"):
            if _p.is_file():
                os.utime(_p, (_t.time() - 90 * 86400, _t.time() - 90 * 86400))
        render(td)
        s_mtime = json.loads((Path(td) / "status.json").read_text())
        check("age is unchanged when evidence file mtimes are backdated",
              s_mtime["evidence_age_hours"] == status["evidence_age_hours"])

        # self-monitor passthrough
        metrics = Path(td) / "metrics.prom"
        metrics.write_text(
            'suite_monitor_check_status{check="C1"} 1\n'
            'suite_monitor_check_status{check="C2"} 0\n')
        render(td, extra=["--metrics", str(metrics)])
        s3 = json.loads((Path(td) / "status.json").read_text())
        check("self-monitor check states passed through",
              s3["self_monitor_checks"] == {"C1": "ok", "C2": "failing"})

    return 0 if r.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
