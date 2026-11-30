# Delta: supply-chain-security — baseline mode is measured, not resting

## ADDED Requirements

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
