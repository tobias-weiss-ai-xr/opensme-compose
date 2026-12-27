#!/usr/bin/env python3
"""
tests/00-static/check_intercom_broker.py — Layer 0 contract for the
openSME-tailored intercom API broker (BFF).

This is NOT the portal's notes/broadcast intercom. It pins the planned
openEduSuite-inspired broker contract so the design cannot silently drift:

  B1  service identity + no public Traefik router by default
  B2  Zitadel OIDC token exchange: /oauth/v2/token, RFC 8693 grant,
      requested JWT, project-audience scopes, confidential client,
      client_secret_basic (Zitadel token exchange reads Basic auth)
  B3  internal route contract: generic WebDAV plus OpenCloud/SOGo6/
      Paperless/Notes/Matrix/CalRS targets
  B4  no mutable image tag in the contract
  B5  documentation present and carries the auth/OpenWebUI/MCP boundary
  B6  compose overlay status is honest (planned or implemented); if implemented, the file exists
  B7  implemented overlay has no host ports, no Traefik router, pinned image, opensme-net
  B8  the Zitadel registrar branch keeps BASIC auth + token-exchange grant
  B9  Matrix appservice is opt-in: Synapse setup emits appservice.yaml when
      the broker AS token is set
  B10 MCP adapter contract: /mcp, Streamable-HTTP protocol 2025-03-26,
      Zitadel bearer auth, broker_request tool, OpenWebUI adapter
  B11 browser mutation origin guard, body-size cap, Secure cookie on HTTPS,
      memory-session cap
  B12 double-submit CSRF token for /broker/* mutations: per-session token
      (secrets), INTERCOM_BROKER_CSRF cookie (SameSite=Strict, readable by
      JS), X-CSRF-Token header required on every mutating call, constant-time
      compare; logout clears the cookie
  B13 app-token route class: static broker-held credentials for apps
      without an OIDC resource server (Invoice Ninja X-API-TOKEN,
      LimeSurvey admin RPC session); no audience_env, per-app MCP POST
      allowance, surveys session-key bridge, endpoints registered

The runtime journey is separate; this check is pure file inspection and runs
on a fresh checkout.

Usage: python3 tests/00-static/check_intercom_broker.py
Exit:  0 pass, 1 fail.
"""

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

CONTRACT = ROOT / "contracts" / "intercom-broker.yml"
DOC = ROOT / "docs" / "intercom-broker.md"

TOKEN_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
JWT_TYPE = "urn:ietf:params:oauth:token-type:jwt"
AUD_PREFIX = "urn:zitadel:iam:org:project:id:"
AUD_SUFFIX = ":aud"

MCP_APP_KEYS = [
    "opencloud", "sogo6", "paperless", "notes", "matrix", "calendar",
    "pipeline",
]

# App-token class (B13): business apps whose REST API is guarded by a
# STATIC broker-held credential instead of a Zitadel project audience.
# (header, prefix): invoice wants a bare X-API-TOKEN header; store
# (RaisFast) and support (nosdesk) authenticate API tokens via the
# standard `Authorization: Bearer <token>` (verified from upstream
# sources: raisfast crates/core/src/middleware/auth.rs resolve_bearer
# rf_ prefix discrimination; nosdesk backend/src/middleware/api_token.rs
# Bearer extraction). The broker forwards the RAW env value with the
# declared prefix.
EXPECTED_APP_TOKEN_ROUTES = {
    "/broker/invoice": (
        "INTERCOM_BROKER_INVOICE_URL", "http://invoiceninja:80",
        "app-token", "INTERCOM_BROKER_NINJA_API_TOKEN", "X-API-TOKEN", "",
    ),
    "/broker/store": (
        "INTERCOM_BROKER_STORE_URL", "http://store:9898",
        "app-token", "INTERCOM_BROKER_STORE_API_TOKEN", "Authorization",
        "Bearer ",
    ),
    "/broker/support": (
        "INTERCOM_BROKER_NOSDESK_URL", "http://nosdesk:8080",
        "app-token", "INTERCOM_BROKER_NOSDESK_API_TOKEN", "Authorization",
        "Bearer ",
    ),
    "/broker/surveys": (
        "INTERCOM_BROKER_LIMESURVEY_URL", "http://limesurvey:8080",
        "limesurvey-rpc", "INTERCOM_BROKER_SURVEYS_ADMIN_PASSWORD", "", "",
    ),
}
# MCP surface of the app-token apps: reads are POST-convention RPCs on
# LimeSurvey (RemoteControl), and Ninja list filters ride POST too, so
# these two get a per-app POST allowance while the global MCP default
# stays read-only. store + support additionally get POST as a deliberate
# write allowance (order capture + ticket creation from the chat).
MCP_APP_KEYS_ALL = MCP_APP_KEYS + ["invoice", "surveys", "store", "support"]
MCP_APP_POST_ALL = {"invoice", "surveys", "store", "support"}

