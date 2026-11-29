# sbom-owned-gate-and-scan-coverage — Tasks

## 1. Gate semantics

- [x] 1.1 Add owned-image classification + `owned_critical_gate` (fail + findings) to
      `scripts/image_security_audit.py`; audit exit code 1 when the gate fails
- [x] 1.2 Wire the committed audit evidence into `tests/00-static/check_sbom.py`
      (coverage + owned gate + recommendations must be empty)
- [x] 1.3 Fix latent TypeError in `check_sbom.py` fleet.cdx.json missing-row sort
      (sort by image, not by row dict)

## 2. Scan coverage

- [x] 2.1 `scan-sbom.sh`: syft→`trivy sbom` fallback with `via` provenance in the
      scan meta sidecar
- [x] 2.2 Import scans for the 9 previously-unscanned images (calrs, paperless-ngx,
      opencloud, invoiceninja-pg, vc-room, raisfast, maintenance-bot, dev-agent,
      taskfleet) with correct meta sidecars
- [x] 2.3 `build_vex.py` scan-dir default aligned with `scan-sbom.sh` output dir
- [x] 2.4 Regenerate inventory, fleet.cdx.json, openvex.json, vex-report.json;
      freshness gate PASS

## 3. Owned image provenance

- [x] 3.1 Versioned nix tags (dev-agent 3.1.0, predictive-agent 4.0.0, taskfleet 1.0.0);
      compose overlays + specs/monitoring.yml retargeted to
      `ghcr.io/tobias-weiss-ai-xr/opensme-compose/<name>:<ver>`
- [x] 3.2 `check_monitoring.py` M10: nix tag ↔ compose default drift check (mutation-verified)
- [x] 3.3 no-latest-allowlist: drop the 4 obsolete rolling entries
- [x] 3.4 dev-agent.nix: `docker` → `docker-client` (no container runtime in a monitor);
      maintenance-bot Dockerfile bases bumped (golang:1.25-alpine, alpine:3.22)
- [x] 3.5 nix-images.yml: build+push monitoring flake images and dev-maintenance-bot
      to the owned namespace; path-scoped triggers
- [x] 3.6 sbom.yml: ghcr login (`packages: read`) so CI can scan the private owned images
- [x] 3.7 After first green CI run: verify the four owned packages exist on ghcr and
      remain scannable in the sbom workflow (pull via GITHUB_TOKEN)
      — nix-images run 46311992191 pushed all 4; manifest-inspect OK anonymously;
      sbom workflow 46314077966 scanned them green (28m28s run)
- [x] 3.8 Digest-pin the 4 owned refs in compose defaults + spec mirror
      (ref@sha256); inventory digest column populated; audit/M10 made digest-aware
