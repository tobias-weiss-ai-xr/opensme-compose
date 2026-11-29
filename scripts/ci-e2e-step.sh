#!/usr/bin/env bash
# scripts/ci-e2e-step.sh — run an E2E journey so a failure is diagnosable
# from the public API.
#
# Job logs require admin rights on this repository, so a red step otherwise
# shows only "Process completed with exit code 1". This wrapper tees the
# journey output, copies the failure context into the step summary (visible
# on the run page) and turns the failing lines into check-run annotations
# (readable via GET /repos/{owner}/{repo}/check-runs/{id}/annotations).
#
# Usage: bash scripts/ci-e2e-step.sh python3 tests/05-e2e/<journey>.py [args]
set -o pipefail

LOG=${CI_E2E_LOG:-/tmp/ci-e2e.log}
SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}

rc=0
"$@" 2>&1 | tee "$LOG" || rc=$?

if [ "$rc" -ne 0 ]; then
  # Optional server-side evidence: CI_E2E_DEBUG_LOGS="opensme-portal opensme-redis"
  # tails those containers into BOTH the job log (grouped, API-fetchable) and
  # the step summary (XADD/XREAD failure lines etc.).
  if [ -n "${CI_E2E_DEBUG_LOGS:-}" ]; then
    # Redis stream state — did the XADD land? (password + stream from .env)
    if [ -f .env ]; then
      set -a; . ./.env; set +a
      echo "::group::redis event stream state"
      echo "XLEN:"; docker exec opensme-redis redis-cli --no-auth-warning -a "$REDIS_PASSWORD" XLEN "${EVENTS_STREAM:-opensme:events}" 2>&1 || true
      echo "XRANGE last 5:"; docker exec opensme-redis redis-cli --no-auth-warning -a "$REDIS_PASSWORD" XREVRANGE "${EVENTS_STREAM:-opensme:events}" + - COUNT 5 2>&1 || true
      echo "::endgroup::"
      {
        echo "### redis event stream state"
        echo '```'
        echo "XLEN:"; docker exec opensme-redis redis-cli --no-auth-warning -a "$REDIS_PASSWORD" XLEN "${EVENTS_STREAM:-opensme:events}" 2>&1 || true
        echo "XRANGE last 5:"; docker exec opensme-redis redis-cli --no-auth-warning -a "$REDIS_PASSWORD" XREVRANGE "${EVENTS_STREAM:-opensme:events}" + - COUNT 5 2>&1 || true
        echo '```'
      } >> "$SUMMARY"
    fi
    echo "::group::container debug logs (${CI_E2E_DEBUG_LOGS})"
    for c in $CI_E2E_DEBUG_LOGS; do
      echo "#### $c (tail 60)"
      docker logs --tail 60 "$c" 2>&1 || true
    done
    echo "::endgroup::"
    for c in $CI_E2E_DEBUG_LOGS; do
      {
        echo "#### $c (tail 60)"
        echo '```'
        docker logs --tail 60 "$c" 2>&1 || true
        echo '```'
      } >> "$SUMMARY"
    done
  fi
  {
    echo "## \`$*\` failed (rc=$rc)"
    echo
    echo '```'
    grep -nE '✗|Traceback|Error|FAIL|error:' "$LOG" | head -40 || true
    echo '```'
    echo
    echo "### last 40 lines"
    echo
    echo '```'
    tail -40 "$LOG"
    echo '```'
  } >> "$SUMMARY"

  # Annotations are capped per step — only the decisive lines are sent.
  grep -E '✗|Traceback|error:' "$LOG" | head -10 \
    | sed 's/%/%25/g' \
    | awk '{printf "::error::%s%%0A\n", $0}' || true
fi

exit "$rc"
