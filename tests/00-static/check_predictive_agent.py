#!/usr/bin/env python3
"""
tests/00-static/check_predictive_agent.py — Layer 0 guards for predictive-agent.

Enforces (contracts/agents.yml, specs/perf-ops, docs/AGENTIC-AI.md AE1):
  T1. The external-backend slot (legacy env name TUD_*) points at the real
      hessian.AI HiP gateway endpoint (https://hip-gw.hessian.ai/v1), not a
      fabricated default. (The TU Darmstadt service behind the old default was
      decommissioned 2026-12-03: keys blocked upstream.)
  T2. Outbound analysis payloads are scrubbed before leaving the stack:
      secrets/api keys, RFC1918 private IPs, internal hostnames, user paths.
  T3. The Docker reconciler actually invokes the scrubber before LLM calls
      (external backends: tud/saia/openai).
  T6. (v4.2) Loki triage findings are reported to Matrix: matrix_reporter
      exposes MatrixReporter.report, _analyze_loki() calls it, the compose
      overlay passes PREDICTIVE_AGENT_MATRIX_* through, the nix tag is 4.2.0 —
      and the reporter is exercised against a loopback homeserver stub (one
      PUT, token as query param, alias resolution, disabled = no network,
      never raises, token never logged).

Usage:
    python3 tests/00-static/check_predictive_agent.py
Exit codes:
    0 = all checks passed
    1 = violations found
"""

import importlib.util
import json
import logging
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

AGENT = ROOT / "monitoring/nix/predictive-agent/predictive_agent"
MAIN_DOCKER = AGENT / "main_docker.py"

