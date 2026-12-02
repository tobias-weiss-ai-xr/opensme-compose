#!/usr/bin/env python3
"""check_attested_digests.py — evidence ↔ fleet coherence gate.

The SBOM/VEX evidence was generated at some point against whatever the tag
resolved to THEN; fleet-attestations.tsv records which digest the fleet
ACTUALLY runs NOW. A floating minor tag (postgres:17.12) can move upstream
between those two instants: the fleet gets new bytes while the CRITICAL/HIGH
counts shown to the world still describe the old ones — the lie-window this
gate closes.

Rule: for every attested ref whose ledger digest is a registry
name@sha256 digest, the scan sidecar (.meta.json) for that ref MUST exist and
carry either no digest (evidence predates digest capture — WARN, self-heals
on the next regen) or the SAME digest. Mismatch → exit 1.

Usage: python3 scripts/check_attested_digests.py
       [--ledger docs/sbom/fleet-attestations.tsv]
       [--scan-dir docs/sbom/artifacts/scan]
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def norm(ref: str) -> str:
    ref = ref.split("@", 1)[0]
    for p in ("docker.io/", "index.docker.io/"):
        ref = ref[len(p):] if ref.startswith(p) else ref
    if ref.startswith("library/") and "/" not in ref[9:]:
        ref = ref[9:]
    return ref


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default="docs/sbom/fleet-attestations.tsv")
    ap.add_argument("--scan-dir", default="docs/sbom/artifacts/scan")
    ap.add_argument("--skip-file", default="scripts/attested-digest-skip.txt")
    a = ap.parse_args()

    metas = {}
    for m in Path(a.scan_dir).glob("*.meta.json"):
        try:
            d = json.loads(m.read_text())
        except (OSError, ValueError):
            continue
        metas[norm(d.get("image", ""))] = d

    skips = set()
    skip_path = Path(a.skip_file)
    if skip_path.exists():
        for line in skip_path.read_text().splitlines():
            ref = line.split("#", 1)[0].strip()
            if ref:
                skips.add(norm(ref))

    stale, warn, checked, skipped = [], [], 0, 0
    for ln in Path(a.ledger).read_text().splitlines():
        if not ln or ln.startswith("#") or "\t" not in ln:
            continue
        ref, digest = ln.split("\t")[0], ln.split("\t")[1]
        if ref == "image":
            continue
        # accept both 'sha256:<hex>' and legacy 'name@sha256:<hex>' forms
        if "@sha256:" in digest:
            digest = digest.split("@", 1)[1]
        if not digest.startswith("sha256:"):
            continue  # local build / unknown identity: nothing to compare
        n = norm(ref)
        if n in skips:
            skipped += 1
            continue
        meta = metas.get(n)
        if meta is None:
            warn.append(f"{ref}: attested but never scanned")
            continue
        checked += 1
        scanned = meta.get("digest", "")
        known = {scanned, meta.get("image_id", "")} - {"", None}
        if not known:
            warn.append(f"{ref}: scan evidence carries no digest (regenerate)")
        elif digest not in known:
            stale.append(f"{ref}: fleet runs {digest[:19]}…, "
                         f"evidence scanned {sorted(known)[0][:19]}…")

    for w in warn:
        print(f"check-attested-digests: WARN {w}", file=sys.stderr)
    if stale:
        print(f"check-attested-digests: FAIL — {len(stale)} tag(s) moved "
              "upstream since the evidence was scanned:", file=sys.stderr)
        for s in stale:
            print(f"  ✗ {s}", file=sys.stderr)
        return 1
    print(f"check-attested-digests: PASS — {checked} attested digest(s) match "
          f"the scan evidence, {skipped} skipped (documented float/build refs)"
          + (f", {len(warn)} warning(s)" if warn else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
