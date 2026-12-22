#!/usr/bin/env python3
"""bump-images.py — P5-4 update train: automated image-bump PR generator.

Renovate-style bump proposals for the pinned compose chain, with the repo's
own honesty rules baked in:

  * scans the SAME compose globs compose_images.py owns (single source of
    truth for what "the image chain" is) and proposes, per pinned image,
    the newest upstream tag that is strictly newer under a conservative
    version ordering — same major by default (`--allow-major` to cross),
    never onto a mutable tag (latest/alpine/stable/… — the no-latest policy);
  * pins every proposal to a DIGEST (`repo:newtag@sha256:…`) so a merged
    bump cannot drift under us; proposals whose digest could not be
    resolved are carried into the PR body under "DO NOT merge yet";
  * emits a `git apply`-able unified patch and a PR body. It NEVER merges,
    pushes, commits, or rewrites the compose chain itself — the only writes
    it can ever do are the two artifact files explicitly passed via
    --write-patch / --write-pr-body, and those refuse to land on any
    *.yml/*.yaml path (a bump proposal that silently overwrites compose
    would be an auto-merge by another name).

Offline-testable by construction: `--selftest` drives the whole pipeline
(scan → plan → patch → PR body → patch round-trip into a parseable compose
tree) against an embedded fixture manifest of current→available refs and
never touches the network. Real upstream checks are opt-in via
`--manifest FILE` (the same fixture format, on disk) or `--upstream` (live
registry API, best-effort per image).

Usage:
    scripts/bump-images.py --selftest
    scripts/bump-images.py                          # scan + report, no writes
    scripts/bump-images.py --manifest bump-manifest.json --json
    scripts/bump-images.py --manifest bump-manifest.json \
        --write-patch /tmp/bump.patch --write-pr-body /tmp/pr.md
    scripts/bump-images.py --upstream --allow-major --service portal

Exit codes: 0 = plan rendered (bumps or a clean chain); 2 = usage /
safety-refusal (no catalog given, bad manifest, rejected artifact sink).
"""
import argparse
import difflib
import json
import re
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from compose_images import COMPOSE_GLOBS, ComposeLoader, expand_defaults, source_for  # noqa: E402

import yaml  # noqa: E402

# ── the never-auto-merge contract ────────────────────────────────────────
# There is deliberately no CLI flag and no code path that can flip this:
# the update train PROPOSES, a human applies (git apply) and rides the
# canary-first flow (scripts/canary-deploy.sh). --selftest pins both facts.
AUTO_MERGE = False
FORBIDDEN_DESTS = {"apply", "merge", "push", "commit"}

# Mutable/moving tags the pin policy already refuses (check_no_latest.py):
# no ordering exists between two "alpine"s, so the train never proposes one.
MUTABLE_TAGS = {
    "latest", "alpine", "stable", "slim", "bookworm", "bullseye", "trixie",
    "edge", "nightly", "main", "master", "dev", "testing", "unstable",
}

DIGEST_MARK = "@sha256:"

_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+){0,3})(?:[-+._][A-Za-z0-9._-]+)?$")


# ── image reference handling ─────────────────────────────────────────────
@dataclass
class ImageRef:
    repo: str
    tag: str
    digest: str  # "sha256:…" or ""


def parse_ref(image: str) -> ImageRef:
    """Split a normalized reference into repo / tag / digest."""
    rest, digest = image, ""
    if DIGEST_MARK in rest:
        rest, _, hexpart = rest.partition(DIGEST_MARK)
        digest = "sha256:" + hexpart
    leaf = rest.rsplit("/", 1)[-1]
    if ":" in leaf:
        repo, _, tag = rest.rpartition(":")
    else:
        repo, tag = rest, ""
    return ImageRef(repo=repo, tag=tag, digest=digest)


def version_key(tag: str) -> tuple[int, ...] | None:
    """Numeric sort key for version-ish tags; None for non-ordered tags."""
    m = _VERSION_RE.match(tag.strip())
    if not m:
        return None
    nums = tuple(int(p) for p in m.group(1).split("."))
    while len(nums) < 4:
        nums = nums + (0,)
    return nums


