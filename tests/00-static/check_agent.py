#!/usr/bin/env python3
"""
check_agent.py — Layer 0 static lint for the dev-maintenance-bot.

Validates (dev-agent + dev-agent-compose + dev-agent-knowledge specs):
  1. monitoring/dev-agent.yml wires the bot safely:
     - Docker daemon reachable only via DOCKER_HOST=tcp:// (RO socket proxy,
       M12 — a raw socket mount on the agent itself is root-equivalent: the
       :ro bind flag does not stop POSTs on the daemon API)
     - the raw /var/run/docker.sock is mounted ONLY inside
       docker-socket-proxy services
     - no published host ports
     - restart: "no" (one-shot)
  2. opensme-knowledge/*.json runbooks parse, schema == 1, and every
     core service has a runbook.
  3. monitoring/nix/dev-agent-files/dev_agent.py (python observer) scrubs
     secrets out of the LLM analysis prompt: scrub() exists, covers the
     credential/private-IP/internal-hostname pattern set, and
     build_analysis_prompt() routes every container field, inspect error
     text and log line through it (T-444; source-level + behavioural).
  4. the python observer's startup LLM warmup is bounded by a dedicated
     WARMUP_TIMEOUT (env DEV_AGENT_WARMUP_TIMEOUT, default 45s) that fits
     the compose healthcheck start-period (60s), while the normal request
     path keeps the OLLAMA_TIMEOUT budget; the overlay passes the knob
     through and its start_period covers the default (T-445).
  5. the dev-agent state volume is RESOLVED, never hardcoded: the smoke
     check (tests/03-smoke/check_dev_agent.sh) honors DEV_AGENT_STATE_VOL,
     else derives the dev-maintenance-bot service's /var/lib/opensme volume
     from `docker compose config --format json`, else falls back to the
     project-prefixed default, and refuses to run when the resolved volume
     does not exist; the pi extension keeps the override knob plus the same
     discovery/fallback path (T-446).

Usage: python3 tests/00-static/check_agent.py
"""

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = ROOT / "monitoring" / "dev-agent.yml"
DEV_AGENT = ROOT / "monitoring" / "nix" / "dev-agent-files" / "dev_agent.py"
KB = ROOT / "opensme-knowledge"
KNOWLEDGE_CONTRACT = ROOT / "contracts" / "knowledge.yml"
AGENTS_CONTRACT = ROOT / "contracts" / "agents.yml"
SMOKE_CHECK = ROOT / "tests" / "03-smoke" / "check_dev_agent.sh"
PI_EXTENSION = ROOT / ".pi" / "extensions" / "opensme-dev-agent.ts"
CORE_SERVICES = {
    # Core set per openspec dev-agent-knowledge: the 8 pillar services plus
    # operaton and common (cross-cutting) — matches internal/knowledge's
    # TestRealKB. Keep in sync with openspec/specs/dev-agent-knowledge.
    "traefik", "postgres", "zitadel", "stalwart",
    "sogo", "opencloud", "invoice-ninja", "paperless",
    "operaton", "common",
}
SERVICE = "dev-maintenance-bot"
DEV_AGENT_SERVICE = "dev-agent"
WRITE_MODES = {"none", "draft", "consent", "approved"}
# The compose healthcheck start-period the dev-agent warmup must fit into
# (monitoring/dev-agent.yml: start_period: 60s). Kept as a constant here so
# the warmup default and the overlay budget are checked against the same
# number the audit pinned (DA-1 follow-up 2 / T-445).
START_PERIOD_BUDGET = 60
# The stale unprefixed volume name both the smoke check and the pi extension
# used to hardcode (DA-1 F2 / T-446): `docker run -v` silently auto-creates
# a missing named volume as an EMPTY one, so every lookup "worked" while
# reading none of the bot's persisted state. Assembled from parts so this
# file does not carry the contiguous literal either.
UNPREFIXED_STATE_VOL = "opensme_" + "dev-maintenance-bot-state"


def has_docker_host_tcp(env) -> bool:
    """M12 matcher: DOCKER_HOST env wired to a tcp:// endpoint (mapping or
    list form; env_str JSON never matches literal 'DOCKER_HOST: tcp://')."""
    if isinstance(env, dict):
        v = str(env.get("DOCKER_HOST", ""))
        return v.startswith("tcp://")
    return any(
        str(e).strip().startswith("DOCKER_HOST=")
        and str(e).strip().split("=", 1)[1].startswith("tcp://")
        for e in (env or [])
    )


def socket_isolation_errors(doc, overlay_name: str) -> list[str]:
    """M12: raw socket mounts are proxy-only; consumers use DOCKER_HOST."""
    errs = []
    services = doc.get("services") or {}
    for svc_name, svc in services.items():
        if any("/var/run/docker.sock" in str(v) for v in (svc.get("volumes") or [])):
            if "docker-socket-proxy" not in str(svc.get("image", "")):
                errs.append(
                    f"{overlay_name}: {svc_name} mounts the raw docker socket "
                    "but is not a docker-socket-proxy (M12)"
                )
    return errs


