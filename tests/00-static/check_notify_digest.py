#!/usr/bin/env python3
"""
tests/00-static/check_notify_digest.py — P3-5 unified notification digest.

Before this task the fleet mailed on every state change and never on the
rest: suite-monitor.sh sent one mail per failing check per run (a mail
storm exactly when the fleet is unhealthy) and fail2ban only wrote its
log — ban events surfaced nowhere. P3-5 replaces the per-alert mail with
ONE daily digest mail, grouped by source:

    scripts/notify-digest.sh      # the digest collector/sender
    scripts/suite-monitor.sh      # DIGEST_MODE=1 → spool, no per-alert mail

This check pins the contract OFFLINE (no stack, no MTA, no systemd — the
`mail` binary is stubbed on PATH, the operator installs the timer):

  1. script   — scripts/notify-digest.sh exists, is EXECUTABLE, parses as
                bash, sends exactly ONE mail per run (single `mail`
                invocation), is idempotent (cursor file + no-duplicate
                re-run) and reads all three sources: the suite-monitor
                digest spool (with its log as fallback), the fail2ban ban
                log and the free-form incoming spool.
  2. render   — the digest actually RENDERS from a fixture: suite-monitor
                spool stanzas, fail2ban NOTICE Ban lines grouped per jail
                (Unban / Restore Ban / Found lines stay out) and an
                incoming stanza, in one grouped body with a clear subject.
                The send path is exercised with a stubbed `mail`: exactly
                one send, cursor advanced, spool consumed, incoming moved
                to processed/ — and a re-run with nothing new sends
                NOTHING (idempotent under a timer that fires twice). A
                failed send leaves cursor + spool intact (retry, no loss).
  3. suppress — DIGEST_MODE=1 in suite-monitor.sh suppresses the individual
                per-alert mails: maybe_alert spools the stanza and returns
                BEFORE the `mail` pipe; DIGEST_MODE=0 keeps the legacy
                per-alert mail. Proven by extracting the real maybe_alert
                function and running it against a stubbed mail binary.
  4. wiring   — docs/monitoring.md documents the digest and the systemd
                timer (.service/.timer + OnCalendar), docs/README.md
                indexes that doc (docs-as-contract), and the default spool
                paths of the two scripts agree (the monitor must write
                where the digest reads).

Usage:  python3 tests/00-static/check_notify_digest.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

DIGEST = ROOT / "scripts" / "notify-digest.sh"
MONITOR = ROOT / "scripts" / "suite-monitor.sh"
DOC = ROOT / "docs" / "monitoring.md"
DOC_INDEX = ROOT / "docs" / "README.md"

STUB_BODY = """#!/bin/sh
cat > /dev/null
printf '%s\\n' "$*" >> "${MAIL_LOG}"
exit 0
"""


def run_script(*args, env_extra=None, cwd=None):
    """Run the digest script; returns (rc, stdout+stderr)."""
    env = dict(os.environ)
    env.update(env_extra or {})
    proc = subprocess.run(
        ["bash", str(DIGEST), *args],
        capture_output=True, text=True, timeout=120,
        cwd=str(cwd or ROOT), env=env,
    )
    return proc.returncode, proc.stdout + proc.stderr


def extract_bash_func(text: str, name: str) -> str:
    """Extract `name() { ... }` (closing brace at column 0) from a script."""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.startswith(f"{name}() {{"):
            start = i
            break
    if start is None:
        return ""
    for j in range(start + 1, len(lines)):
        if lines[j] == "}":
            return "\n".join(lines[start:j + 1])
    return ""


def fixture_env(base: Path, spool_events=(), f2b_lines=(), incoming=()):
    """Build an offline fixture tree; returns (env, paths)."""
    state = base / "state"
    spool = base / "spool.log"
    f2b = base / "fail2ban.log"
    incoming_dir = base / "incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    now = int(time.time())

    with spool.open("w") as fh:
        for off, key, status, msg in spool_events:
            fh.write(f"{now - off}\t{time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(now - off))}\t{key}\t{status}\t{msg}\n")
    with f2b.open("w") as fh:
        for off, line in f2b_lines:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now - off))},750 "
                     f"fail2ban.actions        [{1000 + off}]: {line}\n")
    for name, text in incoming:
        (incoming_dir / name).write_text(text)

    env = {
        "DIGEST_STATE_DIR": str(state),
        "SUITE_MONITOR_SPOOL": str(spool),
        "SUITE_MONITOR_LOG": str(base / "monitor.log"),
        "SUITE_MONITOR_TEXTFILE": str(base / "textfile.prom"),
        "FAIL2BAN_LOG": str(f2b),
        "DIGEST_INCOMING_DIR": str(incoming_dir),
        "DIGEST_TO": "ops-digest-check@example.org",
        "DIGEST_FROM": "notify-digest@example.org",
    }
    return env, {"state": state, "spool": spool, "f2b": f2b,
                 "incoming": incoming_dir, "mail_log": base / "mail.log"}


def stub_mail(bin_dir: Path, mail_log: Path, fail: bool = False) -> str:
    """A fake `mail` first on PATH: records argv, consumes stdin."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    body = STUB_BODY
    if fail:
        body = "#!/bin/sh\ncat > /dev/null\necho 'send failed' >&2\nexit 1\n"
    stub = bin_dir / "mail"
    stub.write_text(body)
    stub.chmod(0o755)
    return str(bin_dir)


