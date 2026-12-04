"""Configuration for predictive-agent v4.0."""

import os

# ─── Core ────────────────────────────────────────────────────────────────────
OPERATOR_NAME = os.environ.get("OPERATOR_NAME", "opensme-predictive-agent")
OPERATOR_NAMESPACE = os.environ.get("OPERATOR_NAMESPACE", "opensme-predictive-agent")
OPERATOR_VERSION = "4.0.0"
WATCH_NAMESPACES = os.environ.get(
    "OPERATOR_WATCH_NAMESPACES", "opensme,default,llm"
).split(",")
SKIP_NAMESPACES = {"opensme-predictive-agent"}

# ─── LLM Backend ─────────────────────────────────────────────────────────────
LLM_BACKEND = os.environ.get("LLM_BACKEND", "ollama")  # ollama, saia, openai
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama.llm.svc.cluster.local:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3-30b-a3b:latest")
OLLAMA_TIMEOUT = int(os.environ.get("OLLAMA_TIMEOUT", "180"))

SAIA_API_URL = os.environ.get("SAIA_API_URL", "https://api.saia.ai/v1")
SAIA_API_KEY = os.environ.get("SAIA_API_KEY", "")
SAIA_MODEL = os.environ.get("SAIA_MODEL", "qwen3.5-35b-a3b")

OPENAI_API_URL = os.environ.get("OPENAI_API_URL", "https://api.openai.com/v1")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o")

# TUD_* is the legacy env name of the generic OpenAI-compatible external
# backend slot; the TU Darmstadt service behind it was decommissioned 2026-12-03
# (keys blocked upstream) — the slot now defaults to the hessian.AI HiP gateway.
TUD_API_URL = os.environ.get("TUD_API_URL", "https://hip-gw.hessian.ai/v1")
TUD_API_KEY = os.environ.get("TUD_API_KEY", "")
TUD_MODEL = os.environ.get("TUD_MODEL", "Qwen3.8/qwen3.8-27b")

# ─── Reconcile ───────────────────────────────────────────────────────────────
RECONCILE_INTERVAL = int(os.environ.get("RECONCILE_INTERVAL", "60"))
# ── Loki triage scan (periodic log investigation) ──────────────────────────
# When LOKI_URL is set and LOKI_SCAN_SECONDS > 0, the reconcile loop also
# asks Loki for error clusters on this host and feeds each *new* cluster
# (24h suppression window) through the same scrub+LLM pipeline the
# unhealthy-container analysis uses. Findings land in /history.
LOKI_URL = os.environ.get("PREDICTIVE_AGENT_LOKI_URL", "")
LOKI_SCAN_SECONDS = int(os.environ.get("PREDICTIVE_AGENT_LOKI_SCAN", "0"))
LOKI_HOST_LABEL = os.environ.get("PREDICTIVE_AGENT_LOKI_HOST", "")
LOKI_WINDOW = os.environ.get("PREDICTIVE_AGENT_LOKI_WINDOW", "30m")
# ── Matrix reporting (v4.2) ────────────────────────────────────────────────
# When URL, token and room are all set, every Loki triage finding is also
# posted to that Matrix room (best effort: a failed send is logged, never
# raised). Any empty value disables the feature.
MATRIX_URL = os.environ.get("PREDICTIVE_AGENT_MATRIX_URL", "")
MATRIX_TOKEN = os.environ.get("PREDICTIVE_AGENT_MATRIX_TOKEN", "")
MATRIX_ROOM = os.environ.get("PREDICTIVE_AGENT_MATRIX_ROOM", "")
STATE_PATH = os.environ.get("PREDICTIVE_AGENT_STATE", "/var/lib/predictive-agent/state")
ANALYSIS_TTL = int(os.environ.get("ANALYSIS_TTL", "300"))
ANALYSIS_TTL_MAX = int(os.environ.get("ANALYSIS_TTL_MAX", "1200"))
MAX_PODS_PER_CYCLE = int(os.environ.get("MAX_PODS_PER_CYCLE", "3"))
LOG_VERBOSITY = os.environ.get("LOG_VERBOSITY", "info")

# ─── Prediction ──────────────────────────────────────────────────────────────
PREDICTION_ENABLED = os.environ.get("PREDICTION_ENABLED", "true").lower() == "true"
PREDICTION_RISK_THRESHOLD = float(os.environ.get("PREDICTION_RISK_THRESHOLD", "0.5"))

# ─── Kalman Filter ───────────────────────────────────────────────────────────
KALMAN_PROCESS_NOISE = float(os.environ.get("KALMAN_PROCESS_NOISE", "1.0"))
KALMAN_MEASUREMENT_NOISE = float(os.environ.get("KALMAN_MEASUREMENT_NOISE", "100.0"))

# ─── Persistence ─────────────────────────────────────────────────────────────
STATE_MODEL_FILE = os.environ.get("STATE_MODEL_FILE", "/var/lib/opensme/state-model.json")
PREDICTIONS_FILE = os.environ.get("PREDICTIONS_FILE", "/var/lib/opensme/predictions.json")
HISTORY_FILE = os.environ.get("HISTORY_FILE", "/var/lib/opensme/analysis-history.json")
HISTORY_MAX = int(os.environ.get("HISTORY_MAX", "100"))

# ─── HTTP ────────────────────────────────────────────────────────────────────
HEALTH_PORT = int(
    os.environ.get("OPERATOR_HEALTH_PROBE_BIND_ADDRESS", "0.0.0.0:8081").split(":")[-1]
)
METRICS_PORT = int(
    os.environ.get("OPERATOR_METRICS_BIND_ADDRESS", "0.0.0.0:8080").split(":")[-1]
)

# ─── Unhealthy pod statuses ──────────────────────────────────────────────────
UNHEALTHY_STATUSES = {
    "CrashLoopBackOff", "Error", "OOMKilled", "ImagePullBackOff", "ErrImagePull",
    "ContainerCreating", "PodInitializing", "CreateContainerError",
    "CreateContainerConfigError", "RunContainerError", "InvalidImageName",
    "RegistryUnavailable", "Evicted", "Pending", "Failed", "Unknown",
}

SKIP_LOGS_STATUSES = {
    "ImagePullBackOff", "ErrImagePull", "ContainerCreating",
    "PodInitializing", "CreateContainerError", "CreateContainerConfigError", "Pending",
}

# ─── Markov States ───────────────────────────────────────────────────────────
MARKOV_STATES = ["HEALTHY", "DEGRADED", "STRESSED", "CRITICAL", "FAILED", "RECOVERED"]
