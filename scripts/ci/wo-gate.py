#!/usr/bin/env python3
"""Static acceptance gates for the Collabora -> World-Office campaign.

Offline (stdlib + PyYAML), path-safe from any git worktree: resolve all paths
against process.cwd(). Used as af acceptance gates via:

    python3 scripts/ci/wo-gate.py <subcommand> <path> [args]

Subcommands:
  absent <path> <regex>            file must NOT contain regex (any line)
  contains <path> <regex>          file must contain regex
  svc <path> <service>             compose service must exist
       [--env KEY[=SUBSTR]] ...    service.environment has KEY (value contains
                                   SUBSTR when given; boolean-style values ok)
       [--key-value KEY=SUBSTR] ... service top-level key KEY has a scalar
                                   value that contains SUBSTR (substring
                                   match, e.g. network_mode=service:stalwart)
       [--requires key,key]        service has these top-level keys
       [--absent key,key]          service must NOT have these keys
Exit 0 = gate passed; exit 2 with a reason = gate failed.
"""
import re
import sys

try:
    import yaml
except ImportError:  # pragma: no cover
    print("gate error: PyYAML not available", file=sys.stderr)
    sys.exit(2)


def fail(msg: str):
    print(f"gate FAILED: {msg}", file=sys.stderr)
    sys.exit(2)


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError as exc:
        fail(f"cannot read {path}: {exc}")


def pop_kv(args):
    envs, keyvals, requires, absent = [], [], [], []
    i = 0
    while i < len(args):
        if args[i] == "--env":
            envs.append(args[i + 1])
            i += 2
        elif args[i] == "--key-value":
            keyvals.append(args[i + 1])
            i += 2
        elif args[i] == "--requires":
            requires = args[i + 1].split(",")
            i += 2
        elif args[i] == "--absent":
            absent = args[i + 1].split(",")
            i += 2
        else:
            i += 1
    return envs, keyvals, requires, absent


def main(argv):
    if len(argv) < 3:
        fail("usage: wo-gate.py <absent|contains|svc> <path> [...]")
    cmd, path = argv[1], argv[2]

    if cmd == "absent":
        rx = re.compile(argv[3])
        hits = [n for n, line in enumerate(read_text(path).splitlines(), 1)
                if rx.search(line)]
        if hits:
            fail(f"{path}: forbidden pattern {argv[3]!r} found at lines {hits[:5]}")
        print(f"gate ok: {path} free of {argv[3]!r}")
        return 0

    if cmd == "contains":
        rx = re.compile(argv[3])
        if not rx.search(read_text(path)):
            fail(f"{path}: required pattern {argv[3]!r} not found")
        print(f"gate ok: {path} contains {argv[3]!r}")
        return 0

    if cmd == "svc":
        doc = yaml.safe_load(read_text(path)) or {}
        services = doc.get("services") or {}
        svc = services.get(argv[3])
        if svc is None:
            fail(f"{path}: service '{argv[3]}' missing (have: {sorted(services)})")
        envs, keyvals, requires, absent = pop_kv(argv[4:])
        env = svc.get("environment") or {}
        for req in requires:
            if req not in svc:
                fail(f"{path}: service '{argv[3]}' missing key '{req}'")
        for req in absent:
            if req in svc:
                fail(f"{path}: service '{argv[3]}' must not have key '{req}'")
        for spec in envs:
            key, _, sub = spec.partition("=")
            if isinstance(env, list):  # list-style environment
                val = next((e for e in env if e.split("=", 1)[0] == key), None)
                val = val.split("=", 1)[1] if val and "=" in val else None
            else:
                val = env.get(key)
            if val is None:
                fail(f"{path}: service '{argv[3]}' env missing '{key}'")
            if sub and sub not in str(val):
                fail(f"{path}: service '{argv[3]}' env {key}={val!r} "
                     f"does not contain {sub!r}")
        for spec in keyvals:
            key, _, sub = spec.partition("=")
            val = svc.get(key)
            if val is None:
                fail(f"{path}: service '{argv[3]}' missing key '{key}' "
                     f"(wanted value containing {sub!r})")
            if not isinstance(val, (str, int, float, bool)):
                fail(f"{path}: service '{argv[3]}' key '{key}' is not a "
                     f"scalar value: {val!r}")
            if sub and sub not in str(val):
                fail(f"{path}: service '{argv[3]}' key '{key}'={val!r} "
                     f"does not contain {sub!r}")
        print(f"gate ok: {path} service '{argv[3]}' shape verified")
        return 0

    fail(f"unknown subcommand {cmd!r}")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
