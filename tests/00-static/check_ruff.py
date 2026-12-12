#!/usr/bin/env python3
"""Ruff gate for the production Python dirs (intercom-broker/, pipeline/,
scripts/, tests/06-live/) using the repo ruff.toml. Skips (rc 0, note) when
no ruff binary is available — CI installs it explicitly."""
import shutil
import subprocess
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent.parent

def find():
    for name in ("ruff",):
        p = shutil.which(name)
        if p:
            return [p]
        local = Path.home() / ".local" / "bin" / name
        if local.exists():
            return [str(local)]
    uvx = shutil.which("uvx")
    if uvx:
        return [uvx, "ruff"]
    return None

def main():
    cmd = find()
    if not cmd:
        print("check_ruff: SKIP (no ruff binary; CI installs it)")
        return 0
    targets = ["intercom-broker", "pipeline", "scripts", "tests/06-live"]
    run = subprocess.run(cmd + ["check"] + targets, cwd=ROOT,
                         capture_output=True, text=True)
    rc, out = run.returncode, run.stdout
    if rc == 0:
        print("check_ruff: production Python dirs clean (E4,E7,E9,F)")
        return 0
    print(out[-2000:])
    print("check_ruff: FAIL")
    return 1

if __name__ == "__main__":
    sys.exit(main())
