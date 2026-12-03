#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""Adopt operator-created agent clients into the broker's agent directory.

Forward-only migration helper for change agentic-founder-stack-v1 (task 3.4):
credentials of pre-existing machine clients are NOT touched; the directory
entries are written straight into the same store the broker reads (redis URL
as configured for the broker, or a JSON lines file for memory deployments
that can be sourced later). Input: TSV `client_id<TAB>name<TAB>scopes,csv`.
"""
import argparse
import json
import os
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tsv", help="client_id<TAB>name<TAB>scopes,csv file ('-' for stdin)")
    ap.add_argument("--redis-url", default=os.environ.get("INTERCOM_BROKER_REDIS_URL", ""))
    ap.add_argument("--out-jsonl", default="", help="also append entries here")
    args = ap.parse_args()

    rows = sys.stdin if args.tsv == "-" else open(args.tsv)
    n = 0
    for line in rows:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            print(f"agents-import: skipping malformed line: {line}", file=sys.stderr)
            continue
        client_id, name = parts[0], parts[1]
        scopes = [s for s in (parts[2].split(",") if len(parts) > 2 else []) if s]
        entry = {
            "client_id": client_id, "name": name,
            "project_id": os.environ.get("INTERCOM_BROKER_AGENT_PROJECT", "agents"),
            "scopes": scopes, "monthly_budget": None, "gateway_key": None,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "created_by": "agents-import", "last_used_at": None, "revoked_at": None,
            "adopted": True,
        }
        if args.out_jsonl:
            with open(args.out_jsonl, "a") as fh:
                fh.write(json.dumps(entry) + "\n")
        if args.redis_url:
            import redis  # only needed for live adoption
            r = redis.Redis.from_url(args.redis_url)
            r.set(f"broker:agent:{client_id}", json.dumps(entry))
        elif not args.out_jsonl:
            print("agents-import: nothing to write (no --redis-url/--out-jsonl)",
                  file=sys.stderr)
            return 2
        n += 1
    print(f"agents-import: adopted {n} agent client(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
