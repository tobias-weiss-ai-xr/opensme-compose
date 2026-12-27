#!/usr/bin/env python3
"""
intercom-broker/app.py — openSME-tailored OIDC API broker (BFF).

This is a separate service from the portal's notes/broadcast intercom.
It authenticates a browser/session through Zitadel, exchanges the subject
token for per-app project-audience JWTs, and reverse-proxies internal app
routes (OpenCloud, SOGo6, Paperless, Notes, Matrix, CalRS).

The broker is internal-only by default. It has no Traefik router in
services/intercom-broker.yml; add an explicitly protected edge only if a
browser-facing deployment needs one.

Run: python3 app.py   (PORT=8080)
"""

import base64
import json
import os
import hmac
import secrets
import signal
import sys
import time
import uuid
from urllib.parse import quote, urlencode

import requests
from flask import Flask, Response, jsonify, make_response, redirect, request

try:
    import redis
except ImportError:  # pragma: no cover - optional for local test
    redis = None

# ── Configuration ────────────────────────────────────────────────

def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def bool_env(name: str, default: bool = False) -> bool:
    return env(name, str(default)).lower() in {"1", "true", "yes", "on"}


app = Flask(__name__)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agents  # noqa: E402  (directory + /agents routes, admin-gated)
app.secret_key = env("INTERCOM_BROKER_SESSION_SECRET", secrets.token_hex(32))

ISSUER_BASE_URL = env("ISSUER_BASE_URL", "https://auth.example").rstrip("/")
AUTHORIZE_URL = env(
    "INTERCOM_BROKER_AUTHORIZE_URL",
    ISSUER_BASE_URL + "/oauth/v2/authorize",
)
TOKEN_URL = env(
    "INTERCOM_BROKER_TOKEN_URL",
    ISSUER_BASE_URL + "/oauth/v2/token",
)
USERINFO_URL = env(
    "INTERCOM_BROKER_USERINFO_URL",
    ISSUER_BASE_URL + "/oidc/v1/userinfo",
)
REDIRECT_URI = env(
    "INTERCOM_BROKER_REDIRECT_URI",
    "https://broker.example/callback",
)
CLIENT_ID = env("INTERCOM_BROKER_OIDC_CLIENT_ID")
CLIENT_SECRET = env("INTERCOM_BROKER_OIDC_CLIENT_SECRET")

SESSION_COOKIE = "intercom_broker_sid"
# Double-submit CSRF token: set as a JS-readable cookie at session creation,
# required back as X-CSRF-Token on every /broker/* mutation. SameSite=Strict
# keeps the cookie out of cross-site navigation; the header requirement holds
# even when Origin headers are absent or misconfigured.
CSRF_COOKIE = "INTERCOM_BROKER_CSRF"
CSRF_HEADER = "X-CSRF-Token"
STATE_COOKIE = "intercom_broker_state"
PUBLIC_URL = env(
    "INTERCOM_BROKER_PUBLIC_URL", "http://intercom-broker:8080"
).rstrip("/")
ALLOWED_ORIGINS = {
    o.strip().rstrip("/")
    for o in env("INTERCOM_BROKER_ALLOWED_ORIGINS", "").split(",")
    if o.strip()
}
SESSION_TTL = int(env("INTERCOM_BROKER_SESSION_TTL", "86400"))
COOKIE_SECURE = (
    bool_env("INTERCOM_BROKER_SESSION_COOKIE_SECURE", False)
    or PUBLIC_URL.startswith("https://")
)
MAX_BODY_BYTES = int(env("INTERCOM_BROKER_MAX_BODY_BYTES", "2097152"))
MEMORY_SESSION_MAX = int(env("INTERCOM_BROKER_MEMORY_SESSION_MAX", "1000"))
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES

TOKEN_EXCHANGE_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"
JWT_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:jwt"

PROJECT_ENV = {
    "opencloud": "INTERCOM_BROKER_OC_PROJECT_ID",
    "sogo6": "INTERCOM_BROKER_SOGO_PROJECT_ID",
    "paperless": "INTERCOM_BROKER_PAPERLESS_PROJECT_ID",
    "notes": "INTERCOM_BROKER_NOTES_PROJECT_ID",
    "matrix": "INTERCOM_BROKER_SYNAPSE_PROJECT_ID",
    "calendar": "INTERCOM_BROKER_CALRS_PROJECT_ID",
    "pipeline": "INTERCOM_BROKER_PIPELINE_PROJECT_ID",
}
PROJECT_IDS = {app_key: env(var) for app_key, var in PROJECT_ENV.items()}

TARGETS = {
    "opencloud": env("INTERCOM_BROKER_OPENCLOUD_URL", "http://opencloud:9200"),
    "sogo6": env("INTERCOM_BROKER_SOGO6_URL", "http://sogo6-server:5000"),
    "paperless": env("INTERCOM_BROKER_PAPERLESS_URL", "http://paperless-ngx:8000"),
    "notes": env("INTERCOM_BROKER_NOTES_URL", "http://notes-backend:8000"),
    "matrix": env("INTERCOM_BROKER_MATRIX_URL", "http://synapse:8008"),
    "calendar": env("INTERCOM_BROKER_CALRS_URL", "http://calendar:3000"),
    "pipeline": env("INTERCOM_BROKER_PIPELINE_URL", "http://pipeline:8091"),
}
CLOUD_BACKEND = env("CLOUD_BACKEND", "opencloud")

