#!/usr/bin/env bash
# scan-sbom.sh — Trivy vulnerability scan for canonical compose images.
#
# Usage:
#   scripts/scan-sbom.sh [--inventory FILE] [--images REF[,REF...]]
#                        [--limit N] [--allow-missing]
#
# Outputs docs/sbom/scan/<safe>-<hash>.trivy.json and a .meta.json sidecar.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${SBOM_SCAN_DIR:-$ROOT/docs/sbom/artifacts/scan}"
INVENTORY="${SBOM_INVENTORY:-$ROOT/docs/sbom/fleet-inventory.tsv}"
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
      sed -n '1,12p' "$0"
      exit 0
      ;;
    *)
      echo "scan-sbom: unknown argument: $arg" >&2
      exit 2
      ;;
  esac
  i=$((i+1))
  done

if ! command -v trivy >/dev/null 2>&1; then
  echo "scan-sbom: trivy not found" >&2
  exit 1
fi
if [[ ! -f "$INVENTORY" ]]; then
  echo "scan-sbom: inventory not found: $INVENTORY" >&2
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

trivy_version="$(trivy --version 2>/dev/null | head -n1 || true)"
failed=0
for image in "${images[@]}"; do
  hash="$(hash_image "$image")"
  safe="$(printf '%s' "$image" | tr -c 'A-Za-z0-9_.-' '_')"
  base="${safe}-${hash}"
  scan="$OUT_DIR/${base}.trivy.json"
  meta="$OUT_DIR/${base}.meta.json"

  via="trivy-image"
  if ! trivy image --format json "$image" > "$scan" 2>/dev/null; then
    # Fallback for images trivy cannot unpack (nix streamLayeredImage tar
    # quirks): syft reads the image and trivy vulnerability-matches the SBOM.
    rm -f "$scan"
    cdx="$OUT_DIR/${base}.cdx.tmp.json"
    via=""
    for src in "docker:${image}" "registry:${image}"; do
      if syft "$src" -o cyclonedx-json="$cdx" >/dev/null 2>&1 \
         && trivy sbom --format json "$cdx" > "$scan" 2>/dev/null; then
        via="syft-sbom-fallback"
        break
      fi
      rm -f "$scan"
    done
    rm -f "$OUT_DIR/${base}.cdx.tmp.json"
    if [ -z "$via" ]; then
      # Fallback 2: some nix dockerTools layers carry PAX-header entries
      # that the image-layer readers in trivy/syft reject with
      # "archive/tar: invalid tar header" even though `docker export`
      # produces the complete rootfs. Export the container filesystem and
      # scan it with `trivy rootfs` (same vulnerability DB + scanners).
      if command -v docker >/dev/null 2>&1; then
        rootdir="$(mktemp -d "${TMPDIR:-/tmp}/scan-rootfs-XXXXXX")"
        cid="$(docker create "$image" 2>/dev/null || true)"
        if [ -n "$cid" ] && docker export "$cid" | tar -x -C "$rootdir"; then
          if trivy rootfs --format json --scanners vuln "$rootdir" > "$scan" 2>/dev/null; then
            via="trivy-rootfs"
          fi
        fi
        if [ -n "$cid" ]; then docker rm -f "$cid" >/dev/null 2>&1 || true; fi
        # nix store trees extract read-only (0555 dirs) — chmod before rm.
        chmod -R u+w "$rootdir" 2>/dev/null || true
        rm -rf "$rootdir" 2>/dev/null || true
      fi
    fi
    if [ -z "$via" ]; then
      failed=$((failed + 1))
      rm -f "$scan" "$meta"
      echo "scan failed: $image" >&2
      continue
    fi
  fi
  python3 - "$image" "$scan" "$meta" "$trivy_version" "$via" <<'PY'
import json, subprocess, sys
from datetime import datetime, timezone
image, scan, meta, trivy_version, via = sys.argv[1:]
doc = json.load(open(scan))
source = doc.get("Metadata", {}).get("RepoTags") or []
digest = next((d.split("@", 1)[1] for d in doc.get("Metadata", {}).get("RepoDigests") or []
                if "@sha256:" in d), "")
image_id = doc.get("Metadata", {}).get("ImageID", "")
if not source and not digest:
    # trivy rootfs (docker export) carries no image metadata — read it
    # from the local docker image the rootfs was exported from.
    try:
        source = json.loads(subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{json .RepoTags}}", image],
            text=True, stderr=subprocess.DEVNULL).strip() or "[]")
        for ref in json.loads(subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image],
                text=True, stderr=subprocess.DEVNULL).strip() or "[]"):
            if "@sha256:" in ref:
                digest = ref.split("@", 1)[1]
                break
        image_id = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        pass
meta_doc = {
    "schema": 1,
    "image": image,
    "scanned_at": datetime.now(timezone.utc).isoformat(),
    "trivy_version": trivy_version,
    "via": via,
    "source": source,
    # digest of what was ACTUALLY unpacked — check_attested_digests.py fails
    # when the fleet runs another digest under the same floating tag.
    "digest": digest,
    "image_id": image_id,
}
json.dump(meta_doc, open(meta, "w"), indent=2)
PY
    echo "scan: $image -> ${base}.trivy.json (${via})"
done

if [ "$failed" -gt 0 ] && [ "$ALLOW_MISSING" -ne 1 ]; then
  echo "scan-sbom: $failed image(s) failed" >&2
  exit 1
fi
echo "scan-sbom: $OUT_DIR ($((${#images[@]} - failed)) image(s))"
