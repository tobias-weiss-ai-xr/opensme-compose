# openSME Compliance

This document describes the compliance testing and reporting infrastructure for openSME.

## Quick Start

Generate compliance reports:

```bash
make compliance
```

This runs the full static test suite and produces timestamped reports in `target/compliance/`:
- `compliance-<timestamp>.json` — Machine-readable JSON report
- `compliance-<timestamp>.md` — Human-readable Markdown report

## Reports

### JSON Report

The JSON report contains:
- Timestamp of the run
- Overall compliance status (PASS/FAIL)
- Exit code of the test suite
- Total duration in seconds
- Command that was executed
- Git information (branch, commit, dirty status)
- Environment information (OS, Python version, hostname)
- Test result counts (passed, failed, warnings, skipped)
- Full stdout and stderr from the test run

### Markdown Report

The Markdown report is designed for human consumption and includes:
- Status summary (PASS/FAIL)
- Timing information
- Git context
- Environment details
- Test result counts
- Full command output
- Error output (if any)

## Usage Examples

```bash
# Run compliance with default output location
make compliance

# Run compliance with custom output directory
python3 scripts/compliance.py /path/to/reports

# Self-check the compliance script
python3 scripts/compliance.py --selfcheck
```

## Integration

### CI/CD

The compliance script is designed to run in CI/CD pipelines. Exit codes:
- `0` — All tests passed, compliance achieved
- `1` — Tests failed, compliance not achieved

Example CI step:

```yaml
- name: Compliance Check
  run: make compliance
```

### Scheduling

Run compliance reports on a schedule to track regression:

```bash
# Daily compliance report
0 2 * * * cd /path/to/openSME-compose && make compliance
```

## GDPR: per-user export & erase (Art. 15 / Art. 17 DSGVO)

GDPR/DSGVO requests are a right with a deadline (Art. 12(3): one month), so
they are handled by TWO runnable scripts — not by prose or manual SQL:

| Script | Right | What it does |
|--------|-------|--------------|
| `scripts/gdpr-export.py` | Art. 15 (Auskunft) | Gathers everything the fleet holds about ONE data subject — Zitadel profile + org memberships (+ PAT/machine-key counts), the postgres rows that reference them, paperless documents tagged `user:<email>` (or owned by them), openCloud drive entries — into one JSON (or `--zip`) bundle with per-section provenance. |
| `scripts/gdpr-erase.py` | Art. 17 (Löschung) | Erases ONE subject as a FIXED cascade: **zitadel → postgres row-check → paperless → opencloud**. |

### The erase cascade is fail-closed

1. **zitadel** — delete the user (v2 `DeleteUser`); the cascade takes auth
   methods, PATs, machine keys, memberships and Zitadel's own projection
   rows with the account.
2. **postgres** — row-count check across the fleet databases. If ANY row
   still references the subject, the erase **aborts** (exit 1,
   `aborted_at: postgres`) BEFORE any content system is touched: a
   half-erased subject (identity gone, data left) is the worst possible
   Art. 17 outcome. Zitadel-owned tables are marked
   `cleared_by_zitadel_cascade` — their rows died in step 1.
3. **paperless** — delete the documents tagged `user:<email>` / owned by
   the subject.
4. **opencloud** — delete the subject's drive (files + the shares they
   granted).

The erase log records the cascade order it actually ran (`order`) plus
per-step status/detail, so an auditor can diff contract vs. reality.

### Safety rails

- A real erase **refuses to run without `--yes`** (exit 2) — no prompt,
  no "assume yes later".
- `--dry-run` lists what WOULD be erased, in cascade order, and **touches
  nothing** (no transport call, no state write; `--out-state` is ignored).
- Every emitted artifact (bundle, plan, erase log, post-erase state) goes
  through key-shaped **redaction** — `token`/`secret`/`password`/
  `api_key`/`credential`/PAT keys are replaced with `[REDACTED]`. Art. 15
  is a right to the DATA, never to the fleet's credentials (counts stay
  visible; material never does).
