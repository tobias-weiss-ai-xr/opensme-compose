#!/usr/bin/env python3
"""check_ci_concurrency.py - Layer 0 gate for host-port contention in CI.

Two CI jobs boot a FULL Compose stack whose edge Traefik publishes host
:443: the mail-profile journey in ci.yml and the mailcow delivery round
trip in mailcow.yml. Hosted runners occasionally place two jobs on the same
VM, and the loser dies with

    failed to bind host port 0.0.0.0:443/tcp: address already in use

(seen 2026-12-30 on three consecutive runs, plus a "middleware hsts@file
does not exist" router storm when the OTHER stack's Traefik won the port).

The fix is a SHARED job-level concurrency group, so both journeys serialize
across workflows. This gate pins it:

  1. every job that boots a demo/full stack (a step running
     scripts/ci-boot-demo.sh, scripts/demo-live.sh or a compose `up`)
     declares a job-level concurrency group with cancel-in-progress false
     (cancelling a half-booted stack leaves containers holding the port);
  2. the mail-profile and mailcow jobs declare the SAME group name, so the
     serialization is real and not two independent groups that never meet.

Usage:  python3 tests/00-static/check_ci_concurrency.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result  # noqa: E402

import yaml  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

# A step that boots a real stack (not a unit-test-only job).
BOOT_MARKERS = (
    "ci-boot-demo.sh",
    "demo-live.sh",
    "docker compose up",
    "scripts/demo.sh",
)


def job_commands(job: dict) -> str:
    parts = []
    for step in job.get("steps") or []:
        parts.append(str(step.get("run") or ""))
    return "\n".join(parts)


def main() -> int:
    room = Result("ci-concurrency")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)
    room.header("Layer 0: CI host-port contention (shared stack boots serialize)")

    stack_jobs = []  # (workflow file, job id, job dict)
    for path in sorted(WORKFLOWS.glob("*.yml")):
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # a YAML error is caught by the lint gate
            room.fail(f"{path.name} is not valid YAML: {exc}")
            continue
        for job_id, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            if any(marker in job_commands(job) for marker in BOOT_MARKERS):
                stack_jobs.append((path.name, job_id, job))

    check(bool(stack_jobs),
               "at least one CI job boots a full stack (the gate is looking "
               "at the right workflows)")
    groups = {}
    for name, job_id, job in stack_jobs:
        conc = job.get("concurrency")
        check(isinstance(conc, dict) and bool(conc.get("group")),
                   f"{name}:{job_id} boots a Compose stack and must declare a "
                   "job-level concurrency group (host :443 cannot be shared)")
        if isinstance(conc, dict):
            check(conc.get("cancel-in-progress") is False,
                       f"{name}:{job_id} must NOT cancel a half-booted stack "
                       "(cancel-in-progress: false) - a cancelled boot leaves "
                       "containers holding the port")
            groups[f"{name}:{job_id}"] = str(conc.get("group"))

    mail_profile = groups.get("ci.yml:mail")
    mailcow = groups.get("mailcow.yml:mailcow")
    check(bool(mail_profile) and mail_profile == mailcow,
               "the mail-profile and mailcow journeys must share ONE group "
               f"(got {mail_profile!r} vs {mailcow!r})")
    check(bool(mail_profile) and "${{ github.ref }}" in mail_profile,
               "the shared group must be ref-scoped, so two branches still "
               "run in parallel")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