# ── App-token apps: static per-app credentials ────────────────────
# JWT-class apps authenticate per-user (RFC 8693 exchange against a
# project audience). Business apps whose REST API is guarded by a
# STATIC app credential have no OIDC resource server to exchange
# against — Invoice Ninja wants X-API-TOKEN, RaisFast and nosdesk
# authenticate API tokens via the standard `Authorization: Bearer`
# header (verified from upstream sources: raisfast resolve_bearer
# discriminates rf_* tokens from JWTs by prefix; nosdesk's
# middleware/api_token.rs extracts the Bearer token), and LimeSurvey's
# RemoteControl wants an admin session key inside the JSON-RPC body. The
# broker forwards ITS OWN credential from its environment (single .env
# source, never a browser-supplied token; errors name the variable,
# like validate_config — the value is never echoed).
APP_TOKEN_ENVS = {
    "invoice": "INTERCOM_BROKER_NINJA_API_TOKEN",
    "store": "INTERCOM_BROKER_STORE_API_TOKEN",
    "support": "INTERCOM_BROKER_NOSDESK_API_TOKEN",
}
# (header name, value prefix): invoice wants a bare header; the
# Bearer-class apps need the scheme prefix in front of the raw token.
APP_TOKEN_HEADERS = {
    "invoice": ("X-API-TOKEN", ""),
    "store": ("Authorization", "Bearer "),
    "support": ("Authorization", "Bearer "),
}
# MCP method allowance: the default stays read-only (GET/HEAD/PROPFIND),
# but invoice + surveys speak POST-convention RPCs even for reads, and
# store + support get POST as a deliberate write allowance (order
# capture, ticket creation) — both ride scoped app tokens, so the app
# side can narrow what the AI may do.
MCP_APP_POST = {"invoice", "surveys", "store", "support"}
SURVEYS_ADMIN_USER = env("INTERCOM_BROKER_SURVEYS_ADMIN_USER", "admin")
SURVEYS_ADMIN_PASSWORD = env("INTERCOM_BROKER_SURVEYS_ADMIN_PASSWORD")

TARGETS.update({
    "invoice": env("INTERCOM_BROKER_INVOICE_URL", "http://invoiceninja:80"),
    "surveys": env("INTERCOM_BROKER_LIMESURVEY_URL", "http://limesurvey:8080"),
    "store": env("INTERCOM_BROKER_STORE_URL", "http://store:9898"),
    "support": env("INTERCOM_BROKER_NOSDESK_URL", "http://nosdesk:8080"),
})
MATRIX_AS_SECRET = env("INTERCOM_BROKER_MATRIX_AS_SECRET", env("MATRIX_AS_SECRET"))
MATRIX_USER_MAP: dict[str, str] = {}
_matrix_map_raw = env("INTERCOM_BROKER_MATRIX_USER_MAP")
if _matrix_map_raw:
    try:
        parsed = json.loads(_matrix_map_raw)
        if isinstance(parsed, dict):
            MATRIX_USER_MAP = {str(k): str(v) for k, v in parsed.items()}
    except json.JSONDecodeError as exc:
        print(f"intercom-broker: invalid INTERCOM_BROKER_MATRIX_USER_MAP: {exc}",
              file=sys.stderr)

BROKER_METHODS = [
    "GET", "HEAD", "POST", "PUT", "PATCH", "DELETE",
    "OPTIONS", "PROPFIND", "MKCOL", "COPY", "MOVE",
]

MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_APP_KEYS = [
    "opencloud", "sogo6", "paperless", "notes", "matrix", "calendar",
    "invoice", "surveys", "store", "support",
]
MCP_ALLOWED_METHODS = [
    m.strip().upper()
    for m in env(
        "INTERCOM_BROKER_MCP_ALLOWED_METHODS", "GET,HEAD,PROPFIND"
    ).split(",")
    if m.strip()
]
BROKER_TOOL = {
    "name": "broker_request",
    "description": "Call an internal openSME app through the authenticated broker.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "app": {"type": "string", "enum": MCP_APP_KEYS},
            "method": {"type": "string", "enum": MCP_ALLOWED_METHODS,
                       "default": "GET"},
            "path": {"type": "string"},
            "body": {"type": "object"},
        },
        "required": ["app", "path"],
    },
}

# ── Session store ────────────────────────────────────────────────

redis_client = None
if redis is not None and env("INTERCOM_BROKER_REDIS_URL"):
    try:
        redis_client = redis.Redis.from_url(
            env("INTERCOM_BROKER_REDIS_URL"), decode_responses=True
        )
        redis_client.ping()
    except Exception as exc:  # pragma: no cover - startup warning
        print(f"intercom-broker: redis unavailable, using memory sessions: {exc}",
              file=sys.stderr)
        redis_client = None

memory_sessions: dict[str, dict] = {}


