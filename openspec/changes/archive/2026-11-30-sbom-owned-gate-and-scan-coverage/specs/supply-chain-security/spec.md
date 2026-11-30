# sbom-owned-gate-and-scan-coverage — spec deltas

## ADDED Requirements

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

## MODIFIED Requirements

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