def is_newer(current: str, candidate: str, allow_major: bool = False) -> bool:
    """Conservative ordering: strictly newer numerics, same major unless
    --allow-major. Equal numerics with a different suffix (`v1.2.3-r0` vs
    `v1.2.3-r1`) are NOT ordered — never proposed."""
    ck, nk = version_key(current), version_key(candidate)
    if ck is None or nk is None:
        return False
    if nk <= ck:
        return False
    if not allow_major and nk[0] != ck[0]:
        return False
    return True


# ── scanning the compose chain (line-addressed, patch-ready) ─────────────
@dataclass
class Row:
    service: str
    image: str        # expanded default reference ("" when env-only)
    raw_line: str     # the `image:` line verbatim (patch fodder)
    path: str         # repo-relative compose file
    line_no: int      # 1-based
    source: str       # local-build | owned | upstream
    note: str = ""


def find_image_line(lines: list[str], service: str) -> tuple[int, str]:
    """Locate the `image:` line of a top-level service block."""
    svc_re = re.compile(r"^  " + re.escape(service) + r":\s*(?:#.*)?$")
    img_re = re.compile(r"^\s+image:\s*(.*)$")
    inside = False
    for idx, line in enumerate(lines, 1):
        if svc_re.match(line):
            inside = True
            continue
        if inside:
            if img_re.match(line):
                return idx, line.rstrip("\n")
            if line.strip() and not line.startswith(" "):
                inside = False  # next top-level key — service block ended
    return 0, ""


def scan_rows(root: Path, only_service: str = "") -> list[Row]:
    """Walk the canonical compose globs under `root` into patch-ready rows."""
    rows: list[Row] = []
    seen: set[tuple[str, str]] = set()
    for pattern in COMPOSE_GLOBS:
        for path in sorted(root.glob(pattern)):
            if not path.is_file():
                continue
            text = path.read_text()
            try:
                doc = yaml.load(text, Loader=ComposeLoader)
            except Exception as exc:
                print(f"bump-images: {path}: unparseable ({exc})", file=sys.stderr)
                continue
            services = (doc or {}).get("services") or {}
            if not isinstance(services, dict):
                continue
            lines = text.splitlines()
            for name, svc in services.items():
                if not isinstance(svc, dict) or "image" not in svc:
                    continue
                if only_service and name != only_service:
                    continue
                image = expand_defaults(str(svc["image"]).strip().strip('"').strip("'"))
                key = (name, image)
                if key in seen:
                    continue
                seen.add(key)
                line_no, raw = find_image_line(lines, name)
                rows.append(Row(
                    service=name,
                    image=image,
                    raw_line=raw,
                    path=str(path.relative_to(root)),
                    line_no=line_no,
                    source=source_for(svc, image),
                ))
    rows.sort(key=lambda r: (r.path, r.line_no))
    return rows


# ── catalogs: where "available upstream" comes from ──────────────────────
class FixtureCatalog:
    """Offline catalog: {current_ref: {available: [tags], digests: {tag: digest}}}.

    Same shape as the `--manifest` JSON file; --selftest builds one in
    memory so the whole pipeline runs with zero network.
    """

    def __init__(self, mapping: dict):
        self.mapping = mapping

    def newer_tags(self, ref: ImageRef) -> list[str]:
        entry = self.mapping.get(f"{ref.repo}:{ref.tag}") or {}
        return list(entry.get("available", []))

    def digest_of(self, ref: ImageRef, tag: str) -> str:
        entry = self.mapping.get(f"{ref.repo}:{ref.tag}") or {}
        return str(entry.get("digests", {}).get(tag, ""))


def load_manifest(path: Path) -> FixtureCatalog:
    """`--manifest` file: {"current": {ref: {available, digests}}} or the bare map."""
    data = json.loads(path.read_text())
    if isinstance(data, dict) and set(data) == {"current"}:
        data = data["current"]
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object of current -> available")
    return FixtureCatalog(data)


DEFAULT_REGISTRY = "registry-1.docker.io"
HUB_AUTH = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:%s:pull"
MANIFEST_ACCEPT = (
    "application/vnd.oci.image.index.v1+json, "
    "application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json, "
    "application/vnd.docker.distribution.manifest.v2+json"
)


