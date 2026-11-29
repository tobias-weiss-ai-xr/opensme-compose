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
import re
import secrets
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
STATE_COOKIE = "intercom_broker_state"
SESSION_TTL = int(env("INTERCOM_BROKER_SESSION_TTL", "86400"))
COOKIE_SECURE = bool_env("INTERCOM_BROKER_SESSION_COOKIE_SECURE", False)

ORIGIN_RE = re.compile(
    env("INTERCOM_BROKER_ORIGIN_REGEX", r"^https://.*$")
)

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
}
PROJECT_IDS = {app_key: env(var) for app_key, var in PROJECT_ENV.items()}

TARGETS = {
    "opencloud": env("INTERCOM_BROKER_OPENCLOUD_URL", "http://opencloud:9200"),
    "sogo6": env("INTERCOM_BROKER_SOGO6_URL", "http://sogo6-server:5000"),
    "paperless": env("INTERCOM_BROKER_PAPERLESS_URL", "http://paperless-ngx:8000"),
    "notes": env("INTERCOM_BROKER_NOTES_URL", "http://notes-backend:8000"),
    "matrix": env("INTERCOM_BROKER_MATRIX_URL", "http://synapse:8008"),
    "calendar": env("INTERCOM_BROKER_CALRS_URL", "http://calendar:3000"),
}
CLOUD_BACKEND = env("CLOUD_BACKEND", "opencloud")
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


def load_session(sid: str | None) -> dict | None:
    if not sid:
        return None
    if redis_client is not None:
        try:
            raw = redis_client.get(f"broker:session:{sid}")
        except Exception as exc:  # Redis outage: fail safe to memory
            print(f"intercom-broker: redis read failed: {exc}", file=sys.stderr)
            return memory_sessions.get(sid)
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None
    return memory_sessions.get(sid)


def save_session(sid: str, data: dict) -> None:
    if redis_client is not None:
        try:
            redis_client.setex(
                f"broker:session:{sid}", SESSION_TTL, json.dumps(data)
            )
            return
        except Exception as exc:  # Redis outage: keep the running process alive
            print(f"intercom-broker: redis write failed: {exc}", file=sys.stderr)
    memory_sessions[sid] = data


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

    try:
        if app_key == "matrix":
            token = matrix_token(session, sid)
        elif app_key == "cloud/webdav":
            token = exchange_app_token(session, sid, "opencloud")
        else:
            token = exchange_app_token(session, sid, app_key)
    except BrokerError as exc:
        return jsonify({"error": str(exc)}), 502

    headers = {}
    for key, value in request.headers.items():
        if key.lower() in {
            "host", "cookie", "authorization", "content-length", "connection",
        }:
            continue
        headers[key] = value
    headers["Authorization"] = f"Bearer {token}"

    try:
        upstream = requests.request(
            request.method,
            target_url(app_key, rest),
            headers=headers,
            data=request.get_data(),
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
    resp.delete_cookie(STATE_COOKIE)
    return resp


@app.route("/logout", methods=["GET", "POST"])
def logout():
    sid = request.cookies.get(SESSION_COOKIE)
    delete_session(sid)
    resp = make_response(jsonify({"status": "logged_out"}))
    resp.delete_cookie(SESSION_COOKIE)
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


# ── CORS ─────────────────────────────────────────────────────────

@app.after_request
def add_cors(resp: Response) -> Response:
    origin = request.headers.get("Origin")
    if origin and ORIGIN_RE.match(origin):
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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(env("PORT", "8080")))
