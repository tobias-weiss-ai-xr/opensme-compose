# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""Agent identity: self-service machine principals for the tenant.

POST/GET/revoke endpoints mounted on the broker (admin-gated). Each agent =
one confidential OIDC client in the dedicated agent project (shared
zitadel_mgmt codepath — one registration truth for operators and product
alike) + optionally one model-gateway virtual key carrying a monthly budget
(LiteLLM-style /key/generate; degraded to None when no gateway is wired).
The directory itself follows the broker's redis-or-memory store discipline.
"""
from __future__ import annotations

import json
import os
import time

import requests
from flask import jsonify, request

_broker_ref = None  # set by register()

from zitadel_mgmt import ZitadelMgmt, MgmtError

# MUST be the IdP's REGISTERED external origin: Zitadel resolves instances
# by Host header, so a bare container URL answers 404 "Instance not found".
ZITADEL_API = os.environ.get(
    "INTERCOM_BROKER_ZITADEL_API", "http://zitadel:8080")
AGENT_PROJECT = os.environ.get("INTERCOM_BROKER_AGENT_PROJECT", "agents")
ADMINS = {e.strip().lower() for e in
          os.environ.get("INTERCOM_BROKER_ADMINS", "").split(",") if e.strip()}
GATEWAY_URL = os.environ.get("INTERCOM_BROKER_GATEWAY_URL", "")
GATEWAY_ADMIN_KEY = os.environ.get("INTERCOM_BROKER_GATEWAY_ADMIN_KEY", "")

_memory_dir: dict[str, dict] = {}


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


class AgentError(Exception):
    pass


# ── directory store (redis-or-memory, mirrors session discipline) ─────────
def _dir_key(aid: str) -> str:
    return f"broker:agent:{aid}"


def _broker():
    """The LIVE broker module — never `import app` (app.py runs as __main__
    in the container and is spec-loaded by the journey; a name import would
    create a SECOND module instance whose memory store forks from the one
    actually serving requests)."""
    return _broker_ref


def store_agent(entry: dict) -> None:
    broker = _broker()
    if broker.redis_client is not None:
        broker.redis_client.set(_dir_key(entry["client_id"]),
                                json.dumps(entry))
    else:
        _memory_dir[entry["client_id"]] = entry


def load_agent(client_id: str) -> dict | None:
    broker = _broker()
    if broker.redis_client is not None:
        try:
            raw = broker.redis_client.get(_dir_key(client_id))
            return json.loads(raw) if raw else None
        except Exception:
            pass
    return _memory_dir.get(client_id)


def list_agents() -> list[dict]:
    broker = _broker()
    if broker.redis_client is not None:
        try:
            keys = list(broker.redis_client.scan_iter("broker:agent:*"))
            return [json.loads(broker.redis_client.get(k)) for k in keys]
        except Exception:
            pass
    return list(_memory_dir.values())


def touch_agent(client_id: str | None) -> None:
    if not client_id:
        return
    entry = load_agent(client_id)
    if entry:
        entry["last_used_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime())
        store_agent(entry)


# ── gateway virtual key (optional) ────────────────────────────────────────
def _gateway_key(name: str, budget: float | None) -> str | None:
    if not GATEWAY_URL:
        return None
    body = {"key_alias": f"agent-{name}", "metadata": {"agent": name}}
    if budget:
        body["max_budget"] = budget
    resp = requests.post(
        GATEWAY_URL.rstrip("/") + "/key/generate", json=body,
        headers={"Authorization": f"Bearer {GATEWAY_ADMIN_KEY}"}, timeout=15)
    if resp.status_code >= 400:
        raise AgentError(f"gateway key issuance failed: {resp.status_code}")
    return (resp.json() or {}).get("key")


def _gateway_spend(key_prefix: str | None) -> float | None:
    if not (GATEWAY_URL and key_prefix):
        return None
    try:
        resp = requests.get(
            GATEWAY_URL.rstrip("/") + f"/key/info?key={key_prefix}",
            headers={"Authorization": f"Bearer {GATEWAY_ADMIN_KEY}"},
            timeout=15)
        info = (resp.json() or {}).get("info", {})
        return float(info.get("spend", 0.0))
    except Exception:
        return None


# ── management helpers ────────────────────────────────────────────────────
def _mgmt() -> ZitadelMgmt:
    pat = env("INTERCOM_BROKER_ZITADEL_PAT")
    if not pat:
        raise AgentError("INTERCOM_BROKER_ZITADEL_PAT not configured")
    return ZitadelMgmt(ZITADEL_API, pat)


def _agent_project(mgmt: ZitadelMgmt) -> str:
    pid = mgmt.project_id(AGENT_PROJECT)
    return pid or mgmt.create_project(AGENT_PROJECT)


def mask(entry: dict) -> dict:
    """Listing projection — client secret NEVER appears (it never was
    persisted; masking exists so the shape stays stable if display fields
    are added later)."""
    out = {k: v for k, v in entry.items() if "secret" not in k.lower()}
    out["gateway_key"] = (entry.get("gateway_key") or "")[:12] or None
    return out


def register(api, broker) -> None:
    global _broker_ref
    _broker_ref = broker

    def require_admin() -> str | None:
        broker = _broker()  # same cookie discipline as the proxy routes
        session = broker.load_session(
            request.cookies.get(broker.SESSION_COOKIE))
        email = ((session or {}).get("email") or "").lower()
        if not email:
            return None
        if email not in ADMINS:
            return None
        return email

    @api.post("/agents")
    def agents_create():
        admin = require_admin()
        if not admin:
            return jsonify({"error": "admin session required"}), 403
        body = request.get_json(silent=True) or {}
        name = (body.get("name") or "").strip()
        scopes = body.get("scopes") or []
        budget = body.get("monthly_budget")
        if not name:
            return jsonify({"error": "name required"}), 400
        try:
            mgmt = _mgmt()
            pid = _agent_project(mgmt)
            client_id, secret_once = mgmt.create_confidential_client(pid, name)
            gkey = _gateway_key(name, budget)
        except (AgentError, MgmtError) as exc:
            return jsonify({"error": str(exc)}), 502
        entry = {
            "client_id": client_id, "name": name, "project_id": pid,
            "scopes": scopes, "monthly_budget": budget,
            "gateway_key": gkey,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "created_by": admin, "last_used_at": None, "revoked_at": None,
        }
        store_agent(entry)
        # secret-once: only this response ever carries it
        return jsonify({"agent": mask(entry), "client_secret": secret_once}), 201

    @api.get("/agents")
    def agents_list():
        # the directory itself is tenant data: agent names and grants are
        # enumerable even though they carry no secrets
        if require_admin() is None:
            return jsonify({"error": "admin session required"}), 403
        out = []
        for entry in list_agents():
            m = mask(entry)
            m["spend_this_cycle"] = _gateway_spend(entry.get("gateway_key"))
            out.append(m)
        return jsonify({"agents": out})

    @api.post("/agents/<client_id>/revoke")
    def agents_revoke(client_id: str):
        admin = require_admin()
        if not admin:
            return jsonify({"error": "admin session required"}), 403
        entry = load_agent(client_id)
        if not entry:
            return jsonify({"error": "unknown agent"}), 404
        try:
            _mgmt().delete_app(entry["project_id"], client_id)
        except MgmtError as exc:
            return jsonify({"error": str(exc)}), 502
        entry["revoked_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                            time.gmtime())
        store_agent(entry)
        return jsonify({"agent": mask(entry)})
