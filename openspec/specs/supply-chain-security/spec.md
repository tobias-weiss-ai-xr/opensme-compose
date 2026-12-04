# supply-chain-security Specification

## Purpose

Provides reproducible supply-chain evidence for the Docker Compose fleet: what images are deployed, what is inside them, which vulnerabilities are present, and which exceptions are justified by VEX.

## Requirements

### Requirement: Canonical deployed-image inventory
The system SHALL produce a canonical inventory of every image referenced by the active Compose file chain and every running Compose container. Each entry MUST identify the service, image reference, digest where available, and source (upstream or locally built). The inventory MUST be usable to reject deployed images that are not in the canonical set.

#### Scenario: Live deployment matches inventory
- **WHEN** the inventory is generated from the active Compose chain and the running fleet
- **THEN** every deployed image appears in the canonical inventory and the deployed-subset gate passes

#### Scenario: Unknown deployed image
- **WHEN** a running container uses an image absent from the canonical inventory
- **THEN** the gate fails and reports the unknown service/image

### Requirement: SBOM generation for every deployed image
The system SHALL generate a CycloneDX SBOM and an SPDX SBOM for every canonical image, plus an aggregate fleet SBOM. SBOM output MUST include package components, licenses, and the image digest/reference, and MUST be valid JSON or SPDX document syntax.

#### Scenario: Per-image SBOM is produced
- **WHEN** the SBOM job runs over the canonical inventory
- **THEN** each image has a CycloneDX and SPDX artifact whose component list is non-empty and whose image digest matches the inventory

#### Scenario: Aggregate SBOM includes all images
- **WHEN** the aggregate SBOM is validated
- **THEN** it contains every canonical image and no duplicate image digest

### Requirement: Vulnerability scan with VEX-backed gate

The system SHALL scan the generated SBOMs or images for vulnerabilities and emit
OpenVEX statements. The gate MUST fail on CRITICAL or HIGH findings unless a valid VEX
statement marks the finding as not affected with a documented justification. The report
MUST include severity counts and scan metadata.

In the transitional baseline phase (`SBOM_BASELINE=1`), upstream third-party findings
MAY be reported warning-only until VEX triage completes; the baseline MUST be visible
in the report and MUST have a defined exit (enforcement flip in
`.github/workflows/sbom.yml`). Images under the repo-owned ghcr namespace are ALWAYS
subject to a blocking CRITICAL gate regardless of baseline mode: any CRITICAL in an
owned image fails the audit with a non-zero exit. Scan coverage MUST be complete: the
committed audit evidence must show a scan for every canonical image (syft→trivy-sbom
fallback artifacts are acceptable when `trivy image` cannot unpack an image), and the
audit MUST carry zero open recommendations.

#### Scenario: Critical finding in an owned image

- **WHEN** an image under the repo-owned namespace reports a CRITICAL vulnerability
- **THEN** the audit fails with a non-zero exit even in baseline mode

#### Scenario: Trivy cannot unpack an image

- **WHEN** `trivy image` fails on an image (e.g. nix streamLayeredImage tar quirks)
- **THEN** the scan script falls back to syft SBOM + `trivy sbom`, records the
  fallback provenance, and the coverage gate passes

#### Scenario: Critical finding without VEX

- **WHEN** the scan finds a CRITICAL vulnerability and no VEX statement excuses it
- **THEN** the CI gate fails and lists the affected image and finding

#### Scenario: Justified exception

- **WHEN** a HIGH finding is marked `not_affected` in a valid VEX statement
- **THEN** the gate passes and records the VEX justification in the report

#### Scenario: Upstream finding in baseline mode

- **WHEN** an upstream image reports CRITICAL/HIGH findings without VEX and the
  baseline is active
- **THEN** the gate warns (does not fail) and the finding is tracked for triage