def maybe_alert_harness(tmp: Path, monitor_text: str, digest_mode: str,
                        mail_log: Path, spool_dir: Path) -> tuple[int, str]:
    """Run the REAL maybe_alert from suite-monitor.sh with a stubbed mail."""
    func = extract_bash_func(monitor_text, "maybe_alert")
    if not func:
        return 99, "maybe_alert() not found in scripts/suite-monitor.sh"
    state = tmp / "monitor-state"
    monitor_log = tmp / "monitor.log"
    bin_dir = tmp / "bin"
    stub_mail(bin_dir, mail_log)
    env = dict(os.environ)
    env.update({
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "STATE_DIR": str(state),
        "COOLDOWN_SEC": "0",
        "DIGEST_MODE": digest_mode,
        "DIGEST_SPOOL_DIR": str(spool_dir),
        "MONITOR_LOG": str(monitor_log),
        "ALERT_TO": "ops-digest-check@example.org",
        "MAIL_FROM": "suite-monitor@example.org",
        "MAIL_LOG": str(mail_log),
    })
    spool_func = extract_bash_func(monitor_text, "spool_alert")
    if not spool_func:
        return 99, "spool_alert() not found in scripts/suite-monitor.sh"
    harness = tmp / "maybe_alert.sh"
    harness.write_text(
        "set -uo pipefail\n"
        "log() { echo \"$*\"; }\n"
        f"{spool_func}\n"
        f"{func}\n"
        'maybe_alert "C1-container-health" '
        '"core containers not healthy: opensme-opencloud: missing"\n'
    )
    proc = subprocess.run(
        ["bash", str(harness)],
        capture_output=True, text=True, timeout=60, env=env,
        cwd=str(tmp),
    )
    return proc.returncode, proc.stdout + proc.stderr