def split_registry(repo: str) -> tuple[str, str]:
    first, _, rest = repo.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        return first, rest
    if "/" not in repo:
        return DEFAULT_REGISTRY, "library/" + repo
    return DEFAULT_REGISTRY, repo


class RegistryCatalog:
    """Live registry catalog (opt-in `--upstream`). Best-effort: an image
    whose registry cannot be answered is skipped with a stderr note and its
    digest simply stays unresolved (the PR body then says DO NOT merge)."""

    def __init__(self) -> None:
        self._auth: dict[str, str] = {}
        self._tag_cache: dict[str, list[str]] = {}

    def _bearer(self, registry: str, repo: str) -> str:
        key = registry + "|" + repo
        if key not in self._auth:
            if registry == DEFAULT_REGISTRY:
                url = HUB_AUTH % repo
                with urllib.request.urlopen(url, timeout=20) as resp:
                    self._auth[key] = "Bearer " + str(json.load(resp).get("token", ""))
            else:
                self._auth[key] = ""
        return self._auth[key]

    def _get(self, url: str, auth: str, accept: str = "") -> tuple[int, dict, dict]:
        req = urllib.request.Request(url, headers={"Accept": accept})
        if auth:
            req.add_header("Authorization", auth)
        with urllib.request.urlopen(req, timeout=20) as resp:
            headers = dict(resp.headers)
            body = json.loads(resp.read() or b"{}")
            return resp.status, body, headers

    def newer_tags(self, ref: ImageRef) -> list[str]:
        registry, repo = split_registry(ref.repo)
        cache_key = registry + "|" + repo
        if cache_key not in self._tag_cache:
            try:
                auth = self._bearer(registry, repo)
                _, body, _ = self._get(f"https://{registry}/v2/{repo}/tags/list", auth)
                tags = [t for t in body.get("tags", []) if t]
                tags.sort(key=lambda t: version_key(t) or (0,))
                self._tag_cache[cache_key] = tags
            except Exception as exc:
                print(f"bump-images: {ref.repo}: registry unavailable ({exc})",
                      file=sys.stderr)
                self._tag_cache[cache_key] = []
        return self._tag_cache[cache_key]

    def digest_of(self, ref: ImageRef, tag: str) -> str:
        registry, repo = split_registry(ref.repo)
        try:
            auth = self._bearer(registry, repo)
            _, _, headers = self._get(
                f"https://{registry}/v2/{repo}/manifests/{tag}", auth, MANIFEST_ACCEPT)
        except Exception as exc:
            print(f"bump-images: {ref.repo}:{tag}: digest unresolved ({exc})",
                  file=sys.stderr)
            return ""
        dig = headers.get("Docker-Content-Digest", "")
        return dig if dig.startswith("sha256:") else ""


# ── planning ─────────────────────────────────────────────────────────────
@dataclass
class Bump:
    row: Row
    current: str       # expanded current ref
    new_tag: str
    digest: str        # "" when the catalog could not answer
    new_ref: str       # digest-pinned proposal
    note: str


def digest_pinned(repo: str, tag: str, digest: str) -> tuple[str, str]:
    ref = f"{repo}:{tag}"
    if digest:
        return ref + DIGEST_MARK + digest.split(":", 1)[1], ""
    return ref, "digest unresolved upstream — resolve (--upstream) before merging"


def plan_bumps(rows: list[Row], catalog, allow_major: bool = False,
               include_owned: bool = False) -> tuple[list[Bump], list[Row]]:
    """Pick at most one proposal per image; return (bumps, manual rows)."""
    bumps: list[Bump] = []
    manual: list[Row] = []
    for row in rows:
        if row.source == "local-build":
            continue  # built in-tree: the chain, not a registry, bumps it
        if row.source == "owned" and not include_owned:
            continue
        if not row.image:
            row.note = "image ref is environment-only (${VAR} without default) — bump the .env/manifest"
            manual.append(row)
            continue
        ref = parse_ref(row.image)
        if not ref.tag or ref.tag.lower() in MUTABLE_TAGS:
            continue  # nothing to order — the pin gate already owns this
        for cand in catalog.newer_tags(ref):
            if not is_newer(ref.tag, cand, allow_major):
                continue
            dig = catalog.digest_of(ref, cand)
            new_ref, note = digest_pinned(ref.repo, cand, dig)
            bumps.append(Bump(row=row, current=row.image, new_tag=cand,
                              digest=dig, new_ref=new_ref, note=note))
            break  # first acceptable candidate (ascending) = smallest step
    return bumps, manual


