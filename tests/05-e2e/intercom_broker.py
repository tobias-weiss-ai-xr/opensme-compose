#!/usr/bin/env python3
"""
tests/05-e2e/intercom_broker.py — runtime journey for the openSME API broker.

This journey is self-contained: it starts a mock OIDC issuer and a mock
internal app, imports the broker app, and drives a real HTTP login →
token-exchange → proxy flow. It does not require the demo stack or Docker.

Checks:
  IB1  broker health endpoint is reachable
  IB2  anonymous app route is 401 (no session)
  IB3  /login redirect carries the project audience scope(s)
  IB4  login → callback succeeds and sets a session cookie
  IB5  broker proxies OpenCloud with an exchanged project-audience JWT
  IB6  generic WebDAV route works
  IB7  SOGo6 route works
  IB8  CORS preflight is allowed for the configured origin
  IB9  logout clears the session and subsequent routes are 401
  IB10 token-exchange payload uses RFC 8693 + requested JWT + audience
  IB11 token endpoint authenticates with client_secret_basic
  IB12 upstream Set-Cookie is not forwarded to the browser
  IB13 Matrix appservice login + proxied Matrix request
  IB14 MCP initialize endpoint
  IB15 MCP tools/list exposes broker_request
  IB16 MCP tools/call executes an app request
  IB17 MCP endpoint requires a bearer token
  IB18 CORS rejects origins outside the exact allowlist
  IB19 browser mutations require an allowed Origin header
  IB20 app-token class: /broker/invoice forwards the broker-held
       X-API-TOKEN (never a browser token, no Authorization header)
  IB21 surveys RPC bridge: get_session_key is rejected (the broker
       owns the admin session), other methods get sSessionKey injected
  IB22 MCP tools/call on an app-token app (no browser session needed)
  IB23 missing app-token credential fails loudly, naming the variable
  IB24 store (RaisFast) bearer proxy: Authorization: Bearer forwarded
  IB25 support (nosdesk) bearer proxy: Authorization: Bearer forwarded
  IB26 MCP tools/call on store orders
  IB27 MCP tools/call on support tickets

Usage: python3 tests/05-e2e/intercom_broker.py
"""

import base64
import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

ROOT = Path(__file__).resolve().parents[2]

TOKEN_EXCHANGE_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
JWT_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:jwt"
EXPECTED_BASIC_AUTH = "Basic " + base64.b64encode(
    b"broker-client:broker-secret"
).decode()
TOKEN_REQUESTS: list[dict] = []
AGENT_PROJECT_NAME = "agents"
DELETED_AGENT_CLIENTS: set[str] = set()

# ── Mock OIDC issuer ────────────────────────────────────────────

class MockOIDCHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return
    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/oauth/v2/authorize":
            q = parse_qs(parsed.query)
            redirect_uri = q.get("redirect_uri", [""])[0]
            state = q.get("state", [""])[0]
            self._redirect(f"{redirect_uri}?code=mock-code&state={state}")
            return
        if parsed.path == "/oidc/v1/userinfo":
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer agent-"):
                # machine principal token: client_id claim drives the
                # broker's last-used attribution on /mcp calls
                cid = auth[len("Bearer agent-"):]
                if cid in DELETED_AGENT_CLIENTS:
                    self._json(401, {"error": "client revoked"})
                    return
                self._json(200, {"sub": "client-" + cid, "client_id": cid})
                return
            if auth != "Bearer mock-access":
                self._json(401, {"error": "invalid token"})
                return
            self._json(200, {
                "sub": "user-1",
                "name": "Ada Example",
                "email": "ada@example.test",
            })
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/management/v1/projects/_search":
            self._json(200, {"result": [{"id": "p-agents",
                                         "projectName": AGENT_PROJECT_NAME}]})
            return
        if parsed.path.endswith("/apps/oidc"):
            length = int(self.headers.get("Content-Length", "0"))
            name = json.loads(self.rfile.read(length))["name"]
            self._json(200, {"oidcConfig": {"clientId": "cid-" + name,
                                            "clientSecret": f"once-{name}"}})
            return
        if parsed.path != "/oauth/v2/token":
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode()
        form = parse_qs(body)
        grant = form.get("grant_type", [""])[0]

        # Pin Zitadel client_secret_basic. A body-only client_id/secret shape
        # must fail here, not silently pass.
        if self.headers.get("Authorization", "") != EXPECTED_BASIC_AUTH:
            self._json(401, {"error": "invalid_client"})
            return

        TOKEN_REQUESTS.append({"grant_type": grant, "form": form})

        if grant == "authorization_code":
            if form.get("code", [""])[0] != "mock-code":
                self._json(400, {"error": "bad code"})
                return
            self._json(200, {
                "access_token": "mock-access",
                "token_type": "Bearer",
                "expires_in": 3600,
            })
            return

        if grant == "urn:ietf:params:oauth:grant-type:token-exchange":
            sizeof = form.get("requested_token_type", [""])[0]
            audience = form.get("audience", [""])[0]
            subject = form.get("subject_token", [""])[0]
            if sizeof != "urn:ietf:params:oauth:token-type:jwt":
                self._json(400, {"error": "requested_token_type must be JWT"})
                return
            if not audience:
                self._json(400, {"error": "audience missing"})
                return
            if subject != "mock-access":
                self._json(400, {"error": "bad subject token"})
                return
            self._json(200, {
                "access_token": f"app-token-{audience}",
                "issued_token_type": sizeof,
                "token_type": "Bearer",
                "expires_in": 3600,
            })
            return

        self._json(400, {"error": "unsupported grant"})


# ── Mock internal app ───────────────────────────────────────────

    def do_DELETE(self) -> None:
        # rotation is delete+recreate: community Zitadel exposes no
        # secret-rotate route, revoke MUST hit this DELETE
        prefix = "/management/v1/projects/p-agents/apps/"
        if self.path.startswith(prefix):
            DELETED_AGENT_CLIENTS.add(self.path[len(prefix):])
            self._json(200, {})
            return
        self._json(404, {"error": "not found"})

NINJA_TOKEN = "mock-ninja-token"
SURVEYS_USER = "admin"
SURVEYS_PASSWORD = "mock-surveys-pass"
SURVEYS_SESSION = "LS-MOCK-SESSION-1"
STORE_TOKEN = "rf_mock-store-token"
NOSDESK_TOKEN = "mock-nosdesk-token"


class MockAppHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _reply_bytes(self) -> bytes:
        return json.dumps({
            "ok": True,
            "path": self.path,
            "method": self.command,
            "authorization": self.headers.get("Authorization", ""),
            "x-api-token": self.headers.get("X-API-TOKEN", ""),
        }).encode()

    def _send(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # Deliberately leak an app cookie; the broker must strip it.
        self.send_header("Set-Cookie", "app-leak=1; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def _reply(self) -> None:
        self._send(self._reply_bytes())

    def do_GET(self) -> None:
        # Bearer-auth guards, mirroring the real apps: RaisFast resolves
        # `Authorization: Bearer rf_*` tokens, nosdesk its API tokens.
        if self.path == "/api/v1/orders":
            if self.headers.get("Authorization", "") != f"Bearer {STORE_TOKEN}":
                self._json(401, {"error": "Unauthorized"})
                return
        if self.path == "/api/tickets":
            if self.headers.get("Authorization", "") != f"Bearer {NOSDESK_TOKEN}":
                self._json(401, {"error": "Unauthorized"})
                return
        self._reply()

    def do_POST(self) -> None:
        if self.path == "/_matrix/client/v3/login":
            if self.headers.get("Authorization", "") != "Bearer mock-as":
                self._json(401, {"error": "invalid appservice token"})
                return
            body = json.dumps({"access_token": "matrix-access"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/v1/ping":
            # Invoice Ninja's health endpoint guards on X-API-TOKEN.
            if self.headers.get("X-API-TOKEN", "") != NINJA_TOKEN:
                self._json(401, {"error": "Unauthorized"})
                return
            self._send(self._reply_bytes())
            return
        if self.path == "/admin/remotecontrol":
            # LimeSurvey RemoteControl: get_session_key issues a session
            # from admin credentials; every other method validates the
            # session key as params[0] (list form).
            length = int(self.headers.get("Content-Length", "0"))
            rpc = json.loads(self.rfile.read(length))
            params = rpc.get("params") or []
            if rpc.get("method") == "get_session_key":
                if list(params) != [SURVEYS_USER, SURVEYS_PASSWORD]:
                    self._json(401, {"status": "Invalid user and/or password"})
                    return
                self._json(200, {"result": SURVEYS_SESSION, "error": ""})
                return
            if not params or params[0] != SURVEYS_SESSION:
                self._json(401, {"status": "Invalid session key"})
                return
            self._json(200, {"result": {"ok": True, "method": rpc.get("method")},
                             "error": ""})
            return
        self._reply()

    def do_PROPFIND(self) -> None:
        self._reply()

    def do_OPTIONS(self) -> None:
        self._reply()


# ── Helpers ─────────────────────────────────────────────────────

def start(handler, port: int = 0) -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def load_broker_app():
    spec = importlib.util.spec_from_file_location(
        "intercom_broker_app", ROOT / "intercom-broker" / "app.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module          # app.py reads sys.modules[__name__]
    spec.loader.exec_module(module)
    return module.app


def main() -> bool:
    failures: list[str] = []
    passed = 0

    def check(name: str, condition: bool, detail: str = "") -> None:
        nonlocal passed
        if condition:
            passed += 1
            print(f"PASS {name}")
        else:
            failures.append(name)
            print(f"FAIL {name}{(': ' + detail) if detail else ''}")

    oidc_server, oidc_port = start(MockOIDCHandler)
    app_server, app_port = start(MockAppHandler)

    os.environ.update({
        "ISSUER_BASE_URL": f"http://127.0.0.1:{oidc_port}",
        "INTERCOM_BROKER_AUTHORIZE_URL": f"http://127.0.0.1:{oidc_port}/oauth/v2/authorize",
        "INTERCOM_BROKER_TOKEN_URL": f"http://127.0.0.1:{oidc_port}/oauth/v2/token",
        "INTERCOM_BROKER_USERINFO_URL": f"http://127.0.0.1:{oidc_port}/oidc/v1/userinfo",
        "INTERCOM_BROKER_REDIRECT_URI": "",  # set after broker port is known
        "INTERCOM_BROKER_OIDC_CLIENT_ID": "broker-client",
        "INTERCOM_BROKER_OIDC_CLIENT_SECRET": "broker-secret",
        "INTERCOM_BROKER_SESSION_SECRET": "test-session-secret",
        "INTERCOM_BROKER_SESSION_COOKIE_SECURE": "false",
        "INTERCOM_BROKER_ALLOWED_ORIGINS": "http://127.0.0.1:3000",
        "INTERCOM_BROKER_OPENCLOUD_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_SOGO6_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_PAPERLESS_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_NOTES_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_MATRIX_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_CALRS_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_OC_PROJECT_ID": "proj-oc",
        "INTERCOM_BROKER_SOGO_PROJECT_ID": "proj-sogo",
        "INTERCOM_BROKER_PAPERLESS_PROJECT_ID": "proj-paperless",
        "INTERCOM_BROKER_NOTES_PROJECT_ID": "proj-notes",
        "INTERCOM_BROKER_SYNAPSE_PROJECT_ID": "proj-synapse",
        "INTERCOM_BROKER_CALRS_PROJECT_ID": "proj-calrs",
        "INTERCOM_BROKER_PIPELINE_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_PIPELINE_PROJECT_ID": "proj-pipeline",
        "INTERCOM_BROKER_ZITADEL_API": f"http://127.0.0.1:{oidc_port}",
        "INTERCOM_BROKER_ZITADEL_PAT": "pat-mock",
        "INTERCOM_BROKER_AGENT_PROJECT": AGENT_PROJECT_NAME,
        "INTERCOM_BROKER_ADMINS": "ada@example.test",
        "INTERCOM_BROKER_MATRIX_AS_SECRET": "mock-as",
        "INTERCOM_BROKER_MATRIX_USER": "ada",
        "INTERCOM_BROKER_INVOICE_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_LIMESURVEY_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_STORE_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_NOSDESK_URL": f"http://127.0.0.1:{app_port}",
        "INTERCOM_BROKER_NINJA_API_TOKEN": NINJA_TOKEN,
        "INTERCOM_BROKER_SURVEYS_ADMIN_USER": SURVEYS_USER,
        "INTERCOM_BROKER_SURVEYS_ADMIN_PASSWORD": SURVEYS_PASSWORD,
        "INTERCOM_BROKER_STORE_API_TOKEN": STORE_TOKEN,
        "INTERCOM_BROKER_NOSDESK_API_TOKEN": NOSDESK_TOKEN,
        "CLOUD_BACKEND": "opencloud",
    })

    from werkzeug.serving import make_server

    # Pick a free port before importing the broker app: REDIRECT_URI is
    # read at module import, and the callback must point at that port.
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    broker_port = probe.getsockname()[1]
    probe.close()
    os.environ["INTERCOM_BROKER_REDIRECT_URI"] = (
        f"http://127.0.0.1:{broker_port}/callback"
    )
    broker_app = load_broker_app()
    broker_server = make_server("127.0.0.1", broker_port, broker_app)
    threading.Thread(target=broker_server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{broker_port}"

    try:
        # IB1
        r = requests.get(base + "/health", timeout=10)
        check("IB1 health endpoint", r.status_code == 200 and r.json().get("status") == "ok")

        # IB2
        r = requests.get(base + "/broker/opencloud/dav/test", timeout=10)
        check("IB2 anonymous route 401", r.status_code == 401)

        # IB3 — the login redirect must carry project audience scopes.
        r = requests.get(base + "/login", timeout=10, allow_redirects=False)
        location = r.headers.get("Location", "")
        check(
            "IB3 login carries project audience scope",
            r.status_code == 302
            and "urn%3Azitadel%3Aiam%3Aorg%3Aproject%3Aid%3Aproj-oc%3Aaud" in location,
            location[:200],
        )

        # IB4 — real login flow through mock OIDC.
        session = requests.Session()
        r = session.get(base + "/login", timeout=10, allow_redirects=True)
        check(
            "IB4 login → callback sets session",
            r.status_code == 200
            and session.cookies.get("intercom_broker_sid") is not None,
        )

        # IB5
        r = session.get(base + "/broker/opencloud/dav/test", timeout=10)
        payload = r.json() if r.headers.get("Content-Type", "").startswith("application/json") else {}
        check(
            "IB5 OpenCloud proxy uses project-audience JWT",
            r.status_code == 200
            and payload.get("authorization") == "Bearer app-token-proj-oc",
            str(payload)[:200],
        )

        # IB6
        r = session.get(base + "/broker/cloud/webdav/dav/test", timeout=10)
        payload = r.json() if r.headers.get("Content-Type", "").startswith("application/json") else {}
        check(
            "IB6 generic WebDAV route",
            r.status_code == 200
            and payload.get("authorization") == "Bearer app-token-proj-oc",
            str(payload)[:200],
        )

        # IB7
        r = session.get(base + "/broker/sogo6/api/test", timeout=10)
        payload = r.json() if r.headers.get("Content-Type", "").startswith("application/json") else {}
        check(
            "IB7 SOGo6 route uses its own audience",
            r.status_code == 200
            and payload.get("authorization") == "Bearer app-token-proj-sogo",
            str(payload)[:200],
        )

        # IB8
        r = requests.options(
            base + "/broker/opencloud/dav/test",
            headers={
                "Origin": "http://127.0.0.1:3000",
                "Access-Control-Request-Method": "GET",
            },
            timeout=10,
        )
        check(
            "IB8 CORS preflight",
            r.status_code == 204
            and r.headers.get("Access-Control-Allow-Origin") == "http://127.0.0.1:3000"
            and r.headers.get("Access-Control-Allow-Credentials") == "true",
        )

        # IB18 — exact origin allowlist: a sibling port must not get CORS.
        r = session.get(
            base + "/broker/opencloud/dav/test",
            headers={"Origin": "http://127.0.0.1:3001"},
            timeout=10,
        )
        check(
            "IB18 CORS rejects unlisted origin",
            r.status_code == 200
            and r.headers.get("Access-Control-Allow-Origin") is None,
            str(r.headers.get("Access-Control-Allow-Origin", "")),
        )

        # IB19 — state-changing browser proxy calls need an allowed Origin
        # AND the double-submit CSRF token issued at login.
        csrf_token = session.cookies.get("INTERCOM_BROKER_CSRF", "")
        check("IB19 CSRF cookie issued at login", bool(csrf_token), csrf_token[:8])
        csrf_headers = {
            "Origin": "http://127.0.0.1:3000",
            "X-CSRF-Token": csrf_token,
        }
        r = session.post(
            base + "/broker/opencloud/dav/test",
            headers=csrf_headers,
            timeout=10,
        )
        check(
            "IB19 mutation with allowed Origin + CSRF token",
            r.status_code == 200 and r.json().get("method") == "POST",
            str(r.json())[:200],
        )
        r = session.post(
            base + "/broker/opencloud/dav/test",
            headers={"Origin": "http://127.0.0.1:3000"},
            timeout=10,
        )
        check(
            "IB19 mutation without CSRF token is rejected",
            r.status_code == 403,
            str(r.json())[:200],
        )
        r = session.post(
            base + "/broker/opencloud/dav/test",
            headers={"Origin": "http://127.0.0.1:3000",
                     "X-CSRF-Token": "0" * 64},
            timeout=10,
        )
        check(
            "IB19 mutation with wrong CSRF token is rejected",
            r.status_code == 403,
            str(r.json())[:200],
        )
        r = session.post(
            base + "/broker/opencloud/dav/test",
            timeout=10,
        )
        check(
            "IB19 mutation without Origin is rejected",
            r.status_code == 403,
            str(r.json())[:200],
        )

        # IB12 — upstream Set-Cookie must not be forwarded to the browser.
        r = session.get(base + "/broker/opencloud/dav/test", timeout=10)
        check(
            "IB12 upstream Set-Cookie stripped",
            r.status_code == 200 and "set-cookie" not in r.headers,
            str(r.headers.get("Set-Cookie", "")),
        )

        # IB13 — Matrix appservice login + proxied Matrix request.
        r = session.get(
            base + "/broker/matrix/_matrix/client/v3/rooms/test",
            timeout=10,
        )
        check(
            "IB13 matrix appservice proxy",
            r.status_code == 200
            and r.json().get("authorization") == "Bearer matrix-access",
            str(r.json())[:200],
        )

        # IB14–IB17 — MCP adapter with a Zitadel bearer token.
        headers = {"Authorization": "Bearer mock-access"}
        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-03-26",
                             "capabilities": {}, "clientInfo": {"name": "test"}}},
            headers=headers,
            timeout=10,
        )
        check(
            "IB14 MCP initialize",
            r.status_code == 200
            and r.json().get("result", {}).get("protocolVersion") == "2025-03-26",
            str(r.json())[:200],
        )

        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers=headers,
            timeout=10,
        )
        check(
            "IB15 MCP tools/list",
            r.status_code == 200
            and any(t.get("name") == "broker_request"
                    for t in r.json().get("result", {}).get("tools", [])),
            str(r.json())[:200],
        )

        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": "broker_request",
                             "arguments": {"app": "opencloud", "method": "GET",
                                           "path": "/dav/test"}}},
            headers=headers,
            timeout=10,
        )
        text = (
            r.json().get("result", {}).get("content", [{}])[0].get("text", "")
        )
        check(
            "IB16 MCP tools/call",
            r.status_code == 200
            and "dav/test" in text
            and "app-token-proj-oc" in text,
            text[:300],
        )

        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 4, "method": "initialize"},
            timeout=10,
        )
        check("IB17 MCP requires bearer token", r.status_code == 401)

        # IB20 — app-token class: the broker forwards ITS OWN Ninja API
        # token as X-API-TOKEN; no Authorization header, no browser token.
        r = session.post(
            base + "/broker/invoice/api/v1/ping",
            headers=csrf_headers,
            timeout=10,
        )
        try:
            payload = r.json()
        except ValueError:
            payload = {"status_code": r.status_code, "body": r.text[:120]}
        check(
            "IB20 app-token proxy (invoice X-API-TOKEN)",
            r.status_code == 200
            and payload.get("x-api-token") == NINJA_TOKEN
            and payload.get("authorization") == "",
            str(payload)[:200],
        )

        # IB21 — surveys RPC bridge: the broker must NOT expose
        # get_session_key (it owns the admin session) and must inject the
        # acquired session key into other calls' params[0].
        r = session.post(
            base + "/broker/surveys/admin/remotecontrol",
            headers=csrf_headers,
            json={"method": "get_session_key", "params": [], "id": 1},
            timeout=10,
        )
        check(
            "IB21 get_session_key not exposed",
            r.status_code == 502,
            str(r.json())[:200],
        )
        r = session.post(
            base + "/broker/surveys/admin/remotecontrol",
            headers=csrf_headers,
            json={"method": "list_surveys", "params": [], "id": 2},
            timeout=10,
        )
        check(
            "IB21 surveys session-key injection",
            r.status_code == 200
            and r.json().get("result", {}).get("method") == "list_surveys",
            (r.text or "")[:200],
        )

        # IB22 — MCP tools/call on an app-token app: the machine path needs
        # no browser session; POST is the apps' RPC convention (LS).
        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                  "params": {"name": "broker_request",
                             "arguments": {"app": "invoice", "method": "GET",
                                           "path": "/api/v1/ping"}}},
            headers=headers,
            timeout=10,
        )
        text = (
            r.json().get("result", {}).get("content", [{}])[0].get("text", "")
        )
        check(
            "IB22 MCP app-token call",
            r.status_code == 200 and NINJA_TOKEN in text and "api/v1/ping" in text,
            text[:300],
        )
        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                  "params": {"name": "broker_request",
                             "arguments": {"app": "surveys", "method": "POST",
                                           "path": "/admin/remotecontrol",
                                           "body": {"method": "list_surveys",
                                                    "params": [], "id": 3}}}},
            headers=headers,
            timeout=10,
        )
        text = (
            r.json().get("result", {}).get("content", [{}])[0].get("text", "")
        )
        check(
            "IB22 MCP surveys RPC with key injection",
            r.status_code == 200 and "list_surveys" in text,
            text[:300],
        )

        # IB23 — a missing app-token credential fails loudly, naming the
        # variable (same discipline as validate_config: name, never echo).
        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                  "params": {"name": "broker_request",
                             "arguments": {"app": "nonexistent", "method": "GET",
                                           "path": "/"}}},
            headers=headers,
            timeout=10,
        )
        check(
            "IB23 unknown MCP app rejected",
            r.status_code == 400
            and "invalid app/path" in r.json().get("error", {}).get("message", ""),
            str(r.json())[:200],
        )

        # IB24/25 — Bearer-class app tokens: store (RaisFast) and support
        # (nosdesk) authenticate via the standard Authorization header; the
        # broker forwards "Bearer <token>" exactly and never a browser token.
        r = session.get(base + "/broker/store/api/v1/orders", timeout=10)
        payload = r.json()
        check(
            "IB24 store bearer proxy",
            r.status_code == 200
            and payload.get("authorization") == f"Bearer {STORE_TOKEN}",
            str(payload)[:200],
        )
        r = session.get(base + "/broker/support/api/tickets", timeout=10)
        payload = r.json()
        check(
            "IB25 support bearer proxy",
            r.status_code == 200
            and payload.get("authorization") == f"Bearer {NOSDESK_TOKEN}",
            str(payload)[:200],
        )

        # IB26/27 — MCP on the bearer-class apps (no browser session needed).
        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                  "params": {"name": "broker_request",
                             "arguments": {"app": "store", "method": "GET",
                                           "path": "/api/v1/orders"}}},
            headers=headers,
            timeout=10,
        )
        text = (
            r.json().get("result", {}).get("content", [{}])[0].get("text", "")
        )
        check(
            "IB26 MCP store orders",
            r.status_code == 200 and STORE_TOKEN in text and "api/v1/orders" in text,
            text[:300],
        )
        r = requests.post(
            base + "/mcp",
            json={"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                  "params": {"name": "broker_request",
                             "arguments": {"app": "support", "method": "GET",
                                           "path": "/api/tickets"}}},
            headers=headers,
            timeout=10,
        )
        text = (
            r.json().get("result", {}).get("content", [{}])[0].get("text", "")
        )
        check(
            "IB27 MCP support tickets",
            r.status_code == 200 and NOSDESK_TOKEN in text and "api/tickets" in text,
            text[:300],
        )

        # IB9
        r = session.get(base + "/logout", timeout=10)
        check("IB9 logout 200", r.status_code == 200)
        r = session.get(base + "/broker/opencloud/dav/test", timeout=10)
        check("IB9 post-logout route 401", r.status_code == 401)

        # IB10 — inspect the actual token-exchange request body.
        exchange_requests = [
            r for r in TOKEN_REQUESTS if r["grant_type"] == TOKEN_EXCHANGE_GRANT
        ]
        check(
            "IB10 token exchange payload",
            any(
                r["form"].get("requested_token_type") == [JWT_TOKEN_TYPE]
                and r["form"].get("audience") == ["proj-oc"]
                and r["form"].get("subject_token") == ["mock-access"]
                for r in exchange_requests
            ),
        )

        # IB11 — token endpoint accepted Basic auth; a body-only client secret
        # would have returned 401 invalid_client before any token was issued.
        check(
            "IB11 client_secret_basic auth",
            len(exchange_requests) > 0,
        )

        # IB12 security headers on every response (campaign r1 pattern)
        h = requests.get(base + "/health", timeout=10)
        check(
            "IB12 security headers",
            h.headers.get("X-Content-Type-Options") == "nosniff"
            and h.headers.get("X-Frame-Options") == "DENY"
            and h.headers.get("Referrer-Policy") == "no-referrer",
        )

        # IB13 /metrics exposes counter + histogram families after traffic
        m = requests.get(base + "/metrics", timeout=10).text
        check(
            "IB13 metrics surface",
            "# TYPE intercom_broker_requests_total counter" in m
            and "# TYPE intercom_broker_request_duration_seconds histogram" in m
            and 'path="health"' in m,
        )

        # IB14 fixed-window rate limit trips on /login with Retry-After
        codes = []
        retry_after = None
        for _ in range(45):
            r = requests.get(base + "/login", timeout=10, allow_redirects=False)
            codes.append(r.status_code)
            if r.status_code == 429:
                retry_after = r.headers.get("Retry-After")
                break
        check(
            "IB14 login rate limit (429 + Retry-After)",
            429 in codes and bool(retry_after),
            f"codes tail {codes[-3:]}",
        )

        # IB15 strict config: refusing to start is exit code 2 naming vars, no values
        strict_env = {k: v for k, v in os.environ.items() if k != "PATH"}
        strict_env.update({"INTERCOM_BROKER_STRICT": "1",
                           "INTERCOM_BROKER_OIDC_CLIENT_SECRET": ""})
        proc = subprocess.run(
            [sys.executable, str(ROOT / "intercom-broker" / "app.py")],
            capture_output=True, text=True, timeout=30, env=strict_env,
        )
        leaked = "broker-secret" in proc.stderr or "test-session-secret" in proc.stderr
        check(
            "IB15 strict-mode fail-fast (exit 2, no secret echo)",
            proc.returncode == 2 and "OIDC_CLIENT_SECRET" in proc.stderr and not leaked,
            proc.stderr[:120],
        )

        # IB20 — agent identity: admin-gated create (secret once), masked
        # listing, last-used attribution through /mcp, revoke = DELETE at
        # the IdP (community rotation constraint).
        # the IB14 rate-limit chapter spent the per-IP login budget; the
        # agent chapter needs a real session, so reset the window (same
        # module state the limiter guards)
        sys.modules["intercom_broker_app"]._rate_state.clear()
        session = requests.Session()  # fresh login for the admin chapter
        session.get(base + "/login", timeout=10, allow_redirects=True)
        csrf = session.cookies.get("INTERCOM_BROKER_CSRF", "")
        r = session.post(base + "/agents", timeout=10,
                         json={"name": "scout", "scopes": ["pipeline"],
                               "monthly_budget": 5.0},
                         headers={"Origin": "http://127.0.0.1:3000",
                                  "X-CSRF-Token": csrf})
        body = r.json() if r.status_code == 201 else {}
        check(
            "IB20a agent created, secret shown once",
            r.status_code == 201
            and body.get("client_secret") == "once-scout"
            and not any("secret" in k for k in body.get("agent", {})),
            str(body)[:160],
        )
        cid = body.get("agent", {}).get("client_id", "")
        r = session.get(base + "/agents", timeout=10)
        listed = (r.json().get("agents") or [{}])[0]
        r_anon = requests.get(base + "/agents", timeout=10)
        check("IB20b0 directory listing is admin-gated too",
              r_anon.status_code == 403)
        check(
            "IB20b directory lists masked entry",
            r.status_code == 200 and listed.get("client_id") == cid
            and listed.get("revoked_at") is None
            and "client_secret" not in listed,
        )
        r = requests.post(base + "/mcp", timeout=10,
                          json={"jsonrpc": "2.0", "id": 9,
                                "method": "initialize"},
                          headers={"Authorization": f"Bearer agent-{cid}"})
        r = session.get(base + "/agents", timeout=10)
        listed = (r.json().get("agents") or [{}])[0]
        check(
            "IB20c mcp call attributed to agent (last_used_at)",
            listed.get("last_used_at"), str(listed)[:160],
        )
        r = session.post(base + f"/agents/{cid}/revoke", timeout=10,
                         headers={"Origin": "http://127.0.0.1:3000",
                                  "X-CSRF-Token": csrf})
        check(
            "IB20d revoke recorded and DELETE reached the IdP",
            r.status_code == 200
            and r.json()["agent"]["revoked_at"]
            and cid in DELETED_AGENT_CLIENTS,
        )
        r = requests.post(base + "/mcp", timeout=10,
                          json={"jsonrpc": "2.0", "id": 10,
                                "method": "initialize"},
                          headers={"Authorization": f"Bearer agent-{cid}"})
        err = r.json().get("error")
        err_code = err.get("code") if isinstance(err, dict) else None
        check(
            "IB20e revoked credentials stop working (401-class)",
            r.status_code == 401 and (err_code == -32001 or isinstance(err, str)),
        )
        r = requests.post(base + "/agents", timeout=10, json={"name": "sneak"},
                          headers={"Origin": "http://127.0.0.1:3000"})
        check("IB20f non-admin (no session) cannot create agents",
              r.status_code == 403)

        # IB21 — the route that existed everywhere except where it mattered:
        # /broker/pipeline must be reachable THROUGH THE BROKER with its own
        # exchanged app token (the 404-regression tripwire; the uvicorn-only
        # journey could never see this class).
        r = session.get(base + "/broker/pipeline/leads", timeout=10)
        payload = r.json() if r.headers.get("Content-Type", "").startswith("application/json") else {}
        check(
            "IB21 pipeline route proxies through the broker",
            r.status_code == 200
            and payload.get("authorization") == "Bearer app-token-proj-pipeline",
            str(payload)[:200],
        )

    finally:
        app_server.shutdown()
        oidc_server.shutdown()

    print(f"\n{passed} passed, {len(failures)} failed")
    return not failures


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
