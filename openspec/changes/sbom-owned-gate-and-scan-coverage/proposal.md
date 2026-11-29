# sbom-owned-gate-and-scan-coverage

## Why

The 2026-11-29 image-security audit found 9 canonical images with no Trivy scan at all
(3 referenced ghcr packages that do not even exist), an owned monitoring image shipping
a full container runtime (24 CRITICAL from dockerd/containerd Go binaries), and two nix
streamLayeredImages that Trivy cannot unpack (`invalid tar header`) — meaning the
previous scan-coverage gate could never reach 100% without a workaround.

## What Changes

- **Two-tier vulnerability gate.** Images under the repo-owned ghcr namespace
  (`ghcr.io/tobias-weiss-ai-xr/opensme-compose/*`) are ours to fix: any CRITICAL there
  FAILS the audit (blocking, no baseline grace). Upstream third-party images stay under
  the transitional baseline (warn-only on CRITICAL/HIGH) until per-CVE VEX triage lands
  and `SBOM_BASELINE=0` flips.
- **Scan-coverage fallback.** `scan-sbom.sh` falls back to syft SBOM → `trivy sbom`
  when `trivy image` cannot unpack an image; artifacts record `"via": "syft-sbom-fallback"`.
- **Owned monitoring images get real package provenance.** dev-agent / predictive-agent /
  taskfleet / dev-maintenance-bot are built and pushed by `nix-images.yml` to the owned
  namespace with VERSIONED tags; compose overlays (and `specs/monitoring.yml`) reference
  exactly those refs. Drift between the nix tag and the compose default is pinned by
  `check_monitoring.py` M10.
- **dev-agent slims to docker-client.** The full `pkgs.docker` closure (dockerd,
  containerd, runc, buildx) is removed from the dev-agent image — a monitor only needs
  the CLI against the read-only socket. Same for the maintenance-bot Dockerfile
  (golang:1.25-alpine / alpine:3.22 bases).
- **Layer 0 owns the gate.** `check_sbom.py` validates the committed
  `docs/sbom/image-security-audit.json`: full scan coverage, owned-CRITICAL gate pass,
  zero open recommendations.

## Impact

- Affected specs: `specs/supply-chain-security/spec.md`
- Affected code: `scripts/image_security_audit.py`, `scripts/scan-sbom.sh`,
  `scripts/build_vex.py` (scan-dir default), `scripts/no-latest-allowlist.txt`,
  `.github/workflows/nix-images.yml`, `.github/workflows/sbom.yml`,
  `monitoring/nix/*`, `monitoring/*.yml`, `specs/monitoring.yml`,
  `opensme-dev-agent/Dockerfile`, `tests/00-static/check_sbom.py`,
  `tests/00-static/check_monitoring.py`, committed SBOM/scan evidence.

## Out of scope

- Per-CVE VEX triage of upstream CRITICAL/HIGH findings (the baseline stays on; tracked
  in `sbom-triage.json` workflow follow-ups).
- Digest-pinning the owned refs (possible only after the CI push creates the packages;
  version tags already satisfy the pinning requirement).
