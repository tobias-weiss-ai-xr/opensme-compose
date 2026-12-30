# SBOM and VEX

This document is the operator runbook for the supply-chain gate. The
executable artifacts are normative: `scripts/`, `tests/00-static/check_sbom.py`,
`.github/workflows/sbom.yml`, `docs/sbom/fleet-inventory.tsv`, and the JSON
evidence under `docs/sbom/`.

## Scope

The canonical image set comes from the compose tree, not from the caller's
environment. This includes the mailcow alternative backend's pinned
submodule compose (`mail/mailcow-dockerized/docker-compose.yml`) and the
optional intercom broker overlay (`services/intercom-broker.yml`), so their
image sets are covered by SBOM/scan/pin evidence too.
`scripts/fleet-inventory.sh` expands compose `${VAR:-default}` values and emits:

```text
service<TAB>image<TAB>digest<TAB>source
```

`--live` additionally checks that every running `docker ps` image is in the
canonical inventory. The gate does not claim to cover images that are not
referenced by the compose tree.

## Pinning policy

`scripts/check_no_latest.py` rejects bare `:latest` or untagged image
references unless the exact reference appears in
`scripts/no-latest-allowlist.txt` with a visible reason. Digest references
(`repo@sha256:...`) pass. Every allowlist entry must still exist in the compose
tree; stale exceptions fail the gate.

The allowlist is intentionally small and reviewed. Prefer explicit version
tags or digest pins. `docs/pin-images.md` describes the opt-in digest manifest
workflow for images whose compose variables support overrides.

## SBOM generation

`scripts/generate-sbom.sh` uses the pinned Syft version from the CI workflow to
write CycloneDX and SPDX documents per image, then
`scripts/aggregate_sbom.py` builds `docs/sbom/fleet.cdx.json`. The aggregate is
deterministically ordered and deduplicates by digest (or image reference when
the digest is not yet known). Images that cannot be resolved are recorded as
`openSME:sbom=missing` in baseline mode; blocking mode refuses a partial set.

## Vulnerability scanning and VEX

`scripts/scan-sbom.sh` runs the pinned Trivy version and writes raw scan JSON
plus metadata. `scripts/build_vex.py` deduplicates Trivy findings, emits
`docs/sbom/openvex.json`, and writes an actionable `docs/sbom/vex-report.json`.

Evidence refresh order (local regen; the CI workflow mirrors it):

```sh
scripts/fleet-inventory.sh --live
scripts/generate-sbom.sh && scripts/scan-sbom.sh
python3 scripts/build_vex.py --scan-dir docs/sbom/artifacts/scan \
    --inventory docs/sbom/fleet-inventory.tsv --triage sbom-triage.json \
    --openvex docs/sbom/openvex.json --report docs/sbom/vex-report.json \
    [--baseline]
bash scripts/update-vex-history.sh   # cmp-guarded snapshot into vex-report-history/
```

`update-vex-history.sh` mirrors the fresh report into the diffable ledger
(`docs/sbom/vex-report-history/vex-report-<date>.json`, cmp-guarded so an
unchanged refresh does not churn the commit). The ledger is the baseline for
`check_sbom_vex_delta.py` — while `SBOM_BASELINE="1"` keeps the absolute VEX
gate warn-only, the delta gate still FAILS any image whose committed report
introduces a NEW untriaged CRITICAL vulnerability that the previous snapshot
and the triage file do not explain, and — scoped to the live-attested set
(`docs/sbom/fleet-attestations.tsv`) — any NEW untriaged HIGH on an image the
fleet actually runs (cleared by any reviewed triage disposition, per the
live-block philosophy). A refresh that widens the un-triaged CRITICAL pool,
or adds HIGHs to running images, must therefore be accompanied by new triage
entries (or an intentional ledger update), not silently committed.

If `trivy image` cannot unpack an image (nix `streamLayeredImage` tar quirks —
seen on `opencloud:9.1.0-nix`), the script falls back to syft SBOM generation
followed by `trivy sbom`; the meta sidecar records
`"via": "syft-sbom-fallback"` for provenance. Every canonical image must end
up with a scan artifact either way — the coverage gate rejects gaps.

Every `not_affected` statement must carry a justification in `sbom-triage.json`.
The gate is blocking when `SBOM_BASELINE=0`: any CRITICAL/HIGH finding without
VEX justification fails. The workflow currently defaults to `SBOM_BASELINE=1`
(warning-only) for the initial baseline; flip it to `0` after the findings are
triaged or fixed.

**Owned-image CRITICAL gate (always blocking).** Images under the repo-owned
namespace `ghcr.io/tobias-weiss-ai-xr/opensme-compose/*` are ours to fix, so
the audit fails with a non-zero exit when ANY of them reports a CRITICAL —
independent of the baseline. Upstream third-party findings stay under the
transitional baseline until per-CVE VEX triage lands. As of 2026-11-29 all
owned images report 0 CRITICAL (dev-agent slims to docker-client, bases on
nixpkgs 26.11; maintenance-bot on alpine:3.22/golang:1.25).

## Strict-mode burn-down report