### Requirement: VEX report freshness and delta gate
The system SHALL maintain a machine-readable VEX report and a history of prior reports. A committed report MUST be regenerated when the inventory changes, and MUST fail the gate when it is stale or when a previously justified exception disappears without replacement evidence.

#### Scenario: Inventory change requires refresh
- **WHEN** an image digest or service image changes
- **THEN** the existing VEX report is considered stale and CI requires regeneration

#### Scenario: Stale VEX report
- **WHEN** the report is older than the configured freshness limit
- **THEN** the gate fails before deployment artifacts are published

#### Scenario: New untriaged CRITICAL regression in baseline mode
- **WHEN** a refreshed VEX report introduces a CRITICAL vulnerability id for an image that is absent from the newest committed history snapshot and has no `not_affected` triage exception
- **THEN** the delta gate fails and names the image, the new vulnerability, and the snapshot it regressed against — even while `SBOM_BASELINE="1"` keeps the absolute gate warning-only

### Requirement: Image reference pinning
Deploy-time Compose image references MUST use explicit version tags or digest pins. Bare `:latest` MUST be rejected unless the image is listed in a documented allowlist with a remediation note. Mutable rolling lines MUST be documented separately.

#### Scenario: Bare latest rejected
- **WHEN** a Compose service uses an image ending in `:latest`
- **THEN** the pinning gate fails and names the service and image

#### Scenario: Allowlisted mutable image
- **WHEN** an image is explicitly allowlisted as intentionally rolling
- **THEN** the gate passes and the allowlist documents why the mutable tag is accepted

### Requirement: CI workflow for SBOM and VEX
The system SHALL run an SBOM/VEX workflow on changes to Compose files, Dockerfiles, nix image definitions, SBOM/VEX scripts, and on a schedule. The workflow MUST generate inventory, SBOMs, scan results, and VEX artifacts, and MUST fail on any gate violation.

#### Scenario: Compose image change triggers workflow
- **WHEN** a Compose or Dockerfile image reference changes on the main branch
- **THEN** the workflow runs and evaluates the new image set

#### Scenario: Scheduled refresh
- **WHEN** the schedule fires without a code change
- **THEN** the workflow regenerates SBOM/VEX evidence and updates freshness metadata

### Requirement: Public artifact hygiene
Generated and committed SBOM/VEX artifacts SHALL NOT contain secret values, internal hostnames, RFC1918 addresses, or private registry credentials. Any such finding MUST fail the hygiene gate.

#### Scenario: SBOM contains an internal hostname
- **WHEN** an SBOM or VEX report contains an internal hostname, private IP, or credential-like string
- **THEN** the hygiene gate fails and identifies the artifact

#### Scenario: Clean public artifact
- **WHEN** SBOM/VEX artifacts are scanned for leaks
- **THEN** no secret or internal-reference pattern matches and the gate passes

### Requirement: Static contract coverage
Layer 0 static checks SHALL verify that the SBOM/VEX workflow contains the inventory, pinning, scan, VEX, freshness, and hygiene gates, and that generated artifacts are valid JSON. The checks MUST fail if a required gate is removed.

#### Scenario: Missing gate
- **WHEN** a required SBOM/VEX gate is deleted from the workflow or scripts
- **THEN** the static suite fails

#### Scenario: Invalid artifact
- **WHEN** an SBOM or VEX report is malformed
- **THEN** the static suite fails

### Requirement: Owned-image provenance and namespace discipline

Images defined in this repository (monitoring nix images, local builds) SHALL be built
by repository CI and pushed to the repo-owned ghcr namespace
`ghcr.io/<owner>/opensme-compose/<name>:<version>` with explicit version tags. Compose
image references (including spec mirrors) MUST default to exactly those versioned refs;
static checks MUST fail when a compose default drifts from the built tag or points
outside the owned namespace.

#### Scenario: Compose default drifts from nix tag

- **WHEN** the tag defined in a monitoring nix image definition differs from the tag
  used in the compose overlay default
- **THEN** the Layer 0 monitoring check fails naming both tags

