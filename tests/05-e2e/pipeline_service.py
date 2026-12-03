#!/usr/bin/env python3
"""Runtime journey: pipeline service over HTTP (memory store).

Boots pipeline/app.py on a free port with uvicorn and walks the founder
loop: rubric-valid lead accepted, fudged total rejected over the wire,
contact stored, opportunity created → legal transitions → agent reopen
denied → human reopen allowed. Pure stdlib client.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_state = {"passed": 0, "failures": []}


def check(name, cond, detail=""):
    if cond:
        _state["passed"] += 1
        print(f"PASS {name}")
    else:
        _state["failures"].append(name)
        print(f"FAIL {name}{(': ' + detail) if detail else ''}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def call(base, method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def main() -> int:
    print("Layer 2: pipeline runtime journey (uvicorn, memory store)")
    port = free_port()
    env = {**os.environ, "PORT": str(port), "PYTHONPATH": str(ROOT / "pipeline")}
    proc = subprocess.Popen(
        [sys.executable, "app.py"], cwd=ROOT / "pipeline", env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                code, body = call(base, "GET", "/health")
                if code == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            check("service came up", False, proc.stdout.read(2000).decode(errors="replace"))
            return 1
        check(f"health (rubric {body.get('rubric')}, store {body.get('store')})", True)

        lead = {"scores": {"fit": 4, "region": 3, "size": 5, "evidence": 4, "timing": 2},
                "score": 3.7, "gates": {"b2b": True, "region_reachable": True},
                "sources": [{"url": "https://example.com/r", "verified": True}],
                "org": "acme", "title": "ACME rollout"}
        code, body = call(base, "POST", "/leads", lead)
        check("rubric-valid lead accepted", code == 201 and body["score"] == 3.7)
        code2, body2 = call(base, "POST", "/leads", {**lead, "score": 5.0})
        check("fudged total rejected over the wire",
                code2 == 422 and any(e["field"] == "score" for e in body2["errors"]))
        code, body = call(base, "GET", "/leads")
        check("lead listed once (reject left no state)", len(body["leads"]) == 1)

        code, contact = call(base, "POST", "/contacts", {"email": "p@acme.example"})
        check("contact stored", code == 201 and contact.get("id"))

        code, opp = call(base, "POST", "/opportunities", {"title": "ACME"},
                         headers={"X-Pipeline-Actor": "bot-1", "X-Actor-Kind": "agent"})
        oid = opp["id"]
        check("opportunity starts at stage new", code == 201 and opp["stage"] == "new")
        for step in ("qualified", "meeting", "quote", "won"):
            code, opp = call(base, "POST", f"/opportunities/{oid}/transitions",
                             {"to": step},
                             headers={"X-Pipeline-Actor": "bot-1", "X-Actor-Kind": "agent"})
            check(f"agent transition → {step}", code == 200 and opp["stage"] == step)
        code, _ = call(base, "POST", f"/opportunities/{oid}/transitions", {"to": "new"},
                       headers={"X-Pipeline-Actor": "bot-1", "X-Actor-Kind": "agent"})
        check("agent reopen of terminal stage denied (403)", code == 403)
        code, opp = call(base, "POST", f"/opportunities/{oid}/transitions", {"to": "new"},
                         headers={"X-Pipeline-Actor": "ada", "X-Actor-Kind": "human"})
        check("human reopen allowed, history appended",
                code == 200 and opp["stage"] == "new" and len(opp["history"]) == 5)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    print(f"\n{_state['passed']} passed, {len(_state['failures'])} failed")
    return 0 if not _state["failures"] else 1


if __name__ == "__main__":
    sys.exit(main())
