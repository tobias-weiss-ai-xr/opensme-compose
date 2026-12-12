#!/usr/bin/env python3
"""paperless_xoauth_sidecar.py — plain IMAP LOGIN → SASL XOAUTH2 bridge.

WHY (campaign P2-2, incoming-invoice loop — see docs/mail-deliverability.md
§ "Auth model reality"):

  * Stalwart community build runs ONE global auth directory provisioned to
    Zitadel OIDC. Plain IMAP authentication therefore answers
    `454 4.7.0 Temporary authentication failure` — only XOAUTH2/OAUTHBEARER
    with a Zitadel access token works.
  * The paperless-ngx fork's MailAccount model has NO auth-mechanism/oauth
    fields (verified via Django meta, 2026-12-10), so paperless can only ever
    offer `LOGIN <user> <password>`.

This sidecar closes that gap without patching the fork: paperless dials
127.0.0.1:11143 in clear text and sends any username plus SIDECAR_PASSWORD;
the sidecar authenticates against stalwart:993 with a Zitadel
client-credentials token and then relays the session byte for byte.

Protocol contract, per client connection:

  1. TLS to STALWART_HOST:STALWART_IMAP_PORT; the `* OK` greeting is
     forwarded verbatim.
  2. Pre-auth: every client command is forwarded verbatim and its reply is
     relayed up to the client's own tag (server continuations `+ …` are
     honoured, so literals/SASL round-trips still work). The ONLY
     intercepted command is `TAG LOGIN <user> <pass>`:
        <pass> != SIDECAR_PASSWORD → `TAG NO [AUTHENTICATIONFAILED] …`,
                                   nothing is sent upstream;
        <pass> == SIDECAR_PASSWORD → the client's tag is reused for a SASL
                                   XOAUTH2 authenticate against Stalwart.
     The upstream answer — untagged lines AND the tagged status — is
     forwarded verbatim, so the client sees a well-formed tagged response
     for the tag it chose.
  3. Once upstream says OK the socket pair becomes a dumb byte pipe in both
     directions: no parsing, no re-encoding, no mailbox-state assumptions
     (SELECT, IDLE, UID FETCH, STORE all pass untouched).

Token handling: POST grant_type=client_credentials to TOKEN_URL; the token is
cached in memory and refetched TOKEN_REFRESH_SKEW seconds (default 60) before
it expires, so a session never presents a token the server is about to reject.

Stdlib only (socket + ssl + urllib) — no third-party runtime deps.

Environment:
  SIDECAR_PASSWORD       shared secret paperless sends as the password (required)
  SIDECAR_LISTEN_HOST    default 127.0.0.1 (loopback only — a 0.0.0.0 bind
                         would offer the mailbox to every container on the
                         compose network for the price of this one secret)
  SIDECAR_LISTEN_PORT    default 11143
  STALWART_HOST          default stalwart (compose DNS of the mail server)
  STALWART_IMAP_PORT     default 993 (implicit TLS)
  SIDECAR_TLS_CAFILE     optional extra CA bundle (PEM); empty = system bundle
  TOKEN_URL              Zitadel token endpoint, …/oauth/v2/token (required)
  TOKEN_CLIENT_ID        OIDC client id with the IMAP scope (required)
  TOKEN_CLIENT_SECRET    its secret (required)
  TOKEN_SCOPE            default "openid profile email"
  XOAUTH_USER            mailbox the token is minted for (required)
  TOKEN_REFRESH_SKEW     seconds before expiry that trigger a refetch (default 60)
  SIDECAR_CONNECT_TIMEOUT  socket timeout for connect/handshake, s (default 30)

Usage:  python3 paperless_xoauth_sidecar.py     (foreground, env-driven)
Exit:   0 clean shutdown · 1 cannot listen · 2 configuration error
"""

import base64
import hmac
import json
import os
import signal
import socket
import socketserver
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CRLF = b"\r\n"
RECV_SIZE = 65536