EXPECTED_ROUTES = {
    "/broker/cloud/webdav": ("INTERCOM_BROKER_OPENCLOUD_URL", "http://opencloud:9200", "INTERCOM_BROKER_OC_PROJECT_ID"),
    "/broker/opencloud": ("INTERCOM_BROKER_OPENCLOUD_URL", "http://opencloud:9200", "INTERCOM_BROKER_OC_PROJECT_ID"),
    "/broker/sogo6": ("INTERCOM_BROKER_SOGO6_URL", "http://sogo6-server:5000", "INTERCOM_BROKER_SOGO_PROJECT_ID"),
    "/broker/paperless": ("INTERCOM_BROKER_PAPERLESS_URL", "http://paperless-ngx:8000", "INTERCOM_BROKER_PAPERLESS_PROJECT_ID"),
    "/broker/notes": ("INTERCOM_BROKER_NOTES_URL", "http://notes-backend:8000", "INTERCOM_BROKER_NOTES_PROJECT_ID"),
    "/broker/matrix": ("INTERCOM_BROKER_MATRIX_URL", "http://synapse:8008", "INTERCOM_BROKER_SYNAPSE_PROJECT_ID"),
    "/broker/calendar": ("INTERCOM_BROKER_CALRS_URL", "http://calendar:3000", "INTERCOM_BROKER_CALRS_PROJECT_ID"),
    "/broker/pipeline": ("INTERCOM_BROKER_PIPELINE_URL", "http://pipeline:8091", "INTERCOM_BROKER_PIPELINE_PROJECT_ID"),
}


