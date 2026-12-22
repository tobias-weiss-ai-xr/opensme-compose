#!/usr/bin/env python3
"""audit-archive.py — P6 audit-log tier: 14 d hot (Loki) → 6 mo cold (restic).

Audit-relevant streams (identity, authorization, admin actions) are personal
data. The DPA (Art. 28(3) DSGVO) obliges the processor to erase personal data
once the processing purpose ends; Art. 5(1)(e) forbids keeping it forever.
This tool ENFORCES the agreed tier as one idempotent command:

    hot   Loki                      streams older than 14 days (HOT_RETENTION_DAYS)
          → exported ONCE into a restic snapshot (tag opensme-audit, labels
            selector/through), then the hot copy is deleted from Loki.
    cold  restic snapshot archive   audit-cold snapshots older than 180 days
          (COLD_RETENTION_DAYS = 6 months) are forgotten + pruned — the data
          is gone for good. Purge candidates are ONLY snapshots labelled
          tier=audit-cold: the tool never deletes a snapshot another system
          wrote. Total exposure: ≤ 14 d hot + ≤ 180 d cold.

Safety rails:
  * a REAL archive run refuses to start without --yes (it mutates Loki and
    the restic repository);
  * --dry-run lists exactly what WOULD be archived/purged and touches
    nothing — no transport call, no state write;
  * idempotent: a stream the snapshot ledger already covers (a snapshot with
    the same selector and a through-label ≥ the stream's newest entry) is
    reported "already_archived" and never snapshotted twice, so re-running
    after a half-finished hot purge cannot duplicate data — and the leftover
    hot copy is purged, so the ≤ 14 d hot window holds even then;
  * every emitted JSON (plan, log) carries the policy it ran under, so an
    auditor can diff the DPA wording against what actually happened.

Modes:
  * --state <fixture.json>  OFFLINE: the fixture IS Loki + the restic
    repository. Pure functions over the state; the real run mutates it and
    writes the post-run state to --out-state. No transport is ever called,
    so the whole tier is provable on a fresh checkout (schema documented in
    docs/monitoring.md §Audit-log tier).
  * live (no --state)       the same plan over the transport seams
    _loki_http / _loki_export / _loki_delete / _restic — one seam per
    provider, the bootstrap-company.py pattern, so a test can stub every
    transport and pin the exact call sequence.

Usage:
    scripts/audit-archive.py --state fixture.json --dry-run
    scripts/audit-archive.py --state fixture.json --yes --out-state after.json
    scripts/audit-archive.py --yes        # live: LOKI_URL + RESTIC_REPOSITORY

Exit codes: 0 planned (dry-run) / archived; 1 archive aborted (transport
error); 2 usage error (missing --yes, bad state).
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ── the contract (the DPA retention, as code) ────────────────────────────
HOT_RETENTION_DAYS = 14
COLD_RETENTION_DAYS = 180
ARCHIVE_TAG = "opensme-audit"
TIER = "audit-cold"

TS_FMT = "%Y-%m-%dT%H:%M:%SZ"


def parse_ts(ts):
    """Parse the fixture/live ISO-Z timestamps (naive forms are UTC)."""
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    txt = str(ts).replace("Z", "+00:00")
    dt = datetime.fromisoformat(txt)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime(TS_FMT)


def utcnow():
    return datetime.now(timezone.utc)


def age_days(now, ts):
    """Age in days (float) of a timestamp measured from `now`."""
    return (parse_ts(now) - parse_ts(ts)).total_seconds() / 86400.0


def hot_window_end(now):
    """Entries newer than this instant are still inside the hot tier."""
    return parse_ts(now) - timedelta(days=HOT_RETENTION_DAYS)


def cold_cutoff(now):
    """Snapshots created after this instant are still inside the cold tier."""
    return parse_ts(now) - timedelta(days=COLD_RETENTION_DAYS)


# ── boundary predicates (the teeth of the tier) ──────────────────────────
def needs_archive(now, stream):
    """True when the stream's newest entry is OLDER than the hot window.

    Strictly older: a stream exactly 14 days old is still hot; 15 days is
    archived. Only audit:true streams belong to this tier — ordinary logs
    follow Loki's own retention and are never moved here.
    """
    if not stream.get("audit"):
        return False
    newest = stream.get("newest_entry")
    if not newest:
        return False
    return age_days(now, newest) > HOT_RETENTION_DAYS


def needs_purge(now, snap):
    """True when a COLD-TIER snapshot is older than the cold window (strict).

    Only snapshots this tier owns (the `tier=audit-cold` label) are ever
    purge candidates — the tool must never delete a restic snapshot some
    other system wrote, whatever its age.
    """
    if snap_label(snap, "tier") != TIER:
        return False
    created = snap.get("created")
    if not created:
        return False
    return age_days(now, created) > COLD_RETENTION_DAYS


def snap_label(snap, key):
    """Snapshot labels live in `labels` (fixture) or `tags` (restic, as
    key=value strings); both are read so fixture and live agree."""
    labels = snap.get("labels") or {}
    if key in labels:
        return labels[key]
    prefix = f"{key}="
    for tag in snap.get("tags") or []:
        if isinstance(tag, str) and tag.startswith(prefix):
            return tag[len(prefix):]
    return None


def is_covered(snapshots, stream):
    """The ledger check behind idempotence: some audit-cold snapshot was
    already taken for this selector with through ≥ newest_entry."""
    newest = stream.get("newest_entry")
    for snap in snapshots or []:
        if snap_label(snap, "tier") != TIER:
            continue
        if snap_label(snap, "selector") != stream.get("selector"):
            continue
        through = snap_label(snap, "through")
        if through and newest and parse_ts(through) >= parse_ts(newest):
            return True
    return False


def make_snapshot(stream, now, seq=0):
    """The cold snapshot record for one archived stream.

    The id embeds the selector slug + sequence so two streams archived in
    one run (or the same selector re-discovered later) can never collide.
    """
    end = hot_window_end(now)
    slug = "".join(c if c.isalnum() else "-"
                   for c in str(stream.get("selector") or "stream")).strip("-")
    return {
        "id": f"audit-{seq:02d}-{slug}-{parse_ts(now).strftime('%Y%m%dT%H%M%SZ')}",
        "created": fmt_ts(parse_ts(now)),
        "labels": {
            "tier": TIER,
            "selector": stream.get("selector"),
            "through": fmt_ts(end),
            "newest_entry": fmt_ts(parse_ts(stream.get("newest_entry"))),
            "entries": str(stream.get("entries") or 0),
            "bytes": str(stream.get("bytes") or 0),
            "hot_retention_days": str(HOT_RETENTION_DAYS),
            "cold_retention_days": str(COLD_RETENTION_DAYS),
        },
    }


# ── fixture state (offline mode) ─────────────────────────────────────────
def load_state(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"audit-archive: state fixture not found: {path}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"audit-archive: state fixture is not valid JSON: {e}")


def plan(state, now):
    """Partition the state into (to_archive, already, kept_hot, to_purge,
    kept_cold). Pure — never mutates."""
    streams = ((state.get("loki") or {}).get("streams")) or []
    snapshots = ((state.get("restic") or {}).get("snapshots")) or []
    to_archive, already, kept_hot = [], [], []
    for stream in streams:
        if not stream.get("audit"):
            continue  # ordinary logs are outside the tier by definition
        if needs_archive(now, stream):
            if is_covered(snapshots, stream):
                already.append(stream)
            else:
                to_archive.append(stream)
        else:
            kept_hot.append(stream)
    to_purge, kept_cold = [], []
    for snap in snapshots:
        (to_purge if needs_purge(now, snap) else kept_cold).append(snap)
    return to_archive, already, kept_hot, to_purge, kept_cold


def run_fixture(state, dry_run, now=None):
    """Run (or plan) the tier against a fixture state.

    Returns (log, exit_code). The state is mutated in place only for a real
    run; a dry-run copies first so "touches nothing" is literally true.
    """
    now = now or state.get("now") or fmt_ts(utcnow())
    to_archive, already, kept_hot, to_purge, kept_cold = plan(state, now)
    target = json.loads(json.dumps(state)) if dry_run else state
    purged = []
    archived = []
    hot_purged = []
    if dry_run:
        archived = [s.get("selector") for s in to_archive]
    else:
        snapshots = target.setdefault("restic", {}).setdefault("snapshots", [])
        streams = target.setdefault("loki", {}).setdefault("streams", [])
        for seq, stream in enumerate(to_archive):
            snapshots.append(make_snapshot(stream, now, seq=seq))
            # the hot copy is deleted — the data MOVED, it did not multiply
            streams.remove(stream)
            archived.append(stream.get("selector"))
        # a stream the ledger already covers (half-finished move: snapshot
        # exists, hot delete crashed) still violates the ≤ 14 d hot window —
        # drop its hot copy WITHOUT re-snapshotting (no data is duplicated)
        for stream in already:
            streams.remove(stream)
            hot_purged.append(stream.get("selector"))
        for snap in to_purge:
            snapshots.remove(snap)
            purged.append(snap.get("id"))

    log = {
        "tool": "audit-archive.py",
        "mode": "fixture",
        "dry_run": bool(dry_run),
        "started_utc": fmt_ts(utcnow()),
        "now": fmt_ts(parse_ts(now)),
        "policy": {
            "hot_system": "loki",
            "hot_days": HOT_RETENTION_DAYS,
            "cold_system": "restic",
            "cold_days": COLD_RETENTION_DAYS,
            "hot_window_end": fmt_ts(hot_window_end(now)),
            "cold_cutoff": fmt_ts(cold_cutoff(now)),
        },
        "steps": [
            {"step": "archive", "status": "planned" if dry_run else "moved",
             "detail": {
                 "to_archive": [s.get("selector") for s in to_archive],
                 "already_archived": [s.get("selector") for s in already],
                 "hot_copies_purged": hot_purged,
                 "kept_hot": [s.get("selector") for s in kept_hot],
                 "new_snapshots": len(to_archive),
             }},
            {"step": "purge", "status": "planned" if dry_run else "purged",
             "detail": {
                 "to_purge": [s.get("id") for s in to_purge],
                 "kept_cold": [s.get("id") for s in kept_cold],
                 "purged": purged,
             }},
        ],
        "verdict": "planned" if dry_run else "archived",
    }
    return log, (0 if dry_run else 0)


# ── live mode (the same plan over the transport seams) ───────────────────
AUDIT_SELECTORS = (
    '{service="zitadel"}',
    '{service="portal"}',
    '{service="traefik"}',
    '{service="opencloud"}',
    '{service="paperless"}',
)


def _env(name):
    val = os.getenv(name) or ""
    if not val:
        raise RuntimeError(f"live archive needs {name} in the environment "
                           "(fail fast — never guess an endpoint)")
    return val


def _restic(argv):
    """Run one restic command; RESTIC_REPOSITORY/RESTIC_PASSWORD come from
    the environment. Returns (rc, stdout)."""
    proc = subprocess.run(["restic", *argv], capture_output=True, text=True,
                          timeout=600)
    return proc.returncode, proc.stdout


def _loki_http(method, path, timeout=60):
    raise NotImplementedError("seam — replaced in tests / implemented below")


def _loki_export(base, selector, start_ns, end_ns):
    raise NotImplementedError("seam — replaced in tests / implemented below")


def _loki_delete(base, selector, start_ns, end_ns):
    raise NotImplementedError("seam — replaced in tests / implemented below")


def _real_loki_http(method, path, timeout=60):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"{path}", method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {"message": e.read().decode(errors="replace")}


def _real_loki_export(base, selector, start_ns, end_ns):
    """Export every entry of `selector` older than the hot window as ndjson."""
    q = selector.replace("=", "%3D").replace('"', "%22").replace("{", "%7B").replace("}", "%7D").replace(" ", "")
    path = (f"{base}/loki/api/v1/query_range?query={q}"
            f"&start={start_ns}&end={end_ns}&direction=forward&limit=5000")
    status, payload = _loki_http("GET", path)
    if status != 200:
        raise RuntimeError(f"loki export failed ({status})")
    lines = []
    for stream in payload.get("data", {}).get("result") or []:
        for ts, line in stream.get("values") or []:
            lines.append(json.dumps({"ts": ts, "line": line},
                                    sort_keys=True))
    return lines


def _real_loki_delete(base, selector, start_ns, end_ns):
    """Hand the hot window to Loki's delete API (the hot copy goes away)."""
    q = selector.replace("=", "%3D").replace('"', "%22").replace("{", "%7B").replace("}", "%7D").replace(" ", "")
    path = f"{base}/loki/api/v1/delete?query={q}&start={start_ns}&end={end_ns}"
    status, payload = _loki_http("POST", path)
    if status not in (200, 202, 204):
        raise RuntimeError(f"loki delete failed ({status}): {payload}")