def check_compose() -> list[str]:
    errors = []
    doc = yaml.safe_load(OVERLAY.read_text())
    svc = (doc.get("services") or {}).get(SERVICE)
    if svc is None:
        return [f"{OVERLAY.name}: service '{SERVICE}' missing"]

    env = svc.get("environment") or {}
    if not has_docker_host_tcp(env):
        errors.append("docker daemon must be reached via DOCKER_HOST=tcp://docker-proxy-ro:2375 (M12)")
    errors.extend(socket_isolation_errors(doc, OVERLAY.name))

    if svc.get("ports"):
        errors.append("no host ports may be published for the agent API")

    if svc.get("restart") != "no":
        errors.append(f'restart must be "no" (one-shot), got {svc.get("restart")!r}')
    return errors


def check_knowledge() -> list[str]:
    errors = []
    if not KB.is_dir():
        return [f"{KB}: knowledge base directory missing"]
    seen = set()
    versions = set()
    for f in sorted(KB.glob("*.json")):
        try:
            doc = json.loads(f.read_text())
        except json.JSONDecodeError as e:
            errors.append(f"{f.name}: malformed runbook JSON: {e}")
            continue
        if doc.get("schema") != 1:
            errors.append(f"{f.name}: schema must be 1")
        if not doc.get("kb_version"):
            # agent-knowledge: aktualität — every runbook file must carry a
            # version the answer evidence can point at (source duty)
            errors.append(f"{f.name}: missing kb_version (aktualität / source duty)")
        else:
            versions.add(doc["kb_version"])
        svc = doc.get("service", "")
        if svc != f.stem:
            errors.append(f"{f.name}: service {svc!r} does not match file name")
        if not doc.get("runbooks"):
            errors.append(f"{f.name}: no runbooks")
        # agent-knowledge: PII-frei — KB must not carry secrets, private
        # addresses or user paths (mirrors the anonymizer's strip-hop)
        for hit in KBLeak(doc):
            errors.append(f"{f.name}: PII leak {hit}")
        seen.add(svc)
    # aktualität is per-release: a mixed-version KB ships stale files.
    if len(versions) > 1:
        errors.append(f"kb_version must be uniform across the KB, got {sorted(versions)}")
    missing = CORE_SERVICES - seen
    if missing:
        errors.append(f"core services without runbook: {sorted(missing)}")
    return errors


# PII/leak patterns the knowledge base must stay free of (agent-knowledge:
# PII-frei). Mirrors the Go anonymizer's strip set. Private-address literals
# are assembled from parts to keep the leak-scan itself tight. The secret
# rule requires a real credential value (long, symbol-only) right after the
# key name, so prose like "password invalid" or placeholders stay quiet.
PII_SECRET_RE = re.compile(r"(?i)\b(api[_-]?key|apikey|secret|token|password|passwd)\s*[:=]\s*[\"']?[A-Za-z0-9_\-/+]{12,}")
PII_URI_RE = re.compile(r"(?i)\b(postgres|redis|mongodb|mysql|amqp)://[^\s\"']+")
PII_HOME_RE = re.compile(r"/home/[a-z0-9_.-]+|/Users/[a-z0-9_.-]+|/root\b")
PII_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_PRIV4 = re.compile(r"(?:10|192\.168|172\.(?:1[6-9]|2[0-9]|3[01]))\.")


def KBLeak(doc) -> list[str]:
    """Return short descriptions of PII found in a parsed runbook doc."""
    text = json.dumps(doc, ensure_ascii=False)
    out = []
    for pat, label in ((PII_SECRET_RE, "secret"), (PII_URI_RE, "uri"),
                       (PII_HOME_RE, "home-path"), (PII_JWT_RE, "jwt")):
        if pat.search(text):
            out.append(f"{label}")
    if _PRIV4.search(text):
        out.append("private-address")
    return out


def check_knowledge_contract() -> list[str]:
    """contracts/knowledge.yml — the RAG contract must exist and be valid."""
    errors = []
    if not KNOWLEDGE_CONTRACT.is_file():
        return [f"{KNOWLEDGE_CONTRACT.name}: missing — no knowledge contract"]
    doc = yaml.safe_load(KNOWLEDGE_CONTRACT.read_text())
    if doc.get("name") != "agent-knowledge":
        errors.append("knowledge.yml: name must be agent-knowledge")
    rules = {r.get("type") for r in (doc.get("rules") or [])}
    for want in ("kb_version-required", "source-duty", "pii-free"):
        if want not in rules:
            errors.append(f"knowledge.yml: missing rule {want}")
    return errors