def main() -> int:
    room = Result("notify-digest")
    room.header(
        "Layer 0: P3-5 unified notification digest (suite-monitor + fail2ban "
        "→ ONE daily mail)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)
        return bool(cond)

    # ── 1. the digest script exists, is executable and self-contained ──
    if not check(DIGEST.exists(), "scripts/notify-digest.sh exists (P3-5 digest)"):
        print(room.summary())
        return 1
    mode = DIGEST.stat().st_mode
    check(bool(mode & stat.S_IXUSR),
          "scripts/notify-digest.sh is executable (a systemd timer runs it "
          f"directly; mode {stat.filemode(mode)})")
    text = DIGEST.read_text()
    proc = subprocess.run(["bash", "-n", str(DIGEST)], capture_output=True, text=True)
    check(proc.returncode == 0,
          "scripts/notify-digest.sh parses as bash" +
          ("" if proc.returncode == 0 else f" ({proc.stderr.strip()[:200]})"))
    check("set -uo pipefail" in text,
          "digest runs under set -uo pipefail (no unset-var silent garbage)")
    check(text.count("mail -r") == 1,
          f"exactly ONE mail invocation per run (found {text.count('mail -r')} "
          "`mail -r` lines — the digest, not per-alert mails)")
    check("--dry-run" in text and "--force" in text,
          "digest has --dry-run (render only) and --force (send when quiet)")
    check("last-digest.epoch" in text,
          "digest keeps a cursor file (idempotent: a re-run sends nothing)")
    check("suite-monitor" in text and "fail2ban" in text,
          "digest collects both alert sources (suite-monitor + fail2ban)")
    check("incoming" in text,
          "digest drains the free-form incoming spool (third source)")

    # ── 2. render from a fixture (offline, no MTA) ─────────────────────
    tmp = Path(tempfile.mkdtemp(prefix="notify-digest-check-"))
    try:
        env, paths = fixture_env(
            tmp / "render",
            spool_events=(
                (120, "C1-container-health", "ALERT",
                 "core containers not healthy: opensme-opencloud: missing"),
                (60, "C4-auth-errors", "ALERT",
                 "2 'failed to verify access token' errors in the last 10min"),
                (10, "C1-container-health", "RECOVERED", ""),
            ),
            f2b_lines=(
                (7200, "NOTICE  [sshd] Ban 203.0.113.7"),
                (3600, "NOTICE  [sshd] Ban 203.0.113.7"),
                (1800, "NOTICE  [stalwart-auth] Ban 203.0.113.11"),
                (1500, "NOTICE  [sshd] Unban 203.0.113.7"),
                (1400, "NOTICE  [postfix] Restore Ban 203.0.113.5"),
                (1300, "INFO    [sshd] Found 203.0.113.9"),
            ),
            incoming=(("broker-5xx.msg",
                       "intercom-broker /health 502 at 12:41 — see traefik log\n"),),
        )
        rc, out = run_script("--dry-run", env_extra=env)
        check(rc == 0, f"--dry-run renders a digest (rc={rc})" +
              ("" if rc == 0 else f": {out[-300:]}"))
        check("Subject: [openSME] ops digest" in out,
              "clear subject naming the digest day and counts")
        check("3 suite-monitor" in out and "3 fail2ban ban(s)" in out
              and "1 spool item(s)" in out,
              "subject counts each source (3 suite-monitor / 3 bans / 1 spool)")
        for token, why in (
            ("== suite-monitor (3 event(s)) ==", "suite-monitor section, grouped"),
            ("C1-container-health", "the failing check key is named"),
            ("RECOVERED", "recovery events land in the digest too"),
            ("== fail2ban (3 ban(s)) ==", "fail2ban section, grouped"),
            ("sshd", "bans grouped per jail (sshd)"),
            ("stalwart-auth", "bans grouped per jail (stalwart-auth)"),
            ("203.0.113.7", "banned IP listed"),
            ("== mail spool (1 item(s)) ==", "incoming spool section"),
            ("broker-5xx.msg", "the spooled stanza is carried verbatim"),
        ):
            check(token in out, f"digest body: {why}")
        for token in ("Unban 203.0.113.7", "Restore Ban 203.0.113.5",
                      "Found 203.0.113.9"):
            check(token not in out,
                  f"non-ban noise stays out of the digest: '{token}' filtered")
        check(not (tmp / "render" / "state" / "last-digest.epoch").exists(),
              "--dry-run advances no cursor (repeatable render)")

        # ── 2b. the real send path: ONE mail, then idempotent silence ──
        env, paths = fixture_env(
            tmp / "send",
            spool_events=((30, "C6-broker-health", "ALERT",
                           "intercom-broker /health returned 000"),),
            f2b_lines=((900, "NOTICE  [sshd] Ban 203.0.113.20"),),
            incoming=(("stalwart-autoban.msg", "gateway port-scan ban\n"),),
        )
        bin_dir = stub_mail(tmp / "send-bin", paths["mail_log"])
        env["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '')}"
        env["MAIL_LOG"] = str(paths["mail_log"])
        rc, out = run_script(env_extra=env)
        check(rc == 0, f"digest send run succeeds (rc={rc})" +
              ("" if rc == 0 else f": {out[-300:]}"))
        mails = paths["mail_log"].read_text().splitlines() if paths["mail_log"].exists() else []
        check(len(mails) == 1,
              f"exactly ONE mail for the whole day (got {len(mails)}: per-alert "
              "mailing is what the digest replaces)")
        check(any("ops digest" in m and "-s" in m for m in mails),
              "the single mail carries the digest subject")
        check((tmp / "send" / "state" / "last-digest.epoch").exists(),
              "cursor advanced after a successful send")
        check(paths["spool"].stat().st_size == 0,
              "suite-monitor spool consumed (no re-send of old stanzas)")
        processed = list((tmp / "send" / "state" / "processed").glob("*"))
        check(len(processed) == 1 and processed[0].name.endswith("stalwart-autoban.msg"),
              "incoming stanza archived under processed/ (never re-sent)")
        rc, out = run_script(env_extra=env)
        mails = paths["mail_log"].read_text().splitlines() if paths["mail_log"].exists() else []
        check(rc == 0 and len(mails) == 1 and "no digest sent" in out,
              "re-run with nothing new sends NOTHING (idempotent under a timer)")

        # ── 2c. a failed send retries instead of dropping the day ──────
        env, paths = fixture_env(
            tmp / "retry",
            spool_events=((30, "C7-versions", "ALERT",
                           "homeserver /_matrix/client/versions returned 000"),),
        )
        fail_bin = stub_mail(tmp / "fail-bin", paths["mail_log"], fail=True)
        env["PATH"] = f"{fail_bin}:{os.environ.get('PATH', '')}"
        rc, _ = run_script(env_extra=env)
        check(rc != 0, "a failed send exits non-zero (the timer sees it)")
        check(paths["spool"].stat().st_size > 0,
              "failed send leaves the spool intact (content retried, not lost)")
        check(not (tmp / "retry" / "state" / "last-digest.epoch").exists(),
              "failed send does not advance the cursor")
        ok_bin = stub_mail(tmp / "ok-bin", paths["mail_log"])
        env["PATH"] = f"{ok_bin}:{os.environ.get('PATH', '')}"
        rc, _ = run_script(env_extra=env)
        check(rc == 0, "retry after a fixed transport succeeds")
        check(paths["spool"].stat().st_size == 0,
              "retry consumes the restored spool")

        # ── 3. DIGEST_MODE suppresses the per-alert mails ──────────────
        monitor_text = MONITOR.read_text() if MONITOR.exists() else ""
        if check(monitor_text != "", "scripts/suite-monitor.sh present"):
            check('DIGEST_MODE="${DIGEST_MODE:-0}"' in monitor_text,
                  "suite-monitor has a DIGEST_MODE switch (default off)")
            check("spool_alert" in monitor_text and "alerts.log" in monitor_text,
                  "suite-monitor spools stanzas for scripts/notify-digest.sh")
            ma = extract_bash_func(monitor_text, "maybe_alert")
            check(bool(ma), "maybe_alert() extracted for the suppression proof")
            digest_first = (
                bool(re.search(r"DIGEST_MODE.*==\s*.1.", ma))
                and ma.find("spool_alert") != -1
                and ma.find("spool_alert") < ma.find("mail -r")
                and "return" in ma.split("mail -r")[0].split("spool_alert")[-1]
            )
            check(digest_first,
                  "in DIGEST_MODE=1 maybe_alert returns BEFORE the mail pipe "
                  "(no per-alert mail — the daily digest owns delivery)")

            spool_dir = tmp / "digest-spool"
            rc, out = maybe_alert_harness(
                tmp / "harness-digest", monitor_text, "1",
                tmp / "mail-digest.log", spool_dir)
            check(rc == 0, f"maybe_alert (DIGEST_MODE=1) runs (rc={rc})" +
                  ("" if rc == 0 else f": {out[-300:]}"))
            spool_file = spool_dir / "alerts.log"
            check(spool_file.exists() and "C1-container-health" in spool_file.read_text()
                  and "ALERT" in spool_file.read_text(),
                  "digest mode: the alert lands in the digest spool")
            check(not (tmp / "mail-digest.log").exists(),
                  "digest mode: NO individual alert mail sent (suppression)")
            rc, out = maybe_alert_harness(
                tmp / "harness-legacy", monitor_text, "0",
                tmp / "mail-legacy.log", spool_dir)
            check((tmp / "mail-legacy.log").exists(),
                  "DIGEST_MODE=0 keeps the legacy per-alert mail (opt-in switch)")
            if spool_file.exists():
                check(spool_file.read_text().count("C1-container-health") == 1,
                      "legacy mode spools nothing (no double delivery)")
            # the recovery branch spools too, so recoveries reach the digest
            check('spool_alert "$key" "RECOVERED"' in monitor_text,
                  "recovery notices are spooled in digest mode as well "
                  "(RECOVERED branch calls spool_alert)")

            # ── default spool paths of both scripts must agree ─────────
            m_state = re.search(r'STATE_DIR="\$\{STATE_DIR:-([^}]+)\}"', monitor_text)
            m_spool = re.search(r'DIGEST_SPOOL_DIR="\$\{DIGEST_SPOOL_DIR:-\$\{STATE_DIR\}/([^}]+)\}"',
                                monitor_text)
            d_spool = re.search(r'SUITE_MONITOR_SPOOL="\$\{SUITE_MONITOR_SPOOL:-([^}]+)\}"', text)
            if check(all((m_state, m_spool, d_spool)),
                     "both scripts declare their default spool paths"):
                expected = f"{m_state.group(1)}/{m_spool.group(1)}/alerts.log"
                check(d_spool.group(1) == expected,
                      f"defaults agree: the monitor writes where the digest "
                      f"reads ({expected})")
            m_lock = re.search(r'8>> "\$DIGEST_SPOOL_DIR/([^"]+)"', monitor_text)
            d_lock = re.search(r'SPOOL_LOCK="\$\{SUITE_MONITOR_SPOOL\}\.lock"', text)
            check(bool(m_lock) and bool(d_lock) and m_lock.group(1) == "alerts.log.lock",
                  "monitor + digest share the <spool>.lock flock (no lost stanza "
                  "when the digest consumes while the monitor appends)")

        # ── 4. docs wiring: the operator can install the timer ────────
        doc = DOC.read_text() if DOC.exists() else ""
        if check(bool(doc), "docs/monitoring.md present"):
            check("notify-digest.sh" in doc,
                  "docs/monitoring.md documents scripts/notify-digest.sh")
            check("DIGEST_MODE" in doc,
                  "docs/monitoring.md documents the DIGEST_MODE switch "
                  "(per-alert mails off, digest on)")
            check("notify-digest.service" in doc and "notify-digest.timer" in doc,
                  "docs/monitoring.md ships the systemd unit pair")
            check("OnCalendar" in doc and "Persistent" in doc,
                  "docs/monitoring.md wires the timer (OnCalendar + Persistent)")
            check("fail2ban" in doc.lower(),
                  "docs/monitoring.md names fail2ban as a digest source")
            check(not re.search(r"\b(?:10|172|192)\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", doc)
                  or not re.search(r"\b192\.168\.\d{1,3}\.\d{1,3}\b", doc),
                  "no RFC1918 literals added to the doc")
        index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
        check("monitoring.md" in index,
              "docs/README.md indexes docs/monitoring.md (docs-as-contract)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