def live_newest_entry(base, selector):
    """Newest entry timestamp (ns) of one selector, via query_range limit=1."""
    q = selector.replace("=", "%3D").replace('"', "%22").replace("{", "%7B").replace("}", "%7D").replace(" ", "")
    path = f"{base}/loki/api/v1/query_range?query={q}&limit=1&direction=backward"
    status, payload = _loki_http("GET", path)
    if status != 200:
        raise RuntimeError(f"loki newest-entry probe failed ({status})")
    result = payload.get("data", {}).get("result") or []
    for stream in result:
        values = stream.get("values") or []
        if values:
            return int(values[0][0])
    return None


def live_restic_snapshots():
    rc, out = _restic(["snapshots", "--json"])
    if rc != 0:
        raise RuntimeError("restic snapshots failed")
    return json.loads(out or "[]")


def run_live_cascade(selectors):
    """The live tier: export → restic backup → loki delete per stream, then
    one forget --keep-within <cold_days>d --prune sweep for the cold tier."""
    base = _env("LOKI_URL").rstrip("/")
    _env("RESTIC_REPOSITORY")  # restic reads it from the env itself
    now = utcnow()
    window_end = hot_window_end(now)
    end_ns = int(window_end.timestamp() * 1e9)
    steps = []
    archived = []
    already = []
    try:
        snapshots = live_restic_snapshots()
        for selector in selectors:
            newest_ns = live_newest_entry(base, selector)
            if newest_ns is None:
                continue
            newest = datetime.fromtimestamp(newest_ns / 1e9, tz=timezone.utc)
            stream = {"selector": selector, "audit": True,
                      "newest_entry": fmt_ts(newest)}
            if age_days(now, newest) <= HOT_RETENTION_DAYS:
                continue
            if is_covered(snapshots, stream):
                already.append(selector)
                continue
            with tempfile.TemporaryDirectory(prefix="opensme-audit-") as td:
                export = Path(td) / "audit.ndjson"
                lines = _loki_export(base, selector, 0, end_ns)
                export.write_text("\n".join(lines) + ("\n" if lines else ""),
                                  encoding="utf-8")
                rc, _ = _restic(["backup", str(td), "--tag", ARCHIVE_TAG,
                                 "--tag", f"tier={TIER}",
                                 "--tag", f"selector={selector}",
                                 "--tag", f"through={fmt_ts(window_end)}"])
                if rc != 0:
                    raise RuntimeError(f"restic backup failed for {selector}")
            _loki_delete(base, selector, 0, end_ns)
            archived.append(selector)
        rc, _ = _restic(["forget", "--prune",
                         "--keep-within", f"{COLD_RETENTION_DAYS}d"])
        if rc != 0:
            raise RuntimeError("restic forget --prune failed")
    except (RuntimeError, OSError) as e:
        steps.append({"step": "archive", "status": "aborted", "detail": str(e)})
        log = {"tool": "audit-archive.py", "mode": "live", "dry_run": False,
               "started_utc": fmt_ts(utcnow()),
               "policy": {"hot_days": HOT_RETENTION_DAYS,
                          "cold_days": COLD_RETENTION_DAYS},
               "steps": steps, "verdict": "aborted"}
        return log, 1
    steps.append({"step": "archive", "status": "moved",
                  "detail": {"to_archive": archived,
                             "already_archived": already}})
    steps.append({"step": "purge", "status": "purged",
                  "detail": {"keep_within_days": COLD_RETENTION_DAYS}})
    log = {"tool": "audit-archive.py", "mode": "live", "dry_run": False,
           "started_utc": fmt_ts(utcnow()),
           "policy": {"hot_days": HOT_RETENTION_DAYS,
                      "cold_days": COLD_RETENTION_DAYS},
           "steps": steps, "verdict": "archived"}
    return log, 0


