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

Usage: python3 tests/05-e2e/intercom_broker.py
"""

import base64
import importlib.util
import json
import os
import socket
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

class MockAppHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _reply(self) -> None:
        auth = self.headers.get("Authorization", "")
        body = json.dumps({
            "ok": True,
            "path": self.path,
            "method": self.command,
            "authorization": auth,
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # Deliberately leak an app cookie; the broker must strip it.
        self.send_header("Set-Cookie", "app-leak=1; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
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
        "INTERCOM_BROKER_ORIGIN_REGEX": r"^http://127\.0\.0\.1.*$",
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
        "INTERCOM_BROKER_MATRIX_AS_SECRET": "",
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

        # IB12 — upstream Set-Cookie must not be forwarded to the browser.
        r = session.get(base + "/broker/opencloud/dav/test", timeout=10)
        check(
            "IB12 upstream Set-Cookie stripped",
            r.status_code == 200 and "set-cookie" not in r.headers,
            str(r.headers.get("Set-Cookie", "")),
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

    finally:
        broker_server.shutdown()
        app_server.shutdown()
        oidc_server.shutdown()

    print(f"\n{passed} passed, {len(failures)} failed")
    return not failures


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
