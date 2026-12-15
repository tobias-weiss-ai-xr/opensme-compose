#!/usr/bin/env python3
"""
check_image_audit.py — unit teeth for scripts/image_security_audit.py.

The audit is the blocking image-security gate (SBOM_BASELINE owner). Two real
defects were found and fixed 2026-12-05 during the daily-check hardening:

  1. pin_status() tested startswith("sha256:") against the full image
     reference. A digest-pinned reference is `repo:tag@sha256:...` — it does
     NOT start with "sha256:", so every digest-pinned image was reported as
     `untagged` (FAIL), and the real mutable-tag exposure was masked. The fix
     detects "@sha256:" anywhere in the reference.

  2. The severity tally read v["Severity"] raw; Trivy also emits findings
     with no Severity key at all (NoSeverity / fix-not-available records),
     which must bucket under UNKNOWN rather than crash or vanish.

These unit checks import the module and exercise the pure functions — no
scan data or stack needed.
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location(
        "image_security_audit", ROOT / "scripts" / "image_security_audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    r = Result("image-audit-units")
    r.header("Layer 0: image_security_audit.py unit teeth")
    try:
        m = _load()
    except Exception as exc:  # noqa: BLE001
        print(f"  {r.C['FAIL']}✗{r.C['NC']} cannot import scripts/image_security_audit.py: {exc}")
        return 1

    # ── pin_status ────────────────────────────────────────────────
    st, ok = m.pin_status("ghcr.io/x/y:1.0@sha256:abcd", [])
    if st == "digest-pinned" and ok == "OK":
        r.ok("pin_status: digest-pinned reference (repo:tag@sha256:…) is "
             "recognised — the startswith('sha256:') bug is gone")
    else:
        r.fail(f"pin_status({st},{ok}): a digest-pinned reference must be "
               "'digest-pinned'/'OK'; the old startswith('sha256:') test "
               "misclassified it as untagged")

    st, ok = m.pin_status("postgres:17.12", [])
    if st == "tagged" and ok == "OK":
        r.ok("pin_status: tag-pinned (immutable tag) is accepted")
    else:
        r.fail(f"pin_status({st},{ok}): an immutable tag must be 'tagged'/'OK'")

    st, ok = m.pin_status("foo:latest", [])
    if st == "mutable-latest" and ok == "FAIL":
        r.ok("pin_status: mutable :latest still FAILs (no regression of the gate)")
    else:
        r.fail(f"pin_status({st},{ok}): :latest must be mutable-latest/FAIL")

    st, ok = m.pin_status("registry.io/ns/app", [])
    if st == "untagged" and ok == "FAIL":
        r.ok("pin_status: bare (untagged) reference FAILs")
    else:
        r.fail(f"pin_status({st},{ok}): untagged must be untagged/FAIL")

    st, ok = m.pin_status("grafana/promtail:3.0.0", ["grafana/promtail:*"])
    if ok == "OK":
        r.ok("pin_status: allowlist match exempts a mutable tag")
    else:
        r.fail(f"pin_status allowlist miss: {st}/{ok}")

    # ── severity_tally normalisation ──────────────────────────────
    tally = m.severity_tally([
        {"Severity": "CRITICAL"}, {"Severity": "HIGH"}, {"Severity": "HIGH"},
        {"Severity": "MEDIUM"}, {"Severity": "LOW"}, {"Severity": "UNKNOWN"},
        {"NoSeverity": True},
    ])
    need = {"CRITICAL": 1, "HIGH": 2, "MEDIUM": 1, "LOW": 1, "UNKNOWN": 2}
    if all(tally.get(k) == v for k, v in need.items()):
        r.ok("severity_tally: canonical 4-level + UNKNOWN/NoSeverity buckets "
             f"sum correctly ({tally})")
    else:
        r.fail(f"severity_tally mis-buckets: {tally}; expected {need}")

    return 0 if r.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
