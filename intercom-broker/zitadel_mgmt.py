# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""Zitadel Management API (v1 REST) — the ONE client-registration codepath.

Shared by the broker's agent-identity endpoints (product) and reachable from
operator tooling; community v4.x exposes no secret-rotate route, so rotation
is delete+recreate (documented platform constraint, see ops script). TLS
verification off by default because the internal endpoint is plain http —
matches scripts/zitadel-client.sh behaviour (-k).
"""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request


class MgmtError(Exception):
    pass


class ZitadelMgmt:
    def __init__(self, base_url: str, pat: str, timeout: int = 20,
                 insecure: bool = True) -> None:
        self.base = base_url.rstrip("/")
        self.pat = pat
        self.timeout = timeout
        self.ctx = ssl._create_unverified_context() if insecure else None

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Authorization": f"Bearer {self.pat}",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout,
                                        context=self.ctx) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise MgmtError(f"{method} {path} → {exc.code}: "
                            f"{exc.read(300).decode(errors='replace')}") from exc
        except OSError as exc:
            raise MgmtError(f"{method} {path} → {exc}") from exc
        return json.loads(raw or b"{}")

    # ── projects ────────────────────────────────────────────────────────
    def project_id(self, name: str) -> str | None:
        out = self._call("POST", "/management/v1/projects/_search", {})
        for p in out.get("result", []):
            if p.get("projectName") == name:
                return p.get("id")
        return None

    def create_project(self, name: str) -> str:
        return self._call("POST", "/management/v1/projects", {"name": name})["id"]

    # ── oidc apps (clients) ─────────────────────────────────────────────
    def create_confidential_client(self, project_id: str, name: str,
                                   redirect_uris: list[str] | None = None) -> tuple[str, str]:
        """Create a confidential OIDC client with client_credentials only
        (machine principal: no auth-code flows, no redirect URIs). Returns
        (clientId, clientSecret) — the secret appears exactly ONCE here."""
        body = {
            "name": name,
            "clientType": "CLIENT_TYPE_CONFIDENTIAL",
            "responseTypes": ["OIDC_RESPONSE_TYPE_TOKEN"],
            "grantTypes": ["OIDC_GRANT_TYPE_CLIENT_CREDENTIALS"],
            "redirectUris": redirect_uris or [],
            "accessTokenType": "ACCESS_TOKEN_TYPE_OPAQUE",
            "clientAssertion": False,
            "skipAuthzForClientCredentials": True,
        }
        out = self._call("POST",
                         f"/management/v1/projects/{project_id}/apps/oidc", body)
        cfg = out.get("oidcConfig") or {}
        client_id = cfg.get("clientId")
        secret = cfg.get("clientSecret")
        if not client_id or not secret:
            raise MgmtError("app created but secret not returned "
                            "(community API drift?)")
        return client_id, secret

    def delete_app(self, project_id: str, app_id: str) -> None:
        self._call("DELETE", f"/management/v1/projects/{project_id}/apps/{app_id}")