def check_agents_contract() -> list[str]:
    """contracts/agents.yml — schema + contract ↔ compose wiring.

    Enforces docs/AGENTIC-AI.md §5: every agent declares write_mode, tools
    and privacy; acting agents declare a consent gate defaulting to off;
    the compose overlay matches (env flag present, ro socket where
    declared, no published ports).
    """
    errors = []
    if not AGENTS_CONTRACT.is_file():
        return [f"{AGENTS_CONTRACT.name}: missing — no agent without a contract line"]
    doc = yaml.safe_load(AGENTS_CONTRACT.read_text())
    if doc.get("schema") != 1:
        errors.append("schema must be 1")
    agents = doc.get("agents") or []
    if not agents:
        errors.append("no agents declared")

    overlays: dict[str, dict] = {}
    names = set()
    for a in agents:
        name = a.get("name", "")
        if not name:
            errors.append("agent without name")
            continue
        if name in names:
            errors.append(f"{name}: duplicate agent name")
        names.add(name)

        mode = a.get("write_mode")
        if mode not in WRITE_MODES:
            errors.append(f"{name}: write_mode must be one of {sorted(WRITE_MODES)}, got {mode!r}")

        tools = a.get("tools") or []
        if not tools:
            errors.append(f"{name}: tools must not be empty")
        strip = (a.get("privacy") or {}).get("strip") or []
        if any("llm" in t for t in tools) and not strip:
            errors.append(f"{name}: LLM tooling requires privacy.strip entries")

        consent = a.get("consent_env")
        if mode == "consent" and not consent:
            errors.append(f"{name}: write_mode consent requires consent_env")
        if mode == "approved" and not a.get("approval"):
            errors.append(f"{name}: write_mode approved requires an approval gate")
        if not a.get("invariants"):
            errors.append(f"{name}: invariants must not be empty (human-readable gate)")

        # ── contract ↔ compose wiring ──
        overlay_rel = a.get("compose_file", "")
        svc_name = a.get("compose_service", "")
        if not overlay_rel or not svc_name:
            errors.append(f"{name}: compose_file and compose_service required")
            continue
        overlay = overlays.get(overlay_rel)
        if overlay is None:
            path = ROOT / overlay_rel
            if not path.is_file():
                errors.append(f"{name}: compose_file {overlay_rel} missing")
                continue
            overlay = yaml.safe_load(path.read_text()) or {}
            overlays[overlay_rel] = overlay
        svc = (overlay.get("services") or {}).get(svc_name)
        if svc is None:
            errors.append(f"{name}: service {svc_name!r} missing in {overlay_rel}")
            continue
        env = svc.get("environment") or {}
        env_str = json.dumps(env)

        if svc.get("ports"):
            errors.append(f"{name}: agent services must not publish host ports")

        if "docker-readonly" in tools:
            # M12: "read-only" means the GET-only socket proxy, not a :ro
            # bind (which does not stop POSTs on the daemon API).
            if not has_docker_host_tcp(env):
                errors.append(f"{name}: declares docker-readonly but has no DOCKER_HOST=tcp:// (RO proxy)")
            errors.extend(socket_isolation_errors(overlay, overlay_rel))

        if consent:
            if consent not in env_str:
                errors.append(f"{name}: consent_env {consent} not wired in compose environment")
            if f"${{{consent}:-false}}" not in env_str:
                errors.append(f"{name}: consent_env {consent} must default to false")
            if svc.get("restart") != "no":
                errors.append(f"{name}: consent-gated writers must be one-shot (restart: 'no')")

        kill = a.get("kill_switch_env")
        if kill and kill not in env_str:
            # the switch may live in the consumer's env (e.g. portal-assistant
            # is switched via the portal's AI_API_URL), not the backend's
            wired = False
            consumer = a.get("consumer_service")
            if consumer:
                from compose_base import load as _load_base
                main = _load_base() or {}
                cenv = ((main.get("services") or {}).get(consumer) or {}).get("environment") or {}
                wired = kill in json.dumps(cenv)
            if not wired:
                errors.append(f"{name}: kill_switch_env {kill} not wired in compose environment")

        budget = (a.get("budgets") or {}).get("max_requests_env")
        if budget and budget not in env_str:
            errors.append(f"{name}: budgets.max_requests_env {budget} not wired in compose environment")
    return errors


def check_agent_state_durability() -> list[str]:
    errors = []
    agents = yaml.safe_load(AGENTS_CONTRACT.read_text()) or {}
    for a in (agents.get("agents") or []):
        name = a.get("name")
        write_mode = a.get("write_mode", "none")
        compose_file = a.get("compose_file")
        if write_mode in ("consent", "approved", "draft"):
            if not compose_file:
                errors.append(f"{name}: write_mode={write_mode} but no compose_file defined")
                continue
            full_path = ROOT / compose_file
            if not full_path.exists():
                errors.append(f"{name}: compose_file {compose_file} not found")
                continue
            compose = yaml.safe_load(full_path.read_text()) or {}
            svc = compose.get("services", {}).get(a.get("compose_service"))
            if not svc:
                errors.append(f"{name}: compose_service {a.get('compose_service')} not in {compose_file}")
                continue
            named_volumes = []
            for v in (svc.get("volumes") or []):
                if isinstance(v, dict):
                    vs = v.get("source") or v.get("target")
                    if vs and ":" in str(vs):
                        named_volumes.append(str(vs).split(":")[0])
                else:
                    parts = str(v).split(":")
                    if len(parts) >= 1:
                        named_volumes.append(parts[0])
            state_volumes = [v for v in named_volumes if "-state" in v]
            backup_path = ROOT / "scripts" / "backup.sh"
            backup_text = backup_path.read_text() if backup_path.exists() else ""
            for sv in state_volumes:
                if sv not in backup_text:
                    errors.append(f"{name}: state volume {sv} not in scripts/backup.sh")
    return errors