def main() -> int:
    result = Result("intercom-broker")
    result.header("Layer 0: openSME intercom API broker contract")
    failures: list[str] = []

    if not CONTRACT.is_file():
        result.fail(f"missing {CONTRACT.relative_to(ROOT)}")
        return 1

    try:
        data = yaml.safe_load(CONTRACT.read_text()) or {}
    except yaml.YAMLError as e:
        result.fail(f"contract YAML parse error: {e}")
        return 1

    broker = data.get("broker") or {}
    auth = data.get("auth") or {}
    routes = data.get("routes") or []

    # ── B1: identity + exposure ─────────────────────────────────────
    if broker.get("service") != "intercom-broker":
        failures.append("B1: broker.service must be 'intercom-broker'")
    if broker.get("public_router") is not False:
        failures.append(
            "B1: broker.public_router must be false — the broker is internal "
            "infrastructure, not an unauthenticated public edge"
        )
    if broker.get("network") != "opensme-net":
        failures.append("B1: broker.network must be 'opensme-net'")
    if broker.get("session_store") != "redis":
        failures.append("B1: broker.session_store must be 'redis'")

    # ── B2: Zitadel token exchange ──────────────────────────────────
    for key in ("issuer_env", "client_id_env", "client_secret_env"):
        if not auth.get(key):
            failures.append(f"B2: auth.{key} is missing")
    if auth.get("confidential_client") is not True:
        failures.append(
            "B2: auth.confidential_client must be true — Zitadel token "
            "exchange must not run through a public PKCE client"
        )
    if auth.get("client_auth_method") != "client_secret_basic":
        failures.append(
            "B2: auth.client_auth_method must be 'client_secret_basic' — "
            "Zitadel token-exchange reads client credentials from the Basic "
            "header, not from the form body"
        )
    if auth.get("grant_type") != TOKEN_GRANT:
        failures.append(f"B2: auth.grant_type must be {TOKEN_GRANT!r}")
    if auth.get("endpoint") != "/oauth/v2/token":
        failures.append(
            "B2: auth.endpoint must be '/oauth/v2/token' — Zitadel's token "
            "endpoint, not Keycloak's /protocol/openid-connect/token"
        )
    if auth.get("requested_token_type") != JWT_TYPE:
        failures.append(
            f"B2: auth.requested_token_type must be {JWT_TYPE!r} — "
            "JWKS-validating backends reject opaque tokens"
        )
    if auth.get("audience_kind") != "project_id":
        failures.append(
            "B2: auth.audience_kind must be 'project_id' — Zitadel token "
            "exchange reduces to project audiences, not Keycloak client IDs"
        )
    if auth.get("audience_scope_prefix") != AUD_PREFIX:
        failures.append(
            f"B2: auth.audience_scope_prefix must be {AUD_PREFIX!r}"
        )
    if auth.get("audience_scope_suffix") != AUD_SUFFIX:
        failures.append(
            f"B2: auth.audience_scope_suffix must be {AUD_SUFFIX!r}"
        )
    scopes = auth.get("login_scopes") or []
    if "openid" not in scopes or "offline_access" not in scopes:
        failures.append(
            "B2: auth.login_scopes must include openid + offline_access"
        )

    # ── B3: route contract ───────────────────────────────────────────
    by_path = {r.get("path"): r for r in routes if isinstance(r, dict)}
    for path, (target_env, default, audience_env) in EXPECTED_ROUTES.items():
        r = by_path.get(path)
        if not r:
            failures.append(f"B3: route {path!r} is missing")
            continue
        if r.get("target_env") != target_env:
            failures.append(f"B3: {path} target_env must be {target_env!r}")
        if r.get("target_default") != default:
            failures.append(f"B3: {path} target_default must be {default!r}")
        if r.get("audience_env") != audience_env:
            failures.append(f"B3: {path} audience_env must be {audience_env!r}")

    # B3b: every routed service must have a registered Flask endpoint — the
    # contract+TARGETS maps once grew a `pipeline` entry whose /broker/pipeline
    # route had no handler (deployed broker answered 404 while the uvicorn-only
    # journey stayed green: the gate never dialed the broker).
    app_src_b3 = (ROOT / "intercom-broker" / "app.py").read_text()
    for path in EXPECTED_ROUTES:
        needle = f'@app.route("{path}"'
        if needle not in app_src_b3:
            failures.append(
                f"B3b: {path} is declared in the contract and TARGETS but has "
                f"no endpoint registration ({needle!r} absent from app.py)"
            )

    webdav = by_path.get("/broker/cloud/webdav") or {}
    if webdav.get("backend_env") != "CLOUD_BACKEND":
        failures.append(
            "B3: generic WebDAV route must switch via CLOUD_BACKEND"
        )
    if webdav.get("backends") != ["opencloud", "nextcloud"]:
        failures.append(
            "B3: generic WebDAV backends must be opencloud + nextcloud"
        )
    if webdav.get("kind") != "generic-webdav":
        failures.append("B3: generic WebDAV route kind must be 'generic-webdav'")

    matrix = by_path.get("/broker/matrix") or {}
    if matrix.get("kind") != "appservice":
        failures.append("B3: /broker/matrix kind must be 'appservice'")
    for key, expected in (
        ("as_token_env", "INTERCOM_BROKER_MATRIX_AS_SECRET"),
        ("user_map_env", "INTERCOM_BROKER_MATRIX_USER_MAP"),
        ("user_env", "INTERCOM_BROKER_MATRIX_USER"),
    ):
        if matrix.get(key) != expected:
            failures.append(f"B3: /broker/matrix {key} must be {expected!r}")

    # ── B13: app-token route class ───────────────────────────────
    # Static-credential bridges (Invoice Ninja X-API-TOKEN, LimeSurvey
    # admin session). The credential lives in the BROKER's environment
    # only; the contract must name the env + header so a half-wired
    # deployment fails at the gate, not at a user's chat message.
    for path, (target_env, default, kind, cred_env, token_header, token_prefix) in (
        EXPECTED_APP_TOKEN_ROUTES.items()
    ):
        r = by_path.get(path)
        if not r:
            failures.append(f"B13: route {path!r} is missing")
            continue
        if r.get("target_env") != target_env:
            failures.append(f"B13: {path} target_env must be {target_env!r}")
        if r.get("target_default") != default:
            failures.append(f"B13: {path} target_default must be {default!r}")
        if r.get("kind") != kind:
            failures.append(f"B13: {path} kind must be {kind!r}")
        if r.get("audience_env"):
            failures.append(
                f"B13: {path} must NOT declare an audience_env — static "
                "credential apps have no Zitadel project audience"
            )
        if kind == "app-token":
            if r.get("token_env") != cred_env:
                failures.append(f"B13: {path} token_env must be {cred_env!r}")
            if r.get("token_header") != token_header:
                failures.append(f"B13: {path} token_header must be {token_header!r}")
            if r.get("token_prefix", "") != token_prefix:
                failures.append(f"B13: {path} token_prefix must be {token_prefix!r}")
        else:  # limesurvey-rpc
            if r.get("admin_user_env") != "INTERCOM_BROKER_SURVEYS_ADMIN_USER":
                failures.append(
                    f"B13: {path} admin_user_env must be "
                    "'INTERCOM_BROKER_SURVEYS_ADMIN_USER'"
                )
            if r.get("admin_password_env") != cred_env:
                failures.append(f"B13: {path} admin_password_env must be {cred_env!r}")

    # B13b: the app must implement the class — credential map, per-app
    # MCP POST allowance, and the surveys session bridge.
    app_src_b13 = (ROOT / "intercom-broker" / "app.py").read_text()
    for needle, why in (
        ("APP_TOKEN_ENVS", "static-credential map"),
        ("APP_TOKEN_HEADERS", "per-app credential header"),
        ("MCP_APP_POST", "per-app MCP POST allowance"),
        ("surveys_session_key", "LimeSurvey session bridge"),
        ("surveys_prepare_body", "session-key injection"),
        ("get_session_key is not exposed", "admin credential must stay server-side"),
        ("INTERCOM_BROKER_SURVEYS_ADMIN_PASSWORD", "surveys credential env"),
    ):
        if needle not in app_src_b13:
            failures.append(f"B13: app.py missing {needle} — {why}")
    for path in EXPECTED_APP_TOKEN_ROUTES:
        needle = f'@app.route("{path}"'
        if needle not in app_src_b13:
            failures.append(
                f"B13: {path} has no endpoint registration ({needle!r} absent)"
            )

    # ── B4: image hygiene ────────────────────────────────────────────
    image = broker.get("default_image") or ""
    if not image:
        failures.append("B4: broker.default_image is missing")
    elif ":latest" in image:
        failures.append(
            "B4: broker.default_image must not be :latest — pin a version"
        )
    if broker.get("image_env") != "INTERCOM_BROKER_IMAGE":
        failures.append("B4: broker.image_env must be INTERCOM_BROKER_IMAGE")

    # ── B5: docs boundary ────────────────────────────────────────────
    if not DOC.is_file():
        failures.append(f"B5: missing {DOC.relative_to(ROOT)}")
    else:
        text = DOC.read_text()
        for phrase in (
            "Zitadel",
            "token exchange",
            "project audience",
            "no public Traefik router",
            "OpenWebUI",
            "MCP",
            "not MCP",
            "client_secret_basic",
        ):
            if phrase.lower() not in text.lower():
                failures.append(
                    f"B5: docs/intercom-broker.md must mention {phrase!r}"
                )

    # ── B6: optional overlay status honesty ──────────────────────────
    if broker.get("overlay_status") not in {"planned", "implemented"}:
        failures.append(
            "B6: broker.overlay_status must be 'planned' or 'implemented'"
        )
    if broker.get("overlay_status") == "implemented":
        compose = ROOT / broker.get("compose_file", "")
        if not compose.is_file():
            failures.append(
                "B6: implemented broker overlay must exist at "
                "services/intercom-broker.yml"
            )
        elif "intercom-broker" not in compose.read_text():
            failures.append(
                "B6: services/intercom-broker.yml must define the "
                "intercom-broker service"
            )
    if broker.get("compose_file") != "services/intercom-broker.yml":
        failures.append(
            "B6: broker.compose_file must name the optional overlay "
            "'services/intercom-broker.yml'"
        )

    # ── B7: implemented overlay hygiene ─────────────────────────────
    if broker.get("overlay_status") == "implemented":
        compose = ROOT / broker.get("compose_file", "")
        if compose.is_file():
            try:
                doc = yaml.safe_load(compose.read_text()) or {}
            except yaml.YAMLError as exc:
                failures.append(f"B7: compose YAML parse error: {exc}")
                doc = {}
            svc = (doc.get("services") or {}).get("intercom-broker") or {}
            if svc.get("ports"):
                failures.append(
                    "B7: services/intercom-broker.yml must not publish host ports"
                )
            labels = svc.get("labels") or {}
            if isinstance(labels, dict) and any(
                str(k).lower().startswith("traefik") for k in labels
            ):
                failures.append(
                    "B7: services/intercom-broker.yml must not carry Traefik labels"
                )
            image = svc.get("image") or ""
            if ":latest" in image:
                failures.append(
                    "B7: services/intercom-broker.yml must not use :latest"
                )
            nets = svc.get("networks") or []
            if "opensme-net" not in nets:
                failures.append(
                    "B7: services/intercom-broker.yml must attach to opensme-net"
                )

    # ── B11: agent-identity surface (self-service machine principals) ──
    ag_src = (ROOT / "intercom-broker" / "agents.py").read_text()
    zm_src = (ROOT / "intercom-broker" / "zitadel_mgmt.py").read_text()
    for needle, why in [
        ("/agents", "agent create/list routes mounted on the broker"),
        ("admin session required", "admin gate with stable error"),
        ("mask(", "listings must project the secret away"),
    ]:
        if needle not in ag_src:
            failures.append(f"B11: agents.py missing {needle} — {why}")
    if "/management/v1/projects/{project_id}/apps/oidc" not in zm_src:
        failures.append("B11: zitadel_mgmt must be the single OIDC-app creation codepath")
    if "ACCESS_TOKEN_TYPE_OPAQUE" not in zm_src or "OIDC_GRANT_TYPE_CLIENT_CREDENTIALS" not in zm_src:
        failures.append("B11: agent clients must be opaque-token client_credentials machines")
    if "delete_app" not in zm_src or "delete+recreate" not in zm_src.lower().replace("delete+recreate","delete+recreate"):
        failures.append("B11: revoke path must exist (community rotation = delete+recreate)")
    if 'skipAuthzForClientCredentials' not in zm_src:
        failures.append("B11: client-credentials tokens need the authz-skip flag (v1 API trap)")
    # the live-module rule: agents must NEVER `import app` by name (second
    # module instance forks the memory store — a production bug class)
    if "import app as broker" in ag_src:
        failures.append("B11: agents.py must not import the broker by name; use the captured reference")

    # ── B10: MCP adapter contract ─────────────────────────────────
    mcp = data.get("mcp") or {}
    if mcp.get("endpoint") != "/mcp":
        failures.append("B10: mcp.endpoint must be '/mcp'")
    if mcp.get("protocol") != "2025-03-26":
        failures.append("B10: mcp.protocol must be '2025-03-26'")
    if mcp.get("auth") != "zitadel_bearer":
        failures.append("B10: mcp.auth must be 'zitadel_bearer'")
    if mcp.get("tool") != "broker_request":
        failures.append("B10: mcp.tool must be 'broker_request'")
    if mcp.get("adapter") != "openwebui_mcp":
        failures.append("B10: mcp.adapter must be 'openwebui_mcp'")
    if mcp.get("app_keys") != MCP_APP_KEYS_ALL:
        failures.append(
            "B10: mcp.app_keys must match the broker app routes"
        )
    if mcp.get("allowed_methods_env") != "INTERCOM_BROKER_MCP_ALLOWED_METHODS":
        failures.append(
            "B10: mcp.allowed_methods_env must be "
            "'INTERCOM_BROKER_MCP_ALLOWED_METHODS'"
        )
    if mcp.get("post_allowance") != sorted(MCP_APP_POST_ALL):
        failures.append(
            "B10: mcp.post_allowance must be the per-app POST list "
            f"{sorted(MCP_APP_POST_ALL)!r}"
        )
    if mcp.get("default_allowed_methods") != ["GET", "HEAD", "PROPFIND"]:
        failures.append(
            "B10: mcp.default_allowed_methods must be GET/HEAD/PROPFIND"
        )

    # ── B9: Matrix appservice wiring (Tuwunel overlay) ─────────────
    tuwunel = ROOT / "services" / "tuwunel.yml"
    if not tuwunel.is_file():
        failures.append("B9: missing services/tuwunel.yml")
    else:
        text = tuwunel.read_text()
        if "TUWUNEL_APPSERVICE_DIR" not in text:
            failures.append(
                "B9: services/tuwunel.yml must configure the appservice directory")
        if "INTERCOM_BROKER_MATRIX_AS_SECRET" not in text:
            failures.append(
                "B9: the appservice registration in services/tuwunel.d/ takes its "
                "as_token from INTERCOM_BROKER_MATRIX_AS_SECRET — the overlay must "
                "document that lineage (one broker secret, no second source)")
        if ":/etc/tuwunel/appservices:ro" not in text:
            failures.append("B9: the appservice directory must mount read-only")
        # no push endpoint in the broker pattern: the appservice file is
        # url-less (broker only CALLS the client API), same posture as the
        # retired `url: null` rule
        if "url:" in text and "url: null" in text:
            failures.append("B9: legacy url key should simply be absent now")

    # ── B11: browser mutation / body / session hardening ──────────
    if broker.get("allowed_origins_env") != "INTERCOM_BROKER_ALLOWED_ORIGINS":
        failures.append(
            "B11: broker.allowed_origins_env must be "
            "'INTERCOM_BROKER_ALLOWED_ORIGINS'"
        )
    if broker.get("mutation_origin_required") is not True:
        failures.append(
            "B11: broker.mutation_origin_required must be true (CSRF/origin guard)"
        )
    if broker.get("max_body_bytes_env") != "INTERCOM_BROKER_MAX_BODY_BYTES":
        failures.append(
            "B11: broker.max_body_bytes_env must be "
            "'INTERCOM_BROKER_MAX_BODY_BYTES'"
        )
    if broker.get("memory_session_max_env") != "INTERCOM_BROKER_MEMORY_SESSION_MAX":
        failures.append(
            "B11: broker.memory_session_max_env must be "
            "'INTERCOM_BROKER_MEMORY_SESSION_MAX'"
        )
    # ── B12: double-submit CSRF token ─────────────────────────────
    if broker.get("csrf_token_required") is not True:
        failures.append(
            "B12: broker.csrf_token_required must be true (token CSRF guard)"
        )
    if broker.get("csrf_cookie") != "INTERCOM_BROKER_CSRF":
        failures.append("B12: broker.csrf_cookie must be 'INTERCOM_BROKER_CSRF'")
    if broker.get("csrf_header") != "X-CSRF-Token":
        failures.append("B12: broker.csrf_header must be 'X-CSRF-Token'")
    if broker.get("csrf_cookie_samesite") != "strict":
        failures.append("B12: broker.csrf_cookie_samesite must be 'strict'")
    if broker.get("csrf_cookie_httponly") is not False:
        failures.append(
            "B12: broker.csrf_cookie_httponly must be false (JS double-submit)"
        )
    app_py = ROOT / "intercom-broker" / "app.py"
    if app_py.exists():
        app_src = app_py.read_text()
        for needle, why in (
            ('CSRF_COOKIE = "INTERCOM_BROKER_CSRF"', "B12 CSRF cookie name"),
            ('CSRF_HEADER = "X-CSRF-Token"', "B12 CSRF header name"),
            ("secrets.token_hex", "B12 per-session token generation"),
            ("compare_digest", "B12 constant-time token compare"),
            ('samesite="Strict"', "B12 CSRF cookie SameSite=Strict"),
        ):
            if needle not in app_src:
                failures.append(f"B12: app.py must contain {why}: {needle!r}")
        if "csrf" not in app_src.split("def require_origin_for_broker_mutations")[1].split("@app.get")[0]:
            failures.append(
                "B12: app.py origin guard must also verify the CSRF token"
            )

    if broker.get("session_cookie_secure_env") != "INTERCOM_BROKER_SESSION_COOKIE_SECURE":
        failures.append(
            "B11: broker.session_cookie_secure_env must be "
            "'INTERCOM_BROKER_SESSION_COOKIE_SECURE'"
        )
    if broker.get("session_cookie_secure_when_https") is not True:
        failures.append(
            "B11: session cookies must be Secure when PUBLIC_URL is HTTPS"
        )

    # ── B8: registrar auth method ──────────────────────────────────
    script = ROOT / "scripts" / "zitadel-client.sh"
    if script.is_file():
        text = script.read_text()
        m = re.search(r"^  intercom-broker\)\n(.*?^    ;;)", text, re.S | re.M)
        if not m:
            failures.append(
                "B8: scripts/zitadel-client.sh has no intercom-broker case branch"
            )
        else:
            block = m.group(1)
            if re.search(r"^\s*USE_(PUBLIC|POST)_AUTH=1\s*$", block, re.M):
                failures.append(
                    "B8: intercom-broker client must use BASIC auth; do not set "
                    "USE_PUBLIC_AUTH or USE_POST_AUTH"
                )
            if "OIDC_GRANT_TYPE_TOKEN_EXCHANGE" not in block:
                failures.append(
                    "B8: intercom-broker client must register the RFC 8693 "
                    "token-exchange grant"
                )

    # B9 — hardening baseline (patterns imported from the openEduSuite
    # intercom campaigns; every item is load-bearing for the fleet overlay,
    # so the contract pins them instead of trusting a refactor to remember).
    app_src = (ROOT / "intercom-broker" / "app.py").read_text()
    compose_src = (ROOT / "services" / "intercom-broker.yml").read_text()
    e2e_src = (ROOT / "tests" / "05-e2e" / "intercom_broker.py").read_text()
    for needle, why in (
        ("def validate_config", "B9: startup config validation missing"),
        ("INTERCOM_BROKER_STRICT", "B9: strict-mode fail-fast gate missing"),
        ('"X-Content-Type-Options", "nosniff"', "B9: nosniff header missing"),
        ('"/login", "/callback"', "B9: rate-limited path set missing"),
        ('intercom_broker_request_duration_seconds histogram',
         "B9: latency histogram missing"),
        ("signal.SIGTERM", "B9: graceful-shutdown handler missing"),
    ):
        if needle not in app_src:
            failures.append(why)
    if "INTERCOM_BROKER_STRICT" not in compose_src:
        failures.append("B9: compose overlay must set INTERCOM_BROKER_STRICT=1")
    for tid in ("IB12", "IB13", "IB14", "IB15"):
        if tid not in e2e_src:
            failures.append(f"B9: journey coverage {tid} missing")

    if failures:
        for f in failures:
            result.fail(f)
    else:
        result.ok(
            "broker contract: Zitadel JWT token exchange + project audience, "
            "internal routes, no public router, optional overlay, Basic-auth token exchange, Matrix appservice, MCP adapter, origin/body/session hardening, docs boundary"
        )

    return result.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
