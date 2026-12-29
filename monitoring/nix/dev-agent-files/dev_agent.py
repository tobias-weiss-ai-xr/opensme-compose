#!/usr/bin/env python3
"""
openSME Dev Agent v3.1-docker — AI-powered Docker container self-healing operator.

This is the Docker Compose version of the K8s dev-agent. Instead of kubectl,
it uses `docker ps`, `docker inspect`, and `docker stats` to monitor containers.

Reconcile loop:
  1. List all containers (docker ps --format json)
  2. Detect unhealthy containers (exited, restarting, unhealthy, OOMKilled)
  3. Fetch logs (docker logs --tail 50)
  4. Send context to LLM for root-cause analysis
  5. Cache analysis with adaptive TTL (300s → 600s → 1200s)
  6. Expose /healthz, /ready, /metrics, /status, /history, /cache endpoints
"""

import http.server
import json
import os
import re
import signal
import subprocess
import threading
import time
import urllib.request
import urllib.error
from collections import deque

# ─── Configuration ────────────────────────────────────────────────────────────
OPERATOR_NAME = os.environ.get("OPERATOR_NAME", "opensme-dev-agent")
OPERATOR_NAMESPACE = os.environ.get("OPERATOR_NAMESPACE", "opensme")
OPERATOR_VERSION = os.environ.get("OPERATOR_VERSION", "3.1.0-docker")
WATCH_NAMESPACES = os.environ.get("OPERATOR_WATCH_NAMESPACES", "opensme,default").split(",")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3-30b-a3b:latest")
OLLAMA_TIMEOUT = int(os.environ.get("OLLAMA_TIMEOUT", "180"))
# Startup warmup budget, deliberately separate from the request budget above:
# the compose healthcheck start-period is 60s, so the warmup must NOT inherit
# OLLAMA_TIMEOUT (180s), because a cold LLM backend would hold startup_complete
# hostage long past the start-period and Docker would report the container
# "unhealthy" while it is merely booting. 45s leaves 15s of slack inside the
# start-period; a warmup that hits this bound is a soft failure (warning +
# metrics, serving continues).
WARMUP_TIMEOUT = int(os.environ.get("DEV_AGENT_WARMUP_TIMEOUT", "45"))
RECONCILE_INTERVAL = int(os.environ.get("RECONCILE_INTERVAL", "60"))
ANALYSIS_TTL = int(os.environ.get("ANALYSIS_TTL", "300"))
ANALYSIS_TTL_MAX = int(os.environ.get("ANALYSIS_TTL_MAX", "1200"))
MAX_PODS_PER_CYCLE = int(os.environ.get("MAX_PODS_PER_CYCLE", "3"))
LOG_VERBOSITY = os.environ.get("LOG_VERBOSITY", "info")
HISTORY_FILE = os.environ.get("HISTORY_FILE", "/var/lib/opensme/analysis-history.json")
HISTORY_MAX = int(os.environ.get("HISTORY_MAX", "100"))
# Upper bound on in-memory analysis cache entries. Entries are normally
# dropped when they expire on lookup, but keys that are never looked up
# again would otherwise accumulate forever on a long-running agent.
CACHE_MAX_ENTRIES = int(os.environ.get("CACHE_MAX_ENTRIES", "500"))
# All HTTP endpoints (probes + metrics + API) share one server on this port.
METRICS_PORT = int(os.environ.get("OPERATOR_METRICS_BIND_ADDRESS", "0.0.0.0:8080").split(":")[-1])

