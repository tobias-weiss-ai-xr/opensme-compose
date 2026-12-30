#!/usr/bin/env python3
"""check_ci_host_ports.py - Layer 0 gate for host-port contention in CI.

Every CI job that boots a full Compose stack publishes host :443 through
its edge Traefik. Hosted runners are reused, so a leftover stack (or a
stale Traefik router) from an earlier job on the same VM makes the next
boot die with

    failed to bind host port 0.0.0.0:443/tcp: address already in use

and, when the leftover Traefik wins the port, the new stack's routers are
dropped with "middleware hsts@file does not exist" - which surfaced as a
FALSE "admin UI broken: HTTP 404" (2026-12-30, three consecutive runs).

Serializing the jobs with a shared job-level concurrency group was tried
first and reverted: it cancelled a real journey instead of fixing the
boot. The contract this gate pins is per-job and local:

  1. every stack-booting job has a "Free host :443 from leftovers"
     pre-flight step BEFORE the boot step (remove containers publishing
     443, then fail loudly if the port is still bound), and
  2. every stack-booting job keeps an `if: always()` teardown, so a failed
     journey cannot leave the port held for the next job.

Usage:  python3 tests/00-static/check_ci_host_ports.py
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
PREFLIGHT_MARKER = "Free host :443 from leftovers"


def step_texts(step: dict) -> str:
    return "\n".join(
        str(part) for part in (step.get("run"), step.get("name"), step.get("uses")) if part
    )


def job_steps(job: dict) -> list:
    return [s for s in (job.get("steps") or []) if isinstance(s, dict)]


def main() -> int:
    room = Result("ci-host-ports")
    room.header("Layer 0: CI host-port contention (free :443 before each stack boot)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    stack_jobs = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # a YAML error is caught by the lint gate
            room.fail(f"{path.name} is not valid YAML: {exc}")
            continue
        for job_id, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            text = "\n".join(step_texts(s) for s in job_steps(job))
            if any(marker in text for marker in BOOT_MARKERS):
                stack_jobs.append((path.name, job_id, job))

    check(bool(stack_jobs),
          "at least one CI job boots a full stack (the gate is looking at "
          "the right workflows)")
    check(len(stack_jobs) >= 3,
          f"expected the demo, mail-profile and mailcow journey jobs, found "
          f"{[f'{w}:{j}' for w, j, _ in stack_jobs]}")

    # Serialization: the stack jobs share ONE ref-scoped concurrency group
    # (verified necessary on 2026-12-30: hosted runners packed the SSO and
    # mail jobs onto the VM that already ran the mailcow stack).
    groups = {}
    for name, job_id, job in stack_jobs:
        conc = job.get("concurrency")
        check(isinstance(conc, dict) and bool(conc.get("group")),
              f"{name}:{job_id} boots a Compose stack publishing :443 and "
              "must declare a job-level concurrency group")
        if isinstance(conc, dict):
            check(conc.get("cancel-in-progress") is False,
                  f"{name}:{job_id} must NOT cancel a half-booted stack "
                  "(cancel-in-progress: false) - a cancelled boot leaves "
                  "containers holding the port")
            groups[f"{name}:{job_id}"] = str(conc.get("group"))
    unique_groups = set(groups.values())
    check(len(unique_groups) == 1,
          "every stack-booting job must share ONE concurrency group so the "
          f"journeys serialize (got {sorted(unique_groups)})")
    check(all("${{ github.ref }}" in g for g in unique_groups),
          "the shared group must be ref-scoped, so two branches still run "
          "in parallel")

    for name, job_id, job in stack_jobs:
        steps = job_steps(job)
        texts = [step_texts(s) for s in steps]
        preflight_at = next(
            (i for i, t in enumerate(texts) if PREFLIGHT_MARKER in t), None)
        boot_at = next(
            (i for i, t in enumerate(texts)
             if any(m in t for m in BOOT_MARKERS)), None)
        check(preflight_at is not None,
              f"{name}:{job_id} boots a Compose stack publishing :443 and "
              "needs the 'Free host :443 from leftovers' pre-flight step "
              "(a leftover stack kills the boot with 'address already in use')")
        if preflight_at is not None and boot_at is not None:
            check(preflight_at < boot_at,
                  f"{name}:{job_id} must free :443 BEFORE the boot step")
        body = texts[preflight_at] if preflight_at is not None else ""
        check("publish=443" in body and "docker rm -f" in body,
              f"{name}:{job_id} pre-flight must actually remove containers "
              "publishing :443")
        check("exit 1" in body,
              f"{name}:{job_id} pre-flight must FAIL when :443 cannot be freed "
              "(a silent continue just moves the failure to the boot)")
        teardown = [s for s in steps if str(s.get("if") or "").strip() == "always()"]
        check(bool(teardown),
              f"{name}:{job_id} needs an `if: always()` teardown so a failed "
              "journey cannot leave :443 held for the next job")
        check(any("down" in step_texts(s) for s in teardown),
              f"{name}:{job_id} teardown must actually bring the stack down")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