def _prune_memory_sessions() -> None:
    now = int(time.time())
    for sid, data in list(memory_sessions.items()):
        if data.get("expires_at", 0) <= now:
            memory_sessions.pop(sid, None)
    if len(memory_sessions) > MEMORY_SESSION_MAX:
        oldest = sorted(
            memory_sessions,
            key=lambda s: memory_sessions[s].get("expires_at", 0),
        )[: len(memory_sessions) - MEMORY_SESSION_MAX]
        for sid in oldest:
            memory_sessions.pop(sid, None)


def _memory_session(sid: str) -> dict | None:
    _prune_memory_sessions()
    data = memory_sessions.get(sid)
    if data is not None and data.get("expires_at", 0) <= int(time.time()):
        memory_sessions.pop(sid, None)
        return None
    return data


def load_session(sid: str | None) -> dict | None:
    if not sid:
        return None
    if redis_client is not None:
        try:
            raw = redis_client.get(f"broker:session:{sid}")
        except Exception as exc:  # Redis outage: fail safe to memory
            print(f"intercom-broker: redis read failed: {exc}", file=sys.stderr)
            return _memory_session(sid)
        if raw is None:
            return _memory_session(sid)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None
    return _memory_session(sid)


def save_session(sid: str, data: dict) -> None:
    data = dict(data)
    data["expires_at"] = int(time.time()) + SESSION_TTL
    if redis_client is not None:
        try:
            redis_client.setex(
                f"broker:session:{sid}", SESSION_TTL, json.dumps(data)
            )
            return
        except Exception as exc:  # Redis outage: keep the running process alive
            print(f"intercom-broker: redis write failed: {exc}", file=sys.stderr)
    memory_sessions[sid] = data
    _prune_memory_sessions()


def delete_session(sid: str | None) -> None:
    if not sid:
        return
    if redis_client is not None:
        try:
            redis_client.delete(f"broker:session:{sid}")
            return
        except Exception as exc:
            print(f"intercom-broker: redis delete failed: {exc}", file=sys.stderr)
    memory_sessions.pop(sid, None)


# ── Auth helpers ─────────────────────────────────────────────────

def audience_scope(project_id: str) -> str:
    return f"urn:zitadel:iam:org:project:id:{project_id}:aud"


def login_scopes() -> str:
    scopes = ["openid", "profile", "email", "offline_access"]
    for project_id in sorted(set(PROJECT_IDS.values())):
        if project_id:
            scopes.append(audience_scope(project_id))
    return " ".join(scopes)


def build_authorize_url(state: str) -> str:
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": login_scopes(),
        "state": state,
    }
    return AUTHORIZE_URL + "?" + urlencode(params)


def client_secret_basic_header() -> str:
    """Zitadel client_secret_basic: URL-encode id/secret, then Base64."""
    if not CLIENT_ID or not CLIENT_SECRET:
        raise BrokerError("intercom-broker OIDC client credentials are missing")
    raw = quote(CLIENT_ID, safe="") + ":" + quote(CLIENT_SECRET, safe="")
    return "Basic " + base64.b64encode(raw.encode()).decode()


def oidc_token_request(data: dict) -> dict:
    # Zitadel's authorization_code and token-exchange grants authenticate the
    # confidential client via the Basic header. Sending client_id/secret only
    # in the form body is rejected with invalid_client on token-exchange.
    resp = requests.post(
        TOKEN_URL,
        data=data,
        headers={"Authorization": client_secret_basic_header()},
        timeout=20,
    )
    if resp.status_code != 200:
        raise BrokerError(
            f"oidc token endpoint returned {resp.status_code}: {resp.text[:200]}"
        )
    try:
        return resp.json()
    except json.JSONDecodeError as exc:
        raise BrokerError(f"oidc token response is not JSON: {exc}") from exc


def exchange_code(code: str) -> dict:
    return oidc_token_request({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
    })


def refresh_subject_token(session: dict, sid: str) -> bool:
    refresh_token = session.get("refresh_token", "")
    if not refresh_token:
        return False
    data = oidc_token_request({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    })
    access_token = data.get("access_token")
    if not access_token:
        return False
    session["access_token"] = access_token
    session["refresh_token"] = data.get("refresh_token", refresh_token)
    save_session(sid, session)
    return True


def fetch_userinfo(access_token: str) -> dict:
    resp = requests.get(
        USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=20,
    )
    if resp.status_code != 200:
        raise BrokerError(
            f"userinfo endpoint returned {resp.status_code}: {resp.text[:200]}"
        )
    try:
        return resp.json()
    except json.JSONDecodeError as exc:
        raise BrokerError(f"userinfo response is not JSON: {exc}") from exc


