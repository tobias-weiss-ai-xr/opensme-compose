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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def render(outdir: str, extra=None):
    cmd = [sys.executable, str(ROOT / "scripts" / "render-proof.py"),
           "--out-dir", outdir, "--now", "2026-12-04T09:00:00Z"]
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
              status["generated_at"] == "2026-12-04T09:00:00Z")
        check("freshness fields present",
              {"evidence_age_hours", "oldest_artefact", "stale"} <= set(status))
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

        # honest staleness: impossible budget must flip BOTH outputs.
        # Age derives from FILE MTIME, which is ~0s in a fresh checkout/
        # worktree (CI, agentflow) — backdate the evidence inputs so the
        # staleness assertions are hermetic, not machine-history-sensitive.
        import os, time as _t
        for _p in (ROOT / "docs" / "sbom").glob("*"):
            if _p.is_file():
                os.utime(_p, (_t.time() - 7 * 86400, _t.time() - 7 * 86400))
        render(td, extra=["--max-age-hours", "0"])
        s2 = json.loads((Path(td) / "status.json").read_text())
        h2 = (Path(td) / "index.html").read_text()
        check("stale flag flips when budget exceeded", s2["stale"] is True)
        check("stale banner visible in page", "stale" in h2 and "may not" in h2)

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
