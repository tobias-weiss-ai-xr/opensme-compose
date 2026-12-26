#!/usr/bin/env python3
"""
tests/00-static/check_xoauth_sidecar.py — XOAUTH2 sidecar for the paperless inbox.

The paperless-ngx fork's MailAccount has no OAuth fields, and Stalwart's
community build authenticates ONLY via OIDC (plain IMAP logins answer
`454 4.7.0`). scripts/paperless_xoauth_sidecar.py bridges that gap: paperless
speaks clear-text LOGIN on 127.0.0.1:11143, the sidecar answers with SASL
XOAUTH2 using a Zitadel client-credentials token, then relays bytes.

This check proves the whole thing OFFLINE (no stack, no Stalwart, no Zitadel):

  1. wiring    — the compose service is a netns PASSENGER of paperless-ngx
                 (no ports/extra_hosts/networks, restart:true depends_on), the
                 listener stays loopback-only, every ${PAPERLESS_XOAUTH_*} var
                 is documented in .env.example and the fail-closed ones are
                 non-empty there (docker compose config renders from it).
                 T-302: the service carries a healthcheck whose probe is
                 exec-form CMD (no CMD-SHELL), drives IMAP traffic (greeting
                 read + NOOP round-trip) against 127.0.0.1:11143 with the
                 image's python3, and carries the 30s/5s/3/15s tuning — and
                 the service itself stays restart: unless-stopped on
                 user: "1000:1000".
                 NOTE: the 11143 endpoint is NOT published on the owner — a
                 docker publish DNATs to the container IP and therefore can
                 never reach a loopback-only listener, and contracts/ports.yml
                 lists paperless-ngx under no-host-ports (so a publish would
                 break Layer 2 as well).
  2. offline   — the sidecar is stdlib-only (no third-party runtime deps).
  3. behaviour — a fake Stalwart (real TLS when openssl can mint a cert) plus a
                 fake Zitadel token endpoint on loopback; one client drives
                 CAPABILITY → LOGIN → LIST → LOGOUT and we assert:
                   * XOAUTH2 was used upstream (payload user/auth=Bearer),
                   * NO clear-text LOGIN ever reached the upstream,
                   * the LIST reply arrived byte-for-byte (transparent relay),
                   * a wrong sidecar password is refused before any upstream
                     authenticate,
                   * the token cache refetches TOKEN_REFRESH_SKEW s before
                     expiry (short TTL + injected clock),
                   * a dead token endpoint yields a tagged NO, never a hang,
                   * the REAL script (container entrypoint) boots, bridges one
                     session and exits 0 on SIGTERM.
  4. docs      — docs/mail-deliverability.md carries the ENABLED recipe
                 (host 127.0.0.1, port 11143) instead of the old disabled one.

Usage:  python3 tests/00-static/check_xoauth_sidecar.py
Exit:   0 pass, 1 fail.
"""

import base64
import http.server
import importlib.util
import os
import queue
import re
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

SCRIPT = ROOT / "scripts" / "paperless_xoauth_sidecar.py"
COMPOSE = ROOT / "services" / "paperless.yml"
ENV_EXAMPLE = ROOT / ".env.example"
DELIVERABILITY = ROOT / "docs" / "mail-deliverability.md"

SERVICE = "paperless-xoauth-sidecar"
OWNER = "paperless-ngx"
SIDECAR_PASSWORD = "test-sidecar-password"
XOAUTH_USER = "invoices@example.test"
CLIENT_ID = "test-client-id"
CLIENT_SECRET = "test-client-secret"


# ── module loading ──────────────────────────────────────────────────────────