def exchange_app_token(session: dict, sid: str, app_key: str) -> str:
    tokens = session.setdefault("app_tokens", {})
    entry = tokens.get(app_key)
    if isinstance(entry, dict) and entry.get("expires_at", 0) > time.time():
        return entry["token"]
    if isinstance(entry, str):
        # Legacy session shape: use it once, then replace with expiring state.
        return entry

    project_id = PROJECT_IDS.get(app_key)
    if not project_id:
        raise BrokerError(f"project audience missing for {app_key}")

    payload = {
        "grant_type": TOKEN_EXCHANGE_GRANT,
        "subject_token": session.get("access_token", ""),
        "subject_token_type": ACCESS_TOKEN_TYPE,
        "requested_token_type": JWT_TOKEN_TYPE,
        "audience": project_id,
        "scope": "openid",
    }
    try:
        data = oidc_token_request(payload)
    except BrokerError:
        if not refresh_subject_token(session, sid):
            raise
        payload["subject_token"] = session["access_token"]
        data = oidc_token_request(payload)
    token = data.get("access_token")
    if not token:
        raise BrokerError(f"token exchange for {app_key} returned no access_token")
    expires_in = max(int(data.get("expires_in", 300)), 60)
    tokens[app_key] = {"token": token, "expires_at": time.time() + expires_in}
    save_session(sid, session)
    return token


def matrix_user(session: dict) -> str:
    """Map the Zitadel identity to a Matrix appservice user localpart.

    Synapse's appservice login accepts a localpart or a full @user:server ID.
    Zitadel's opaque `sub` is not a Matrix localpart; use an explicit map or
    the email localpart only when the appservice namespace contains it.
    """
    email = str(session.get("email", ""))
    sub = str(session.get("sub", ""))
    mapped = MATRIX_USER_MAP.get(email) or MATRIX_USER_MAP.get(sub)
    if mapped:
        return mapped
    fixed = env("INTERCOM_BROKER_MATRIX_USER")
    if fixed:
        return fixed
    if email:
        return email.split("@", 1)[0].lower()
    return sub.lower()


def matrix_token(session: dict, sid: str) -> str:
    if session.get("matrix_token"):
        return session["matrix_token"]
    if not MATRIX_AS_SECRET:
        raise BrokerError("matrix appservice secret missing")
    user = matrix_user(session)
    if not user:
        raise BrokerError("matrix user identity missing")
    resp = requests.post(
        TARGETS["matrix"].rstrip("/") + "/_matrix/client/v3/login",
        json={
            "type": "m.login.application_service",
            "identifier": {"type": "m.id.user", "user": user},
        },
        headers={"Authorization": f"Bearer {MATRIX_AS_SECRET}"},
        timeout=20,
    )
    if resp.status_code != 200:
        raise BrokerError(
            f"matrix login returned {resp.status_code}: {resp.text[:200]}"
        )
    try:
        payload = resp.json()
        access_token_value = payload.get("access_token")
    except json.JSONDecodeError as exc:
        raise BrokerError(f"matrix login response is not JSON: {exc}") from exc
    if not access_token_value:
        raise BrokerError("matrix login returned no access_token")
    session["matrix_token"] = access_token_value
    save_session(sid, session)
    return access_token_value


class BrokerError(Exception):
    pass


def surveys_session_key(session: dict, sid: str) -> str:
    """Acquire (and cache per session) a LimeSurvey RemoteControl key.

    Mirrors matrix_token: the app's own protocol issues a session from a
    broker-held credential. The admin password is never exposed through
    any route — get_session_key is rejected outright (see
    surveys_prepare_body).
    """
    if session.get("surveys_key"):
        return session["surveys_key"]
    if not SURVEYS_ADMIN_PASSWORD:
        raise BrokerError(
            "INTERCOM_BROKER_SURVEYS_ADMIN_PASSWORD is empty — surveys "
            "bridge disabled"
        )
    resp = requests.post(
        TARGETS["surveys"].rstrip("/") + "/admin/remotecontrol",
        json={
            "method": "get_session_key",
            "params": [SURVEYS_ADMIN_USER, SURVEYS_ADMIN_PASSWORD],
            "id": 0,
        },
        timeout=20,
    )
    try:
        payload = resp.json()
    except (ValueError, requests.RequestException) as exc:
        raise BrokerError(f"surveys session response invalid: {exc}") from exc
    key = payload.get("result")
    if resp.status_code != 200 or not key or payload.get("status"):
        raise BrokerError(
            f"surveys session rejected: {payload.get('status') or resp.status_code}"
        )
    session["surveys_key"] = str(key)
    save_session(sid, session)
    return session["surveys_key"]


def surveys_prepare_body(raw: bytes, session: dict, sid: str) -> bytes:
    """Inject the broker's LimeSurvey session key into a JSON-RPC body.

    RemoteControl passes the session key as params[0] (list form) or an
    sSessionKey member (dict form). get_session_key itself is refused —
    the broker manages that key and never hands out the admin credential.
    """
    try:
        rpc = json.loads(raw or b"{}")
    except ValueError as exc:
        raise BrokerError("surveys body is not JSON-RPC") from exc
    if not isinstance(rpc, dict):
        raise BrokerError("surveys body is not a JSON-RPC object")
    if rpc.get("method") == "get_session_key":
        raise BrokerError(
            "get_session_key is not exposed through the broker; call the "
            "desired method directly and the broker attaches its session"
        )
    key = surveys_session_key(session, sid)
    params = rpc.get("params")
    if params is None:
        params = [key]
    elif isinstance(params, list):
        params = [key] + params
    elif isinstance(params, dict):
        params = {"sSessionKey": key, **params}
    else:
        raise BrokerError("surveys params must be a list or object")
    rpc["params"] = params
    return json.dumps(rpc).encode()


