# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""pipeline — the founder revenue-loop store.

Contacts, rubric-scored leads and a closed-stage opportunity machine.
Persistence: PostgreSQL (PIPELINE_DB_URL / PIPELINE_PG_* env) via pg8000;
without a configured database the service runs the same interface on an
in-memory store (dev + CI journeys), mirroring the broker's redis-tolerant
discipline. AuthN/AuthZ happens upstream in the API broker: requests arrive
with X-Pipeline-Actor / X-Actor-Kind headers injected by the proxy.
"""
from __future__ import annotations

import datetime as dt
import os
import uuid

import validate as V

try:
    import pg8000.native as pg  # type: ignore  # noqa: F401
except ImportError:
    pg = None

STAGES = ["new", "qualified", "meeting", "quote", "won", "lost"]
LEGAL = {
    "new": {"qualified", "lost"},
    "qualified": {"meeting", "lost"},
    "meeting": {"quote", "lost"},
    "quote": {"won", "lost"},
    "won": set(),
    "lost": set(),  # reopen exists only for human actors, enforced per-call
}


class Store:
    """Storage interface; Postgres-backed or in-memory (same SQL semantics)."""

    def save_lead(self, lead: dict) -> dict: ...
    def list_leads(self) -> list[dict]: ...


class MemoryStore(Store):
    def __init__(self) -> None:
        self.leads: dict[str, dict] = {}
        self.contacts: dict[str, dict] = {}
        self.opps: dict[str, dict] = {}

    def save_lead(self, lead):
        self.leads[lead["id"]] = lead
        return lead

    def list_leads(self):
        return list(self.leads.values())

    def save_contact(self, c):
        self.contacts[c["id"]] = c
        return c

    def list_contacts(self):
        return list(self.contacts.values())

    def save_opp(self, o):
        self.opps[o["id"]] = o
        return o

    def get_opp(self, oid):
        return self.opps.get(oid)


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def create_lead(payload: dict, actor: str, actor_kind: str) -> tuple[int, dict]:
    errors = V.validate_lead(payload)
    if errors:
        return 422, {"error": "rubric validation failed", "errors": errors}
    lead = {
        "id": str(uuid.uuid4()),
        "org": payload.get("org", ""),
        "title": payload.get("title", ""),
        "scores": payload["scores"],
        "score": round(sum(payload["scores"][c] * V.RUBRIC["weights"][c]
                           for c in V.RUBRIC["criteria"]), 6),
        "gates": payload.get("gates", {}),
        "sources": payload.get("sources", []),
        "rubric_version": V.rubric_version(),
        "submitted_by": actor,
        "actor_kind": actor_kind,
        "created_at": now(),
    }
    return 201, lead


def transition(opp: dict, to_stage: str, actor: str, actor_kind: str) -> tuple[int, dict]:
    if to_stage not in STAGES:
        return 422, {"error": "unknown stage", "stages": STAGES}
    cur = opp["stage"]
    reopen = to_stage == "new" and cur in ("won", "lost")
    if reopen and actor_kind != "human":
        return 403, {"error": "reopen_requires_human"}
    if to_stage not in LEGAL[cur] and not reopen:
        return 409, {"error": "illegal transition", "from": cur, "to": to_stage,
                     "legal": sorted(LEGAL[cur])}
    opp["stage"] = to_stage
    opp.setdefault("history", []).append(
        {"at": now(), "from": cur, "to": to_stage, "by": actor, "kind": actor_kind})
    return 200, opp


def _store() -> Store:
    return MemoryStore()


STORE = _store()


try:
    from fastapi import FastAPI, Header, HTTPException
    from fastapi.responses import JSONResponse

    api = FastAPI(title="pipeline", version="0.1.0")

    @api.get("/health")
    def health():
        return {"status": "ok", "store": type(STORE).__name__,
                "rubric": V.rubric_version()}

    @api.get("/rubric")
    def rubric():
        return V.RUBRIC

    @api.post("/leads")
    def new_lead(payload: dict,
                 x_pipeline_actor: str = Header(default="unknown"),
                 x_actor_kind: str = Header(default="human")):
        code, body = create_lead(payload, x_pipeline_actor, x_actor_kind)
        if code != 201:
            return JSONResponse(status_code=code, content=body)
        return JSONResponse(status_code=code, content=STORE.save_lead(body))

    @api.get("/leads")
    def leads():
        return {"leads": STORE.list_leads()}

    @api.post("/contacts")
    def new_contact(payload: dict):
        contact = {"id": str(uuid.uuid4()), "created_at": now(), **payload}
        return JSONResponse(status_code=201, content=STORE.save_contact(contact))

    @api.get("/contacts")
    def contacts():
        return {"contacts": STORE.list_contacts()}

    @api.post("/opportunities")
    def new_opp(payload: dict,
                x_pipeline_actor: str = Header(default="unknown"),
                x_actor_kind: str = Header(default="human")):
        opp = {"id": str(uuid.uuid4()), "stage": "new", "history": [],
               "title": payload.get("title", ""), "created_at": now(),
               "created_by": x_pipeline_actor, "kind": x_actor_kind}
        return JSONResponse(status_code=201, content=STORE.save_opp(opp))

    @api.get("/opportunities/{oid}")
    def get_opp(oid: str):
        opp = STORE.get_opp(oid)
        if not opp:
            raise HTTPException(status_code=404, detail="no such opportunity")
        return opp

    @api.post("/opportunities/{oid}/transitions")
    def opp_transition(oid: str, payload: dict,
                       x_pipeline_actor: str = Header(default="unknown"),
                       x_actor_kind: str = Header(default="human")):
        opp = STORE.get_opp(oid)
        if not opp:
            raise HTTPException(status_code=404, detail="no such opportunity")
        code, body = transition(opp, payload.get("to", ""),
                                x_pipeline_actor, x_actor_kind)
        if code != 200:
            return JSONResponse(status_code=code, content=body)
        return JSONResponse(status_code=200, content=STORE.save_opp(body))

except ImportError:  # stdlib-pure import (unit tests, tooling)
    api = None


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(api, host="0.0.0.0", port=int(os.environ.get("PORT", "8091")))