# ── rendering: patch + PR body ───────────────────────────────────────────
def replace_ref_in_line(raw: str, old_ref: str, new_ref: str) -> str | None:
    """Swap the reference inside the verbatim image line (keeps ${VAR:-…}
    wrappers intact). None when the reference is not present verbatim —
    e.g. the effective ref came from an .env override."""
    if old_ref and old_ref in raw:
        return raw.replace(old_ref, new_ref, 1)
    return None


def apply_bump(text: str, bump: Bump) -> str | None:
    """Return the file text with this bump applied, or None when the target
    line drifted (regenerated file, hand edit) — drift is never patched."""
    lines = text.splitlines(keepends=True)
    idx = bump.row.line_no - 1
    if idx < 0 or idx >= len(lines):
        return None
    if lines[idx].strip() != bump.row.raw_line.strip():
        return None
    new_line = replace_ref_in_line(lines[idx], bump.current, bump.new_ref)
    if new_line is None:
        return None
    lines[idx] = new_line
    return "".join(lines)


def render_patch(bumps: list[Bump], root: Path) -> str:
    """`git apply`-able unified diff across the touched compose files."""
    by_file: dict[str, list[Bump]] = {}
    for bump in bumps:
        by_file.setdefault(bump.row.path, []).append(bump)
    chunks: list[str] = []
    for path, group in sorted(by_file.items()):
        old_text = (root / path).read_text()
        new_text = old_text
        for bump in group:
            patched = apply_bump(new_text, bump)
            if patched is None:
                bump.note = "line drifted since scan — NOT patched (re-run before merging)"
                continue
            new_text = patched
        if new_text == old_text:
            continue
        diff = difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile="a/" + path,
            tofile="b/" + path,
        )
        chunks.append("".join(diff))
    return "".join(chunks)


def split_patch_by_file(patch: str) -> dict[str, str]:
    """Split a multi-file unified patch into {target: single-file patch},
    mirroring how `git apply` routes hunks per file."""
    sections: dict[str, list[str]] = {}
    pending: list[str] | None = None
    for line in patch.splitlines(keepends=True):
        if line.startswith("--- "):
            pending = []
        elif line.startswith("+++ "):
            pending = sections.setdefault(line[4:].strip(), [])
        elif pending is not None:
            pending.append(line)
    return {target: "".join(body) for target, body in sections.items()}


def apply_unified_patch(text: str, patch: str) -> str:
    """Minimal unified-diff applier for ONE file's patch section — used ONLY
    by --selftest to prove the emitted patch round-trips into a parseable
    compose tree. Operators use the real `git apply`."""
    plines = patch.splitlines()
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    consumed = 0
    i = 0
    hunk = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")
    while i < len(plines):
        m = hunk.match(plines[i])
        if not m:
            i += 1
            continue
        start = int(m.group(1)) - 1
        while consumed < start and consumed < len(lines):
            out.append(lines[consumed])
            consumed += 1
        i += 1
        while i < len(plines) and not plines[i].startswith("@@"):
            body = plines[i]
            if body.startswith("\\"):
                i += 1
                continue  # "\ No newline at end of file"
            if body.startswith("-"):
                consumed += 1
            elif body.startswith("+"):
                out.append(body[1:] + "\n")
            else:
                out.append(lines[consumed])
                consumed += 1
            i += 1
        continue
    while consumed < len(lines):
        out.append(lines[consumed])
        consumed += 1
    return "".join(out)