#### Scenario: Reference to a non-existent package

- **WHEN** a compose service references an owned image that no workflow builds and
  pushes
- **THEN** the Layer 0 monitoring check fails naming the service and reference

### Requirement: Image-monitoring separation

A monitoring image MUST NOT embed a container runtime (docker daemon, containerd,
runc). Where the monitor interacts with the host Docker socket it SHALL include only
the CLI client required to talk to that socket.

#### Scenario: Runtime binaries in a monitor image

- **WHEN** a scan of a monitoring-owned image exposes dockerd, containerd or runc
  components
- **THEN** the image definition is rejected (static check or audit recommendation)

### Requirement: SBOM baseline switch tracks evidence

The workflow env `SBOM_BASELINE` (`.github/workflows/sbom.yml`) SHALL equal
`"0"` if and only if the committed VEX evidence
(`docs/sbom/vex-report.json`, schema 1) reports `gate_findings == 0`
(zero CRITICAL/HIGH findings without a VEX statement).

- When `gate_findings == 0`, the value SHALL be flipped to `"0"` (strict
  mode: VEX gate blocking, scans mandatory, freshness strict) — staying on
  `"1"` with a clean gate is a violation.
- When `gate_findings > 0`, the value SHALL remain `"1"` — flipping to
  `"0"` early breaks CI at the next workflow run.
- The switch SHALL gate all four evidence steps (generate-sbom,
  scan-sbom, build_vex, freshness) via `if [ "${SBOM_BASELINE}" = "1" ]`
  conditionals; partial gating that leaves `--allow-missing` alive is a
  violation.
- The invariant SHALL be enforced by a static check with a mutation tooth
  (`tests/00-static/check_sbom_baseline_flip.py`,
  mutation `sbom-baseline-flipped-early`).

#### Scenario: gate clean — flip required

- **WHEN** `docs/sbom/vex-report.json` reports `gate_findings: 0`
- **AND** `.github/workflows/sbom.yml` sets `SBOM_BASELINE: "1"`
- **THEN** the static check fails, demanding the flip to `"0"`.

#### Scenario: gate dirty — baseline stays

- **WHEN** `gate_findings > 0` (e.g. 3840 un-triaged CRITICAL/HIGH)
- **AND** `SBOM_BASELINE: "0"`
- **THEN** the static check fails — strict mode would fail the next CI run.

#### Scenario: evidence regenerated wider

- **WHEN** a fresh scan adds an image with un-triaged findings
- **THEN** `gate_findings > 0` again and the invariant forces
  `SBOM_BASELINE` back to `"1"` (or blocks the flip check red until the
  env matches) — warn-only can never become a silent resting state.

### Requirement: Published tenant proof page from pipeline evidence
The deployment SHALL serve a read-only proof page (and a machine-readable
JSON twin) generated exclusively from artefacts the supply-chain pipeline
already produces: deployed component inventory with pinned versions and
digests, VEX posture (critical/high counts with open/justified split), last
attestation timestamp, and current self-monitor check states. The page MUST
state its own generation time, MUST degrade to an explicit staleness warning
rather than showing stale data as current, and MUST redact hostnames, IPs,
account identifiers and any secret-like values.

#### Scenario: Fresh evidence renders green
- **WHEN** the pipeline has published evidence younger than one full
  scheduled run and no un-triaged criticals on attested-live images
- **THEN** the proof page shows per-component status, the generation
  timestamp, and links to the human-readable field report

#### Scenario: Stale evidence is honest
- **WHEN** the newest artefact is older than the staleness budget
- **THEN** the page renders a visible staleness warning naming the oldest
  artefact's age and the JSON twin's freshness field reports it as stale

#### Scenario: Redaction is enforced by contract test
- **WHEN** the rendered page and its JSON twin are scanned by the
  redaction contract test
- **THEN** neither contains RFC1918 addresses, deployment hostnames, or
  values matching credential patterns
