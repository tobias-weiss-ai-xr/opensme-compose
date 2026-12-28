#!/usr/bin/env bash
# generate-sbom.sh — generate per-image CycloneDX + SPDX SBOMs and an aggregate.
#
# Usage:
#   scripts/generate-sbom.sh [--inventory FILE] [--images REF[,REF...]]
#                            [--limit N] [--allow-missing]
#
# Outputs under docs/sbom/ (SBOM_OUT_DIR):
#   <service>-<hash>.cdx.json
#   <service>-<hash>.spdx.json
#   fleet.cdx.json
#
# Requires syft (and PyYAML for the inventory helper).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${SBOM_OUT_DIR:-$ROOT/docs/sbom/artifacts}"
INVENTORY="${SBOM_INVENTORY:-$ROOT/docs/sbom/fleet-inventory.tsv}"
AGG_OUT="${SBOM_AGG_OUT:-$ROOT/docs/sbom/fleet.cdx.json}"
IMAGES=""
LIMIT=0
ALLOW_MISSING=0
args=("$@")
i=0
while (( i < ${#args[@]} )); do
  arg="${args[i]}"
  case "$arg" in
    --inventory)
      i=$((i+1)); INVENTORY="${args[i]:-$INVENTORY}" ;;
    --images)
      i=$((i+1)); IMAGES="${args[i]:-}" ;;
    --limit)
      i=$((i+1)); LIMIT="${args[i]:-0}" ;;
    --allow-missing)
      ALLOW_MISSING=1 ;;
    --help|-h)
      sed -n '1,14p' "$0"
      exit 0
      ;;
    *)
      echo "generate-sbom: unknown argument: $arg" >&2
      exit 2
      ;;
  esac
  i=$((i+1))
done
if ! command -v syft >/dev/null 2>&1; then
  echo "generate-sbom: syft not found" >&2
  exit 1
fi
if [[ ! -f "$INVENTORY" ]]; then
  echo "generate-sbom: inventory not found: $INVENTORY" >&2
  exit 1
fi

mkdir -p "$OUT_DIR"
images=()
if [[ -n "$IMAGES" ]]; then
  IFS=',' read -r -a images <<< "$IMAGES"
else
  while IFS=$'\t' read -r service image _digest _source; do
    [[ "$service" == "service" || -z "$image" ]] && continue
    images+=("$image")
  done < "$INVENTORY"
fi
if [ "$LIMIT" -gt 0 ]; then
  images=("${images[@]:0:LIMIT}")
fi

hash_image() {
  printf '%s' "$1" | sha256sum | cut -c1-12
}

generated=0
failed=0
for image in "${images[@]}"; do
  hash="$(hash_image "$image")"
  safe="$(printf '%s' "$image" | tr -c 'A-Za-z0-9_.-' '_')"
  base="${safe}-${hash}"
  cdx="$OUT_DIR/${base}.cdx.json"
  spdx="$OUT_DIR/${base}.spdx.json"

  ok=0
  # Explicit `docker:` source: bare refs make stereoscope hang on the very
  # nix dockerTools layer tars that the rootfs fallback below handles; the
  # docker-daemon path fails fast (18s) and lets the fallback run.
  if syft "docker:${image}" -o cyclonedx-json > "$cdx" \
     && syft "docker:${image}" -o spdx-json > "$spdx"; then
    ok=1
  else
    rm -f "$cdx" "$spdx"
    # Fallback: some nix dockerTools layer tars carry PAX-header entries
    # that syft's image-layer reader rejects ("archive/tar: invalid tar
    # header") although `docker export` yields the full rootfs. Scan the
    # exported directory with the image's ref as source name/version so
    # aggregate_sbom.py matches it like a normal image SBOM.
    if [[ "$image" != *@* ]] && command -v docker >/dev/null 2>&1; then
      ref="${image%%@*}"
      if [[ "$ref" == *:* ]]; then
        sbom_base="${ref%:*}"; sbom_tag="${ref##*:}"
      else
        sbom_base="$ref"; sbom_tag=""
      fi
      rootdir="$(mktemp -d "${TMPDIR:-/tmp}/sbom-rootfs-XXXXXX")"
      cid="$(docker create "$image" 2>/dev/null || true)"
      if [ -n "$cid" ] && docker export "$cid" | tar -x -C "$rootdir"; then
        if syft dir:"$rootdir" --source-name "$sbom_base" --source-version "$sbom_tag" \
             -o cyclonedx-json > "$cdx" \
           && syft dir:"$rootdir" --source-name "$sbom_base" --source-version "$sbom_tag" \
             -o spdx-json > "$spdx"; then
          ok=1
        fi
      fi
      if [ -n "$cid" ]; then docker rm -f "$cid" >/dev/null 2>&1 || true; fi
      # nix store trees extract read-only (0555 dirs) — chmod before rm.
      chmod -R u+w "$rootdir" 2>/dev/null || true
      rm -rf "$rootdir" 2>/dev/null || true
    fi
  fi
  if [ "$ok" = 1 ]; then
    generated=$((generated + 1))
    echo "SBOM: $image -> ${base}.cdx.json / ${base}.spdx.json"
  else
    failed=$((failed + 1))
    rm -f "$cdx" "$spdx"
    echo "SBOM failed: $image" >&2
  fi
done

if [ "$failed" -gt 0 ] && [ "$ALLOW_MISSING" -ne 1 ]; then
  echo "generate-sbom: $failed image(s) failed; refusing to publish partial set" >&2
  exit 1
fi

mkdir -p "$(dirname "${AGG_OUT}")"
# The aggregate covers the FULL inventory (with --allow-missing placeholders for
# every image that has no per-image SBOM), NOT just the --images scan list. CI
# passes a restricted scan list to avoid syft pulling unresolvable local builds,
# but the aggregate only reads existing cdx files + inventory rows — it pulls
# nothing — so restricting it would drop the local-build/unpullable images from
# fleet.cdx.json and trip the hygiene gate's inventory-coverage check.
python3 "$ROOT/scripts/aggregate_sbom.py" \
  --dir "$OUT_DIR" \
  --inventory "$INVENTORY" \
  --allow-missing \
  --out "${AGG_OUT}"

echo "SBOM aggregate: ${AGG_OUT} ($generated image(s))"