def app_token_credential(app_key: str) -> str:
    env_name = APP_TOKEN_ENVS[app_key]
    secret = env(env_name)
    if not secret:
        raise BrokerError(f"{env_name} is empty — {app_key} bridge disabled")
    return secret


def bearer_token() -> str:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return ""


def mcp_response(rid, result=None, error=None, status: int = 200):
    body = {"jsonrpc": "2.0", "id": rid}
    if error is not None:
        body["error"] = error
    else:
        body["result"] = result
    return jsonify(body), status


def exchange_subject_token(subject_token: str, app_key: str) -> str:
    project_id = PROJECT_IDS.get(app_key)
    if not project_id:
        raise BrokerError(f"project audience missing for {app_key}")
    payload = {
        "grant_type": TOKEN_EXCHANGE_GRANT,
        "subject_token": subject_token,
        "subject_token_type": ACCESS_TOKEN_TYPE,
        "requested_token_type": JWT_TOKEN_TYPE,
        "audience": project_id,
        "scope": "openid",
    }
    data = oidc_token_request(payload)
    token = data.get("access_token")
    if not token:
        raise BrokerError(f"token exchange for {app_key} returned no access_token")
    return token


# ── Proxy ────────────────────────────────────────────────────────

def target_url(app_key: str, rest: str) -> str:
    target_key = "opencloud" if app_key == "cloud/webdav" else app_key
    base = TARGETS[target_key].rstrip("/")
    cleaned = rest.lstrip("/")
    if app_key == "cloud/webdav":
        prefix = "/remote.php/dav" if CLOUD_BACKEND == "nextcloud" else ""
        return base + prefix + (("/" + cleaned) if cleaned else "")
    return base + (("/" + cleaned) if cleaned else "")


def proxy(app_key: str, rest: str) -> Response:
    if request.method == "OPTIONS":
        return Response(status=204)

    sid = request.cookies.get(SESSION_COOKIE)
    session = load_session(sid)
    if not session:
        return jsonify({"error": "authentication required"}), 401

    headers = {}
    for key, value in request.headers.items():
        if key.lower() in {
            "host", "cookie", "authorization", "content-length", "connection",
        }:
            continue
        headers[key] = value
    body = request.get_data()

    try:
        if app_key == "matrix":
            token = matrix_token(session, sid)
            headers["Authorization"] = f"Bearer {token}"
        elif app_key in APP_TOKEN_ENVS:
            name, prefix = APP_TOKEN_HEADERS[app_key]
            headers[name] = prefix + app_token_credential(app_key)
        elif app_key == "surveys":
            body = surveys_prepare_body(body, session, sid)
            headers["Content-Type"] = "application/json"
        elif app_key == "cloud/webdav":
            token = exchange_app_token(session, sid, "opencloud")
            headers["Authorization"] = f"Bearer {token}"
        else:
            token = exchange_app_token(session, sid, app_key)
            headers["Authorization"] = f"Bearer {token}"
    except BrokerError as exc:
        return jsonify({"error": str(exc)}), 502

    try:
        upstream = requests.request(
            request.method,
            target_url(app_key, rest),
            headers=headers,
            data=body,
            allow_redirects=False,
            timeout=30,
        )
    except requests.RequestException as exc:
        return jsonify({"error": f"upstream unavailable: {exc}"}), 502

    skip = {
        "content-length", "transfer-encoding", "connection",
        "content-encoding", "set-cookie",
    }
    response_headers = {
        key: value
        for key, value in upstream.headers.items()
        if key.lower() not in skip
    }
    return Response(
        upstream.content,
        status=upstream.status_code,
        headers=response_headers,
    )


# ── CSRF / origin guard for browser mutations ─────────────────────

MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE", "MKCOL", "COPY", "MOVE"}


# ── Hardening (patterns proven in the openEduSuite intercom campaigns) ──
# Startup validation, security headers, fixed-window rate limit, /metrics
# and graceful shutdown. Validation is STRICT opt-in (INTERCOM_BROKER_STRICT)
# so the self-contained e2e journey can boot with a mock issuer; compose
# ships the flag on — a half-configured deployment must fail at boot, loudly,
# naming variables but NEVER echoing secret values.

def validate_config() -> list[str]:
    """Human-readable startup problems; names of missing vars only."""
    problems: list[str] = []
    for name, value in (("INTERCOM_BROKER_OIDC_CLIENT_ID", CLIENT_ID),
                        ("INTERCOM_BROKER_OIDC_CLIENT_SECRET", CLIENT_SECRET)):
        if not value:
            problems.append(f"{name} is empty")
    if ISSUER_BASE_URL.endswith("auth.example"):
        problems.append("ISSUER_BASE_URL still points at the example placeholder")
    if REDIRECT_URI.startswith("https://broker.example"):
        problems.append("INTERCOM_BROKER_REDIRECT_URI still points at the example placeholder")
    if not ALLOWED_ORIGINS:
        problems.append("INTERCOM_BROKER_ALLOWED_ORIGINS is empty — every /broker/* mutation would 403")
    if not env("INTERCOM_BROKER_SESSION_SECRET"):
        problems.append("INTERCOM_BROKER_SESSION_SECRET unset (ephemeral key: sessions die on every restart)")
    return problems