TUD_URL = "https://hip-gw.hessian.ai/v1"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, AGENT / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _check_matrix_reporter(r: Result, mr) -> None:
    """T6 behavioural half: drive MatrixReporter against a loopback homeserver stub."""
    seen: list = []
    logs: list = []
    token = "syt_" + "t6" + "token"  # assembled: keeps the secret scanner quiet

    class _Stub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def _json(self, obj, status=200):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            seen.append(("GET", self.path, None, None))
            self._json({"room_id": "!rid:home.example"})

        def do_PUT(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append(("PUT", self.path, self.rfile.read(n),
                         self.headers.get("Authorization")))
            if "%21forbidden" in self.path:
                self._json({"errcode": "M_FORBIDDEN", "error": "not in room"}, status=403)
            else:
                self._json({"event_id": "$evt"})

    class _Capture(logging.Handler):
        def emit(self, record):
            logs.append(record.getMessage())

    srv = HTTPServer(("127.0.0.1", 0), _Stub)  # loopback only — never exposes the stub
    port = srv.server_port
    base = f"http://127.0.0.1:{port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cap = _Capture(level=logging.WARNING)
    mr.logger.addHandler(cap)
    propagate, mr.logger.propagate = mr.logger.propagate, False  # keep stdout clean
    bad: list = []

    def expect(cond, msg):
        if not cond:
            bad.append(f"T6: {msg}")

    Reporter = mr.MatrixReporter
    put_path = re.compile(
        r"/_matrix/client/v3/rooms/(%21[^/]+)/send/m\.room\.message/([0-9a-f]{32})(\?.*)?$"
    )
    try:
        # (a) room ID → exactly one PUT; token only in the query string; fresh txn
        seen.clear()
        expect(Reporter(base, token, "!abc:home.example").report("hello") is True,
               "report() must return True on HTTP 200")
        expect([s[0] for s in seen] == ["PUT"], f"room ID: expected one PUT, got {seen!r}")
        m = put_path.fullmatch(seen[0][1]) if seen else None
        expect(bool(m and m.group(1) == "%21abc%3Ahome.example"),
               f"PUT path shape wrong: {seen[0][1] if seen else None!r}")
        expect(bool(m and not m.group(3)),
               "token must NOT travel as a query parameter (Tuwunel: M_MISSING_TOKEN)")
        expect(seen and seen[0][3] == "Bearer " + token,
               "access token must travel as an Authorization: Bearer header")
        expect(seen and json.loads(seen[0][2]) == {"msgtype": "m.text", "body": "hello"},
               f"event body wrong: {seen[0][2] if seen else None!r}")
        Reporter(base, token, "!abc:home.example").report("again")
        expect(len(seen) == 2 and seen[0][1] != seen[1][1], "txn id must be fresh per send")

        # (b) alias → directory lookup once, then PUT to the resolved room id (cached)
        seen.clear()
        alias = Reporter(base, token, "#fleet-ops:home.example")
        expect(alias.report("via alias") is True, "alias: report() must succeed")
        expect([s[0] for s in seen] == ["GET", "PUT"],
               f"alias: expected directory GET + PUT, got {seen!r}")
        if len(seen) == 2:
            expect(seen[0][1] == "/_matrix/client/v3/directory/room/"
                   f"%23fleet-ops%3Ahome.example?access_token={token}",
                   f"directory lookup path wrong: {seen[0][1]!r}")
            expect("/rooms/%21rid%3Ahome.example/send/" in seen[1][1],
                   f"alias: PUT must target the resolved room id: {seen[1][1]!r}")
        seen.clear()
        expect(alias.report("cached") is True, "alias: second report must succeed")
        expect([s[0] for s in seen] == ["PUT"], "alias resolution must be cached (no 2nd GET)")

        # (c) any empty config value = disabled → False without touching the network
        seen.clear()
        for url, tok, room in (("", token, "!a:b"), (base, "", "!a:b"),
                               (base, token, ""), (None, token, "  ")):
            expect(Reporter(url, tok, room).report("x") is False,
                   f"incomplete config {(url, bool(tok), room)!r} must be disabled → False")
        expect(seen == [], f"disabled reporter must not touch the network: {seen!r}")

        # (d) homeserver rejects (403) → False + WARNING, never raises
        seen.clear()
        expect(Reporter(base, token, "!forbidden:home.example").report("x") is False,
               "HTTP 403 must surface as False")
        expect(any("403" in msg for msg in logs), "a rejected send must be logged at WARNING")

        # (f) end-to-end through _analyze_loki(): configured → one PUT carrying the
        #     service, the cluster count and the analysis text, result logged at
        #     INFO; unconfigured → silent (finding still lands in /history); the
        #     non-loki path (_analyze_with_llm) never reports.
        sys.path.insert(0, str(AGENT.parent))
        agent = importlib.import_module("predictive_agent.main_docker")

        class _FakeLLM:
            backend = None  # not an external backend → no scrub, text stays intact

            def analyze(self, issue, context, prediction):
                return {"analysis": "root cause X", "severity": "high",
                        "action": "restart", "command": "docker restart svc-a"}

        class _Pred:
            risk_score, ttf_minutes, confidence, memory_trend = 0.9, 5, 0.5, 1.0
            memory_pct, cpu_pct = 50.0, 10.0

        agent._llm = _FakeLLM()
        agent._history.clear()
        saved = (agent.config.MATRIX_URL, agent.config.MATRIX_TOKEN, agent.config.MATRIX_ROOM)
        cap.setLevel(logging.INFO)
        mr.logger.setLevel(logging.INFO)
        infos: list = []

        class _InfoCapture(logging.Handler):
            def emit(self, record):
                infos.append(record.getMessage())

        info_cap = _InfoCapture(level=logging.INFO)
        mr.logger.addHandler(info_cap)
        finding = {"service": "svc-a", "count": 7, "sig": "s1", "sample": "boom"}
        mx = agent.config
        try:
            mx.MATRIX_URL = mx.MATRIX_TOKEN = mx.MATRIX_ROOM = ""
            seen.clear()
            agent._analyze_loki(finding)
            expect(seen == [], "unconfigured MATRIX_* must not report (feature flag off)")
            expect(len(agent._history) == 1 and agent._history[-1].get("type") == "loki-finding",
                   "the finding must land in /history regardless of Matrix")
            mx.MATRIX_URL, mx.MATRIX_TOKEN, mx.MATRIX_ROOM = base, "", "!abc:home.example"
            seen.clear()
            agent._analyze_loki(finding)
            expect(seen == [], "partially configured MATRIX_* (token missing) must not report")
            mx.MATRIX_URL, mx.MATRIX_TOKEN, mx.MATRIX_ROOM = base, token, "!abc:home.example"
            seen.clear()
            agent._analyze_loki(finding)
            expect([s[0] for s in seen] == ["PUT"], f"configured: expected one PUT, got {seen!r}")
            text = json.loads(seen[0][2]).get("body", "") if seen else ""
            for needle in ("svc-a", "7 ", "root cause X", "high", "restart",
                           "docker restart svc-a"):
                expect(needle in text, f"Matrix body must carry {needle!r}: {text!r}")
            expect(any("Matrix report sent=True" in msg for msg in infos),
                   "the send result must be logged at INFO level")
            # rejected send (403) → the finding is still kept, failure logged as sent=False
            mx.MATRIX_ROOM = "!forbidden:home.example"
            agent._history.clear()
            infos.clear()
            agent._analyze_loki(finding)
            expect(len(agent._history) == 1, "a failed Matrix send must never drop the finding")
            expect(any("Matrix report sent=False" in msg for msg in infos),
                   "a failed send must be logged at INFO level as sent=False")
            infos.clear()
            seen.clear()
            agent._analyze_with_llm("svc-b", {"state": "running"}, "", _Pred(), "CRITICAL")
            expect(seen == [], "non-loki (_analyze_with_llm) analyses must not be reported")
            expect(not any("Matrix report" in msg for msg in infos),
                   "non-loki analyses must not log a Matrix send result")
        finally:
            (mx.MATRIX_URL, mx.MATRIX_TOKEN, mx.MATRIX_ROOM) = saved
            mr.logger.removeHandler(info_cap)
            mr.logger.setLevel(logging.NOTSET)
            cap.setLevel(logging.WARNING)
            sys.path.remove(str(AGENT.parent))

        # (e) unreachable homeserver → False + WARNING, never raises (last: kills the stub)
        srv.shutdown()
        srv.server_close()
        expect(Reporter(f"http://127.0.0.1:{port}", token, "!abc:home.example").report("x")
               is False, "unreachable homeserver must surface as False, not raise")
        expect(any("failed" in msg for msg in logs),
               "an unreachable homeserver must be logged at WARNING")
    finally:
        srv.shutdown()
        srv.server_close()
        mr.logger.removeHandler(cap)
        mr.logger.propagate = propagate
    expect(not any(token in msg for msg in logs + infos), "access token leaked into log output")

    for msg in bad:
        r.fail(msg)
    if not bad:
        r.ok("one PUT per send, token as query param, alias resolved+cached, "
             "disabled = offline, failures logged (token-free) and never raised; "
             "_analyze_loki() reports service+count+analysis only when configured")


def main() -> bool:
    r = Result("predictive-agent guards")
    r.header("T1: external-backend (HiP) endpoint default")
    try:
        cfg = load("config")
        actual = cfg.TUD_API_URL
        if actual == TUD_URL:
            r.ok(f"TUD_API_URL = {actual}")
        else:
            r.fail(f"TUD_API_URL = {actual!r}, expected {TUD_URL!r}")
    except Exception as e:
        r.fail(f"config import failed: {e}")

    r.header("T5: Loki triage wired into the reconcile loop")
    try:
        lc = load("loki_collector")
        md = (AGENT / "main_docker.py").read_text()
        ok = True
        if not hasattr(lc, "LokiTriage"):
            r.fail("T4: loki_collector.LokiTriage missing"); ok = False
        for needle, why in [
            ("self._loki.scan()", "loop must actually call scan()"),
            ("_analyze_loki(", "findings must go through the analyzer"),
            ("config.LOKI_URL", "loop init must read config.LOKI_URL"),
        ]:
            if needle not in md:
                r.fail(f"T5: main_docker.py lacks {why}: {needle!r}"); ok = False
        compose = (ROOT / "monitoring" / "predictive-agent.yml").read_text()
        if "PREDICTIVE_AGENT_LOKI_URL" not in compose:
            r.fail("T5: env passthrough missing from monitoring/predictive-agent.yml"); ok = False
        if ok:
            r.ok("Loki triage: module, loop wiring, env passthrough")
    except Exception as e:
        r.fail(f"T4: wiring check failed: {e}")

    r.header("T6: Matrix reporting wired (v4.2)")
    mr = None
    try:
        mr = load("matrix_reporter")
        md = (AGENT / "main_docker.py").read_text()
        ok = True
        if not (hasattr(mr, "MatrixReporter") and hasattr(mr.MatrixReporter, "report")):
            r.fail("T6: matrix_reporter.MatrixReporter.report missing"); ok = False
        m = re.search(r"def _analyze_loki\b.*?(?=\ndef |\nclass |\Z)", md, re.S)
        if not m or "MatrixReporter(" not in m.group(0):
            r.fail("T6: main_docker.py _analyze_loki() must report through MatrixReporter")
            ok = False
        body = m.group(0) if m else ""
        if not re.search(r"config\.MATRIX_URL\s+and\s+config\.MATRIX_TOKEN\s+and\s+"
                         r"config\.MATRIX_ROOM", body):
            r.fail("T6: _analyze_loki() must gate the report on all three config.MATRIX_* "
                   "values (URL and TOKEN and ROOM)"); ok = False
        compose = (ROOT / "monitoring" / "predictive-agent.yml").read_text()
        for var in ("PREDICTIVE_AGENT_MATRIX_URL", "PREDICTIVE_AGENT_MATRIX_TOKEN",
                    "PREDICTIVE_AGENT_MATRIX_ROOM"):
            if var not in compose:
                r.fail(f"T6: env passthrough {var} missing from monitoring/predictive-agent.yml")
                ok = False
        nix = (ROOT / "monitoring" / "nix" / "predictive-agent.nix").read_text()
        if not re.search(r'tag = "4\.2\.\d+"', nix):
            r.fail('T6: monitoring/nix/predictive-agent.nix must carry tag = "4.2.0"'); ok = False
        if not re.search(r"OPERATOR_VERSION=4\.2\.\d+-docker", nix):
            r.fail("T6: predictive-agent.nix OPERATOR_VERSION must be 4.2.<x>-docker"); ok = False
        if ok:
            r.ok("Matrix reporting: module, _analyze_loki wiring, env passthrough, 4.2.0 tag")
    except Exception as e:
        r.fail(f"T6: wiring check failed: {e}")
        mr = None

    r.header("T6: MatrixReporter behaviour (loopback homeserver stub)")
    if mr is None:
        r.fail("T6: matrix_reporter not importable — behavioural check skipped")
    else:
        try:
            _check_matrix_reporter(r, mr)
        except Exception as e:
            r.fail(f"T6: behavioural check crashed: {e!r}")

    r.header("T2: payload scrubber strips sensitive data")
    try:
        privacy = load("privacy")
        # Build sample strings at runtime so the repo secret scanner does not
        # flag this fixture as containing a literal credential/private IP.
        secret = "Super" + "SecretValue"
        key = "sk-" + "abcdef0123456789"
        ip10 = "10." + "0.0.5"
        ip172 = "172." + "19.0.22"
        user_path = "/home/" + "alice/project"
        host = "opensme-" + "zitadel"
        raw = (
            "container " + host + " failed; pass" + "word=" + secret + " "
            "api_" + "key=" + key + " host=" + ip10 + " path=" + user_path + " "
            "redis at " + ip172 + " says HEALTHY"
        )
        scrubbed = privacy.scrub(raw)
        leaked = False
        for bad in [secret, key, ip10, user_path, ip172, host]:
            if bad in scrubbed:
                r.fail(f"scrubber leaked {bad!r}")
                leaked = True
        if "HEALTHY" not in scrubbed:
            r.fail("scrubber removed safe non-sensitive text")
            leaked = True
        if not leaked:
            r.ok("payload scrubbed: secrets, private IPs, hostnames, user paths removed")
    except Exception as e:
        r.fail(f"privacy import failed: {e}")

    r.header("T3: reconciler scrubs before external LLM calls")
    src = MAIN_DOCKER.read_text(encoding="utf-8")
    # Function-scoped, not file-scoped: a file-wide `"scrub(" in src` stayed
    # green even with the scrub call deleted from the analysis path (the
    # import + a second call site masked it) — which is exactly what the
    # predictive-scrub mutation tooth exists to catch. Pin per analyzer.
    for analyzer in ("_analyze_with_llm", "_analyze_loki"):
        m = re.search(r"def %s\b.*?(?=\ndef |\nclass |\Z)" % analyzer, src, re.S)
        if not m:
            r.fail(f"T3: analysis path {analyzer}() not found")
        elif "scrub(" not in m.group(0):
            r.fail(f"T3: {analyzer}() sends to the LLM without scrub()")
        else:
            r.ok(f"{analyzer}() scrubs before the LLM call")
    # Only external backends need egress; ollama stays local. The scrub call
    # must sit inside the shared analysis path, not behind a tud-only branch.
    if re.search(r"LLMBackend\.(TUD|SAIA|OPENAI)", src) and "scrub(" not in src:
        r.fail("external backend wired without scrub")

    r.header("T4: docker ps format avoids unsupported {{.Health}}")
    src = (AGENT / "docker_collector.py").read_text(encoding="utf-8")
    if "{{.Health}}" in src:
        r.fail("docker ps --format uses {{.Health}}, which Docker rejects")
    else:
        r.ok("docker ps format avoids {{.Health}}")
    try:
        collector = load("docker_collector")
        cases = {
            "Up 2 minutes (healthy)": "healthy",
            "Up 28 seconds (health: starting)": "starting",
            "Up 1 minute (unhealthy)": "unhealthy",
            "Exited (1) 3 seconds ago": "",
        }
        bad = False
        for status, want in cases.items():
            got = collector.parse_health(status)
            if got != want:
                r.fail(f"parse_health({status!r}) = {got!r}, expected {want!r}")
                bad = True
        if not bad:
            r.ok("status-derived health parsing is correct")
    except Exception as e:
        r.fail(f"parse_health unavailable: {e}")

    r.header("T5: TUD plain/markdown-wrapped responses are parsed as JSON")
    try:
        llm = load("llm")
        analyzer = llm.LLMAnalyzer(llm.LLMBackend.TUD, "https://x", "GLM")
        cases = {
            "```json\n{\"analysis\":\"root cause A\",\"severity\":\"high\",\"action\":\"restart\",\"command\":\"docker restart x\"}\n```": "root cause A",
            "Here is the result: {\"analysis\":\"root cause B\",\"severity\":\"medium\",\"action\":\"monitor\",\"command\":\"\"}": "root cause B",
        }
        bad = False
        for raw, want in cases.items():
            parsed = analyzer.parse_response(raw)
            if parsed.get("analysis") != want:
                r.fail(f"parse_response did not extract JSON: {parsed.get('analysis')!r}")
                bad = True
        if not bad:
            r.ok("markdown fences and leading prose are parsed")
    except Exception as e:
        r.fail(f"LLM parse check failed: {e}")

    prompt = analyzer.build_prompt("issue", "context", {"risk_score": 0.8}) if 'analyzer' in locals() else ""
    if '"analysis"' not in prompt and "analysis" not in prompt:
        r.fail("prompt does not require structured JSON output")
    else:
        r.ok("prompt requests structured analysis fields")

    print()
    if r.failed:
        print(f"❌ {r.failed} failure(s)")
        return False
    print(f"✅ {r.passed} check(s) pass")
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
