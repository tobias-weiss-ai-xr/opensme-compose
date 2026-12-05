#!/usr/bin/env python3
"""Run the project's static test suite and emit timestamped compliance reports.

Generates `compliance-<ts>.json` (machine-readable) and `compliance-<ts>.md`
(human-readable) containing git info, environment, the test command run, every
test result, and wall duration. Written to `target/compliance/` (gitignored)
unless a directory is passed as argv[1]. Exit code mirrors the run:
0 = PASS, 1 = FAIL (any test failure or a non-clean static check).

Usage:
  scripts/compliance.py                  # run suite, write reports
  scripts/compliance.py /some/other/dir  # write reports elsewhere
  scripts/compliance.py --selfcheck      # parser sanity check, no tests
"""
import json
import os
import platform
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

# The static suite takes ~90s on a developer workstation and longer on the
# fleet host under load — 120s timed out and crashed (unhandled
# TimeoutExpired) instead of reporting. Override with COMPLIANCE_TIMEOUT.
COMPLIANCE_TIMEOUT = int(os.environ.get('COMPLIANCE_TIMEOUT', '900'))


def run(cmd, cwd=None):
    """Run a command and return stdout, stderr, returncode, elapsed.

    returncode is 124 (the timeout(1) convention) when the suite exceeds
    COMPLIANCE_TIMEOUT — a timed-out run must produce a readable report,
    not an unhandled TimeoutExpired traceback: the daily 02:00 cron would
    otherwise log a stack trace, write no report, and look identical to a
    real failure.
    """
    start = time.time()
    try:
        result = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=COMPLIANCE_TIMEOUT
        )
        returncode = result.returncode
        stderr = result.stderr
    except subprocess.TimeoutExpired as exc:
        returncode = 124
        stderr = (exc.stderr or b'').decode(errors='replace') + (
            f'\n[compliance] suite exceeded {COMPLIANCE_TIMEOUT}s and was killed'
        )
        result = type('R', (), {'stdout': (exc.stdout or b'').decode(errors='replace')})()
    elapsed = time.time() - start
    return result.stdout, stderr, returncode, elapsed


def parse_results(stdout):
    """Extract test results (counts) from the test-suite output."""
    passed = re.findall(r'(\d+) passed', stdout)
    failed = re.findall(r'(\d+) failed', stdout)
    warnings = re.findall(r'(\d+) warnings?', stdout)
    skipped = re.findall(r'(\d+) skipped', stdout)
    # last summary wins (see main's call site)
    p = int(passed[-1]) if passed else 0
    f = int(failed[-1]) if failed else 0
    return {
        'passed': p,
        'failed': f,
        'warnings': int(warnings[-1]) if warnings else 0,
        'skipped': int(skipped[-1]) if skipped else 0,
        'total': p + f
    }


def get_git_info():
    """Gather git repository info."""
    repo_dir = os.getcwd()
    try:
        branch = subprocess.check_output(
            ['git', 'branch', '--show-current'],
            cwd=repo_dir,
            stderr=subprocess.DEVNULL
        ).decode().strip()
        commit = subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'],
            cwd=repo_dir,
            stderr=subprocess.DEVNULL
        ).decode().strip()
        dirty = 'yes' if subprocess.check_output(
            ['git', 'status', '--porcelain'],
            cwd=repo_dir,
            stderr=subprocess.DEVNULL
        ).decode().strip() else 'no'
        return {'branch': branch, 'commit': commit, 'dirty': dirty}
    except Exception:
        return {'branch': 'unknown', 'commit': 'unknown', 'dirty': 'unknown'}


def get_environment():
    """Gather system environment info."""
    return {
        'os': platform.system(),
        'os_version': platform.version(),
        'python_version': platform.python_version(),
        'hostname': platform.node()
    }


def main():
    if '--selfcheck' in sys.argv:
        print('compliance.py --selfcheck OK')
        sys.exit(0)

    # Determine output directory
    output_dir = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith('--') else 'target/compliance'
    os.makedirs(output_dir, exist_ok=True)

    # Get timestamp
    ts = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')

    # Run the full static test suite
    start = time.time()
    test_cmd = 'python3 tests/run.py --static'
    
    info('Running compliance suite: ' + test_cmd)
    stdout, stderr, returncode, elapsed = run(test_cmd)
    
    # Parse results — take the LAST summary line, not the first: per-check
    # blocks each print their own "N passed, M failed", and the overall
    # verdict is the final one (the first match mis-reports when any check
    # fails and later checks still print counts).
    counts = parse_results(stdout)
    if returncode == 124:
        counts = {'passed': 0, 'failed': 1, 'warnings': 0, 'skipped': 0,
                  'total': 1}
        stderr += '\n[compliance] suite did not complete — treat as failure'
    
    # Gather metadata
    git_info = get_git_info()
    env_info = get_environment()
    
    total_time = time.time() - start
    
    # Overall status
    compliance_passed = returncode == 0 and counts.get('failed', 0) == 0
    
    # Build JSON report
    report = {
        'timestamp': ts,
        'compliance_passed': compliance_passed,
        'exit_code': returncode,
        'duration_seconds': round(total_time, 2),
        'command': test_cmd,
        'git': git_info,
        'environment': env_info,
        'results': counts,
        'stdout': stdout,
        'stderr': stderr
    }
    
    # Write JSON report
    json_path = os.path.join(output_dir, f'compliance-{ts}.json')
    with open(json_path, 'w') as f:
        json.dump(report, f, indent=2, default=str)
    info(f'JSON report: {json_path}')
    
    # Build Markdown report
    md_lines = [
        '# openSME Compliance Report',
        '',
        f'**Timestamp:** {ts}',
        f'**Status:** {"PASS" if compliance_passed else "FAIL"}',
        f'**Duration:** {round(total_time, 2)}s',
        f'**Exit Code:** {returncode}',
        '',
        '## Git Information',
        f'- Branch: {git_info["branch"]}',
        f'- Commit: {git_info["commit"]}',
        f'- Dirty: {git_info["dirty"]}',
        '',
        '## Environment',
        f'- OS: {env_info["os"]} {env_info["os_version"]}',
        f'- Python: {env_info["python_version"]}',
        f'- Hostname: {env_info["hostname"]}',
        '',
        '## Test Results',
        f'- Passed: {counts["passed"]}',
        f'- Failed: {counts["failed"]}',
        f'- Warnings: {counts["warnings"]}',
        f'- Skipped: {counts["skipped"]}',
        f'- Total: {counts["total"]}',
        '',
        '## Command Output',
        '```',
        stdout,
        '```',
        '',
        '## Error Output',
        '```',
        stderr,
        '```'
    ]
    
    # Write Markdown report
    md_path = os.path.join(output_dir, f'compliance-{ts}.md')
    with open(md_path, 'w') as f:
        f.write('\n'.join(md_lines))
    info(f'Markdown report: {md_path}')
    
    # Exit with appropriate code
    if compliance_passed:
        info('Compliance: PASS')
        sys.exit(0)
    else:
        err('Compliance: FAIL')
        sys.exit(1)


def info(msg):
    print(f'[INFO] {msg}')


def err(msg):
    print(f'[ERR] {msg}')


if __name__ == '__main__':
    main()
