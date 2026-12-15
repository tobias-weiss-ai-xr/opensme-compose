#!/usr/bin/env python3
"""
check_compliance_report.py — regression teeth for scripts/compliance.py.

compliance.py drives the daily 02:00 host cron (`make compliance`) and writes
timestamped PASS/FAIL reports. Two real defects were found and fixed 2026-12-05:

  1. parse_results() used re.search (the FIRST "N passed" match). Every test
     block prints its own count, so the report recorded the FIRST block
     (e.g. 34 passed) instead of the suite total (55). A daily report that
     under-reports what actually ran hides a regression.

  2. run() had subprocess.run(timeout=120) with NO TimeoutExpired handling. The
     suite takes ~90s, so any slower host (load) crashed with an unhandled
     traceback, wrote NO report, and exited ambiguously — indistinguishable
     from a real failure.

Both are pure/static here: we import compliance.py and unit-test the functions,
so no stack or full-suite run is needed.
"""
import importlib.util
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _load_compliance():
    spec = importlib.util.spec_from_file_location(
        "compliance", ROOT / "scripts" / "compliance.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    r = Result("compliance-report")
    r.header("Layer 0: compliance.py report contract")
    try:
        c = _load_compliance()
    except Exception as exc:  # noqa: BLE001
        print(f"  {r.C['FAIL']}✗{r.C['NC']} cannot import scripts/compliance.py: {exc}")
        return 1 if r.summary() else 1

    # 1) parse_results must take the LAST summary line, not the first.
    #    A realistic multi-block suite output: per-check lines then a Total.
    multi = (
        "── Layer 0: Static validation ──\n"
        "  yaml-lint: 34 passed, 0 failed, 1 skipped (35 total) PASS\n"
        "── Layer 1: Spec compliance ──\n"
        "  spec-validation: 282 passed, 0 failed (285 total) PASS\n"
        "  Total: 55 passed, 0 failed\n"
    )
    counts = c.parse_results(multi)
    if counts["failed"] == 0 and counts["passed"] == 55:
        r.ok(f"parse_results reads the LAST summary (passed={counts['passed']}, "
             f"failed={counts['failed']}) — the suite Total, not the first block")
    else:
        r.fail(f"parse_results mis-reported the suite: passed={counts['passed']} "
               f"failed={counts['failed']} — must take the LAST 'N passed / M "
               "failed' summary (the Total, 55), not the first block (34)")

    # specifically: a FIRST block that passes but a LATER total that fails must
    # surface the failure.
    regressed = (
        "  yaml-lint: 34 passed, 0 failed (35 total) PASS\n"
        "  Total: 54 passed, 1 failed\n"
    )
    rc = c.parse_results(regressed)
    if rc["failed"] >= 1:
        r.ok("a later failing Total is not masked by an earlier passing block")
    else:
        r.fail(f"regression masked: parse_results({regressed!r}) -> {rc}; "
               "a 1-failed Total must report failed>=1")

    # 2) run() must convert a timeout into a clean rc-124, not a traceback.
    orig = getattr(c, "COMPLIANCE_TIMEOUT", None)
    try:
        c.COMPLIANCE_TIMEOUT = 1  # seconds — short enough to force the path
        try:
            out, err, code, _el = c.run("sleep 3", cwd=str(ROOT))
        except BaseException as exc:  # noqa: BLE001
            r.fail(f"run() raised on timeout instead of returning: "
                   f"{type(exc).__name__}: {exc}")
        else:
            if code == 124 and "timeout" in (err or "").lower() or "exceeded" in (err or "").lower():
                r.ok("run() returns rc=124 + a readable note on timeout "
                     "(no unhandled TimeoutExpired traceback)")
            else:
                r.fail(f"run() timeout not surfaced as rc=124: code={code} "
                       f"err={(err or '')[:80]!r}")
    finally:
        if orig is not None:
            c.COMPLIANCE_TIMEOUT = orig

    return 0 if r.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
