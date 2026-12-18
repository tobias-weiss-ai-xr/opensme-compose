#!/usr/bin/env python3
"""
compose_images.py — canonical image inventory for the openSME compose tree.

Emits one TSV row per service image:
    service<TAB>image<TAB>digest<TAB>source

- `image` is the compose-file default image reference (environment defaults
  are expanded, not the caller's environment).
- `digest` is a sha256 digest when the reference contains one, or when a
  local image is available and `--resolve-local` is used (registry identity
  from RepoDigests, falling back to the local image ID for images that were
  built locally and never pushed — e.g. invoiceninja-pg:5, which exists on
  no registry); otherwise "-".
- `source` is `local-build`, `owned`, or `upstream`.

Options:
    --live              fail when a running container's image is not in the
                        canonical inventory
    --resolve-local     ask docker for local image digests
    --json              emit JSON instead of TSV

The script never edits compose files.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("compose_images.py: PyYAML is required (pip install pyyaml)")

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_GLOBS = [
    "docker-compose.yml",
    "idm/*.yml",
    "opencloud/*.yml",
    "mail/*.yml",
    # mailcow is an alternative backend with its own upstream image set;
    # include its pinned submodule compose so SBOM/scan coverage is honest.
    "mail/mailcow-dockerized/docker-compose.yml",
    "services/*.yml",
    "monitoring/*.yml",
    "profiles/*.yml",
]

VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:-([^}]*))?\}")


class ComposeLoader(yaml.SafeLoader):
    pass

def _construct_reset(loader, node):
    return []

def _construct_override(loader, node):
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)

ComposeLoader.add_constructor("!reset", _construct_reset)
ComposeLoader.add_constructor("!override", _construct_override)


def expand_defaults(value: str) -> str:
    """Expand compose `${VAR:-default}` slices using the default, not env."""
    while True:
        m = VAR_RE.search(value)
        if not m:
            return value
        default = m.group(3) if m.group(2) else ""
        value = value[:m.start()] + default + value[m.end():]


def normalize_image(value: str) -> str:
    return expand_defaults(str(value).strip().strip('"').strip("'"))


# Image refs that are declared in the compose tree but CANNOT be pulled or
# built in CI — they get the same "local-build, skipped with a reason" treatment
# so the supply-chain gate records WHY instead of failing on an unresolvable
# ref. Each entry MUST carry its reason in mail/stalwart.yml (or the relevant
# file) next to the image: declaration.
UNPULLABLE_REFS = {
    # upstream publishes NO standalone webadmin image (docker hub org has no
    # webadmin repo, quay is empty, ghcr does not exist, GitHub repo archived —
    # superseded by stalwartlabs/webui static assets, bundled in the server
    # image since v1.2.4). Profile-gated (mail-admin) so a plain compose up
    # never trips over it. See mail/stalwart.yml §stalwart-webadmin.
    "stalwartlabs/webadmin:v1.2.4",
}


def source_for(service: dict, image: str) -> str:
    if service.get("build"):
        return "local-build"
    if image in UNPULLABLE_REFS:
        # documented-unpullable: treated as a local build so CI skips it with a
        # recorded reason instead of dying on an UNAUTHORIZED pull.
        return "local-build"
    if image.startswith("registry.openedusuite.org/openedusuite-nix/") \
       or image.startswith("ghcr.io/tobias-weiss-ai-xr/"):
        return "owned"
    return "upstream"


def _docker_inspect(image: str, fmt: str) -> str:
    """Return the docker inspect formatted value for an image, or "" when the
    image is absent (never raises — resolve-local is best-effort)."""
    try:
        return subprocess.check_output(
            ["docker", "image", "inspect", "--format", fmt, image],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        ).strip()
    except Exception:
        return ""


def image_digest(image: str, resolve_local: bool) -> str:
    if "@sha256:" in image:
        return image.split("@sha256:", 1)[1]
    if not resolve_local:
        return "-"
    out = _docker_inspect(image, "{{json .RepoDigests}}")
    values = json.loads(out) if out else []
    for ref in values:
        if "@sha256:" in ref:
            return ref.split("@sha256:", 1)[1]
    # locally built image: it has a RepoTags entry but no registry identity
    # (RepoDigests is empty), so the local ImageID is the only stable digest.
    # This is what lets a build host / self-hosted CI runner locally RESOLVE
    # a bare local-build like invoiceninja-pg:5 instead of forcing a pull.
    out = _docker_inspect(image, "{{.Id}}")
    if out.startswith("sha256:"):
        return out[len("sha256:"):]
    return "-"


def collect(resolve_local: bool = False) -> list[dict]:
    rows: list[dict] = []
    seen = set()
    for pattern in COMPOSE_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            try:
                doc = yaml.load(path.read_text(), Loader=ComposeLoader)
            except Exception as exc:
                print(f"compose_images: {path}: unparseable ({exc})", file=sys.stderr)
                continue
            services = (doc or {}).get("services") or {}
            if not isinstance(services, dict):
                continue
            for service_name, service in services.items():
                if not isinstance(service, dict) or not service.get("image"):
                    continue
                image = normalize_image(service["image"])
                if not image:
                    continue
                key = (service_name, image)
                if key in seen:
                    continue
                seen.add(key)
                rows.append({
                    "service": service_name,
                    "image": image,
                    "digest": image_digest(image, resolve_local),
                    "source": source_for(service, image),
                    "file": str(path.relative_to(ROOT)),
                })
    rows.sort(key=lambda r: (r["service"], r["image"]))
    return rows


def live_images() -> list[str]:
    try:
        out = subprocess.check_output(
            ["docker", "ps", "--format", "{{.Image}}"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=15,
        )
    except Exception:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def strip_digest(image: str) -> str:
    return image.split("@sha256:", 1)[0]


def _live_allowlist() -> dict[str, str]:
    """scripts/live-gate-allowlist.txt — `image | reason` lines (same format
    as fleet-attest-allowlist.txt). Images here are running on the host but
    deliberately NOT suite supply-chain: build tooling, or legacy containers
    kept alive while their services are decommissioned. Reason mandatory."""
    path = Path(__file__).resolve().parent / "live-gate-allowlist.txt"
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith("#") or "|" not in line:
                continue
            img, _, why = line.partition("|")
            out[img.strip()] = why.strip()
    return out


def live_gate(rows: list[dict]) -> int:
    canonical = {strip_digest(r["image"]) for r in rows}
    live = live_images()
    if not live:
        print("live gate: no running containers; canonical inventory only")
        return 0
    allow = _live_allowlist()
    missing = sorted({strip_digest(i) for i in live if strip_digest(i) not in canonical})
    allowed = [m for m in missing if m in allow]
    missing = [m for m in missing if m not in allow]
    for a in allowed:
        print(f"live gate: allowed non-suite image {a} — {allow[a]}", file=sys.stderr)
    if missing:
        print("live gate: running images not in canonical inventory:", file=sys.stderr)
        for image in missing:
            print(f"  ✗ {image}", file=sys.stderr)
        return 1
    print(f"live gate: {len(live)} running container image(s) all canonical")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="canonical compose image inventory")
    parser.add_argument("--live", action="store_true", help="check running images")
    parser.add_argument("--resolve-local", action="store_true",
                        help="ask docker for local sha256 digests")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    args = parser.parse_args()

    rows = collect(resolve_local=args.resolve_local)
    if not rows:
        print("compose_images: no images found", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"schema": 1, "images": rows}, indent=2))
    else:
        print("service\timage\tdigest\tsource")
        for r in rows:
            print(f'{r["service"]}\t{r["image"]}\t{r["digest"]}\t{r["source"]}')

    if args.live:
        return live_gate(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
