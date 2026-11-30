#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# update-vex-history.sh — snapshots docs/sbom/vex-report.json into the
# diffable history ledger consumed by check_sbom_vex_delta.py.
#
# The delta/regression gate needs the IMMEDIATELY-PREVIOUS evidence state,
# so every evidence refresh (build_vex.py) must land here too. The cmp guard
# keeps an unchanged refresh from churning the ledger (idempotency is also
# what keeps update-vex-history-idempotently in a workflow job from re-triggering
# the SBOM workflow through the docs/sbom/** path filter).
#
# Regen order (also in docs/sbom.md):
#   fleet-inventory.sh --live
#   generate-sbom.sh && scan-sbom.sh
#   python3 scripts/build_vex.py ...
#   bash scripts/update-vex-history.sh        <- this file
# ---------------------------------------------------------------------------
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPORT="$here/docs/sbom/vex-report.json"
HIST="$here/docs/sbom/vex-report-history"

if [[ ! -f "$REPORT" ]]; then
  echo "update-vex-history: $REPORT missing — run build_vex.py first" >&2
  exit 1
fi

mkdir -p "$HIST"
DATED="$HIST/vex-report-$(date -u +%Y-%m-%d).json"
if [[ -f "$DATED" ]] && cmp -s "$REPORT" "$DATED"; then
  echo "update-vex-history: unchanged ($(basename "$DATED")) — no snapshot written"
else
  cp "$REPORT" "$DATED"
  echo "update-vex-history: wrote $(basename "$DATED")"
fi
