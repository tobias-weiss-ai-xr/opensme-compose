#!/usr/bin/env bash
# fleet-inventory.sh — canonical fleet image inventory and live-subset gate.
# Usage:
#   scripts/fleet-inventory.sh [--live] [--resolve-local]
# Writes docs/sbom/fleet-inventory.tsv (or $FLEET_INVENTORY).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${FLEET_INVENTORY:-$ROOT/docs/sbom/fleet-inventory.tsv}"
LIVE=0
RESOLVE=0
for arg in "$@"; do
  case "$arg" in
    --live) LIVE=1 ;;
    --resolve-local) RESOLVE=1 ;;
    --help|-h)
      sed -n '1,12p' "$0"
      exit 0
      ;;
    *)
      echo "fleet-inventory: unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

mkdir -p "$(dirname "$OUT")"
args=()
if [ "$LIVE" -ne 0 ]; then args+=(--live); fi
if [ "$RESOLVE" -ne 0 ]; then args+=(--resolve-local); fi
python3 "$ROOT/scripts/compose_images.py" "${args[@]}" > "$OUT"

# Host-infra images (systemd/docker-managed on the fleet, no compose
# declaration): curated in docs/sbom/host-images.tsv so the WHOLE supply-chain
# gate (scan, VEX, live-block, audit) covers what the hosts actually run.
HOST_IMAGES="$ROOT/docs/sbom/host-images.tsv"
if [ -f "$HOST_IMAGES" ]; then
    awk -F'\t' '!/^#/ && NF==4' "$HOST_IMAGES" \
      | while IFS=$'\t' read -r svc img dig src; do
          awk -F'\t' -v i="$img" 'BEGIN{f=0} $2==i{f=1} END{exit !f}' "$OUT" || printf '%s\t%s\t%s\t%s\n' "$svc" "$img" "$dig" "$src" >> "$OUT"
        done
fi

echo "fleet inventory: $OUT"
awk 'NR>1 {print $2}' "$OUT" | sort -u | wc -l | tr -d ' ' | xargs -I{} echo "canonical images: {}"