# LLM backend config
LLM_BACKEND = os.environ.get("LLM_BACKEND", "ollama")
SAIA_API_URL = os.environ.get("SAIA_API_URL", "")
SAIA_API_KEY = os.environ.get("SAIA_API_KEY", "")
SAIA_MODEL = os.environ.get("SAIA_MODEL", "qwen3.5-35b-a3b")
TUD_API_URL = os.environ.get("TUD_API_URL", "")
TUD_API_KEY = os.environ.get("TUD_API_KEY", "")
TUD_MODEL = os.environ.get("TUD_MODEL", "Qwen3.8/qwen3.8-27b")
OPENAI_API_URL = os.environ.get("OPENAI_API_URL", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o")

# Unhealthy container statuses (Docker)
# Note: Docker's health "starting" state is transient during the healthcheck
# start-period — a container still warming up is NOT unhealthy. Flagging it
# fires false-positive LLM analyses on every normal container start, so it is
# deliberately excluded (matches the documented intent: exited, restarting,
# unhealthy, OOMKilled); a container that never becomes healthy transitions
# to "unhealthy" once its start-period elapses and is then caught.
UNHEALTHY_STATUSES = {
    "exited", "restarting", "dead", "removing",
}
UNHEALTHY_HEALTH = {
    "unhealthy",
}

# Statuses where logs are typically empty or unhelpful
SKIP_LOGS_STATUSES = {"created", "restarting", "removing"}

# ─── State ────────────────────────────────────────────────────────────────────
startup_complete = False
ready = False
shutting_down = False
last_reconcile = 0
last_analysis = ""
model_warmup_time = 0
analysis_cache = {}
analysis_history = deque(maxlen=HISTORY_MAX)
metrics = {
    "reconcile_total": 0,
    "errors_total": 0,
    "unhealthy_containers_total": 0,
    "analyses_total": 0,
    "cache_hits_total": 0,
    "cache_misses_total": 0,
    "llm_calls_total": 0,
    "llm_errors_total": 0,
    "warmup_seconds": 0,
    "model_warmup_seconds": 0,
}


# ─── Docker helpers ───────────────────────────────────────────────────────────
def run_cmd(cmd, timeout=30):
    """Run a command and return (returncode, stdout, stderr)."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout.strip(), result.stderr.strip()
    except Exception as e:
        return 1, "", str(e)


def docker_available():
    """Check if docker CLI is available and the daemon is running."""
    rc, _, _ = run_cmd(["docker", "version", "--format", "json"], timeout=5)
    return rc == 0


def get_containers():
    """List all containers (running and stopped) as JSON.
    Returns a list of dicts with id, name, status, image, health."""
    rc, stdout, _ = run_cmd(
        ["docker", "ps", "-a", "--format",
         "{{.ID}}|{{.Names}}|{{.Status}}|{{.Image}}|{{.State}}|{{.Health}}"],
        timeout=10
    )
    if rc != 0 or not stdout:
        return []

    containers = []
    for line in stdout.split("\n"):
        if not line.strip():
            continue
        parts = line.split("|")
        if len(parts) < 6:
            continue
        cid, name, status, image, state, health = parts[:6]
        containers.append({
            "id": cid,
            "name": name,
            "status": status,
            "image": image,
            "state": state,
            "health": health if health != "none" else "",
        })
    return containers


def get_container_logs(name, tail=50):
    """Fetch recent logs for a container."""
    rc, stdout, _ = run_cmd(["docker", "logs", "--tail", str(tail), name], timeout=10)
    if rc != 0:
        return ""
    return stdout


def get_container_inspect(name):
    """Inspect a container for detailed state, exit code, OOM, etc."""
    rc, stdout, _ = run_cmd(["docker", "inspect", "--format",
                             "{{.State.Status}}|{{.State.ExitCode}}|{{.State.OOMKilled}}|{{.State.Error}}|{{.RestartCount}}",
                             name], timeout=5)
    if rc != 0 or not stdout:
        return None
    parts = stdout.split("|")
    if len(parts) < 5:
        return None
    return {
        "status": parts[0],
        "exit_code": parts[1],
        "oom_killed": parts[2].lower() == "true",
        "error": parts[3],
        "restart_count": parts[4],
    }


def is_unhealthy(container):
    """Determine if a container is unhealthy."""
    state = container.get("state", "")
    health = container.get("health", "")
    status = container.get("status", "").lower()

    # Exited, dead, removing
    if state in UNHEALTHY_STATUSES:
        return True
    # Unhealthy health status
    if health in UNHEALTHY_HEALTH:
        return True
    # OOMKilled in status
    if "oomkilled" in status or "out of memory" in status:
        return True
    # Restarting
    if "restart" in status:
        return True
    return False


def should_skip_logs(container):
    """Skip log fetching for certain states."""
    state = container.get("state", "")
    return state in SKIP_LOGS_STATUSES


# --- Secret scrubber (outbound LLM privacy) ---------------------------------
# Container logs routinely carry credentials (connection URLs with userinfo,
# JWTs, Authorization headers, credential key=value dumps) and internal
# topology (RFC1918 addresses, compose service hostnames, user paths). The
# Go dev-maintenance-bot anonymizes everything it sends to a model; this
# scrubber gives the python observer parity, honouring the dev-agent
# contract line in contracts/agents.yml (privacy.strip: secrets,
# private_ips, internal_hostnames, user_paths).
#
# Env knob: DEV_AGENT_SCRUB=0 (or false/no/off) disables scrubbing for
# tests that need raw payloads. Default ON: nothing credential-shaped may
# reach whichever LLM backend is configured.
SCRUB_ENABLED = os.environ.get("DEV_AGENT_SCRUB", "1").strip().lower() not in (
    "0", "false", "no", "off",
)

# Explicit replacement marker. No prefix of the original material is kept:
# even four surviving characters of a credential are a partial leak.
REDACTED = "[REDACTED]"

# Work caps. The patterns are linear (plain alternations, no nested
# quantifiers), but a pathological multi-megabyte line must never stall the
# reconcile loop: text beyond SCRUB_MAX_CHARS is dropped whole (never
# half-scrubbed), and nesting deeper than SCRUB_MAX_DEPTH is returned
# as-is. The prompt slices logs to their last 2000 chars before scrubbing,
# so these caps are safety nets for odd callers, not the normal path.
SCRUB_MAX_CHARS = 20000
SCRUB_MAX_DEPTH = 8

# Credential key=value / "key": "value" pairs. Key names mirror the
# outbound payload catalog (tests/06-security/llm_outbound.py) and the KB
# PII scan (tests/00-static/check_agent.py); longer alternatives first so
# access_token is not eaten by a bare token match. The key itself survives
# (it tells the model WHICH field was a credential); only the value goes.
_SCRUB_KV_RE = re.compile(
    r"(?i)\b((?:api[_-]?key|apikey|access[_-]?key|accesskey|access[_-]?token|"
    r"refresh[_-]?token|client[_-]?secret|private[_-]?key|authorization|"
    r"proxy[_-]?authorization|credential|cookie|session|bearer|password|"
    r"passwd|passphrase|pwd|pass|secret|token|auth)[\"']?\s*[:=]\s*[\"']?)"
    r"[^\s\"',;}\[\]]+"
)

# Authorization-style header values (Bearer <token>, Basic <b64>).
_SCRUB_AUTH_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/=]{8,}")

# URLs with userinfo (scheme://user:pass@host): the scheme and host
# survive (that is diagnostic value), the user:pass part goes. Covers db
# connection strings (postgres/redis/mysql/amqp/...) and any http(s) URL
# with embedded credentials.
_SCRUB_USERINFO_RE = re.compile(
    r"(?i)(\b[a-z][a-z0-9+.\-]*://)[^\s/@\"']+:[^\s/@\"']+@"
)

# JWTs (header.payload.signature, base64url segments starting eyJ).
_SCRUB_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")

# Long base64/hex runs that look like keys, shared secrets or cert blobs.
# Thresholds sit above anything structural the analysis needs (container
# short-ids are 12 hex chars, UUID segments at most 12).
_SCRUB_B64_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])"
)
_SCRUB_HEX_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32,}(?![0-9a-fA-F])")

# RFC1918 private ranges plus link-local and loopback. Octets stay escaped
# so this file never contains a literal private address.
_SCRUB_IP_RE = re.compile(
    r"\b(?:10\.(?:\d{1,3}\.){2}\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.(?:\d{1,3}\.)\d{1,3}"
    r"|192\.168\.(?:\d{1,3}\.)\d{1,3}"
    r"|169\.254\.(?:\d{1,3}\.)\d{1,3}"
    r"|127\.(?:\d{1,3}\.){2}\d{1,3})\b"
)

# Internal container hostnames: the compose service catalog with optional
# internal domain suffixes, PLUS any hostname carrying an internal-domain
# suffix (db.internal, mail.lan, cache.docker): same strip approach as the
# outbound catalog in tests/06-security/llm_outbound.py; the Go bot's list
# is NOT duplicated here. Container names keep their service suffix
# ("...-portal"), which carries the diagnostic value; only the internal
# hostname token goes.
_SCRUB_HOST_RE = re.compile(
    r"\b(?:opensme|opendesk-sme|sogo6?|paperless|zitadel|stalwart|postgres|"
    r"redis|traefik|kalender|opencloud|invoice-ninja|dev-agent|"
    r"dev-maintenance-bot|predictive-agent|taskfleet|ollama|pgbouncer|"
    r"gotenberg|memcached)"
    r"(?:\.local|\.internal|\.home\.arpa|\.lan|\.compose|\.opensme|\.docker)?\b"
    r"|\b[a-z0-9][a-z0-9-]{1,}"
    r"\.(?:local|internal|home\.arpa|lan|compose|docker)\b",
    re.IGNORECASE,
)

# Absolute user paths (identity material, contract: user_paths).
_SCRUB_HOME_RE = re.compile(r"/(?:home|Users)/[A-Za-z0-9_.-]+|/root\b")

# Dict keys whose VALUE is a credential by construction: scrubbing nested
# structures must not rely on key and value sharing one string.
_SCRUB_KEY_NAMES = {
    "password", "passwd", "passphrase", "pwd", "pass", "secret", "token",
    "apikey", "accesskey", "accesstoken", "refreshtoken", "clientsecret",
    "privatekey", "authorization", "auth", "bearer", "cookie", "session",
    "credential",
}


def _scrub_text(text):
    """Apply every scrub pattern to one string. Never raises."""
    if not text:
        return text
    if len(text) > SCRUB_MAX_CHARS:
        # Cap work per string: the tail is dropped whole, never half-scrubbed.
        text = text[:SCRUB_MAX_CHARS]
    # Order matters: JWTs, URL userinfo and header values first (their
    # shapes are more specific), then generic key=value, then key-shaped
    # base64/hex runs, then topology (IPs, hostnames, user paths).
    text = _SCRUB_JWT_RE.sub(REDACTED, text)
    text = _SCRUB_USERINFO_RE.sub(lambda m: m.group(1) + REDACTED + "@", text)
    text = _SCRUB_AUTH_RE.sub(lambda m: m.group(1) + " " + REDACTED, text)
    text = _SCRUB_KV_RE.sub(lambda m: m.group(1) + REDACTED, text)
    text = _SCRUB_B64_RE.sub(REDACTED, text)
    text = _SCRUB_HEX_RE.sub(REDACTED, text)
    text = _SCRUB_IP_RE.sub(REDACTED, text)
    text = _SCRUB_HOST_RE.sub(REDACTED, text)
    text = _SCRUB_HOME_RE.sub(REDACTED, text)
    return text


def _scrub_value(value, depth):
    """Recursively scrub strings inside nested dict/list structures."""
    if depth > SCRUB_MAX_DEPTH:
        return value
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            key_name = ""
            if isinstance(key, str):
                key_name = key.strip().strip("\"'").replace("_", "").replace("-", "").lower()
            if key_name in _SCRUB_KEY_NAMES and isinstance(item, (str, int, float)):
                # The key itself says the value is a credential: replace
                # scalars wholesale instead of pattern-matching the value.
                out[key] = REDACTED
            else:
                out[key] = _scrub_value(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return type(value)(_scrub_value(v, depth + 1) for v in value)
    return value


def scrub(value):
    """Redact credential-shaped material before it can reach an LLM prompt.

    Accepts a string or a nested dict/list/tuple structure (values are
    scrubbed recursively; dict keys are kept so the shape stays readable).
    Replaced with the explicit [REDACTED] marker: credential key=value and
    key: value pairs (password, token, secret, api key, bearer,
    authorization, cookie, session, ...), Authorization/Bearer header
    values, URL userinfo (scheme user:pass host), JWTs, long key-shaped
    base64/hex runs, RFC1918/private addresses, internal container
    hostnames and user paths. Counters, exit codes, restart counts,
    severities and container-name suffixes survive, so root-cause analysis
    stays useful.

    Contract: stdlib-only, idempotent (scrub(scrub(x)) == scrub(x)),
    never raises on odd input: anything it cannot scrub is returned
    unchanged and nothing is logged (printing the input would re-leak the
    very material being hidden). Work per string is capped
    (SCRUB_MAX_CHARS). DEV_AGENT_SCRUB=0 disables scrubbing (tests only).
    """
    if not SCRUB_ENABLED:
        return value
    try:
        return _scrub_value(value, 0)
    except Exception:
        # A scrubber failure must not take down the reconcile loop, and the
        # failing input must never be printed.
        return value


# ─── LLM analysis ────────────────────────────────────────────────────────────
def call_ollama(prompt, model=None, timeout=None):
    """Call Ollama LLM for analysis. Returns analysis text or empty string.

    `timeout` defaults to the OLLAMA_TIMEOUT request budget; only the
    startup warmup passes the shorter WARMUP_TIMEOUT (T-445).
    """
    model = model or OLLAMA_MODEL
    url = f"{OLLAMA_URL.rstrip('/')}/api/generate"
    payload = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": 0,
            "num_predict": 256,
        },
        "format": "json",
    }).encode()
    try:
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        resp = urllib.request.urlopen(req, timeout=timeout or OLLAMA_TIMEOUT)
        data = json.loads(resp.read())
        return data.get("response", "").strip()
    except Exception as e:
        if LOG_VERBOSITY == "debug":
            print(f"[DEBUG] Ollama error: {e}", flush=True)
        return ""


def call_openai(prompt, api_url=None, api_key=None, model=None, timeout=None):
    """Call an OpenAI-compatible API (LiteLLM, vLLM, SAIA, TUD, OpenAI).

    Works with any endpoint that implements POST /v1/chat/completions or
    POST /chat/completions. This includes:
    - LiteLLM proxy (http://localhost:4000/v1)
    - Local vLLM endpoint (http://localhost:8000/v1)
    - Local llama.cpp endpoint (http://localhost:8080/v1)
    - SAIA, TUD, OpenAI cloud APIs

    `timeout` defaults to the OLLAMA_TIMEOUT request budget; only the
    startup warmup passes the shorter WARMUP_TIMEOUT (T-445).
    """
    api_url = api_url or OPENAI_API_URL
    api_key = api_key or OPENAI_API_KEY
    model = model or OPENAI_MODEL
    endpoint = f"{api_url.rstrip('/')}/chat/completions"
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "temperature": 0,
        "max_tokens": 256,
    }).encode()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        req = urllib.request.Request(endpoint, data=payload, headers=headers)
        resp = urllib.request.urlopen(req, timeout=timeout or OLLAMA_TIMEOUT)
        data = json.loads(resp.read())
        choices = data.get("choices", [])
        if choices:
            return choices[0].get("message", {}).get("content", "").strip()
        return ""
    except Exception as e:
        if LOG_VERBOSITY == "debug":
            print(f"[DEBUG] OpenAI-compatible error: {e}", flush=True)
        return ""


def call_saia(prompt, model=None, timeout=None):
    """Call SAIA LLM API (OpenAI-compatible)."""
    return call_openai(prompt, api_url=SAIA_API_URL, api_key=SAIA_API_KEY,
                       model=model or SAIA_MODEL, timeout=timeout)


def call_tud(prompt, model=None, timeout=None):
    """Call TUD LLM API (OpenAI-compatible)."""
    return call_openai(prompt, api_url=TUD_API_URL, api_key=TUD_API_KEY,
                       model=model or TUD_MODEL, timeout=timeout)


def call_llm(prompt, model=None, timeout=None):
    """Dispatch LLM call based on LLM_BACKEND env var.

    Backends:
    - ollama:  Local Ollama (OLLAMA_URL/api/generate)
    - openai:  OpenAI-compatible (OPENAI_API_URL/chat/completions) — works with LiteLLM, vLLM, llama.cpp
    - saia:    SAIA cloud API (OpenAI-compatible)
    - tud:     TUD LLM service (OpenAI-compatible)

    `timeout` is optional: request-path callers omit it and get the full
    OLLAMA_TIMEOUT budget; only warmup() passes WARMUP_TIMEOUT so a cold
    backend cannot outlive the healthcheck start-period (T-445).
    """
    backend = LLM_BACKEND.lower()
    if backend == "ollama":
        return call_ollama(prompt, model, timeout)
    elif backend == "openai":
        return call_openai(prompt, model=model, timeout=timeout)
    elif backend == "saia":
        return call_saia(prompt, model, timeout)
    elif backend == "tud":
        return call_tud(prompt, model, timeout)
    else:
        # Default to ollama for unknown backends
        return call_ollama(prompt, model, timeout)


def build_analysis_prompt(container, logs, inspect_info):
    """Build the LLM prompt for root-cause analysis.

    Privacy choke point: this is the single place the outbound LLM payload
    is assembled, so every value that originates outside this module
    container name/image/status/state/health, the inspect-derived state
    and error text, and the log tail - passes through scrub() BEFORE it is
    formatted into the prompt. No caller can reach call_llm() with raw
    container data. The static instruction text and the JSON response
    contract below are NOT scrubbed (they carry no data); the agent's own
    HTTP error strings never enter this path, so they stay untouched too.
    """
    name = scrub(container.get("name", "unknown"))
    image = scrub(container.get("image", "unknown"))
    status = scrub(container.get("status", "unknown"))
    state = scrub(container.get("state", "unknown"))
    health = scrub(container.get("health", ""))

    inspect_str = ""
    if inspect_info:
        # Nested structure: scrub() walks the dict values (keys survive,
        # so exit code / OOM / restart counters stay readable).
        clean_inspect = scrub(inspect_info)
        inspect_str = f"""
Exit code: {clean_inspect.get('exit_code', 'N/A')}
OOM killed: {clean_inspect.get('oom_killed', False)}
Restart count: {clean_inspect.get('restart_count', '0')}
Error: {clean_inspect.get('error', 'none')}"""

    # Log tail: slice first (bounds the work), then scrub every line.
    logs_str = scrub(logs[-2000:]) if logs else "(no logs available)"

    return f"""You are a container debugging expert. Analyze this unhealthy Docker container and provide a root cause.

Container: {name}
Image: {image}
Status: {status}
State: {state}
Health: {health or 'N/A'}{inspect_str}

Recent logs (last 50 lines):
{logs_str}

Respond in JSON with these fields:
- analysis: brief root cause (1-2 sentences)
- severity: critical | high | medium | low
- action: recommended fix
- command: docker command to fix (or empty)

JSON:"""


def analyze_container(container, logs, inspect_info):
    """Analyze an unhealthy container with LLM. Returns analysis dict or None."""
    prompt = build_analysis_prompt(container, logs, inspect_info)
    analysis_text = call_llm(prompt)
    if not analysis_text:
        return None
    try:
        result = json.loads(analysis_text)
        result["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        result["container"] = container.get("name", "unknown")
        return result
    except json.JSONDecodeError:
        return {"analysis": analysis_text, "severity": "unknown",
                "action": "manual investigation needed", "command": "",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "container": container.get("name", "unknown")}


# ─── Cache ───────────────────────────────────────────────────────────────────
def cache_key(container):
    """Generate a cache key for a container."""
    return f"{container.get('name', 'unknown')}:{container.get('state', 'unknown')}:{container.get('health', '')}"


def get_cached(key):
    """Get cached analysis if within TTL."""
    if key not in analysis_cache:
        return None
    entry = analysis_cache[key]
    age = time.time() - entry["timestamp"]
    if age < entry["ttl"]:
        entry["hits"] = entry.get("hits", 0) + 1
        metrics["cache_hits_total"] += 1
        return entry
    del analysis_cache[key]
    metrics["cache_misses_total"] += 1
    return None


def set_cached(key, analysis):
    """Cache analysis with adaptive TTL."""
    ttl = ANALYSIS_TTL
    if len(analysis_cache) > 10:
        ttl = min(ttl * 2, ANALYSIS_TTL_MAX)
    # Bound memory: once the cache passes its cap, drop expired entries so
    # stale analyses for long-forgotten containers cannot accumulate.
    if len(analysis_cache) >= CACHE_MAX_ENTRIES:
        now = time.time()
        for k in [k for k, e in analysis_cache.items()
                  if now - e.get("timestamp", 0) >= e.get("ttl", 0)]:
            del analysis_cache[k]
    analysis_cache[key] = {
        "timestamp": time.time(),
        "analysis": analysis,
        "ttl": ttl,
        "hits": 0,
    }


# ─── Reconcile loop ──────────────────────────────────────────────────────────
def load_history():
    """Restore persisted analysis history (survives container restarts).

    The history is written after every reconcile; without this load the
    volume would only ever accumulate files that nothing reads back.
    Malformed/legacy files are dropped silently (best effort).
    """
    global analysis_history
    try:
        with open(HISTORY_FILE, "r") as f:
            data = json.load(f)
        if isinstance(data, list):
            analysis_history = deque(data[-HISTORY_MAX:], maxlen=HISTORY_MAX)
            print(f"[INFO] Restored {len(analysis_history)} history entries", flush=True)
    except (OSError, json.JSONDecodeError):
        pass


def reconcile():
    """Main reconcile loop: detect unhealthy containers, analyze with LLM."""
    global last_reconcile, last_analysis

    metrics["reconcile_total"] += 1
    now = time.time()
    last_reconcile = now

    if not docker_available():
        if LOG_VERBOSITY == "debug":
            print("[DEBUG] Docker not available, skipping reconcile", flush=True)
        return

    containers = get_containers()
    unhealthy = [c for c in containers if is_unhealthy(c)]

    # Filter by watch namespaces (container-name substring match,
    # e.g. "opensme" matches containers named "opensme-portal", ...).
    # Note: this is name-based, NOT the compose project name — container
    # names here are "opensme-*", so a project name like "opensme-compose"
    # would match nothing.
    if WATCH_NAMESPACES and WATCH_NAMESPACES != [""]:
        ns_prefixes = [ns.strip() for ns in WATCH_NAMESPACES if ns.strip()]
        if ns_prefixes:
            unhealthy = [c for c in unhealthy
                         if any(p in c.get("name", "") for p in ns_prefixes)]

    metrics["unhealthy_containers_total"] = len(unhealthy)

    if not unhealthy:
        if metrics["reconcile_total"] % 10 == 0:
            print(f"[INFO] All {len(containers)} containers healthy", flush=True)
        return

    # Limit analyses per cycle
    to_analyze = unhealthy[:MAX_PODS_PER_CYCLE]

    for container in to_analyze:
        key = cache_key(container)
        cached = get_cached(key)
        if cached:
            if LOG_VERBOSITY == "debug":
                print(f"[DEBUG] Cache hit for {container['name']}", flush=True)
            continue

        logs = ""
        if not should_skip_logs(container):
            logs = get_container_logs(container["name"])

        inspect_info = get_container_inspect(container["name"])

        analysis = analyze_container(container, logs, inspect_info)
        if analysis:
            set_cached(key, analysis)
            analysis_history.append(analysis)
            last_analysis = analysis.get("analysis", "")
            metrics["analyses_total"] += 1
            metrics["llm_calls_total"] += 1
            print(f"[INFO] Analyzed {container['name']}: {analysis.get('analysis', 'N/A')}", flush=True)
        else:
            metrics["llm_errors_total"] += 1

    # Persist history
    try:
        with open(HISTORY_FILE, "w") as f:
            json.dump(list(analysis_history), f, indent=2)
    except Exception:
        pass


def warmup():
    """Best-effort, time-bounded startup warmup of the LLM backend.

    Dispatches through call_llm() so the warmup targets the configured
    backend (ollama | openai | saia | tud) instead of always dialing
    OLLAMA_URL. The call is bounded by WARMUP_TIMEOUT (env
    DEV_AGENT_WARMUP_TIMEOUT, default 45s), NOT by the OLLAMA_TIMEOUT
    request budget: the compose healthcheck start-period is 60s, and a
    cold backend given the full 180s would hold startup_complete hostage
    past it, so Docker flips the container to "unhealthy" while it is
    merely booting.

    A warmup timeout is a SOFT failure: exactly one warning line, the
    elapsed time (the timeout value) recorded in metrics as
    warmup_seconds / model_warmup_seconds, and serving continues; the
    first real analysis request still gets the full OLLAMA_TIMEOUT budget.

    Returns the elapsed seconds.
    """
    global model_warmup_time
    t0 = time.time()
    reply = ""
    try:
        reply = call_llm("Hello", timeout=WARMUP_TIMEOUT)
    except Exception:
        # call_llm() already swallows its own backend errors; this belt only
        # guards against the dispatch itself raising so warmup can never
        # abort startup.
        pass
    model_warmup_time = time.time() - t0
    metrics["warmup_seconds"] = round(model_warmup_time, 2)
    metrics["model_warmup_seconds"] = round(model_warmup_time, 2)
    if not reply:
        print(f"[WARN] LLM warmup incomplete after {model_warmup_time:.1f}s "
              f"(DEV_AGENT_WARMUP_TIMEOUT={WARMUP_TIMEOUT}s, "
              f"backend={LLM_BACKEND}): backend cold, slow or unreachable; "
              "continuing to serve, analysis requests keep the "
              f"OLLAMA_TIMEOUT={OLLAMA_TIMEOUT}s budget", flush=True)
    else:
        print(f"[INFO] Model warmup: {model_warmup_time:.1f}s", flush=True)
    return model_warmup_time


def reconcile_loop():
    """Background reconcile loop."""
    global startup_complete
    # Warmup the LLM model: bounded by WARMUP_TIMEOUT (default 45s), not the
    # 180s request budget, so it always fits the 60s healthcheck start-period.
    # A timeout stays soft (warning + metrics, startup continues).
    warmup()

    startup_complete = True
    while not shutting_down:
        try:
            reconcile()
        except Exception as e:
            metrics["errors_total"] += 1
            print(f"[ERROR] Reconcile error: {e}", flush=True)
        time.sleep(RECONCILE_INTERVAL)


# ─── HTTP server ─────────────────────────────────────────────────────────────
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Suppress access logs

    def _json(self, data, code=200):
        body = json.dumps(data, indent=2, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            self._json({"status": "ok" if startup_complete else "starting"})
        elif self.path == "/ready":
            self._json({"ready": ready})
        elif self.path == "/metrics":
            self._json({
                "metrics": metrics,
                "cache_size": len(analysis_cache),
                "history_size": len(analysis_history),
            })
        elif self.path == "/status":
            self._json({
                "operator": OPERATOR_NAME,
                "version": OPERATOR_VERSION,
                "uptime_seconds": round(time.time() - _start_time, 1),
                "last_reconcile": last_reconcile,
                "model_warmup_seconds": metrics.get("model_warmup_seconds", 0),
                "cache_size": len(analysis_cache),
                "history_size": len(analysis_history),
                "docker_available": docker_available(),
            })
        elif self.path == "/history":
            self._json(list(analysis_history))
        elif self.path == "/cache":
            self._json(list(analysis_cache.values()))
        else:
            self._json({"error": "not found"}, 404)


def start_server():
    """Start the HTTP server in a background thread."""
    global ready
    # Threading server: /status (and /metrics) run blocking `docker` CLI
    # calls; on a single-threaded server one slow request would stall the
    # /healthz and /ready probes past the compose healthcheck timeout.
    server = http.server.ThreadingHTTPServer(("0.0.0.0", METRICS_PORT), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ready = True
    print(f"[INFO] Metrics server on :{METRICS_PORT}", flush=True)
    return server


# ─── Main ────────────────────────────────────────────────────────────────────
_start_time = time.time()


def signal_handler(signum, frame):
    global shutting_down
    shutting_down = True
    print(f"[INFO] Received signal {signum}, shutting down...", flush=True)


def main():
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    print(f"[INFO] === {OPERATOR_NAME} v{OPERATOR_VERSION} starting ===", flush=True)
    print(f"[INFO] Docker available: {docker_available()}", flush=True)
    print(f"[INFO] LLM: {LLM_BACKEND} / {OLLAMA_MODEL}", flush=True)
    print(f"[INFO] Reconcile interval: {RECONCILE_INTERVAL}s", flush=True)

    # Restore persisted history (volume-backed) before serving
    load_history()

    # Start metrics server
    server = start_server()

    # Start reconcile loop (blocks until shutdown)
    reconcile_loop()

    server.shutdown()
    print("[INFO] Shutdown complete", flush=True)


if __name__ == "__main__":
    main()