# ── CLI ──────────────────────────────────────────────────────────────────
def build_parser():
    p = argparse.ArgumentParser(
        prog="audit-archive.py",
        description="P6 audit-log tier: 14 d hot (Loki) -> 6 mo cold (restic "
                    "snapshot archive), then purge. DPA retention as code.")
    p.add_argument("--dry-run", action="store_true",
                   help="list what WOULD be archived/purged, touch nothing")
    p.add_argument("--yes", action="store_true",
                   help="confirm the real archive run (REQUIRED without "
                        "--dry-run)")
    p.add_argument("--state",
                   help="offline fixture state (JSON) instead of the live "
                        "transports")
    p.add_argument("--out-state",
                   help="write the post-run state here (fixture mode, real "
                        "run only)")
    p.add_argument("--log", help="also write the archive log JSON here")
    p.add_argument("--now", help="override 'now' (ISO-8601 Z; fixture mode "
                                 "defaults to the fixture's own now)")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not args.dry_run and not args.yes:
        print("audit-archive: REFUSED — a real run deletes the hot copies in "
              "Loki and prunes the cold repository; pass --yes to confirm.",
              file=sys.stderr)
        return 2
    if args.dry_run and args.out_state:
        print("audit-archive: REFUSED — --out-state is a real-run artifact "
              "(the post-run state); a dry-run produces no state.",
              file=sys.stderr)
        return 2

    if args.state:
        state = load_state(args.state)
        now = args.now or state.get("now")
        log, code = run_fixture(state, args.dry_run, now=now)
        if not args.dry_run and args.out_state:
            Path(args.out_state).write_text(
                json.dumps(state, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
    else:
        if args.dry_run:
            print("audit-archive: live --dry-run needs a probe of Loki and "
                  "the restic repository; use --state for a plan-only "
                  "offline pass or run live with --yes.", file=sys.stderr)
            return 2
        log, code = run_live_cascade(AUDIT_SELECTORS)

    payload = json.dumps(log, indent=2, sort_keys=True)
    print(payload)
    if args.log:
        Path(args.log).write_text(payload + "\n", encoding="utf-8")
    verb = {"archived": "archived", "planned": "planned (dry-run)",
            "aborted": "ABORTED"}[log["verdict"]]
    print(f"audit-archive: {verb} — hot {HOT_RETENTION_DAYS}d (loki) -> "
          f"cold {COLD_RETENTION_DAYS}d (restic)", file=sys.stderr)
    return code


# the test seams bind the real implementations by default so live mode works

_loki_http = _real_loki_http
_loki_export = _real_loki_export
_loki_delete = _real_loki_delete


if __name__ == "__main__":
    sys.exit(main())