def render_pr_body(bumps: list[Bump], manual: list[Row]) -> str:
    lines_out: list[str] = [
        "## Update train (P5-4): automated image bumps",
        "",
        "Generated by `scripts/bump-images.py` — a **proposal only**.",
        "This tool NEVER merges, pushes, commits, or edits the compose chain",
        "by itself: a human reviews the patch, applies it, and rides the",
        "canary-first rollout below.",
        "",
    ]
    if bumps:
        lines_out += [
            "| service | compose file | current | proposed (digest-pinned) |",
            "|---|---|---|---|",
        ]
        for b in bumps:
            lines_out.append(
                f"| {b.row.service} | `{b.row.path}` | `{b.current}` | `{b.new_ref}` |")
        lines_out.append("")
    pending = [b for b in bumps if not b.digest]
    if pending:
        lines_out += ["### Digests still unresolved — DO NOT merge these yet", ""]
        for b in pending:
            lines_out.append(f"- `{b.new_ref}` ({b.row.service}): {b.note}")
        lines_out.append("")
    if manual:
        lines_out += ["### Needs a human (not patchable by the train)", ""]
        for r in manual:
            where = r.path + (f":{r.line_no}" if r.line_no else "")
            lines_out.append(f"- `{where}` service `{r.service}`: "
                             "image ref is environment-only — bump the .env/manifest instead")
        lines_out.append("")
    lines_out += [
        "### Apply",
        "",
        "```sh",
        "git apply bump-images.patch",
        "python3 scripts/compose_images.py        # inventory still canonical",
        "python3 tests/run.py --layer 0           # pin/static gates stay green",
        "```",
        "",
        "### Canary-first rollout (never straight to the fleet)",
        "",
        "```sh",
        "scripts/canary-deploy.sh --all   # pilot host → suite-monitor green gate → fleet",
        "```",
        "",
        "### Roll-forward rollback",
        "",
        "```sh",
        "scripts/canary-deploy.sh --rollback   # tag/commit swap back + restic note",
        "```",
        "",
    ]
    return "\n".join(lines_out) + "\n"


# ── write sinks (the only places this tool may ever write) ───────────────
def guard_sink(path: Path) -> None:
    """Refuse artifact sinks that would amount to editing the chain."""
    if path.suffix in (".yml", ".yaml"):
        raise SystemExit(
            f"bump-images: refusing {path}: a bump artifact must never overwrite "
            "a YAML/compose file — apply the patch deliberately with `git apply`")
    for pattern in COMPOSE_GLOBS:
        if path.match(pattern) or path.match("*/" + pattern):
            raise SystemExit(
                f"bump-images: refusing {path}: inside the compose-chain globs")


def write_sink(path: Path, content: str, label: str) -> None:
    guard_sink(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    print(f"bump-images: wrote {label} -> {path} ({len(content)} bytes)")


# ── CLI ──────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="P5-4 update train: image-bump patch + PR body generator "
                    "(proposals only — never merges)")
    p.add_argument("--manifest", metavar="FILE", type=Path,
                   help="offline catalog JSON: {ref: {available: [tags], "
                        "digests: {tag: sha256:…}}}")
    p.add_argument("--upstream", action="store_true",
                   help="query the registries live (best-effort, network)")
    p.add_argument("--allow-major", action="store_true",
                   help="propose major-version jumps (default: same major only)")
    p.add_argument("--include-owned", action="store_true",
                   help="also plan registry.openedusuite.org / ghcr owned images")
    p.add_argument("--service", metavar="NAME", help="limit the plan to one service")
    p.add_argument("--json", action="store_true", help="machine-readable plan")
    p.add_argument("--write-patch", metavar="FILE", type=Path,
                   help="write the git apply-able patch here (never a compose file)")
    p.add_argument("--write-pr-body", metavar="FILE", type=Path,
                   help="write the PR body markdown here")
    p.add_argument("--selftest", action="store_true",
                   help="offline end-to-end fixture run (no network, no repo writes)")
    return p


