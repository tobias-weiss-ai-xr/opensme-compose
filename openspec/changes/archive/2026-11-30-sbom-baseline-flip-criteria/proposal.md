# Proposal: sbom-baseline-flip-criteria

## Why

`SBOM_BASELINE: "1"` in `.github/workflows/sbom.yml` is the supply-chain
gate's migration escape hatch (missing scans allowed, VEX warn-only,
freshness lenient). Nothing ties that flag to any evidence — it can stay
"1" forever, silently downgrading the gate to a warning printer. Today the
committed VEX evidence still shows 3840 un-triaged CRITICAL/HIGH findings,
so warn-only is honest right now, but the flip decision was ad-hoc and
reversible without a trace.

## What Changes

1. **Flip invariant, machine-checked** (new `tests/00-static/check_sbom_baseline_flip.py`):
   `SBOM_BASELINE` must equal `"0"` **iff** the committed VEX evidence has
   zero un-triaged CRITICAL/HIGH gate findings — and must stay `"1"` while
   it does not. The switch must also gate all four evidence steps
   (generate-sbom, scan-sbom, build_vex, freshness). Mutation tooth
   `sbom-baseline-flipped-early` proves the check.
2. **Flip criteria, normative** (spec delta on `supply-chain-security`):
   the target state is strict mode; warn-only is a *measured* state, not a
   resting place. Moving to "0" requires per-finding VEX coverage of every
   CRITICAL/HIGH in the fleet evidence (85 CRITICAL + ~3478 HIGH today,
   concentrated in open-webui, the mailcow stack, and sogo).
3. **Mutable-pin cleanup found en route**: `matrixdotorg/synapse:latest`
   (allowlisted "upstream rolling") is now pinned `v1.136.0`; the allowlist
   row is gone.

## Impact

- Affected specs: `supply-chain-security` (baseline-mode requirement).
- Affected code: `tests/00-static/check_sbom_baseline_flip.py` (new),
  `tests/run.py`, `docs/VALIDATION.md`, `tests/00-static/check_mutations.py`,
  `services/synapse.yml`, `specs/services.yml`,
  `scripts/no-latest-allowlist.txt`, evidence scans.
- Non-impact: CI stays green (evidence still shows un-triaged pool ⇒ "1"
  is the correct committed value; the invariant keeps them in sync).