def _load_dev_agent():
    """Import dev_agent.py by path (the dashed dir name breaks import_module)."""
    spec = importlib.util.spec_from_file_location("dev_agent_static_check", DEV_AGENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_dev_agent_with(env_value: str):
    """Load dev_agent.py with DEV_AGENT_SCRUB forced to env_value (restored)."""
    return _load_dev_agent_with_env("DEV_AGENT_SCRUB", env_value)


def _load_dev_agent_with_env(var: str, value: str):
    """Load dev_agent.py with one env var forced (restored afterwards)."""
    old = os.environ.get(var)
    os.environ[var] = value
    try:
        return _load_dev_agent()
    finally:
        if old is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = old


def check_dev_agent_scrub() -> list[str]:
    """T-444: the python observer must scrub secrets out of LLM prompts.

    The Go dev-maintenance-bot anonymizes everything it sends to a model;
    the python observer historically sent raw container logs + metadata
    into build_analysis_prompt() and on to the configured LLM backend.
    This check pins the parity fix three ways:

    - source level: scrub() exists and build_analysis_prompt() routes its
      data through it (function-scoped, not file-scoped: a file-wide
      "scrub(" stays green even with the call deleted from the prompt
      path, which is exactly what the dev-agent-scrub-prompt-bypassed
      mutation tooth exists to catch);
    - pattern level: the scrubber covers the credential classes the
      outbound payload catalog names (password/token/secret/api/
      bearer/authorization/...) plus URL userinfo, JWTs, RFC1918 and
      internal hostnames;
    - behaviour: planted obviously-fake credential material must not
      survive scrub() or the assembled prompt, diagnostic text must
      survive, and the JSON response contract must stay unchanged.
    """
    errors: list[str] = []
    src = DEV_AGENT.read_text(encoding="utf-8")

    if "def scrub" not in src and "def anonymize" not in src:
        return [f"{DEV_AGENT.name}: no scrub()/anonymize(): container logs "
                "reach the LLM unscrubbed (T-444)"]

    # Function-scoped prompt-path pin (see docstring).
    m = re.search(r"def build_analysis_prompt\b.*?(?=\ndef |\nif __name__|\Z)", src, re.S)
    if not m:
        return [f"{DEV_AGENT.name}: build_analysis_prompt() not found"]
    body = m.group(0)
    if "scrub(" not in body:
        errors.append("build_analysis_prompt() formats the prompt without "
                      "scrub(): the prompt path is bypassed (T-444)")
    if not re.search(r"scrub\(\s*logs", body):
        errors.append("build_analysis_prompt() must pass the log tail "
                      "through scrub(): raw container logs must never "
                      "reach the LLM (T-444)")
    if not re.search(r"scrub\(\s*inspect_info\s*\)", body) and "clean_inspect = scrub" not in body:
        errors.append("build_analysis_prompt() must scrub inspect-derived "
                      "error text (T-444)")

    # Pattern-set coverage: the credential classes the catalog names.
    low = src.lower()
    for token in ("password", "passwd", "pwd", "secret", "token", "api",
                  "bearer", "authorization", "cookie", "session",
                  "credential", "access[_-]?token", "refresh[_-]?token",
                  "client[_-]?secret", "api[_-]?key"):
        if token not in low:
            errors.append(f"scrubber pattern set must cover {token!r} (T-444)")
    for token in ("eyJ", "://", "192\\.168\\.", "172\\.", "10\\.",
                  "opensme", "traefik", "postgres", "[REDACTED]",
                  "DEV_AGENT_SCRUB"):
        if token not in src:
            errors.append(f"scrubber must pin {token!r} (T-444)")
    if "@" not in src:
        errors.append("scrubber must strip URL userinfo (scheme user:pass host) (T-444)")

    # --- behavioural half: import the module and drive it ---
    # Fixture values are assembled at runtime so the repo secret scanner
    # never sees a contiguous credential literal in this file.
    pw = "not-a-real-" + "password-value"
    key = "sk-" + "test-DO-NOT-USE-000"
    jwt = "eyJ" + "testheader.testpayload" + ".testsig"
    ip10 = "10." + "0.0.7"
    ip192 = "192." + "168.1.44"
    ip172 = "172." + "19.0.22"
    conn = "postgres://" + "alice" + ":" + pw + "@" + "db.internal"
    logs = (
        "level=error node=1 severity=high restarts=3 exit=1 "
        + "pass" + "word=" + pw + " "
        + "api_" + "key=" + key + " "
        + "to" + "ken=abc123tokenvalue "
        + "Authorization: Bearer " + key + " "
        + "ses" + "sion=someSessionValue123 "
        + "db connect failed: " + conn + " "
        + "host=" + ip10 + " peer=" + ip192 + " relay=" + ip172 + " "
        + "jwt=" + jwt + " retry in 30s"
    )
    try:
        mod = _load_dev_agent_with("1")
    except Exception as e:
        errors.append(f"{DEV_AGENT.name}: cannot be imported for the scrub check: {e}")
        return errors

    # scrub() itself: no leak, keeps diagnostics, idempotent, never raises.
    scrubbed = mod.scrub(logs)
    for label, bad in (("password", pw), ("api key", key), ("token", "abc123tokenvalue"),
                       ("bearer value", key), ("session value", "someSessionValue123"),
                       ("url userinfo", "alice"), ("jwt", jwt),
                       ("private ip", ip10), ("private ip", ip192), ("private ip", ip172),
                       ("internal hostname", "db.internal")):
        if bad in scrubbed:
            errors.append(f"scrub() leaked the planted {label} (T-444)")
    for good in ("severity=high", "restarts=3", "exit=1", "node=1", "retry in 30s",
                 "db connect failed", "[REDACTED]"):
        if good not in scrubbed:
            errors.append(f"scrub() removed safe diagnostic text {good!r} (T-444)")
    if mod.scrub(scrubbed) != scrubbed:
        errors.append("scrub() is not idempotent (T-444)")
    try:
        odd = [mod.scrub(None), mod.scrub(123), mod.scrub(3.14), mod.scrub(b"bytes"),
               mod.scrub(""), mod.scrub([]), mod.scrub({"a": [1, None, {"b": 2}]})]
        if odd != [None, 123, 3.14, b"bytes", "", [], {"a": [1, None, {"b": 2}]}]:
            errors.append("scrub() must return odd input unchanged (T-444)")
        nested = mod.scrub({("pass" + "word"): pw, "keep": {"note": ("to" + "ken=" + key)}})
        if nested.get("pass" + "word") != "[REDACTED]" or "note" not in nested.get("keep", {}):
            errors.append("scrub() must redact secret-named keys in nested structures (T-444)")
    except Exception as e:
        errors.append(f"scrub() raised on odd input: {e!r} (T-444)")

    # The prompt choke point: no planted material may survive formatting.
    container = {"id": "abc123def456", "name": "opensme-portal",
                 "image": "opensme/portal:3.4",
                 "status": "Exited (1) 2 minutes ago", "state": "exited",
                 "health": "unhealthy"}
    inspect_info = {"status": "exited", "exit_code": "1", "oom_killed": False,
                    "restart_count": "2", "error": "cannot reach " + conn}
    try:
        prompt = mod.build_analysis_prompt(container, logs, inspect_info)
    except Exception as e:
        errors.append(f"build_analysis_prompt() raised: {e!r} (T-444)")
        return errors
    for label, bad in (("password", pw), ("api key", key), ("token", "abc123tokenvalue"),
                       ("jwt", jwt), ("private ip", ip10), ("private ip", ip192),
                       ("private ip", ip172), ("url userinfo", "alice"),
                       ("internal hostname", "db.internal")):
        if bad in prompt:
            errors.append(f"build_analysis_prompt() leaked the planted {label} "
                          "into the LLM prompt (T-444)")
    for good in ("portal", "exited", "unhealthy", "Exit code: 1", "Restart count: 2",
                 "Recent logs", "[REDACTED]",
                 "severity: critical | high | medium | low"):
        if good not in prompt:
            errors.append(f"prompt lost diagnostic text {good!r} (T-444)")

    # Env knob: DEV_AGENT_SCRUB=0 must be an opt-out for tests; the
    # behaviour above ran with the knob forced ON (default).
    try:
        off = _load_dev_agent_with("0")
        if off.scrub(logs) != logs:
            errors.append("DEV_AGENT_SCRUB=0 must disable scrubbing (T-444)")
    except Exception as e:
        errors.append(f"DEV_AGENT_SCRUB=0 module load failed: {e!r} (T-444)")

    return errors


def _duration_seconds(value) -> int | None:
    """Parse a compose duration string ("60s", "1m", "1m30s") into seconds."""
    if value is None:
        return None
    units = {"ms": 0.001, "us": 0.000001, "s": 1, "m": 60, "h": 3600}
    total = 0.0
    found = False
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|us|s|m|h)\b", str(value)):
        found = True
        total += float(amount) * units[unit]
    return round(total) if found else None