def report(rows: list[Row], bumps: list[Bump], manual: list[Row], as_json: bool) -> None:
    if as_json:
        print(json.dumps({
            "schema": 1,
            "scanned": len(rows),
            "bumps": [
                {"service": b.row.service, "file": b.row.path,
                 "current": b.current, "proposed": b.new_ref,
                 "digest": b.digest, "note": b.note}
                for b in bumps
            ],
            "manual": [
                {"service": r.service, "file": r.path, "reason": r.note}
                for r in manual
            ],
        }, indent=2))
        return
    print(f"bump-images: scanned {len(rows)} image ref(s) in the compose chain")
    for b in bumps:
        tail = f"  [{b.note}]" if b.note else ""
        print(f"  ↥ {b.row.path}:{b.row.line_no} {b.row.service}: "
              f"{b.current} -> {b.new_ref}{tail}")
    for r in manual:
        print(f"  ? {r.path}:{r.line_no} {r.service}: {r.note or 'env-driven ref — manual bump'}")
    if not bumps and not manual:
        print("  = chain already at the newest pinned versions (for this catalog)")


def run(args: argparse.Namespace) -> int:
    if args.upstream and args.manifest:
        print("bump-images: choose ONE catalog source (--manifest or --upstream)",
              file=sys.stderr)
        return 2
    if not args.upstream and not args.manifest:
        print("bump-images: no catalog source — pass --manifest FILE (offline) "
              "or --upstream (live)", file=sys.stderr)
        return 2
    catalog: FixtureCatalog | RegistryCatalog = (
        RegistryCatalog() if args.upstream else load_manifest(args.manifest))
    rows = scan_rows(ROOT, only_service=args.service)
    bumps, manual = plan_bumps(rows, catalog,
                               allow_major=args.allow_major,
                               include_owned=args.include_owned)
    report(rows, bumps, manual, args.json)
    if args.write_patch or args.write_pr_body:
        patch = render_patch(bumps, ROOT)
        body = render_pr_body(bumps, manual)
        if args.write_patch:
            if not patch.strip():
                print("bump-images: no patchable bumps — no patch written")
            else:
                write_sink(args.write_patch, patch, "patch")
        if args.write_pr_body:
            write_sink(args.write_pr_body, body, "PR body")
    return 0


# ── selftest (offline, deterministic, no repo writes) ────────────────────
HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64
NGINX_HEX = "9" * 64
NEW_NGINX_HEX = "e" * 64

FIXTURE_COMPOSE = """services:
  db:
    image: ${POSTGRES_IMAGE:-postgres:17.12}
  edge:
    image: traefik:v3.7.13
  cache:
    image: redis:alpine
  static:
    image: nginx:1.27.4@sha256:%s
  mail:
    image: ${MAIL_IMAGE}
  bouncer:
    image: edoburu/pgbouncer:v1.26.1-p0
  owned-app:
    image: ghcr.io/tobias-weiss-ai-xr/opensme-compose/calrs:1.6.0-openSME
""" % NGINX_HEX

FIXTURE_IDM = """services:
  idp:
    image: ghcr.io/zitadel/zitadel:v3.4.0
"""

FIXTURE_MANIFEST = {
    "postgres:17.12": {
        "available": ["19.1", "17.13"],
        "digests": {"17.13": "sha256:" + HEX_A, "19.1": "sha256:" + HEX_B},
    },
    "traefik:v3.7.13": {
        "available": ["v3.8.1"],
        "digests": {"v3.8.1": "sha256:" + HEX_C},
    },
    "nginx:1.27.4": {
        "available": ["1.27.5"],
        "digests": {"1.27.5": "sha256:" + NEW_NGINX_HEX},
    },
    "redis:alpine": {"available": ["alpine"], "digests": {}},
    "edoburu/pgbouncer:v1.26.1-p0": {
        "available": ["v1.25.0"],  # OLDER — must never be proposed
        "digests": {"v1.25.0": "sha256:" + HEX_D},
    },
    "ghcr.io/zitadel/zitadel:v3.4.0": {
        "available": ["v3.5.1"],
        "digests": {"v3.5.1": "sha256:" + HEX_D},
    },
    "ghcr.io/tobias-weiss-ai-xr/opensme-compose/calrs:1.6.0-openSME": {
        "available": ["1.7.0-openSME"],
        "digests": {"1.7.0-openSME": "sha256:" + HEX_A},
    },
}


def build_fixture(root: Path) -> None:
    (root / "idm").mkdir(parents=True, exist_ok=True)
    (root / "docker-compose.yml").write_text(FIXTURE_COMPOSE)
    (root / "idm" / "zitadel.yml").write_text(FIXTURE_IDM)