# config key → env var name (used for the fail-closed startup report)
REQUIRED_ENV = {
    "password": "SIDECAR_PASSWORD",
    "token_url": "TOKEN_URL",
    "client_id": "TOKEN_CLIENT_ID",
    "client_secret": "TOKEN_CLIENT_SECRET",
    "user": "XOAUTH_USER",
}


class ConfigError(Exception):
    """A required env var is missing or malformed — fail closed at startup."""


class TokenError(Exception):
    """The token endpoint could not mint a usable access token."""


class UpstreamError(Exception):
    """The IMAP upstream is unusable (connect, TLS or greeting failure)."""


def log(msg: str) -> None:
    print(f"xoauth-sidecar: {msg}", flush=True)


# ── configuration ───────────────────────────────────────────────────────────

def _env(env, key, default=None):
    value = env.get(key)
    if value is None or value == "":
        return default
    return value


def _int_env(env, key, default):
    raw = _env(env, key)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ConfigError(f"{key}={raw!r} is not an integer") from None


def load_config(env=None) -> dict:
    """Read the sidecar config from the environment (fail closed)."""
    env = os.environ if env is None else env
    cfg = {
        "listen_host": _env(env, "SIDECAR_LISTEN_HOST", "127.0.0.1"),
        "listen_port": _int_env(env, "SIDECAR_LISTEN_PORT", 11143),
        "stalwart_host": _env(env, "STALWART_HOST", "stalwart"),
        "stalwart_port": _int_env(env, "STALWART_IMAP_PORT", 993),
        "cafile": _env(env, "SIDECAR_TLS_CAFILE", ""),
        "token_url": _env(env, "TOKEN_URL"),
        "client_id": _env(env, "TOKEN_CLIENT_ID"),
        "client_secret": _env(env, "TOKEN_CLIENT_SECRET"),
        "scope": _env(env, "TOKEN_SCOPE", "openid profile email"),
        "user": _env(env, "XOAUTH_USER"),
        "skew": _int_env(env, "TOKEN_REFRESH_SKEW", 60),
        "password": env.get("SIDECAR_PASSWORD") or "",
        "connect_timeout": _int_env(env, "SIDECAR_CONNECT_TIMEOUT", 30),
    }
    missing = sorted(REQUIRED_ENV[k] for k in REQUIRED_ENV if not cfg[k])
    if missing:
        raise ConfigError("missing required env: " + ", ".join(missing))
    return cfg


# ── token cache (client_credentials, refreshed before expiry) ───────────────