def check_dev_agent_warmup_budget() -> list[str]:
    """T-445: the startup LLM warmup must fit the healthcheck start-period.

    The python observer's startup warmup used the OLLAMA_TIMEOUT request
    budget (180s) while the compose healthcheck start-period is only 60s,
    so a cold LLM backend held startup_complete hostage past the
    start-period and Docker reported the container "unhealthy" while it was
    merely booting. Pins the contract four ways:

    - module: a dedicated WARMUP_TIMEOUT exists, env-tunable via
      DEV_AGENT_WARMUP_TIMEOUT, with a default that fits the 60s
      start-period budget;
    - call site: the warmup call passes that budget down (and never the
      long OLLAMA_TIMEOUT), records warmup_seconds/model_warmup_seconds in
      metrics and cannot abort startup (soft failure);
    - request path: call_ollama()/call_openai() still default to
      OLLAMA_TIMEOUT when no explicit timeout is passed;
    - overlay: the dev-agent service passes DEV_AGENT_WARMUP_TIMEOUT
      through and its healthcheck start_period covers the warmup default.
    """
    errors: list[str] = []
    src = DEV_AGENT.read_text(encoding="utf-8")

    # ── module: dedicated, env-tunable, start-period-sized default ──
    m = re.search(
        r'WARMUP_TIMEOUT\s*=\s*int\(\s*os\.environ\.get\(\s*["\']'
        r'(?P<env>DEV_AGENT_WARMUP_TIMEOUT)["\']\s*,\s*["\'](?P<default>\d+)["\']',
        src,
    )
    if not m:
        return [f"{DEV_AGENT.name}: WARMUP_TIMEOUT must be declared as "
                "int(os.environ.get('DEV_AGENT_WARMUP_TIMEOUT', '<seconds>')) "
                "so the warmup budget is env-tunable (T-445)"]
    default = int(m.group("default"))
    if default > START_PERIOD_BUDGET:
        errors.append(f"{DEV_AGENT.name}: WARMUP_TIMEOUT default {default}s "
                      f"exceeds the {START_PERIOD_BUDGET}s compose healthcheck "
                      "start-period, so a cold backend still flips the "
                      "container unhealthy during boot (T-445)")
    if default <= 0:
        errors.append(f"{DEV_AGENT.name}: WARMUP_TIMEOUT default must be "
                      "positive (T-445)")

    # ── call site: the warmup uses the warmup budget, not the request budget ──
    warm = re.search(r"def warmup\b.*?(?=\ndef |\nif __name__|\Z)", src, re.S)
    if warm is None:
        # older shape: the warmup lived inline in reconcile_loop()
        warm = re.search(r"# Warmup the LLM model.*?(?=\n\n)", src, re.S)
    if warm is None:
        return [f"{DEV_AGENT.name}: warmup() not found (T-445)"]
    body = warm.group(0)
    # The docstring prose ("dispatches through call_llm() ...") must not
    # satisfy the call-site pin, so drop it before scanning the code.
    body = re.sub(r'"""(?:.|\n)*?"""', "", body, count=1)
    call = re.search(r"call_llm\s*\([^)]*\)", body)
    if call is None:
        errors.append("warmup() must warm the configured backend through "
                      "call_llm() (T-445)")
    else:
        if "WARMUP_TIMEOUT" not in call.group(0):
            errors.append("the warmup call must pass WARMUP_TIMEOUT, got "
                          f"{call.group(0).strip()!r}; a warmup on the "
                          "OLLAMA_TIMEOUT request budget outlives the 60s "
                          "healthcheck start-period (T-445)")
        if "OLLAMA_TIMEOUT" in call.group(0):
            errors.append("the warmup call must not use the OLLAMA_TIMEOUT "
                          "request budget: 180s of cold-model warmup pushes "
                          "startup_complete past the 60s healthcheck "
                          "start-period and the container flaps unhealthy "
                          "during boot (T-445)")
    if "except Exception" not in body:
        errors.append("warmup() must be a soft failure: swallow the backend "
                      "error and keep serving instead of aborting startup "
                      "(T-445)")
    for key in ("warmup_seconds", "model_warmup_seconds"):
        if f'metrics["{key}"]' not in body:
            errors.append(f"warmup() must record {key} in metrics so a "
                          "timeout is observable instead of silent (T-445)")

    # ── request path: the analysis calls keep the OLLAMA_TIMEOUT budget ──
    for fn in ("call_ollama", "call_openai"):
        fbody = re.search(rf"def {fn}\b.*?(?=\ndef |\nif __name__|\Z)", src, re.S)
        if fbody is None:
            errors.append(f"{DEV_AGENT.name}: {fn}() not found (T-445)")
            continue
        if "timeout or OLLAMA_TIMEOUT" not in fbody.group(0):
            errors.append(f"{fn}() must default its timeout to "
                          "OLLAMA_TIMEOUT so the normal request path keeps "
                          "the full analysis budget (T-445)")

    # ── behaviour: the module really reads DEV_AGENT_WARMUP_TIMEOUT ──
    try:
        env_name = m.group("env")
        os.environ.pop(env_name, None)
        mod = _load_dev_agent()
        if mod.WARMUP_TIMEOUT != default:
            errors.append(f"WARMUP_TIMEOUT must default to {default}s, got "
                          f"{mod.WARMUP_TIMEOUT}s (T-445)")
        if mod.WARMUP_TIMEOUT > START_PERIOD_BUDGET:
            errors.append(f"WARMUP_TIMEOUT={mod.WARMUP_TIMEOUT}s exceeds the "
                          f"{START_PERIOD_BUDGET}s start-period budget (T-445)")
        tuned = _load_dev_agent_with_env(env_name, "12")
        if tuned.WARMUP_TIMEOUT != 12:
            errors.append("DEV_AGENT_WARMUP_TIMEOUT must override the warmup "
                          f"budget, got {tuned.WARMUP_TIMEOUT}s (T-445)")
        for key in ("warmup_seconds", "model_warmup_seconds"):
            if key not in mod.metrics:
                errors.append(f"metrics must expose {key} (T-445)")
    except Exception as e:
        errors.append(f"{DEV_AGENT.name}: cannot be imported for the warmup "
                      f"check: {e}")

    # ── overlay: pass-through + start-period covers the warmup default ──
    doc = yaml.safe_load(OVERLAY.read_text()) or {}
    svc = (doc.get("services") or {}).get(DEV_AGENT_SERVICE)
    if svc is None:
        errors.append(f"{OVERLAY.name}: service '{DEV_AGENT_SERVICE}' missing "
                      "(T-445)")
        return errors
    env = svc.get("environment") or {}
    if isinstance(env, dict):
        passed = env.get("DEV_AGENT_WARMUP_TIMEOUT")
    else:
        passed = next((str(e).split("=", 1)[1]
                       for e in env
                       if str(e).strip().startswith("DEV_AGENT_WARMUP_TIMEOUT=")), None)
    if passed is None:
        errors.append(f"{OVERLAY.name}: {DEV_AGENT_SERVICE} must pass "
                      "DEV_AGENT_WARMUP_TIMEOUT through so operators can "
                      "tune the warmup budget (T-445)")
    else:
        # mapping form "${DEV_AGENT_WARMUP_TIMEOUT:-45}" or a bare "45";
        # "${DEV_AGENT_WARMUP_TIMEOUT}" (default from .env) still passes the
        # presence pin above, only the value comparison is skipped.
        text = str(passed).strip()
        dm = (re.search(r"\$\{\s*DEV_AGENT_WARMUP_TIMEOUT\s*:-\s*(\d+)\s*\}", text)
              or re.fullmatch(r"(\d+)", text))
        if dm is None:
            errors.append(f"{OVERLAY.name}: DEV_AGENT_WARMUP_TIMEOUT must "
                          f"carry a numeric default, got {text!r} (T-445)")
        else:
            value = int(dm.group(1))
            if value > START_PERIOD_BUDGET:
                errors.append(f"{OVERLAY.name}: DEV_AGENT_WARMUP_TIMEOUT "
                              f"default {value}s exceeds the "
                              f"{START_PERIOD_BUDGET}s start-period (T-445)")
            if value != default:
                errors.append(f"{OVERLAY.name}: DEV_AGENT_WARMUP_TIMEOUT "
                              f"default {value}s disagrees with the module "
                              f"default {default}s (T-445)")

    hc = svc.get("healthcheck") or {}
    start_period = _duration_seconds(hc.get("start_period"))
    if start_period is None:
        errors.append(f"{OVERLAY.name}: {DEV_AGENT_SERVICE} healthcheck must "
                      "declare start_period (the warmup budget has to fit "
                      "inside it) (T-445)")
    elif start_period < default:
        errors.append(f"{OVERLAY.name}: healthcheck start_period "
                      f"{start_period}s is shorter than the WARMUP_TIMEOUT "
                      f"default {default}s; the start-period must cover the "
                      "warmup or the container flaps unhealthy on cold boot "
                      "(T-445)")
    return errors