def selftest() -> int:
    checks = 0

    def ok(cond: bool, what: str) -> None:
        nonlocal checks
        if not cond:
            raise AssertionError("selftest: " + what)
        checks += 1

    def guard_refuses(path: Path) -> bool:
        try:
            guard_sink(path)
        except SystemExit:
            return True
        return False

    # 1. reference + ordering primitives
    ref = parse_ref("postgres:17.12")
    ok(ref.repo == "postgres" and ref.tag == "17.12" and ref.digest == "",
       "parse_ref tag-only")
    ref = parse_ref("nginx:1.27.4@sha256:" + NGINX_HEX)
    ok(ref.digest == "sha256:" + NGINX_HEX and ref.tag == "1.27.4",
       "parse_ref digest-pinned")
    ref = parse_ref("registry.openedusuite.org:5000/team/app:v2.1")
    ok(ref.repo.startswith("registry.openedusuite.org") and ref.tag == "v2.1",
       "parse_ref registry port")
    ok(is_newer("17.12", "17.13"), "minor bump is newer")
    ok(not is_newer("17.12", "19.1"), "major bump refused by default")
    ok(is_newer("17.12", "19.1", allow_major=True), "major bump allowed on flag")
    ok(not is_newer("v1.26.1-p0", "v1.25.0"), "older candidate refused")
    ok(not is_newer("v1.26.1-p0", "v1.26.1-r1"), "suffix-only drift is not ordered")
    ok(is_newer("v1.26.1-p0", "v1.26.2-r0"), "genuine patch bump ordered")
    ok(version_key("alpine") is None, "mutable tag has no ordering")
    ok(version_key("v3.7.13") == (3, 7, 13, 0), "v-prefix versions key")

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        build_fixture(root)

        # 2. scan a synthetic compose tree (the real globs, a fixture root)
        rows = scan_rows(root)
        ok(len(rows) == 8, f"fixture scan found 8 rows, got {len(rows)}")
        db = next(r for r in rows if r.service == "db")
        ok(db.image == "postgres:17.12", "env default expanded in scan")
        ok(db.raw_line.endswith("${POSTGRES_IMAGE:-postgres:17.12}"),
           "raw line keeps the ${VAR:-default} wrapper")
        ok(db.line_no == 3, "line number points at the image line")
        ok(next(r for r in rows if r.service == "owned-app").source == "owned",
           "owned registry prefix classifies as owned")
        ok(next(r for r in rows if r.service == "db").source == "upstream",
           "docker hub image classifies as upstream")

        # 3. planning against the fixture catalog
        catalog = FixtureCatalog(FIXTURE_MANIFEST)
        bumps, manual = plan_bumps(rows, catalog)
        got = {(b.row.service, b.new_tag) for b in bumps}
        ok(("db", "17.13") in got, "smallest acceptable bump chosen for db")
        ok(("edge", "v3.8.1") in got, "bump planned for edge")
        ok(("static", "1.27.5") in got, "digest-pinned ref still gets tag bumps")
        ok(("idp", "v3.5.1") in got, "bump planned in a second compose file")
        ok(not any(s == "cache" for s, _ in got), "mutable tag never proposed")
        ok(not any(s == "bouncer" for s, _ in got), "older candidate never proposed")
        ok(not any(s == "owned-app" for s, _ in got), "owned images need --include-owned")
        ok(any(r.service == "mail" for r in manual), "env-only ref lands in manual")
        pinned = [b for b in bumps if b.row.service in ("db", "edge", "static", "idp")]
        ok(pinned and all(DIGEST_MARK in b.new_ref for b in pinned),
           "every registry-sourced proposal is digest-pinned")
        ok(next(b for b in bumps if b.row.service == "db").digest == "sha256:" + HEX_A,
           "digest travels with the proposal")

        major_bumps, _ = plan_bumps(rows, catalog, allow_major=True)
        ok(any(b.row.service == "db" and b.new_tag == "19.1" for b in major_bumps),
           "--allow-major crosses the major boundary")
        owned_bumps, _ = plan_bumps(rows, catalog, include_owned=True)
        ok(any(b.row.service == "owned-app" and b.new_tag == "1.7.0-openSME"
               for b in owned_bumps), "--include-owned plans owned images")

        # 4. patch: git apply-able, wrapper-preserving, round-trip safe
        patch = render_patch(bumps, root)
        ok(patch.startswith("--- a/docker-compose.yml"), "unified diff headers")
        ok("+++ b/idm/zitadel.yml" in patch, "both files covered by one patch")
        ok("+    image: ${POSTGRES_IMAGE:-postgres:17.13@sha256:" + HEX_A + "}" in patch,
           "patch keeps the ${VAR:-default} wrapper and pins the digest")
        ok("-    image: traefik:v3.7.13" in patch, "verbatim old line removed once")
        sections = split_patch_by_file(patch)
        ok(set(sections) == {"b/docker-compose.yml", "b/idm/zitadel.yml"},
           "patch splits into one section per target file")
        for fpath in sorted(root.rglob("*.yml")):
            rel = "b/" + str(fpath.relative_to(root))
            patched = apply_unified_patch(fpath.read_text(), sections[rel])
            doc = yaml.safe_load(patched)
            ok(isinstance(doc, dict) and "services" in doc,
               f"patched {fpath.name} still parses as compose")
        merged = apply_unified_patch(
            (root / "docker-compose.yml").read_text(), sections["b/docker-compose.yml"])
        ok("postgres:17.13@sha256:" + HEX_A in merged, "db bump survives the round-trip")
        ok("traefik:v3.8.1@sha256:" + HEX_C in merged, "edge bump survives the round-trip")
        ok("nginx:1.27.5@sha256:" + NEW_NGINX_HEX in merged,
           "digest-pinned ref bumped tag AND digest")
        ok("redis:alpine" in merged, "untouched refs stay untouched")

        # 5. drift safety: a moved line is never patched by guesswork
        moved = root / "moved"
        build_fixture(moved)
        mtext = (moved / "docker-compose.yml").read_text().splitlines(keepends=True)
        mtext.insert(0, "# drift: a new line above the services block\n")
        (moved / "docker-compose.yml").write_text("".join(mtext))
        drifted = render_patch(bumps, moved)
        ok("postgres:17.13" not in drifted, "drifted lines are skipped, not guessed")
        ok("zitadel:v3.5.1" in drifted, "undrifted files still patched normally")

        # 6. PR body honesty
        body = render_pr_body(bumps, manual)
        ok("NEVER merges" in body, "PR body states the never-auto-merge contract")
        ok("canary-deploy.sh --all" in body, "PR body prescribes canary-first")
        ok("--rollback" in body and "restic" in body, "PR body prescribes rollback")
        ok("environment-only" in body, "manual follow-ups surfaced")

        # 7. manifest file path == in-memory fixture path
        mpath = root / "manifest.json"
        mpath.write_text(json.dumps({"current": FIXTURE_MANIFEST}))
        cat = load_manifest(mpath)
        ok(cat.digest_of(parse_ref("postgres:17.12"), "17.13") == "sha256:" + HEX_A,
           "manifest file loads into the same catalog shape")

        # 8. write sinks can never land on the compose chain
        ok(guard_refuses(root / "docker-compose.yml"), "sink guard refuses compose root")
        ok(guard_refuses(moved / "idm" / "zitadel.yml"), "sink guard refuses chain yaml")
        ok(guard_refuses(root / "sub" / "nested.yml"), "sink guard refuses any .yml sink")
        ok(not guard_refuses(root / "bump.patch"), "sink guard allows patch artifacts")

    # 9. the never-auto-merge contract is structural
    ok(AUTO_MERGE is False, "AUTO_MERGE is constant False")
    dests = {a.dest for a in build_parser()._actions}
    ok(not (dests & FORBIDDEN_DESTS), "no apply/merge/push/commit flag exists")

    print(f"bump-images: selftest OK — {checks} assertion(s), offline, no repo writes")
    return 0


if __name__ == "__main__":
    _parser = build_parser()
    _args = _parser.parse_args()
    if _args.selftest:
        try:
            _rc = selftest()
        except AssertionError as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(1)
        sys.exit(_rc)
    sys.exit(run(_args))