def load_sidecar():
    """Import scripts/paperless_xoauth_sidecar.py as a module (no side effects)."""
    spec = importlib.util.spec_from_file_location("paperless_xoauth_sidecar", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── fakes ───────────────────────────────────────────────────────────────────

class TokenHandler(http.server.BaseHTTPRequestHandler):
    """Fake Zitadel: POST /oauth/v2/token → client_credentials token."""

    def do_POST(self):  # noqa: N802 (http.server API)
        harness = self.server.harness
        length = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"))
        if self.path != "/oauth/v2/token":
            self.send_error(401, "not a token endpoint")
            return
        with harness.token_lock:
            harness.token_requests.append({k: v[0] for k, v in form.items()})
            token = f"tok-{len(harness.token_requests)}"
            harness.current_token = token
        payload = ("{\"access_token\":\"%s\",\"token_type\":\"Bearer\","
                   "\"expires_in\":%d}" % (token, harness.ttl)).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # silence the fake's stderr chatter
        pass


class ImapHandler(socketserver.BaseRequestHandler):
    """Fake Stalwart: XOAUTH2-only IMAP server with one invoice mailbox."""

    def _send(self, text):
        self.request.sendall(text.encode("utf-8"))

    def handle(self):
        harness = self.server.harness
        self.request.settimeout(10)
        reader = self.request.makefile("rb")
        self._send("* OK [CAPABILITY IMAP4rev1 AUTH=XOAUTH2 IDLE] fake-stalwart ready\r\n")
        while True:
            line = reader.readline()
            if not line:
                return
            parts = line.decode("utf-8", "replace").rstrip("\r\n").split(" ", 2)
            if len(parts) < 2:
                return
            tag, name = parts[0], parts[1].upper()
            rest = parts[2] if len(parts) > 2 else ""
            if name == "CAPABILITY":
                self._send("* CAPABILITY IMAP4rev1 AUTH=XOAUTH2 IDLE\r\n"
                           f"{tag} OK CAPABILITY completed\r\n")
            elif name == "LOGIN":
                # Stalwart with an OIDC directory: plaintext auth is inert
                harness.upstream_logins.append(line)
                self._send(f"{tag} NO [PRIVACYREQUIRED] LOGIN disabled\r\n")
            elif name == "AUTHENTICATE":
                fields = rest.split(" ", 1)
                mechanism = fields[0].upper()
                payload = base64.b64decode(fields[1].strip()) if len(fields) > 1 else b""
                harness.authenticate.append((mechanism, payload))
                if harness.upstream_accepts(payload):
                    self._send("* CAPABILITY IMAP4rev1 AUTH=XOAUTH2 IDLE\r\n"
                               f"{tag} OK [CAPABILITY IMAP4rev1] AUTHENTICATE completed\r\n")
                else:
                    self._send(f"{tag} NO [AUTHENTICATIONFAILED] bad SASL exchange\r\n")
            elif name == "LIST":
                self._send('* LIST (\\HasNoChildren) "/" "INBOX"\r\n'
                           '* LIST (\\HasNoChildren) "/" "INVOICES 2026"\r\n'
                           f"{tag} OK LIST completed\r\n")
            elif name == "LOGOUT":
                self._send(f"* BYE fake-stalwart signing off\r\n{tag} OK LOGOUT completed\r\n")
                return
            else:
                self._send(f"{tag} OK {name} completed\r\n")


class TokenServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class ImapServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Harness:
    """Fake token endpoint + fake IMAP upstream, both on loopback."""

    def __init__(self, ttl=3600, with_upstream=True):
        self.ttl = ttl
        self.token_lock = threading.Lock()
        self.token_requests = []
        self.current_token = None
        self.authenticate = []
        self.upstream_logins = []
        self._servers = []
        self._tmp = tempfile.mkdtemp(prefix="opensme-xoauth-")
        self.token_url = self._start_token_server()
        self.upstream_addr = self._start_upstream() if with_upstream else None

    # -- token endpoint ----------------------------------------------------
    def _start_token_server(self):
        server = TokenServer(("127.0.0.1", 0), TokenHandler)
        server.harness = self
        self._serve(server)
        return f"http://127.0.0.1:{server.server_address[1]}/oauth/v2/token"

    # -- IMAP upstream (real TLS when openssl can mint a certificate) ------
    def _start_upstream(self):
        cert, key = self._mint_certificate()
        server = ImapServer(("127.0.0.1", 0), ImapHandler)
        server.harness = self
        if cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
        self._serve(server)
        self.tls = bool(cert)
        self.cafile = str(cert) if cert else ""
        return server.server_address[:2]

    def _mint_certificate(self):
        """Throwaway self-signed cert for 127.0.0.1 (openssl CLI; None if absent)."""
        cert = Path(self._tmp) / "fake-stalwart.crt"
        key = Path(self._tmp) / "fake-stalwart.key"
        try:
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-keyout", str(key), "-out", str(cert), "-days", "2",
                 "-subj", "/CN=fake-stalwart",
                 "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                capture_output=True, timeout=120, check=True)
        except (OSError, subprocess.SubprocessError):
            return None, None
        if not (cert.exists() and key.exists()):
            return None, None
        return cert, key

    def _serve(self, server):
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self._servers.append(server)

    # -- helpers -----------------------------------------------------------
    def upstream_accepts(self, payload):
        """True when the SASL payload matches the token this endpoint minted."""
        if self.current_token is None:
            return False
        expected = f"user={XOAUTH_USER}\x01auth=Bearer {self.current_token}\x01\x01"
        return payload == expected.encode("utf-8")

    def shutdown_all(self):
        for server in self._servers:
            server.shutdown()
            server.server_close()


class FakeClock:
    """Injectable clock so token-expiry logic needs no real sleeping."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class ImapClient:
    """Minimal IMAP client for driving the sidecar."""

    def __init__(self, addr):
        self.sock = socket.create_connection(addr, timeout=10)
        self.reader = self.sock.makefile("rb")

    def greeting(self):
        return self.reader.readline()

    def command(self, tag, text):
        """Send `tag text` and read everything up to the tagged completion."""
        self.sock.sendall(f"{tag} {text}\r\n".encode("utf-8"))
        lines = []
        while True:
            line = self.reader.readline()
            if not line:
                break
            lines.append(line)
            if line.startswith(tag.encode("ascii") + b" "):
                break
        return lines

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def tagged(lines, tag):
    """The tagged status line for `tag`, or b''."""
    prefix = tag.encode("ascii") + b" "
    for line in lines:
        if line.startswith(prefix):
            return line
    return b""


# ── sidecar bootstrap ───────────────────────────────────────────────────────

def start_sidecar(module, harness, extra_env=None, tokens=None):
    """Boot the sidecar in-process on an ephemeral loopback port."""
    env = {
        "SIDECAR_PASSWORD": SIDECAR_PASSWORD,
        "SIDECAR_LISTEN_HOST": "127.0.0.1",
        "SIDECAR_LISTEN_PORT": "0",
        "STALWART_HOST": "127.0.0.1",
        "STALWART_IMAP_PORT": str(harness.upstream_addr[1]),
        "SIDECAR_TLS_CAFILE": harness.cafile,
        "TOKEN_URL": harness.token_url,
        "TOKEN_CLIENT_ID": CLIENT_ID,
        "TOKEN_CLIENT_SECRET": CLIENT_SECRET,
        "TOKEN_SCOPE": "openid profile email",
        "XOAUTH_USER": XOAUTH_USER,
        "TOKEN_REFRESH_SKEW": "60",
        "SIDECAR_CONNECT_TIMEOUT": "10",
    }
    env.update(extra_env or {})
    cfg = module.load_config(env)
    cache = tokens if tokens is not None else module.TokenCache(
        cfg["token_url"], cfg["client_id"], cfg["client_secret"],
        cfg["scope"], cfg["skew"], cfg["connect_timeout"])
    server = module.build_server(cfg, cache)
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, server.server_address[:2]


# ── 1. wiring ───────────────────────────────────────────────────────────────

def check_wiring(result):
    if not SCRIPT.exists():
        result.fail(f"{SCRIPT} missing — the sidecar script is the deliverable")
        return
    doc = yaml.safe_load(COMPOSE.read_text()) or {}
    services = doc.get("services") or {}
    svc = services.get(SERVICE)
    if not svc:
        result.fail(f"services/paperless.yml: no {SERVICE} service")
        return

    # netns discipline: passenger of paperless-ngx, owner carries the names
    # (T-302 phrasing: the service must declare NO networks:/ports:/
    # extra_hosts: and no STANDALONE network_mode — the only permissible
    # network_mode is the passenger pin 'service:paperless-ngx' itself).
    if svc.get("network_mode") != f"service:{OWNER}":
        result.fail(f"{SERVICE}: network_mode must be the passenger pin "
                    f"'service:{OWNER}' — no standalone network_mode "
                    f"(bridge/host/none) (got {svc.get('network_mode')!r})")
    else:
        result.ok(f"{SERVICE}: passenger of {OWNER} (shared netns)")
    for forbidden in ("ports", "networks", "extra_hosts"):
        if svc.get(forbidden):
            result.fail(f"{SERVICE}: declares {forbidden}: — a network_mode service "
                        "may carry none of ports/networks/extra_hosts (netns R1/R2)")
        else:
            result.ok(f"{SERVICE}: no {forbidden}: (netns rules)")
    depends = (svc.get("depends_on") or {}).get(OWNER)
    if depends == {"condition": "service_started", "restart": True}:
        result.ok(f"{SERVICE}: depends_on {OWNER} with restart: true "
                  "(owner recreate drags the passenger)")
    else:
        result.fail(f"{SERVICE}: depends_on.{OWNER} must be "
                    f"{{condition: service_started, restart: true}} (got {depends!r})")
    if "paperless" in (svc.get("profiles") or []):
        result.ok(f"{SERVICE}: starts with the paperless profile")
    else:
        result.fail(f"{SERVICE}: missing the 'paperless' profile — the owner "
                    "would run without its auth bridge")
    limits = ((svc.get("deploy") or {}).get("resources") or {}).get("limits") or {}
    if limits.get("cpus") and limits.get("memory"):
        result.ok(f"{SERVICE}: resource limits {limits}")
    else:
        result.fail(f"{SERVICE}: missing deploy.resources.limits cpus+memory")
    # T-302: the probe must exercise the IMAP bridge itself, in exec form,
    # from inside the shared netns — a connect-only probe waves a wedged
    # listener through, and CMD-SHELL drags a shell onto the health path.
    health = svc.get("healthcheck") or {}
    test = health.get("test")
    if isinstance(test, list) and test and test[0] == "CMD":
        result.ok(f"{SERVICE}: healthcheck test is exec-form CMD "
                  "(not CMD-SHELL — the health path stays shell-free)")
    else:
        result.fail(f"{SERVICE}: healthcheck test must be exec-form "
                    f"[CMD, ...], not CMD-SHELL (got {test!r})")
    probe = " ".join(str(part) for part in (test or []))
    if "127.0.0.1" in probe and "11143" in probe:
        result.ok(f"{SERVICE}: healthcheck probes the netns loopback listener "
                  "(127.0.0.1:11143 — a publish could never reach a "
                  "loopback bind, so the probe must run in the container)")
    else:
        result.fail(f"{SERVICE}: healthcheck must target 127.0.0.1:11143 "
                    f"(got {probe!r})")
    if "python3" in probe:
        result.ok(f"{SERVICE}: healthcheck runs python3 (the entrypoint "
                  "already proves the image ships it)")
    else:
        result.fail(f"{SERVICE}: healthcheck must use python3 — the only "
                    "interpreter the image guarantees")
    if any(word in probe for word in ("NOOP", "readline", "recv")):
        result.ok(f"{SERVICE}: healthcheck drives IMAP traffic (greeting read "
                  "+ NOOP round-trip — a wedged listener still accepts TCP)")
    else:
        result.fail(f"{SERVICE}: healthcheck must read the greeting or send "
                    "NOOP, not just open a socket")
    for key, want in (("interval", "30s"), ("timeout", "5s"),
                      ("retries", "3"), ("start_period", "15s")):
        got = health.get(key)
        if str(got) == want:
            result.ok(f"{SERVICE}: healthcheck {key}: {got}")
        else:
            result.fail(f"{SERVICE}: healthcheck {key} must be {want} "
                        f"(got {got!r})")

    # T-302: lifecycle + privilege pins
    if svc.get("restart") == "unless-stopped":
        result.ok(f"{SERVICE}: restart: unless-stopped (docker revives a dead "
                  "bridge; the healthcheck covers the wedged case)")
    else:
        result.fail(f"{SERVICE}: restart must be unless-stopped "
                    f"(got {svc.get('restart')!r})")
    if str(svc.get("user") or "") == "1000:1000":
        result.ok(f"{SERVICE}: runs as user 1000:1000 (no privilege at all)")
    else:
        result.fail(f"{SERVICE}: user must be 1000:1000 "
                    f"(got {svc.get('user')!r})")

    env = svc.get("environment") or {}
    for key in ("SIDECAR_PASSWORD", "TOKEN_URL", "TOKEN_CLIENT_ID",
                "TOKEN_CLIENT_SECRET", "XOAUTH_USER"):
        if key in env:
            result.ok(f"{SERVICE}: passes {key}")
        else:
            result.fail(f"{SERVICE}: environment.{key} missing")
    secret = str(env.get("SIDECAR_PASSWORD") or "")
    if secret.startswith("${PAPERLESS_XOAUTH_SIDECAR_PASSWORD:?"):
        result.ok(f"{SERVICE}: SIDECAR_PASSWORD is fail-closed (:? guard)")
    else:
        result.fail(f"{SERVICE}: SIDECAR_PASSWORD must come from "
                    "${{PAPERLESS_XOAUTH_SIDECAR_PASSWORD:?…}} (got {secret!r})")
    if str(env.get("SIDECAR_LISTEN_PORT") or "") == "11143":
        result.ok(f"{SERVICE}: listens on 11143 (paperless MailAccount target)")
    else:
        result.fail(f"{SERVICE}: SIDECAR_LISTEN_PORT must be 11143 "
                    f"(got {env.get('SIDECAR_LISTEN_PORT')!r})")
    if str(env.get("SIDECAR_LISTEN_HOST") or "") == "127.0.0.1":
        result.ok(f"{SERVICE}: loopback-only listener (compose network cannot "
                  "reach the XOAUTH2 bridge)")
    else:
        result.fail(f"{SERVICE}: SIDECAR_LISTEN_HOST must be 127.0.0.1 "
                    f"(got {env.get('SIDECAR_LISTEN_HOST')!r})")
    if services.get(OWNER, {}).get("ports"):
        result.fail(f"{OWNER}: publishes host ports — the sidecar binds loopback "
                    "inside the netns, so a publish cannot reach it and any "
                    "other port widens the paperless attack surface")
    else:
        result.ok(f"{OWNER}: no host port publish (loopback bridge only)")

    # .env.example documents every interpolated PAPERLESS_XOAUTH_* var, and the
    # fail-closed ones are non-empty (docker compose config renders from it)
    text = COMPOSE.read_text()
    referenced = sorted({"PAPERLESS_XOAUTH_" + part.split("}", 1)[0].split(":", 1)[0]
                         for part in text.split("${PAPERLESS_XOAUTH_")[1:]})
    env_lines = {}
    for line in ENV_EXAMPLE.read_text().splitlines():
        if line.startswith("PAPERLESS_XOAUTH_") and "=" in line:
            key, _, value = line.partition("=")
            env_lines[key] = value
    for var in referenced:
        if var not in env_lines:
            result.fail(f".env.example: {var} not documented")
        elif not env_lines[var].strip() and f"${{{var}:?" in text:
            result.fail(f".env.example: {var} is a :? guard and must carry a "
                        "non-empty placeholder (compose config renders from "
                        ".env.example)")
        else:
            result.ok(f".env.example: {var} documented")


# ── 2. stdlib-only ──────────────────────────────────────────────────────────

def check_stdlib_only(result, module):
    import ast
    tree = ast.parse(SCRIPT.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    third_party = sorted(name for name in imported if name and name not in stdlib)
    if third_party:
        result.fail(f"{SCRIPT.name} imports non-stdlib modules {third_party} — "
                    "the repo has zero runtime Python deps")
    else:
        result.ok(f"{SCRIPT.name}: stdlib only ({len(imported)} modules)")
    if hasattr(module, "main") and hasattr(module, "handle_client"):
        result.ok("sidecar exposes main()/handle_client() (container entrypoint)")
    else:
        result.fail("sidecar lacks main()/handle_client() — cannot run as a service")


# ── 3. behaviour ────────────────────────────────────────────────────────────

def check_session(result, module, harness):
    server, addr = start_sidecar(module, harness)
    try:
        client = ImapClient(addr)
        greeting = client.greeting()
        if greeting.startswith(b"* OK"):
            result.ok("upstream greeting relayed to the client")
        else:
            result.fail(f"greeting not relayed: {greeting!r}")

        cap = client.command("a1", "CAPABILITY")
        if b"* CAPABILITY" in b"".join(cap) and tagged(cap, "a1").startswith(b"a1 OK"):
            result.ok("pre-auth CAPABILITY round-trips transparently")
        else:
            result.fail(f"CAPABILITY did not round-trip: {cap!r}")

        login = client.command("a2", f"LOGIN paperless {SIDECAR_PASSWORD}")
        if tagged(login, "a2").startswith(b"a2 OK"):
            result.ok("LOGIN answered OK through the XOAUTH2 handshake")
        else:
            result.fail(f"LOGIN was not bridged to XOAUTH2: {login!r}")

        if len(harness.authenticate) == 1:
            mechanism, payload = harness.authenticate[0]
            expected = (f"user={XOAUTH_USER}\x01auth=Bearer "
                        f"{harness.current_token}\x01\x01").encode()
            if mechanism == "XOAUTH2" and payload == expected:
                result.ok("upstream saw SASL XOAUTH2 with user/auth=Bearer")
            else:
                result.fail(f"upstream authenticate was {mechanism} {payload!r}, "
                            f"expected XOAUTH2 {expected!r}")
        else:
            result.fail(f"expected exactly one upstream authenticate, got "
                        f"{harness.authenticate!r}")
        if harness.upstream_logins:
            result.fail(f"clear-text LOGIN leaked upstream: {harness.upstream_logins!r}")
        else:
            result.ok("no clear-text LOGIN reached the upstream")

        listing = client.command("a3", 'LIST "" "*"')
        body = b"".join(listing)
        if b'* LIST (\\HasNoChildren) "/" "INVOICES 2026"' in body \
                and tagged(listing, "a3").startswith(b"a3 OK"):
            result.ok("post-auth bytes relay verbatim (LIST body + tag)")
        else:
            result.fail(f"LIST reply not relayed byte-for-byte: {listing!r}")

        logout = client.command("a4", "LOGOUT")
        if tagged(logout, "a4").startswith(b"a4 OK"):
            result.ok("LOGOUT completed through the pipe")
        else:
            result.fail(f"LOGOUT failed through the pipe: {logout!r}")
        client.close()

        # the token request the handshake needed
        requests = harness.token_requests
        if len(requests) == 1 and requests[0].get("grant_type") == "client_credentials" \
                and requests[0].get("client_id") == CLIENT_ID \
                and requests[0].get("client_secret") == CLIENT_SECRET \
                and requests[0].get("scope"):
            result.ok("token minted via client_credentials with id/secret/scope")
        else:
            result.fail(f"unexpected token endpoint traffic: {requests!r}")

        # a wrong sidecar password must be refused before any upstream auth
        before = len(harness.authenticate)
        bad = ImapClient(addr)
        bad.greeting()
        denied = bad.command("b1", "LOGIN paperless not-the-sidecar-password")
        status = tagged(denied, "b1")
        if status.startswith(b"b1 NO"):
            result.ok("wrong sidecar password → tagged NO")
        else:
            result.fail(f"wrong sidecar password was accepted: {denied!r}")
        if len(harness.authenticate) == before:
            result.ok("refused login never touched the upstream XOAUTH2 path")
        else:
            result.fail("a refused login still authenticated upstream")
        bad.close()

        # a dead token endpoint must answer NO instead of hanging
        broken = module.TokenCache(harness.token_url.replace("/oauth/v2/token", "/denied"),
                                   CLIENT_ID, CLIENT_SECRET, "openid email", 60, 10)
        broken_server, broken_addr = start_sidecar(module, harness, tokens=broken)
        try:
            stuck = ImapClient(broken_addr)
            stuck.greeting()
            failed = stuck.command("c1", f"LOGIN paperless {SIDECAR_PASSWORD}")
            if tagged(failed, "c1").startswith(b"c1 NO"):
                result.ok("token-endpoint failure → tagged NO (no hang)")
            else:
                result.fail(f"dead token endpoint did not fail cleanly: {failed!r}")
            stuck.close()
        finally:
            broken_server.shutdown()
            broken_server.server_close()
    finally:
        server.shutdown()
        server.server_close()


# ── 3b. real entrypoint (subprocess: env wiring, logging, signal shutdown) ──

def _pump_output(stream, sink, collected):
    for line in stream:
        collected.append(line.rstrip())
        sink.put(line)
    sink.put(None)


def wait_for_listener(proc, timeout=25):
    """Read the child's stdout until it reports the address it bound."""
    sink = queue.Queue()
    collected = []
    threading.Thread(target=_pump_output, args=(proc.stdout, sink, collected),
                     daemon=True).start()
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            line = sink.get(timeout=0.2)
        except queue.Empty:
            continue
        if line is None:
            break
        match = re.search(r"listening on ([\d.]+):(\d+)", line)
        if match:
            return (match.group(1), int(match.group(2))), collected
    return None, collected


def check_entrypoint(result, harness):
    """Run the actual script (as the container does) and drive one session."""
    before = len(harness.authenticate)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "SIDECAR_PASSWORD": SIDECAR_PASSWORD,
        "SIDECAR_LISTEN_HOST": "127.0.0.1",
        "SIDECAR_LISTEN_PORT": "0",
        "STALWART_HOST": "127.0.0.1",
        "STALWART_IMAP_PORT": str(harness.upstream_addr[1]),
        "SIDECAR_TLS_CAFILE": harness.cafile,
        "TOKEN_URL": harness.token_url,
        "TOKEN_CLIENT_ID": CLIENT_ID,
        "TOKEN_CLIENT_SECRET": CLIENT_SECRET,
        "XOAUTH_USER": XOAUTH_USER,
    }
    proc = subprocess.Popen([sys.executable, str(SCRIPT)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)
    try:
        addr, boot_log = wait_for_listener(proc)
        if not addr:
            result.fail(f"sidecar process never reported a listener: {boot_log!r}")
            return
        result.ok(f"entrypoint boots and logs its listener ({addr[0]}:{addr[1]})")
        client = ImapClient(addr)
        client.greeting()
        login = client.command("s1", f"LOGIN paperless {SIDECAR_PASSWORD}")
        if tagged(login, "s1").startswith(b"s1 OK"):
            result.ok("container entrypoint bridges LOGIN → XOAUTH2")
        else:
            result.fail(f"entrypoint session failed: {login!r}")
        client.close()
        if len(harness.authenticate) == before + 1:
            result.ok("entrypoint session reached the upstream exactly once")
        else:
            result.fail(f"entrypoint session made {len(harness.authenticate) - before} "
                        "upstream authenticates (expected 1)")
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        time.sleep(0.2)          # let the stdout pump drain the last lines
        tail = "\n".join(boot_log)
        if proc.returncode == 0 and "stopped" in tail:
            result.ok("SIGTERM → clean shutdown (exit 0)")
        else:
            result.fail(f"unclean shutdown rc={proc.returncode}: {tail!r}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=10)


def check_expiry_refresh(result, module):
    """The cache must refetch TOKEN_REFRESH_SKEW seconds before expiry."""
    clock = FakeClock()
    short = Harness(ttl=10, with_upstream=False)
    cache = module.TokenCache(short.token_url, CLIENT_ID, CLIENT_SECRET,
                              "openid email", skew=5, timeout=10, clock=clock)
    try:
        first = cache.get()
        second = cache.get()          # same instant → served from cache
        clock.advance(4)              # 4s into a 10s token, 5s skew → still fresh
        third = cache.get()
        clock.advance(1)              # exactly at expiry-skew → refetch
        fourth = cache.get()
        counts = len(short.token_requests)
        if counts == 2 and first == second == third != fourth:
            result.ok(f"token cached until {5}s before expiry "
                      f"({counts} fetches for 4 gets)")
        else:
            result.fail(f"expiry refresh broken: {counts} fetches, tokens "
                        f"{first!r}/{second!r}/{third!r}/{fourth!r}")
        if fourth == short.current_token:
            result.ok("refetched token is the endpoint's current one")
        else:
            result.fail("refetch did not pick up the newly minted token")

        # a short-lived token with the default 60s skew is never reused
        live = Harness(ttl=2, with_upstream=False)
        cache2 = module.TokenCache(live.token_url, CLIENT_ID, CLIENT_SECRET,
                                   "openid email", skew=60, timeout=10)
        cache2.get()
        cache2.get()
        if len(live.token_requests) == 2:
            result.ok("TTL shorter than the skew refetches on every use")
        else:
            result.fail(f"stale token reused: {len(live.token_requests)} fetches "
                        f"for 2 gets with expires_in=2")
        live.shutdown_all()
    finally:
        short.shutdown_all()


# ── 4. docs ─────────────────────────────────────────────────────────────────

def check_docs(result):
    text = DELIVERABILITY.read_text()
    if "127.0.0.1" in text and "11143" in text and "enabled=true" in text:
        result.ok("docs/mail-deliverability.md carries the enabled MailAccount "
                  "recipe (127.0.0.1:11143)")
    else:
        result.fail("docs/mail-deliverability.md must document the ENABLED "
                    "MailAccount recipe: enabled=true, host 127.0.0.1, port 11143")
    if "paperless_xoauth_sidecar" in text:
        result.ok("docs/mail-deliverability.md names the sidecar script")
    else:
        result.fail("docs/mail-deliverability.md does not name "
                    "scripts/paperless_xoauth_sidecar.py")
    if "enabled: false" in text:
        result.fail("docs/mail-deliverability.md still documents the disabled "
                    "(`enabled: false`) MailAccount — flip the recipe")
    else:
        result.ok("docs/mail-deliverability.md no longer ships the disabled recipe")


def main() -> int:
    result = Result("xoauth-sidecar")
    result.header("Layer 0: XOAUTH2 sidecar for the paperless inbox (offline)")

    module = load_sidecar()
    check_wiring(result)
    check_stdlib_only(result, module)

    harness = Harness()
    try:
        if harness.tls:
            result.info(f"fake Stalwart speaks real TLS (CA: {harness.cafile})")
        else:
            # openssl missing: keep the session end-to-end on a plaintext
            # upstream rather than silently dropping the behaviour checks
            result.warn("openssl unavailable — falling back to a plaintext "
                        "upstream (TLS wrap untested on this host)")

            def plain_connect(host, port, cafile="", timeout=30):
                return socket.create_connection((host, port), timeout=timeout)

            module.open_upstream = plain_connect
        check_session(result, module, harness)
        check_entrypoint(result, harness)
        check_expiry_refresh(result, module)
    finally:
        harness.shutdown_all()

    check_docs(result)
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