- Unknown principals abort at zitadel (exit 1) — the tool never guesses.

### Offline mode: `--state <fixture.json>`

Both scripts run without a stack: `--state` treats a JSON fixture as the
whole fleet state (no transport is ever called — the test suite poisons
the seams to prove it). Fixture schema:

```json
{
  "zitadel": {"users": [{"id": "u-1", "userName": "jane.doe",
    "profile": {"email": "jane.doe@testwerk.example"},
    "memberships": [{"orgId": "org-24", "role": "ORG_OWNER"}],
    "personalAccessTokens": 2, "machineKeys": 1}]},
  "postgres": {"databases": [{"name": "notes", "tables": [
    {"schema": "public", "table": "notes_note", "rows": 2,
     "samples": [{"title": "…"}]}]}]},
  "paperless": {"documents": [{"id": 4711, "owner": "jane.doe@…",
    "tags": ["user:jane.doe@…"]}]},
  "opencloud": {"files": [{"path": "jane/x.pdf", "owner": "jane.doe@…"}],
    "shares_granted_by_user": 3}
}
```

`rows` is the per-table row count that still references the subject (what
the live `information_schema` probe returns); tables marked
`cleared_by_zitadel_cascade: true` are zitadel-owned and assumed emptied
by cascade step 1. A real erase additionally writes the post-erase state
to `--out-state` for the audit file.

### Live mode (operator)

Without `--state` the same cascade runs over the four transport seams
(`_zitadel_http` / `_pg_script` / `_paperless_http` / `_opencloud_http` —
the single-seam pattern of `scripts/bootstrap-company.py`). Credentials
come from the environment and are never logged:
`ZITADEL_BASE`/`ZITADEL_PAT`, `PAPERLESS_BASE`/`PAPERLESS_TOKEN`,
`OPENCLOUD_BASE`/`OPENCLOUD_TOKEN`, `GDPR_DATABASES` (comma-separated
row-check list, default `zitadel,paperless,notes,invoiceninja`).

### Test wiring

`tests/00-static/check_gdpr_erase.py` (Layer 0) pins the whole contract
offline: executability, cascade order, dry-run touches nothing, the
fail-closed row-check aborts before paperless/opencloud, the `--yes`
gate, the Art. 15 JSON/zip bundle, and redaction. The mutation tooth
`gdpr-erase-row-check-disabled` (in `tests/00-static/check_mutations.py`)
flips the row-check off and proves the gate goes red.

## Test Suite Layers

The compliance script drives `tests/run.py --static` which executes:

| Layer | Description | Scope |
|-------|-------------|-------|
| Layer 0 | Static validation | YAML lint, compose config, env checks, secret scan |
| Layer 1 | Spec compliance | Docker compose files match service specifications |
| Layer 2 | Contract validation | Networks, ports, health checks, security constraints |

All layers must pass for compliance to be achieved.

## Script Details

The compliance script (`scripts/compliance.py`):
- Uses `argparse` for option parsing
- Runs tests via `subprocess.run()`
- Generates reports with full provenance
- Exit code matches test suite exit code

## Git Information

Reports capture:
- Current branch
- Current commit hash
- Dirty working tree status (uncommitted changes)

This helps correlate compliance results with specific code states.

## Environment Information

Reports capture:
- Operating system and version
- Python version
- Hostname

This helps diagnose environment-specific issues.

## History

| Date | Author | Change |
|------|--------|--------|
| 2026-10-12 | generated by agentflow PW-1 | Initial compliance infrastructure |
| 2026-12-22 | agentflow T-603 | GDPR per-user export (`scripts/gdpr-export.py`, Art. 15) + erase (`scripts/gdpr-erase.py`, Art. 17) as runnable, offline-testable scripts with a fail-closed cascade |