if bool_env("INTERCOM_BROKER_STRICT", False):
    _problems = validate_config()
    for _p in _problems:
        print(f"[intercom-broker] config: {_p}", file=sys.stderr)
    if _problems:
        print("[intercom-broker] refusing to start (INTERCOM_BROKER_STRICT=1)", file=sys.stderr)
        sys.exit(2)


@app.after_request
def security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if COOKIE_SECURE or request.headers.get("X-Forwarded-Proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


# Fixed-window limiter for the unauthenticated OIDC entry points (login
# spam / token-endpoint burn). In-process by design, same documented caveat
# as the backchannel-logout jti cache: per-replica on purpose today (the
# broker is internal-only, single instance). Key = client IP.
_RATE_LIMIT = int(env("INTERCOM_BROKER_LOGIN_RATE_LIMIT", "30"))
_RATE_WINDOW = int(env("INTERCOM_BROKER_LOGIN_RATE_WINDOW", "60"))
_RATE_PATHS = {"/login", "/callback", "/mcp"}
_rate_state: dict[str, tuple[int, int]] = {}


@app.before_request
def rate_limit_public_endpoints():
    if request.path not in _RATE_PATHS:
        return None
    now = int(time.time())
    key = request.remote_addr or "?"
    window, count = _rate_state.get(key, (now, 0))
    if now - window >= _RATE_WINDOW:
        window, count = now, 0
    count += 1
    _rate_state[key] = (window, count)
    if count > _RATE_LIMIT:
        resp = jsonify({"error": "rate limit exceeded"})
        resp.status_code = 429
        resp.headers["Retry-After"] = str(max(1, _RATE_WINDOW - (now - window)))
        return resp
    return None


# Minimal stdlib Prometheus surface (the dependency set stays flask+requests
# +optional-redis). Cardinality guard: buckets on the first path segment only.
_METRICS_START: dict[int, float] = {}
_HIST_BUCKETS = (0.01, 0.05, 0.1, 0.5, 1.0, 2.5, 10.0)
_metrics_counts: dict[tuple, int] = {}
_metrics_hist: dict[float, int] = {}
_metrics_sum = 0.0


def _path_class(path: str) -> str:
    seg = [p for p in path.split("/") if p]
    return "/".join(seg[:2]).lower() or "root"


@app.before_request
def metrics_start():
    _METRICS_START[id(request)] = time.perf_counter()


@app.after_request
def metrics_observe(response: Response) -> Response:
    t0 = _METRICS_START.pop(id(request), None)
    if t0 is not None:
        cls = f"{response.status_code // 100}xx"
        k = (_path_class(request.path), request.method, cls)
        _metrics_counts[k] = _metrics_counts.get(k, 0) + 1
        dur = time.perf_counter() - t0
        globals()["_metrics_sum"] = _metrics_sum + dur
        for b in _HIST_BUCKETS:
            if dur <= b:
                _metrics_hist[b] = _metrics_hist.get(b, 0) + 1
    return response


@app.get("/metrics")
def metrics():
    lines = [
        "# HELP intercom_broker_requests_total Proxied/served requests by class.",
        "# TYPE intercom_broker_requests_total counter",
    ]
    for (path, method, cls), n in sorted(_metrics_counts.items()):
        lines.append(f'intercom_broker_requests_total{{path="{path}",method="{method}",status="{cls}"}} {n}')
    lines += ["# HELP intercom_broker_request_duration_seconds Request latency.",
              "# TYPE intercom_broker_request_duration_seconds histogram"]
    cum = 0
    for b in _HIST_BUCKETS:
        cum += _metrics_hist.get(b, 0)
        lines.append(f"intercom_broker_request_duration_seconds_bucket{{le=\"{b}\"}} {cum}")
    lines.append(f"intercom_broker_request_duration_seconds_bucket{{le=\"+Inf\"}} {sum(_metrics_counts.values())}")
    lines.append(f"intercom_broker_request_duration_seconds_sum {_metrics_sum:.6f}")
    lines.append(f"intercom_broker_request_duration_seconds_count {sum(_metrics_counts.values())}")
    return Response("\n".join(lines) + "\n", mimetype="text/plain; version=0.0.4")


def _graceful_shutdown(signum, _frame):
    """Compose/k8s SIGTERM: close the redis pool and go; a second signal is
    an operator saying NOW."""
    if redis_client is not None:
        try:
            redis_client.close()
        except Exception:  # noqa: BLE001 - shutdown must not raise
            pass
    if getattr(_graceful_shutdown, "seen", False):
        sys.exit(1)
    _graceful_shutdown.seen = True
    sys.exit(0)


signal.signal(signal.SIGTERM, _graceful_shutdown)
signal.signal(signal.SIGINT, _graceful_shutdown)


@app.before_request
def require_origin_for_broker_mutations():
    if request.method in MUTATING_METHODS and request.path.startswith("/broker/"):
        origin = (request.headers.get("Origin") or "").rstrip("/")
        if origin not in ALLOWED_ORIGINS:
            return jsonify({"error": "origin not allowed"}), 403
        # Double-submit CSRF token: the browser session must echo the token
        # issued at login (cookie) through the header. /mcp stays
        # bearer-authenticated and is not covered by this guard.
        session = load_session(request.cookies.get(SESSION_COOKIE))
        session_csrf = (session or {}).get("csrf", "")
        header_csrf = request.headers.get(CSRF_HEADER, "")
        if (
            not session_csrf
            or not header_csrf
            or not hmac.compare_digest(session_csrf, header_csrf)
        ):
            return jsonify({"error": "csrf token missing or invalid"}), 403
    return None


# ── Routes ───────────────────────────────────────────────────────

@app.get("/health")
def health():
    return jsonify({"status": "ok"})


@app.get("/")
def index():
    sid = request.cookies.get(SESSION_COOKIE)
    return jsonify({
        "service": "intercom-broker",
        "authenticated": load_session(sid) is not None,
        "routes": sorted(TARGETS) + ["cloud/webdav"],
    })


@app.get("/login")
def login():
    if not CLIENT_ID or not CLIENT_SECRET:
        return jsonify({
            "error": "intercom-broker OIDC client credentials are missing"
        }), 500
    state = secrets.token_urlsafe(32)
    resp = make_response(redirect(build_authorize_url(state)))
    resp.set_cookie(
        STATE_COOKIE,
        state,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="Lax",
        max_age=600,
    )
    return resp


@app.get("/callback")
def callback():
    code = request.args.get("code")
    state = request.args.get("state")
    expected = request.cookies.get(STATE_COOKIE)
    if not code or not state or state != expected:
        return jsonify({"error": "invalid oidc state/code"}), 400

    try:
        token_data = exchange_code(code)
        access_token = token_data.get("access_token")
        if not access_token:
            raise BrokerError("oidc code exchange returned no access_token")
        user = fetch_userinfo(access_token)
    except BrokerError as exc:
        return jsonify({"error": str(exc)}), 502

    sid = uuid.uuid4().hex
    session = {
        "access_token": access_token,
        "refresh_token": token_data.get("refresh_token", ""),
        "sub": user.get("sub", ""),
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "app_tokens": {},
        "csrf": secrets.token_hex(32),
    }
    save_session(sid, session)

    resp = make_response(redirect("/"))
    resp.set_cookie(
        SESSION_COOKIE,
        sid,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="Lax",
        max_age=SESSION_TTL,
    )
    resp.set_cookie(
        CSRF_COOKIE,
        session["csrf"],
        httponly=False,
        secure=COOKIE_SECURE,
        samesite="Strict",
        max_age=SESSION_TTL,
    )
    resp.delete_cookie(STATE_COOKIE)
    return resp


@app.route("/logout", methods=["GET", "POST"])
def logout():
    sid = request.cookies.get(SESSION_COOKIE)
    delete_session(sid)
    resp = make_response(jsonify({"status": "logged_out"}))
    resp.delete_cookie(SESSION_COOKIE)
    resp.delete_cookie(CSRF_COOKIE)
    return resp


# ── Broker routes ───────────────────────────────────────────────

@app.route("/broker/cloud/webdav", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/cloud/webdav/<path:rest>", methods=BROKER_METHODS)
def broker_webdav(rest: str):
    return proxy("cloud/webdav", rest)


@app.route("/broker/opencloud", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/opencloud/<path:rest>", methods=BROKER_METHODS)
def broker_opencloud(rest: str):
    return proxy("opencloud", rest)


@app.route("/broker/sogo6", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/sogo6/<path:rest>", methods=BROKER_METHODS)
def broker_sogo6(rest: str):
    return proxy("sogo6", rest)


@app.route("/broker/paperless", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/paperless/<path:rest>", methods=BROKER_METHODS)
def broker_paperless(rest: str):
    return proxy("paperless", rest)


@app.route("/broker/notes", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/notes/<path:rest>", methods=BROKER_METHODS)
def broker_notes(rest: str):
    return proxy("notes", rest)


@app.route("/broker/matrix", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/matrix/<path:rest>", methods=BROKER_METHODS)
def broker_matrix(rest: str):
    return proxy("matrix", rest)


@app.route("/broker/calendar", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/calendar/<path:rest>", methods=BROKER_METHODS)
def broker_calendar(rest: str):
    return proxy("calendar", rest)


@app.route("/broker/pipeline", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/pipeline/<path:rest>", methods=BROKER_METHODS)
def broker_pipeline(rest: str):
    return proxy("pipeline", rest)


@app.route("/broker/invoice", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/invoice/<path:rest>", methods=BROKER_METHODS)
def broker_invoice(rest: str):
    return proxy("invoice", rest)


@app.route("/broker/surveys", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/surveys/<path:rest>", methods=BROKER_METHODS)
def broker_surveys(rest: str):
    return proxy("surveys", rest)


@app.route("/broker/store", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/store/<path:rest>", methods=BROKER_METHODS)
def broker_store(rest: str):
    return proxy("store", rest)


@app.route("/broker/support", defaults={"rest": ""}, methods=BROKER_METHODS)
@app.route("/broker/support/<path:rest>", methods=BROKER_METHODS)
def broker_support(rest: str):
    return proxy("support", rest)


@app.get("/.well-known/oauth-protected-resource")
def mcp_protected_resource():
    return jsonify({
        "resource": PUBLIC_URL + "/mcp",
        "authorization_servers": [ISSUER_BASE_URL],
    })


@app.route("/mcp", methods=["POST"])
def mcp():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return mcp_response(
            None, error={"code": -32700, "message": "parse error"}, status=400
        )
    rid = payload.get("id")
    token = bearer_token()
    if not token:
        return mcp_response(
            rid, error={"code": -32001, "message": "authentication required"},
            status=401,
        )
    try:
        user = fetch_userinfo(token)
    except BrokerError as exc:
        return mcp_response(
            rid, error={"code": -32001, "message": str(exc)}, status=401
        )
    agents.touch_agent(user.get("client_id"))  # last-used attribution (agentic calls)

    method = payload.get("method")
    if method == "initialize":
        return mcp_response(rid, result={
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {
                "name": "openSME intercom broker",
                "version": "0.1.0",
            },
        })
    if method == "tools/list":
        return mcp_response(rid, result={"tools": [BROKER_TOOL]})

    if method == "tools/call":
        params = payload.get("params")
        if not isinstance(params, dict):
            return mcp_response(
                rid, error={"code": -32602, "message": "params must be an object"},
                status=400,
            )
        if params.get("name") != "broker_request":
            return mcp_response(
                rid, error={"code": -32602, "message": "unknown tool"}, status=400
            )
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return mcp_response(
                rid, error={"code": -32602, "message": "arguments must be an object"},
                status=400,
            )
        app_key = args.get("app")
        path = args.get("path")
        method_name = str(args.get("method", "GET")).upper()
        if app_key not in MCP_APP_KEYS or not isinstance(path, str):
            return mcp_response(
                rid, error={"code": -32602, "message": "invalid app/path"},
                status=400,
            )
        if method_name not in MCP_ALLOWED_METHODS and not (
            method_name == "POST" and app_key in MCP_APP_POST
        ):
            return mcp_response(
                rid, error={"code": -32602, "message": "method not allowed"},
                status=400,
            )

        try:
            headers = {}
            data = None
            body = args.get("body")
            if body is not None:
                if isinstance(body, (dict, list)):
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body)
                else:
                    data = str(body)
            if app_key == "matrix":
                session = {
                    "access_token": token,
                    "sub": user.get("sub", ""),
                    "email": user.get("email", ""),
                    "app_tokens": {},
                }
                sid = "mcp-" + uuid.uuid4().hex
                app_token = matrix_token(session, sid)
                delete_session(sid)
                headers["Authorization"] = f"Bearer {app_token}"
            elif app_key in APP_TOKEN_ENVS:
                name, prefix = APP_TOKEN_HEADERS[app_key]
                headers[name] = prefix + app_token_credential(app_key)
            elif app_key == "surveys":
                session = {
                    "access_token": token,
                    "sub": user.get("sub", ""),
                    "email": user.get("email", ""),
                    "app_tokens": {},
                }
                sid = "mcp-" + uuid.uuid4().hex
                raw = data.encode() if isinstance(data, str) else b""
                data = surveys_prepare_body(raw, session, sid)
                delete_session(sid)
                headers["Content-Type"] = "application/json"
            else:
                app_token = exchange_subject_token(token, app_key)
                headers["Authorization"] = f"Bearer {app_token}"

            upstream = requests.request(
                method_name,
                target_url(app_key, path),
                headers=headers,
                data=data,
                allow_redirects=False,
                timeout=30,
            )
        except (BrokerError, requests.RequestException) as exc:
            return mcp_response(
                rid, error={"code": -32000, "message": str(exc)}, status=502
            )

        text = upstream.text
        if len(text) > 20000:
            text = text[:20000] + "…"
        return mcp_response(rid, result={
            "content": [{"type": "text", "text": text}],
            "isError": upstream.status_code >= 400,
        })

    return mcp_response(
        rid, error={"code": -32601, "message": "method not found"}, status=400
    )


# ── CORS ─────────────────────────────────────────────────────────

@app.after_request
def add_cors(resp: Response) -> Response:
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    origin = (request.headers.get("Origin") or "").rstrip("/")
    if origin and origin in ALLOWED_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Expose-Headers"] = (
            "etag,dav,Content-Security-Policy,Location,Authorization,"
            "depth,content-type,ocs-apirequest"
        )
        if request.method == "OPTIONS":
            resp.headers["Access-Control-Allow-Methods"] = ",".join(BROKER_METHODS)
            requested = request.headers.get("Access-Control-Request-Headers")
            if requested:
                resp.headers["Access-Control-Allow-Headers"] = requested
    return resp


import types as _types

agents.register(app, _types.SimpleNamespace(
    load_session=load_session,
    SESSION_COOKIE=SESSION_COOKIE,
    redis_client=redis_client,
    memory_sessions=memory_sessions,
))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(env("PORT", "8080")))
