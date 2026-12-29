# Audit: dev-maintenance-bot watch/reconcile subsystem (DA-1)

Date: 2026 · Scope: `monitoring/nix/dev-agent-files/dev_agent.py`, `monitoring/dev-agent.yml`,
`opensme-dev-agent/Dockerfile`, `monitoring/nix/dev-agent-files/{Dockerfile,entrypoint.sh,healthcheck.sh}`,
`.pi/extensions/opensme-dev-agent.ts`. Method: static read-and-fix. No docker stack started.

## Findings

| # | SEV | Area | Location | What is wrong | Fix |
|---|-----|------|----------|---------------|-----|
| F1 | HIGH | watch | `monitoring/dev-agent.yml:59` | Python agent filters by **container-name substring**, but the overlay defaulted `OPERATOR_WATCH_NAMESPACES` to `opensme-compose` (copied from the Go bot's exact-match project-label default). The stack's containers are explicitly named `opensme-*` (opensme-traefik, …), so the substring `opensme-compose` matched **zero** containers — the agent silently watched nothing by default. The `.env.example` already documents the correct `opensme,default`. | Applied: default → `opensme,default` (+ comment explaining the two different filter models). |
| F2 | HIGH | pi extension | `.pi/extensions/opensme-dev-agent.ts:20-21` | `STATE_VOL = "opensme_dev-maintenance-bot-state"` does not name the volume the stack actually creates. Compose prefixes volumes with the project name (verified `opensme-compose` on a running container; `scripts/backup.sh:163` default). `docker run -v` then **auto-creates** a different, empty volume, so `/status` and `/diag` read nothing persisted. Tests/03-smoke has the same stale name (out of scope). | Applied: default → `opensme-compose_dev-maintenance-bot-state`, overridable via `DEV_AGENT_STATE_VOL`. |
| F3 | MED | reconcile | `dev_agent.py:493` | Startup warmup always dialed `call_ollama` no matter what `LLM_BACKEND` is set to. For saia/tud/openai deployments it warmed up (and could stall up to `OLLAMA_TIMEOUT`=180s) on the wrong endpoint before `startup_complete` — while Docker's start-period is only 60s → flapping "unhealthy". | Applied: warmup now dispatches through `call_llm("Hello")` (respects backend). |
| F4 | MED | watch | `dev_agent.py:72` | `UNHEALTHY_HEALTH` included `"starting"` — a transient Docker health state during the healthcheck start-period. Every normally-starting container was flagged unhealthy and sent to the LLM (false positives, wasted calls/noise). The module docstring's own contract is "exited, restarting, unhealthy, OOMKilled". A never-healthy container transitions to `unhealthy` anyway after start-period. | Applied: removed `"starting"` from the set (+ comment). |
| F5 | MED | HTTP | `dev_agent.py:559` | Single-threaded `HTTPServer` with a blocking `docker_available()` (up to 5s `run_cmd`) in the `/status` request path — one slow request stalls `/healthz` and `/ready` past the compose healthcheck timeout (5s). | Applied: `ThreadingHTTPServer` (stdlib). |
| F6 | MED | cache | `dev_agent.py:46,382` | `analysis_history` is bounded (`HISTORY_MAX` deque, persisted) but `analysis_cache` is unbounded: stale entries are only dropped on lookup, so never-revisited keys (e.g. state-churn names) accumulate on a long-running agent; `/cache` and `/metrics` dump them all. | Applied: cap `CACHE_MAX_ENTRIES` (default 500), prune expired entries past the cap. |
| F7 | LOW | version drift | `dev_agent.py:31` vs `monitoring/dev-agent.yml:53` | `OPERATOR_VERSION` was hardcoded `"3.1.0-docker"` while compose/entrypoint pass/echo `"3.1.0"` — `/status` and the startup banner disagree with the entrypoint banner. | Applied: read from env, fallback `"3.1.0-docker"` (entrypoint default unchanged). |
| F8 | LOW | config drift | `monitoring/dev-agent.yml:84`, Dockerfiles EXPOSE 8081 | `OPERATOR_HEALTH_PROBE_BIND_ADDRESS: 0.0.0.0:8081` is dead: the agent consolidated all endpoints on the `OPERATOR_METRICS_BIND_ADDRESS` port (8080) and never reads the 8081 var. Harmless, cosmetic surface. | Deferred (cosmetic; no behavior impact). |

## Recommended follow-ups (deferred by design)

1. **CLOSED (T-446) smoke test volume name**: `tests/03-smoke/check_dev_agent.sh` no longer
   hardcodes the unprefixed `opensme_dev-maintenance-bot-state` name (it only ever passed
   because `docker run -v` auto-creates a throwaway EMPTY volume). The script now resolves the
   real volume, in order: an explicit `DEV_AGENT_STATE_VOL` override, else the
   `dev-maintenance-bot` service's `/var/lib/opensme` volume derived from
   `docker compose -f docker-compose.yml -f monitoring/dev-agent.yml --profile maintenance
   config --format json` (compose reports the logical name on the service entry; the real
   project-prefixed name comes from the top-level volumes map), else the
   `${COMPOSE_PROJECT_NAME:-opensme-compose}_dev-maintenance-bot-state` default with a clear
   informational line when compose config is unavailable. The resolved volume must already
   exist (`docker volume inspect`): a missing or renamed volume fails the check with an
   actionable message instead of being silently auto-created and masked. Image build, one-shot
   run, healthz and evidence probes are unchanged and still consume `STATE_VOL`. Gated by
   `tests/00-static/check_agent.py` plus the `dev-agent-state-volume-hardcoded` tooth in
   `tests/00-static/check_mutations.py`.
2. **CLOSED (T-445) warmup timeout vs start-period**: the startup warmup no longer
   rides the 180s request budget. `dev_agent.py` declares a dedicated
   `WARMUP_TIMEOUT = int(os.environ.get("DEV_AGENT_WARMUP_TIMEOUT", "45"))` and
   `warmup()` passes it down (`call_llm("Hello", timeout=WARMUP_TIMEOUT)`), while
   `call_ollama()` / `call_openai()` still default to `OLLAMA_TIMEOUT` when no
   explicit timeout is passed, so the normal analysis request path is unchanged.
   A warmup timeout is a soft failure: exactly one `[WARN]` line, the elapsed
   time (the timeout value) recorded in metrics as `warmup_seconds` /
   `model_warmup_seconds`, and serving continues, so `startup_complete` flips
   without waiting for the model, so a cold backend can no longer hold the
   container in "starting" past the healthcheck start-period. The overlay
   passes `DEV_AGENT_WARMUP_TIMEOUT` (default 45s, with a comment explaining
   the start-period relationship) and its dev-agent healthcheck declares
   `start_period: 60s`, which covers the warmup default; the probe itself
   stays disabled by default (the 2026-12-10 OpenVZ runc-exec quirk, see
   b4915ab) but is now a knob (`DEV_AGENT_HEALTHCHECK_DISABLE`), so a host
   that re-enables it inherits the same start-period budget. No other
   service, resource limit or port was touched. Gated by
   `tests/00-static/check_agent.py` (module default <= 60s, warmup call uses
   `WARMUP_TIMEOUT`, request path keeps `OLLAMA_TIMEOUT`, overlay pass-through
   and `start_period >=` default) plus the `dev-agent-warmup-timeout-reverted`
   tooth in `tests/00-static/check_mutations.py`.
3. **CLOSED (T-444) python observer secret scrubber**: `dev_agent.py` now ships a stdlib-only
   `scrub()` (anonymizer parity with the Go bot): credential key=value / key: value pairs
   (password, passwd, pwd, secret, token, api key, access/refresh token, client secret,
   authorization, bearer, cookie, session, credential), Authorization/Bearer header values,
   URLs with userinfo (scheme user:pass host), JWTs, long key-shaped base64/hex runs, RFC1918
   addresses, internal container hostnames and user paths are replaced with the explicit
   `[REDACTED]` marker (no secret prefix is kept). `build_analysis_prompt()`, the single place
   the outbound LLM payload is assembled, passes every container field, inspect-derived error
   text and log line through `scrub()` before formatting, so no future caller can reach the LLM
   backend with raw container data; counters, exit codes, restart counts, severities and
   container-name suffixes survive, and the JSON response contract the model is asked for is
   unchanged. Scrubbing is idempotent, never raises on odd input (odd input is returned
   unchanged and never logged), caps work per string, and can be disabled for tests via
   `DEV_AGENT_SCRUB=0` (default ON, documented in the module). Gated by
   `tests/00-static/check_agent.py` (source-level prompt-path pin plus behavioural
   scrub/prompt assertions) and the `dev-agent-scrub-prompt-bypassed` mutation tooth in
   `tests/00-static/check_mutations.py`; the Go bot is untouched.
4. **CLOSED (T-446) typed the state-volume lookup**: the pi extension
   (`.pi/extensions/opensme-dev-agent.ts`) replaces the constant-only lookup with
   `resolveStateVolume()`: `DEV_AGENT_STATE_VOL` override, else the
   `dev-maintenance-bot` service's `/var/lib/opensme` volume parsed from
   `docker compose config --format json` (run from the repo root, synchronous via `execSync`,
   bounded by a 10s timeout, wrapped so any failure falls back instead of throwing), else the
   project-prefixed default (`${COMPOSE_PROJECT_NAME:-opensme-compose}_dev-maintenance-bot-state`).
   This eliminates F2-class regressions under a custom `COMPOSE_PROJECT_NAME`, and the command
   semantics of /status, /heal, /diag, /drafts, /approve, /reject and /feedback are unchanged.
   Gated by `tests/00-static/check_agent.py` (override knob + discovery/fallback path pinned)
   together with the smoke-check half in follow-up 1 and the same
   `dev-agent-state-volume-hardcoded` tooth.
5. **Expose `CACHE_MAX_ENTRIES` in `monitoring/dev-agent.yml`** if operators want to tune it.

## Verified clean

- **Loop resilience**: `reconcile()` is wrapped in try/except; `run_cmd` returns `(1,"",exc)` for any
  failure incl. `TimeoutExpired`; `call_*`/`analyze_container` swallow their own errors — one bad
  container or LLM call cannot abort the loop.
- **Timeouts bounded**: all `run_cmd` calls bounded (5/10/30s) and all LLM calls bounded
  (`OLLAMA_TIMEOUT`); no unbounded network/subprocess waits remain.
- **History persistence + bounds**: `load_history()` restores the volume file, drops malformed data
  silently, deque is `maxlen=HISTORY_MAX`, file rewritten each reconcile — survives restarts, bounded.
- **Secret hygiene**: API keys are env-only, never logged; HTTP Authorization header never printed
  (urllib errors carry no headers); prompts carry only container metadata + logs; no `eval`/`exec`/
  `pickle` of model output (output parsed with `json.loads` only).
- **Path/env consistency**: `WORKDIR /opt/dev-agent` + `COPY dev_agent.py entrypoint.sh healthcheck.sh`
  match `entrypoint.sh`'s `exec python3 /opt/dev-agent/dev_agent.py`; runtime dirs (`/var/lib/opensme`,
  `/var/log/opensme`, `/var/cache/opensme`, `/run/opensme`) are created by entrypoint and matched by
  `HISTORY_FILE`, the `dev-agent-state:/var/lib/opensme` mount and the Dockerfile `VOLUME`.
- **healthcheck wiring**: Dockerfile `healthcheck.sh liveness` and compose `curl :8080/healthz` both
  probe the single server (port parsed from `OPERATOR_METRICS_BIND_ADDRESS`, `##*:`); python:3.13-slim
  ships curl. Python 3.13 vs stdlib-only code: compatible.
- **Go bot vs python observer separation**: `dev-maintenance-bot` (Go, one-shot, exact project-label
  match, `DEV_AGENT_WATCH=opensme-compose` **correct**) vs `dev-agent` (python, name-substring match,
  now defaulting to `opensme` **correct**) — `DEV_AGENT_LLM_BACKEND` opt-in isolation intact.

## Verification

Acceptance gate passed: `test -s docs/audits/dev-agent-watch.md` ✓ ·
`python3 -m py_compile dev_agent.py` ✓ · `bash -n entrypoint.sh` ✓ · `bash -n healthcheck.sh` ✓ ·
`monitoring/dev-agent.yml` YAML-valid ✓.
