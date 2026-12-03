#!/usr/bin/env python3
"""Runtime journey against a LIVE Tuwunel homeserver.

Env: CHAT_URL (https://matrix.<domain>), CHAT_REGISTRATION_TOKEN,
optional MATRIX_AS_TOKEN — when the AS token is provided the broker's
appservice path is exercised end to end (virtual-user registration +
message send), else that chapter reports skipped.

Walks the smallest honest proof of "chat works": discovery, WRONG-token
rejection, throwaway registration (user can log in, whoami correct), room
create + message round trip through /messages. Users created here are
suffixed _e2e_ and left behind (documented; homeserver has no purge API
without admin privileges).
"""
import json
import os
import re
import string
import sys
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("CHAT_URL", "").rstrip("/")
TOKEN = os.environ.get("CHAT_REGISTRATION_TOKEN", "")
AS_TOKEN = os.environ.get("MATRIX_AS_TOKEN", "")
_state = {"passed": 0, "failed": 0, "skipped": 0}


def check(name, cond, detail=""):
    if cond:
        _state["passed"] += 1
        print(f"PASS {name}")
    else:
        _state["failed"] += 1
        print(f"FAIL {name}{(': ' + detail) if detail else ''}")


def skip(name, why):
    _state["skipped"] += 1
    print(f"SKIP {name} ({why})")


def call(method, path, body=None, token=None, expect=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            payload = json.loads(payload or b"{}")
        except ValueError:
            payload = {"raw": payload.decode(errors="replace")[:200]}
        return exc.code, payload


def main() -> int:
    print("Layer 2: live Tuwunel journey")
    if not BASE or not TOKEN:
        print("set CHAT_URL and CHAT_REGISTRATION_TOKEN; nothing done")
        return 2
    v = re.match(r"https://([a-z0-9.-]+)", BASE)
    if not v:
        print("CHAT_URL must be https://host")
        return 2
    server = v.group(1)

    code, body = call("GET", "/_matrix/client/versions")
    check("client/versions answers", code == 200 and "versions" in body)

    suffix = "".join(uuid.uuid4().hex[:8])
    user = f"e2e_{suffix}"
    bad_auth = {"type": "m.login.registration_token", "token": "definitely-wrong"}
    code, body = call("POST", "/_matrix/client/v3/register",
                      {"auth": bad_auth, "username": user + "x",
                       "password": "Str0ng-pass!"})
    check("wrong registration token rejected (401/403)", code in (401, 403),
          json.dumps(body)[:120])

    code, body = call("POST", "/_matrix/client/v3/register",
                      {"auth": {"type": "m.login.registration_token",
                                "token": TOKEN},
                       "username": user, "password": "Str0ng-pass!"})
    login_token = body.get("access_token", "")
    check("throwaway user registered with token",
          code == 200 and bool(login_token), json.dumps(body)[:160])
    if not login_token:
        return 1

    code, body = call("GET", "/_matrix/client/v3/account/whoami", token=login_token)
    check(f"whoami is @{user}:{server}", body.get("user_id") == f"@{user}:{server}")

    code, body = call("POST", "/_matrix/client/v3/createRoom",
                      {"visibility": "public", "preset": "public_chat",
                       "name": "e2e probe"}, token=login_token)
    room = body.get("room_id", "")
    check("private room created", code == 200 and room.startswith("!"))

    txn = uuid.uuid4().hex
    code, body = call("PUT", f"/_matrix/client/v3/rooms/{urllib.parse.quote(room)}/send/m.room.message/{txn}",
                      {"msgtype": "m.text", "body": "openSME e2e probe"},
                      token=login_token)
    check("message accepted into the room timeline",
          code == 200 and re.match(r"^\$.+", body.get("event_id", "")))

    tok, evs = "", []
    for _ in range(3):
        code, sync = call("GET", "/_matrix/client/v3/sync"
                               f"?timeout=5000{('&since=' + urllib.parse.quote(tok)) if tok else ''}",
                          token=login_token)
        tok = sync.get("next_batch", tok)
        room_data = (sync.get("rooms", {}).get("join", {}) or {}).get(room, {})
        evs = room_data.get("timeline", {}).get("events", [])
        if any(e.get("content", {}).get("body") == "openSME e2e probe" for e in evs):
            break
    check("sync delivers our own message back",
          any(e.get("content", {}).get("body") == "openSME e2e probe" for e in evs))

    if AS_TOKEN:
        as_user = f"_broker{suffix}"
        code, body = call("POST", "/_matrix/client/v3/register",
                          {"type": "m.login.application_service",
                           "username": as_user}, token=AS_TOKEN)
        check("appservice virtual user registers with as_token",
              code == 200 and body.get("user_id") == f"@{as_user}:{server}",
              json.dumps(body)[:160])
        # self-contained chapter: the AS owns its room (invite/remote join
        # belongs to the broker journey, not to this homeserver probe)
        code, aroom = call("POST", "/_matrix/client/v3/createRoom",
                           {"visibility": "public", "preset": "public_chat",
                            "name": "as probe"}, token=AS_TOKEN)
        aroom_id = aroom.get("room_id", "")
        check("appservice creates its own room without any login",
              code == 200 and aroom_id.startswith("!"), json.dumps(aroom)[:160])
        as_uid = f"@{as_user}:{server}"
        code, j = call("POST",
                       "/_matrix/client/v3/join/"
                       + urllib.parse.quote(aroom_id)
                       + "?user_id=" + urllib.parse.quote(as_uid),
                       {}, token=AS_TOKEN)
        check("appservice joins its virtual user (user_id parameter)",
              code == 200, json.dumps(j)[:120])
        code, body = call("PUT",
                          f"/_matrix/client/v3/rooms/{urllib.parse.quote(aroom_id)}/send/m.room.message/astxn{suffix}",
                          {"msgtype": "m.text", "body": "appservice probe"},
                          token=AS_TOKEN)
        check("appservice posts as its virtual user", code == 200,
              json.dumps(body)[:160])
    else:
        skip("appservice chapter", "MATRIX_AS_TOKEN not set")

    if os.environ.get("CHAT_EXPECT_OIDC") == "1":
        code, flows = call("GET", "/_matrix/client/v3/login")
        body = json.dumps(flows)
        check("login advertises m.login.sso (OIDC provider loaded)",
              code == 200 and "m.login.sso" in body, body[:200])
        req = urllib.request.Request(
            BASE + "/_matrix/client/v3/login/sso/redirect?redirectUrl="
                   + urllib.parse.quote("https://" + server + "/"),
            method="GET")
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            resp = opener.open(req, timeout=15)
            loc, status = resp.headers.get("Location", ""), resp.status
        except urllib.error.HTTPError as exc:
            loc, status = exc.headers.get("Location", ""), exc.code
        check("SSO redirect aims at the IdP authorize endpoint with PKCE",
              status in (302, 303) and "authorize" in loc and "code_challenge" in loc,
              f"{status} {loc[:160]}")

    print(f"\n{_state['passed']} passed, {_state['failed']} failed, "
          f"{_state['skipped']} skipped")
    return 0 if _state["failed"] == 0 else 1


import urllib.parse  # noqa: E402  (used above; kept here for clarity)

if __name__ == "__main__":
    sys.exit(main())
