#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""chat-bootstrap.py — register the bot user + ensure the shared start room.

Stdlib only (a fleet host has neither jq nor curl guarantees; the bash first
draft learned that the hard way). Idempotent: existing login short-circuits
registration; existing joined room short-circuits createRoom.

Env: CHAT_URL, CHAT_REGISTRATION_TOKEN, MATRIX_USER (default testuser),
     MATRIX_PASSWORD, CHAT_ROOM_ALIAS (default #support:<host of CHAT_URL>).
"""
import json
import os
import sys
import urllib.error
import urllib.request

API = os.environ["CHAT_URL"].rstrip("/") + "/_matrix/client/v3"
TOKEN = os.environ["CHAT_REGISTRATION_TOKEN"]
USER = os.environ.get("MATRIX_USER", "testuser")
PASS = os.environ["MATRIX_PASSWORD"]
ALIAS = os.environ.get("CHAT_ROOM_ALIAS") or "#support:" + API.split("//", 1)[1].split("/")[0]


def call(method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw or b"{}")
        except ValueError:
            return exc.code, {"raw": raw.decode(errors="replace")[:300]}


def login():
    _, d = call("POST", "/login", {"type": "m.login.password",
                                   "identifier": {"type": "m.id.user", "user": USER},
                                   "password": PASS,
                                   "initial_device_display_name": "opensme-bootstrap"})
    return d.get("access_token", "")


tok = login()
if not tok:
    code, d = call("POST", "/register", {
        "auth": {"type": "m.login.registration_token", "token": TOKEN},
        "username": USER, "password": PASS,
        "initial_device_display_name": "opensme-bootstrap"})
    tok = d.get("access_token", "")
    if not tok:
        print(f"chat-bootstrap: register failed ({code}): {d}", file=sys.stderr)
        sys.exit(1)
    print(f"chat-bootstrap: registered @{USER}")
else:
    print("chat-bootstrap: login ok, registration skipped")

_, who = call("GET", "/account/whoami", token=tok)
_, rooms = call("GET", "/rooms", token=tok)
joined = rooms.get("joined_rooms") or []
if joined:
    print(f"chat-bootstrap: user={who.get('user_id')} already in {joined[0]}")
    sys.exit(0)
code, room = call("POST", "/createRoom", {
    "name": "openSME",
    # LOCALPART only — Tuwunel rejects an alias containing ':' ("expects a
    # localpart, not the full room alias"; Synapse was lenient here)
    "room_alias_name": ALIAS.lstrip("#").split(":")[0],
    "visibility": "public", "preset": "public_chat",
    "topic": "openSME shared space"}, token=tok)
if code != 200:
    print(f"chat-bootstrap: createRoom failed ({code}): {room}", file=sys.stderr)
    sys.exit(1)
print(f"chat-bootstrap: user={who.get('user_id')} room={room.get('room_id')} as {ALIAS}")