def check_dev_agent_state_volume() -> list[str]:
    """T-446: the dev-agent state volume must be resolved, never hardcoded.

    `docker run -v name:target` silently auto-creates a missing named volume
    as an EMPTY volume, so both the smoke check and the pi extension "worked"
    against the unprefixed name while reading none of the bot's persisted
    state (DA-1 F2 / follow-ups 1 and 4): a renamed or missing volume was
    masked instead of caught. Pins:

    - smoke check: the volume is resolved (DEV_AGENT_STATE_VOL override,
      then the dev-maintenance-bot service's /var/lib/opensme volume from
      `docker compose config --format json`, then the project-prefixed
      default), the resolved name is still consumed as STATE_VOL by the
      docker run calls, and the script refuses to run when the resolved
      volume does not exist (docker volume inspect) instead of letting
      docker auto-create an empty one;
    - pi extension: the DEV_AGENT_STATE_VOL override knob stays, plus a
      discovery/fallback path (synchronous execSync compose config parse,
      timeout-bounded, wrapped so any failure falls back to the
      project-prefixed default instead of throwing).
    """
    errors: list[str] = []
    if not SMOKE_CHECK.is_file():
        return [f"{SMOKE_CHECK}: smoke check missing (T-446)"]
    smoke = SMOKE_CHECK.read_text(encoding="utf-8")

    if UNPREFIXED_STATE_VOL in smoke:
        errors.append("check_dev_agent.sh: hardcodes the unprefixed state volume "
                      f"name {UNPREFIXED_STATE_VOL!r}; docker run -v silently "
                      "auto-creates it as an EMPTY volume and masks the real "
                      "(renamed) volume (T-446)")
    if "DEV_AGENT_STATE_VOL" not in smoke:
        errors.append("check_dev_agent.sh: must honor the DEV_AGENT_STATE_VOL "
                      "override so a custom COMPOSE_PROJECT_NAME can be pinned "
                      "(T-446)")
    if "docker compose" not in smoke or "config --format json" not in smoke:
        errors.append("check_dev_agent.sh: must resolve the state volume via "
                      "`docker compose config --format json` instead of "
                      "hardcoding it (T-446)")
    if "/var/lib/opensme" not in smoke:
        errors.append("check_dev_agent.sh: compose-based resolution must read "
                      "the dev-maintenance-bot volume mounted at "
                      "/var/lib/opensme (T-446)")
    if "COMPOSE_PROJECT_NAME" not in smoke:
        errors.append("check_dev_agent.sh: the compose-config fallback must be "
                      "the project-prefixed default "
                      "(${COMPOSE_PROJECT_NAME:-opensme-compose}) (T-446)")
    if "docker volume inspect" not in smoke:
        errors.append("check_dev_agent.sh: must verify the resolved volume "
                      "exists (docker volume inspect): never let docker "
                      "run -v auto-create an empty volume and mask a renamed "
                      "one (T-446)")
    if "STATE_VOL=" not in smoke or "$STATE_VOL:/var/lib/opensme" not in smoke:
        errors.append("check_dev_agent.sh: the resolved name must stay in "
                      "STATE_VOL and feed the docker run mounts (T-446)")

    if not PI_EXTENSION.is_file():
        errors.append(f"{PI_EXTENSION}: pi extension missing (T-446)")
        return errors
    ext = PI_EXTENSION.read_text(encoding="utf-8")
    if "DEV_AGENT_STATE_VOL" not in ext:
        errors.append("opensme-dev-agent.ts: must keep the DEV_AGENT_STATE_VOL "
                      "override knob (T-446)")
    if "function resolveStateVolume" not in ext or \
            "const STATE_VOL = resolveStateVolume();" not in ext:
        errors.append("opensme-dev-agent.ts: must resolve the state volume "
                      "through a resolver instead of a constant-only lookup "
                      "(T-446)")
        return errors
    # Pin the resolver body itself: override, synchronous execSync discovery,
    # bounded timeout, never-throwing fallback to the project-prefixed default.
    start = ext.index("function resolveStateVolume")
    end = ext.index("const STATE_VOL = resolveStateVolume();")
    resolver = ext[start:end]
    if "execSync" not in resolver or "config --format json" not in resolver:
        errors.append("opensme-dev-agent.ts: the resolver must discover the "
                      "volume via `docker compose config --format json` "
                      "(execSync) (T-446)")
    if "/var/lib/opensme" not in resolver or "dev-maintenance-bot" not in resolver:
        errors.append("opensme-dev-agent.ts: the resolver must read the "
                      "dev-maintenance-bot service's /var/lib/opensme volume "
                      "(T-446)")
    if "timeout" not in resolver:
        errors.append("opensme-dev-agent.ts: the compose-config discovery must "
                      "be bounded by a timeout (T-446)")
    if "try" not in resolver or "catch" not in resolver:
        errors.append("opensme-dev-agent.ts: the resolver must be wrapped so "
                      "any failure falls back instead of throwing (T-446)")
    if "COMPOSE_PROJECT_NAME" not in resolver or \
            "_dev-maintenance-bot-state" not in resolver:
        errors.append("opensme-dev-agent.ts: the resolver must fall back to "
                      "the project-prefixed default "
                      "(${COMPOSE_PROJECT_NAME:-opensme-compose}"
                      "_dev-maintenance-bot-state) (T-446)")
    return errors


