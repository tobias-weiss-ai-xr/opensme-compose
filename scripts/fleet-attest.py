#!/usr/bin/env python3
"""fleet-attest.py — prove what the live fleet actually runs.

SSHes to the fleet host, enumerates every RUNNING container's authoritative
digest (RepoDigests, or the local image ID for built images), and cross-checks
each reference against the canonical SBOM inventory. Output is a dated
attestation ledger (docs/sbom/fleet-attestations.tsv) that build_vex.py can
consume via --block-critical-from: a CRITICAL on an image the fleet REALLY
runs must be triaged, even while the whole-fleet backlog still runs in
baseline warn-only mode.

Why this exists: the 2026-12-01 stalwart incident (the host served rcgen
self-signed certs for months while the repo config said Let's Encrypt — pure
config drift invisible to every existing gate) and the paperless drift this
script found on its first run (host :3.3.4-oidc vs repo :3.5.1-oidc). Tags
float; the fleet must not.

Usage:
  scripts/fleet-attest.py --host user@host [--key FILE]
                          [--inventory docs/sbom/fleet-inventory.tsv]
                          [--out docs/sbom/fleet-attestations.tsv]
                          [--allowlist scripts/fleet-attest-allowlist.txt]
Exit 0 = every running image canonical/allowlisted; 1 = offenders (ledger is
still written so the audit trail records the drift).
"""
import argparse
import datetime as dt
import fnmatch
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REMOTE = r"""
set -u
if docker ps -q >/dev/null 2>&1; then D=docker; else D="sudo -n docker"; fi
# Container objects carry no RepoDigests (image field) — resolve them via the
# deduplicated image IDs so registry digests reach the ledger.
$D ps -q | xargs -r $D inspect --format '{{.Config.Image}} {{.Image}}' \
  | sort -u > /tmp/fa_pairs.$$
while read -r cfg img; do
  rd="$($D image inspect --format '{{range .RepoDigests}}{{.}} {{end}}' "$img" 2>/dev/null || true)"
  printf '%s\t%s\t%s\n' "$cfg" "$img" "${rd%% }"
done < /tmp/fa_pairs.$$
rm -f /tmp/fa_pairs.$$
"""


def sh(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def observed(host: str, key: str | None) -> list[tuple[str, str, str]]:
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
           "-o", "StrictHostKeyChecking=accept-new"]
    if key:
        ssh += ["-i", key, "-o", "IdentitiesOnly=yes"]
    r = sh(ssh + [host, REMOTE])
    if r.returncode != 0:
        sys.exit(f"fleet-attest: ssh {host} failed: {r.stderr.strip()[:300]}")
    rows = []
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        cfg, img_id, rd_first = parts
        rd_first = rd_first.split()[0] if rd_first.strip() else ""
        # canonical form: bare sha256 value — registry-independent, comparable
        # against both scan-time RepoDigests and ImageID.
        digest = (rd_first.split("@", 1)[1] if "@sha256:" in rd_first
                  else img_id)
        rows.append((cfg, digest))
    return rows


def load_allowlist(path: Path) -> list[tuple[str, str]]:
    """Parse `pattern # reason` entries from an allowlist file.

    Blank and comment lines are ignored. Every non-comment line MUST carry
    `pattern # reason` with a non-empty reason: an unreasoned entry is an
    unaudited hole in what the live fleet may run, so the run aborts with a
    non-zero exit and an error naming the line and pattern instead of
    silently accepting the line as a bare pattern.
    """
    if not path.exists():
        return []
    out: list[tuple[str, str]] = []
    for n, ln in enumerate(path.read_text().splitlines(), 1):
        pat, sep, reason = ln.partition("#")
        pat = pat.strip()
        reason = reason.strip()
        if not pat:
            continue  # blank or pure comment line
        if not sep or not reason:
            raise SystemExit(
                f"fleet-attest: allowlist line {n} ({pat}) missing reason - "
                "every non-comment allowlist entry needs `pattern # reason`"
            )
        out.append((pat, reason))
    return out


def norm(ref: str) -> str:
    """Canonicalise for comparison: strip digest + docker.io/library noise."""
    ref = ref.split("@", 1)[0]
    for p in ("docker.io/", "index.docker.io/"):
        if ref.startswith(p):
            ref = ref[len(p):]
    if ref.startswith("library/") and "/" not in ref[len("library/"):]:
        ref = ref[len("library/"):]
    return ref


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--key")
    ap.add_argument("--inventory", default="docs/sbom/fleet-inventory.tsv")
    ap.add_argument("--out", default="docs/sbom/fleet-attestations.tsv")
    ap.add_argument("--allowlist",
                    default="scripts/fleet-attest-allowlist.txt")
    a = ap.parse_args()

    inv = {norm(ln.split("\t")[1]) for ln in
           Path(a.inventory).read_text().splitlines()
           if ln and not ln.startswith("#") and "\t" in ln} - {"image"}
    allowed = load_allowlist(Path(a.allowlist))

    seen, offenders = {}, []
    allowlisted: list[tuple[str, str]] = []
    canonical = 0
    for cfg_image, digest in observed(a.host, a.key):
        n = norm(cfg_image)
        # a tag-configured container may pull a floating tag: identity is the
        # digest we observed; canonicality is judged on the tag reference.
        if n in seen:
            continue
        seen[n] = digest
        if n in inv:
            canonical += 1
            continue
        hit = next((pat for pat, _ in allowed
                    if fnmatch.fnmatch(n, pat)), None)
        if hit is not None:
            allowlisted.append((cfg_image, hit))
            continue
        offenders.append(cfg_image)

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = Path(a.out)
    lines = ["# fleet attestation ledger — WHAT THE LIVE HOST ACTUALLY RAN at scan time",
             "# generated by scripts/fleet-attest.py (SCG-style digest evidence;" +
             f" host={a.host} at={stamp})",
             "# image\timage_id_or_digest\tsite"]
    for n, d in sorted(seen.items()):
        lines.append(f"{n}\t{d or '-'}\t{a.host}")
    out.write_text("\n".join(lines) + "\n")
    print(f"fleet-attest: {len(seen)} running image(s) attested -> {out}")
    print(f"fleet-attest: {canonical} canonical inventory match(es), "
          f"{len(allowlisted)} allowlisted")
    for ref, pat in sorted(allowlisted):
        print(f"fleet-attest: allowlisted {ref} (via {pat})")
    if offenders:
        print("fleet-attest: NOT in canonical inventory or allowlist:",
              file=sys.stderr)
        for o in sorted(set(offenders)):
            print(f"  ✗ {o}", file=sys.stderr)
        return 1
    print("fleet-attest: all running images canonical or allowlisted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