class TokenCache:
    """Caches one access token and refetches it `skew` seconds before expiry."""

    def __init__(self, url, client_id, client_secret, scope,
                 skew=60, timeout=30, clock=time.time):
        self.url = url
        self.client_id = client_id
        self.client_secret = client_secret
        self.scope = scope
        self.skew = max(0, int(skew))
        self.timeout = timeout
        self.clock = clock
        self._token = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def _fresh(self) -> bool:
        return self._token is not None and self.clock() < self._expires_at - self.skew

    def get(self) -> str:
        """Return a token valid for at least `skew` more seconds."""
        with self._lock:
            if not self._fresh():
                self._token, self._expires_at = self._fetch()
            return self._token

    def _fetch(self) -> tuple[str, float]:
        body = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "scope": self.scope,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }).encode("ascii")
        request = urllib.request.Request(
            self.url, data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TokenError(f"{self.url} answered {exc.code}") from exc
        except OSError as exc:
            raise TokenError(f"{self.url} unreachable: {exc}") from exc
        except ValueError as exc:
            raise TokenError(f"{self.url} returned non-JSON: {exc}") from exc
        token = payload.get("access_token")
        if not token:
            raise TokenError(f"{self.url} returned no access_token "
                             f"(keys: {sorted(payload)})")
        try:
            ttl = float(payload.get("expires_in", 3600))
        except (TypeError, ValueError):
            ttl = 3600.0
        return token, self.clock() + ttl


def xoauth2_string(user: str, token: str) -> bytes:
    """The SASL XOAUTH2 payload Stalwart (and Gmail-style IMAP) expects."""
    return f"user={user}\x01auth=Bearer {token}\x01\x01".encode("utf-8")


# ── sockets ─────────────────────────────────────────────────────────────────

def tls_context(cafile: str = "") -> ssl.SSLContext:
    """Verification-on client context; `cafile` adds/overrides trust anchors."""
    return ssl.create_default_context(
        purpose=ssl.Purpose.SERVER_AUTH, cafile=cafile or None)


def open_upstream(host: str, port: int, cafile: str = "", timeout: int = 30):
    """Connect to the IMAP upstream and wrap it in TLS (verified)."""
    raw = socket.create_connection((host, port), timeout=timeout)
    try:
        return tls_context(cafile).wrap_socket(raw, server_hostname=host)
    except Exception:
        raw.close()
        raise


def _readline(fileobj) -> bytes:
    return fileobj.readline()


def parse_command(line: bytes):
    """Split an IMAP command line into (tag, NAME, rest); None if unparseable."""
    text = line.decode("utf-8", "replace").rstrip("\r\n")
    if not text:
        return None
    parts = text.split(" ", 2)
    if len(parts) < 2 or not parts[0]:
        return None
    return parts[0], parts[1].upper(), parts[2] if len(parts) > 2 else ""


def _unquote(token: str) -> str:
    if len(token) >= 2 and token.startswith('"') and token.endswith('"'):
        return token[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return token


def parse_login(rest: str):
    """Return (user, password) of a LOGIN argument string, or None."""
    parts = rest.split(" ", 1)
    if len(parts) != 2 or not parts[1].strip():
        return None
    return _unquote(parts[0]), _unquote(parts[1].strip())


def _password_ok(rest: str, expected: str) -> bool:
    """The client's LOGIN password must equal SIDECAR_PASSWORD (constant time).

    The username is deliberately NOT checked: the mailbox the token is minted
    for comes from XOAUTH_USER, so paperless may send anything it likes.
    """
    credentials = parse_login(rest)
    if credentials is None:
        return False
    return hmac.compare_digest(credentials[1].encode("utf-8"),
                               expected.encode("utf-8"))


# ── session handling ────────────────────────────────────────────────────────

def _relay_until_tag(uf, conn, cf, upstream, tag):
    """Relay the upstream answer of one forwarded command to the client.

    Returns "tag" when the tagged completion went out, "eof" when a side hung
    up. Server continuations (`+ …`) are forwarded and answered with the
    client's next line, untouched — a pipelined literal therefore still works.
    """
    tag_bytes = tag.encode("ascii", "replace") + b" " if tag else None
    while True:
        uline = _readline(uf)
        if not uline:
            return "eof"
        conn.sendall(uline)
        if uline.startswith(b"+"):
            extra = _readline(cf)
            if not extra:
                return "eof"
            upstream.sendall(extra)
            continue
        if tag_bytes is not None:
            if uline.startswith(tag_bytes):
                return "tag"
        elif not uline.startswith(b"* "):
            return "tag"


def xoauth2_login(uf, conn, upstream, tag: str, cfg: dict, tokens: TokenCache) -> bool:
    """Answer the client's LOGIN with an upstream XOAUTH2 authenticate.

    The client's own tag is reused, so the tagged status Stalwart returns is a
    valid completion for the command the client sent — untagged lines
    (e.g. the post-auth CAPABILITY) are forwarded as they arrive.
    """
    try:
        token = tokens.get()
    except TokenError as exc:
        log(f"token fetch failed: {exc}")
        conn.sendall(tag.encode("ascii", "replace")
                     + b" NO [AUTHENTICATIONFAILED] sidecar: no access token" + CRLF)
        return False
    b64 = base64.b64encode(xoauth2_string(cfg["user"], token)).decode("ascii")
    upstream.sendall(tag.encode("ascii", "replace")
                     + b" AUTHENTICATE XOAUTH2 " + b64.encode("ascii") + CRLF)
    tag_bytes = tag.encode("ascii", "replace") + b" "
    while True:
        uline = _readline(uf)
        if not uline:
            return False
        if uline.startswith(b"+"):
            # Stalwart rejected the SASL exchange and asks for more: answer
            # with the empty line that makes it emit the tagged NO we forward.
            upstream.sendall(CRLF)
            continue
        conn.sendall(uline)
        if uline.startswith(tag_bytes):
            status = uline[len(tag_bytes):].split(None, 1)
            ok = bool(status) and status[0].upper() == b"OK"
            if not ok:
                log(f"upstream rejected XOAUTH2 for {cfg['user']}: "
                    f"{uline[len(tag_bytes):].decode('utf-8', 'replace').strip()}")
            return ok


def _pump(src, dst) -> None:
    try:
        while True:
            data = src.recv(RECV_SIZE)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def pipe(a, b) -> None:
    """Raw bidirectional relay until either side closes (authenticated state)."""
    reader = threading.Thread(target=_pump, args=(a, b), daemon=True)
    reader.start()
    _pump(b, a)
    reader.join(timeout=5)


def handle_client(conn, cfg: dict, tokens: TokenCache) -> None:
    """One paperless session: pre-auth command pump, then a raw byte pipe."""
    conn.settimeout(cfg["connect_timeout"])
    cf = conn.makefile("rb")
    upstream = None
    try:
        upstream = open_upstream(cfg["stalwart_host"], cfg["stalwart_port"],
                                 cfg["cafile"], cfg["connect_timeout"])
        upstream.settimeout(cfg["connect_timeout"])
        uf = upstream.makefile("rb")
        greeting = _readline(uf)
        if not greeting:
            raise UpstreamError("no greeting from "
                                f"{cfg['stalwart_host']}:{cfg['stalwart_port']}")
        conn.sendall(greeting)
        while True:
            line = _readline(cf)
            if not line:
                return
            parsed = parse_command(line)
            if parsed is not None and parsed[1] == "LOGIN":
                if not _password_ok(parsed[2], cfg["password"]):
                    log("login rejected: sidecar password mismatch")
                    conn.sendall(parsed[0].encode("ascii", "replace")
                                 + b" NO [AUTHENTICATIONFAILED] sidecar: "
                                   b"bad credentials" + CRLF)
                    return
                if not xoauth2_login(uf, conn, upstream, parsed[0], cfg, tokens):
                    return
                break
            upstream.sendall(line)
            if _relay_until_tag(uf, conn, cf, upstream,
                                parsed[0] if parsed else None) != "tag":
                return
        # authenticated — from here on the wire belongs to the client
        conn.settimeout(None)
        upstream.settimeout(None)
        pipe(conn, upstream)
    except (OSError, UpstreamError) as exc:
        log(f"session ended: {exc}")
    finally:
        if upstream is not None:
            try:
                upstream.close()
            except OSError:
                pass
        try:
            cf.close()           # drop the makefile's fd reference explicitly
            conn.close()
        except OSError:
            pass


def make_handler(cfg: dict, tokens: TokenCache):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            handle_client(self.request, cfg, tokens)

    return Handler


class SidecarServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def build_server(cfg: dict, tokens: TokenCache) -> SidecarServer:
    return SidecarServer((cfg["listen_host"], cfg["listen_port"]),
                         make_handler(cfg, tokens))


def main() -> int:
    try:
        cfg = load_config()
    except ConfigError as exc:
        log(f"config error: {exc}")
        return 2
    tokens = TokenCache(cfg["token_url"], cfg["client_id"], cfg["client_secret"],
                        cfg["scope"], cfg["skew"], cfg["connect_timeout"])
    try:
        server = build_server(cfg, tokens)
    except OSError as exc:
        log(f"cannot listen on {cfg['listen_host']}:{cfg['listen_port']}: {exc}")
        return 1
    bound_host, bound_port = server.server_address[:2]
    log(f"listening on {bound_host}:{bound_port} → "
        f"{cfg['stalwart_host']}:{cfg['stalwart_port']} (XOAUTH2 as {cfg['user']})")
    try:
        tokens.get()
    except TokenError as exc:
        log(f"warning: no token at startup (paperless logins will retry): {exc}")

    def _stop(signum, frame):
        log(f"signal {signum} — shutting down")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
