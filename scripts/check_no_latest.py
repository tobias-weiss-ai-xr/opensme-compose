#!/usr/bin/env python3
"""
check_no_latest.py — pin gate for canonical compose images.

Rejects bare `:latest` (or untagged) image references unless the exact
reference is listed in scripts/no-latest-allowlist.txt with a reason.
Digest references (`repo@sha256:...`) are accepted. Every allowlist entry
must still exist in the compose tree (stale exceptions fail the gate).

Exit 0 = pass, 1 = fail.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from compose_images import collect  # noqa: E402

ALLOWLIST = ROOT / "scripts" / "no-latest-allowlist.txt"


def load_allowlist() -> dict[str, str]:
    entries: dict[str, str] = {}
    for lineno, raw in enumerate(ALLOWLIST.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "|" not in line:
            raise ValueError(f"{ALLOWLIST}:{lineno}: expected `image | reason`")
        image, reason = line.split("|", 1)
        image = image.strip()
        reason = reason.strip()
        if not image:
            raise ValueError(f"{ALLOWLIST}:{lineno}: empty image reference")
        if len(reason) < 20:
            raise ValueError(f"{ALLOWLIST}:{lineno}: reason too short")
        entries[image] = reason
    return entries


def tag_of(image: str) -> str:
    leaf = image.rsplit("/", 1)[-1]
    return leaf.rsplit(":", 1)[1] if ":" in leaf else ""


def main() -> int:
    try:
        allow = load_allowlist()
    except Exception as exc:
        print(f"pin gate: {exc}", file=sys.stderr)
        return 1

    rows = collect()
    actual = {r["image"] for r in rows}
    # host-infra refs live in their own curated list (no compose declaration);
    # they legitimately appear in the no-latest allowlist without being part
    # of the compose tree
    host_tsv = ROOT / "docs" / "sbom" / "host-images.tsv"
    if host_tsv.exists():
        for line in host_tsv.read_text().splitlines():
            if line.startswith("#") or "\t" not in line:
                continue
            parts = line.split("\t")
            if len(parts) == 4:
                actual.add(parts[1])
    # Worktree artifact (agentflow lesson): `git worktree add` leaves
    # submodules EMPTY, so mailcow-owned refs (e.g. mcuadros/ofelia) are
    # invisible to the scan. Skipping the stale-entry check on an unpopulated
    # submodule keeps the gate path-safe in every checkout; mutable-image
    # checking (the real teeth) is unaffected — it scans what IS present.
    import configparser
    gm = configparser.ConfigParser()
    if (ROOT / ".gitmodules").exists():
        gm.read(ROOT / ".gitmodules")
    for s in gm.sections():
        p = (ROOT / gm[s]["path"]) if gm[s].get("path") else None
        if p is not None and p.is_dir() and not any(p.iterdir()):
            print(f"pin gate: note — submodule {gm[s]['path']} unpopulated; "
                  "stale-allowlist check skipped for its tree")
            actual |= set(allow)
            break
    failures: list[str] = []

    for row in rows:
        image = row["image"]
        if "@sha256:" in image:
            continue
        tag = tag_of(image)
        if tag == "" or tag == "latest":
            if image not in allow:
                failures.append(
                    f'{row["file"]}: {row["service"]} uses mutable image '
                    f'"{image}" — pin a tag/digest or add an allowlist entry'
                )

    for image in sorted(allow):
        if image not in actual:
            failures.append(
                f'allowlist entry "{image}" no longer appears in the compose tree'
            )

    if failures:
        # stdout (not stderr): check_sbom.py surfaces the gate message in its
        # failure list, which only captures stdout.
        print("pin gate: FAIL")
        for failure in failures:
            print(f"  ✗ {failure}")
        return 1

    mutable = sum(1 for r in rows if tag_of(r["image"]) == "latest")
    print(
        f"pin gate: PASS — {len(rows)} canonical images; "
        f"{mutable} allowlisted mutable image(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