`scripts/sbom_strict_report.py` is the planning half of the strict flip. It
re-reads the same evidence the gate reads (`docs/sbom/artifacts/scan/*.trivy.json`
plus `sbom-triage.json`, joined exactly the way `scripts/build_vex.py` joins
them) and reports the CRITICAL/HIGH findings that still carry no `not_affected`
disposition - precisely the debt that keeps `SBOM_BASELINE=0` from passing.

```sh
python3 scripts/sbom_strict_report.py          # readable summary
python3 scripts/sbom_strict_report.py --json   # machine-readable plan
python3 scripts/sbom_strict_report.py --list kernel-headers
```

`--json` emits `{gate_findings, by_package, by_image, tranches,
recommended_tranches}`: the two maps rank the open debt by package and by
image, and `tranches` ranks the classes that can be verified mechanically in
bulk (kernel-header packages such as `linux-libc-dev`, Go stdlib findings that
an image rebuild clears, distro packages with a published fixed version, and
the upstream-unfixed pool), each with a count and a one-line rationale.
`--list <tranche>` dumps the `(image, vulnerability, package, installed)` rows
of one tranche, so a bulk triage entry set is derived from the scan artifacts
instead of hand-typed.

The report is stdlib-only, offline, and strictly read-only: it never writes to
(or otherwise mutates) any evidence, and it exits 0 even with findings present,
because the debt is its input, not its failure. It plans and never excuses
anything - every finding it lists still needs a reviewed, reasoned
`sbom-triage.json` entry before it leaves the gate counter. That discipline is
enforced machine-side by `tests/00-static/check_sbom.py`: a `not_affected`
entry must use an OpenVEX justification and carry a substantive note, and the
kernel-header class must state the headers-only / host-kernel argument.

## Freshness and delta

`scripts/check_sbom_freshness.py` rejects reports older than 24 hours and
reports whose `inventory_digest` no longer matches the current inventory. The
CI workflow regenerates evidence on a daily schedule and on compose/Dockerfile/
nix/script changes. Committed evidence is validated by
`tests/00-static/check_sbom.py`; freshness is enforced in CI with
`SBOM_STRICT_FRESH=1`.

## VEX delta gate and gate-trip reaction

Two automatic guards make the daily 03:17 run visible even though nobody
watches it:

1. **Delta gate** (`tests/00-static/check_sbom_vex_delta.py`) — compares the
   committed `docs/sbom/vex-report.json` against the newest snapshot in
   `docs/sbom/vex-report-history/` and FAILS when any image gains a NEW
   untriaged CRITICAL vulnerability that neither the previous snapshot nor a
   `not_affected` triage exception explains — even while `SBOM_BASELINE="1"`
   keeps the absolute gate warn-only (a silent regression cannot hide behind
   the baseline) — and, over the live-attested set only, when a running
   image gains a NEW untriaged HIGH (any reviewed triage disposition clears
   it). Fleet-wide HIGHs stay baseline debt; new HIGHs on the live set do not.
   The ledger must be valid and date-ordered; a report older
   than the newest snapshot also fails. The check is part of the static suite
   (`tests/run.py --static`) and carries the mutation tooth
   `sbom-vex-delta-regression` in `check_mutations.py`.
2. **Gate-trip issue reaction** (`.github/workflows/sbom.yml`) — on ANY step
   failure the workflow files (or comments on) a single idempotent
   `SBOM/VEX gate` issue so the trip is visible on the repo dashboard; the
   next green run closes it. Requires the `issues: write` permission (granted).

Both together mean: baseline mode silences the absolute counters, but neither
a regression nor a failing scheduled run can go unnoticed.

## Image security audit

`scripts/image_security_audit.py` produces a consolidated `docs/sbom/image-security-audit.json`
report that cross-references the canonical inventory with per-image Trivy scans.
It tallies pinning status (digest vs tagged vs allowlisted vs mutable FAIL),
scan coverage, and CVE totals by severity, with actionable recommendations
(e.g., images to pin, images missing scans, or images to triage). The
audit runs in CI; the report is committed as evidence and validated by the
Layer 0 check: full scan coverage, the owned-CRITICAL gate passing, and zero
open recommendations are required, otherwise `check_sbom.py` fails.

## Artifact hygiene

The static gate scans `docs/sbom/*.json` for RFC1918/link-local addresses,
split-horizon hostname markers, credential-like tokens, and user-home paths.
Do not commit internal hostnames, private IPs, API keys, or absolute
workstation paths into SBOM/VEX evidence. Project brand/registry hostnames are
public and tracked, so they are not treated as leaks.

## Committed vs regenerated evidence

The small authoritative reports are git-tracked: `fleet-inventory.tsv`, the
aggregate `fleet.cdx.json`, `openvex.json`, `vex-report.json` and the history
ledger `vex-report-history/`. Heavy
per-image CycloneDX/SPDX and Trivy scan JSON are gitignored
(`docs/sbom/scan/`, `docs/sbom/*.cdx.json`, `*.spdx.json`) and regenerated +
uploaded by the CI workflow; `check_sbom.py` enforces aggregate coverage of
every inventory image on the committed evidence alone.

## Rollback

The gate is evidence-only: it does not edit compose files or restart services.
To roll back, restore the previous `docs/sbom/` evidence, keep the previous
`sbom-triage.json`, and re-run the workflow. If a failing gate blocks a deploy,
fix the image or add a justified VEX exception rather than disabling the gate.
