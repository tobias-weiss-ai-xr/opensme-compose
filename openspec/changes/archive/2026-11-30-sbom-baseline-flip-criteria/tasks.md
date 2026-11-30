# Tasks: sbom-baseline-flip-criteria

## 1. Flip invariant

- [x] 1.1 `tests/00-static/check_sbom_baseline_flip.py`: recompute flip
      eligibility from committed `docs/sbom/vex-report.json`
      (`gate_findings == 0`), assert `SBOM_BASELINE` matches, assert the
      switch gates all four evidence steps
- [x] 1.2 Wire into `tests/run.py` static suite + `docs/VALIDATION.md`
      check inventory
- [x] 1.3 Mutation tooth `sbom-baseline-flipped-early` in
      `tests/00-static/check_mutations.py` (setting `"0"` while evidence
      is dirty must flip the check red)

## 2. Normative criteria

- [x] 2.1 Spec delta `specs/supply-chain-security/spec.md`: baseline
      switch tracks evidence (3 scenarios: clean→flip, dirty→stay,
      widened→return to "1")

## 3. En-route cleanup

- [x] 3.1 Pin `matrixdotorg/synapse:v1.136.0` in `services/synapse.yml`
      + `specs/services.yml`; drop the `:latest` allowlist row; rescan
      evidence (freshness PASS)