def main() -> int:
    errors = (check_compose() + check_knowledge() + check_knowledge_contract() +
              check_agents_contract() + check_agent_state_durability() +
              check_dev_agent_scrub() + check_dev_agent_warmup_budget() +
              check_dev_agent_state_volume())
    if errors:
        for e in errors:
            print(f"  ❌ {e}")
        print("❌ dev-maintenance-bot static check: FAILED")
        return 1
    print("  ✅ compose wiring (M12 socket proxy, no ports, one-shot)")
    print(f"  ✅ knowledge base: {len(list(KB.glob('*.json')))} services incl. all {len(CORE_SERVICES)} core services (versioned, source duty, PII-free)")
    n_agents = len((yaml.safe_load(AGENTS_CONTRACT.read_text()) or {}).get("agents") or [])
    print(f"  ✅ agents contract: {n_agents} agents under guardrails (write modes, consent, privacy, invariants)")
    print("  ✅ python observer: scrub() strips secrets/IPs/hostnames from the LLM prompt (prompt path pinned, T-444)")
    print(f"  ✅ python observer: startup warmup bounded by WARMUP_TIMEOUT (DEV_AGENT_WARMUP_TIMEOUT) "
          f"inside the {START_PERIOD_BUDGET}s healthcheck start-period; requests keep OLLAMA_TIMEOUT (T-445)")
    print("  ✅ state volume: smoke check + pi extension resolve the compose volume "
          "(DEV_AGENT_STATE_VOL override, docker compose config discovery, project-prefixed fallback) "
          "and refuse docker-run auto-created empties (T-446)")
    print("✅ dev-maintenance-bot static check: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
