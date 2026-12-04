#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""Matrix room reporter for predictive-agent v4.2 — best effort, never raises.

Posts plain-text findings to one Matrix room through the client-server v3 API:

    PUT {url}/_matrix/client/v3/rooms/{room}/send/m.room.message/{txn}
        Authorization: Bearer <token> (Tuwunel rejects query-param auth)
    {"msgtype": "m.text", "body": <text>}

``txn`` is a fresh ``uuid4().hex`` per send — the homeserver de-duplicates on
it, so a retried request can never double-post. The token travels as an Authorization
parameter (contract), so this module never logs the endpoint, only the room,
and strips the token from any exception text before it reaches the log.

``room`` may be a room ID (``!…``) or an alias (``#…``). The ``send`` endpoint
accepts identifiers only (spec: "the room identifier (not alias)"), so an
alias is resolved once through ``GET /_matrix/client/v3/directory/room/{alias}``
and cached on the instance — the same flow scripts/ai-room-bot.py,
scripts/booking-notify.sh and the portal broadcast bridge use.

Feature-flag semantics: an empty URL, token or room means *disabled* —
:meth:`MatrixReporter.report` then returns ``False`` without touching the
network. Every other failure is logged at WARNING and surfaces as ``False``;
nothing here may ever raise into the reconcile loop.

Stdlib only, like the rest of the package.
"""

import json
import logging
import urllib.parse
import urllib.request
from uuid import uuid4

logger = logging.getLogger("predictive-agent-docker")

TIMEOUT = 10  # seconds — one send must never stall the reconcile loop


class MatrixReporter:
    """Post plain-text messages to one Matrix room (best effort)."""

    def __init__(self, url: str, token: str, room: str):
        self.url = (url or "").rstrip("/")
        self.token = token or ""
        self.room = (room or "").strip()
        # Room IDs are used as given; aliases are resolved lazily and cached.
        self._room_id = self.room if self.room.startswith("!") else ""

    @property
    def enabled(self) -> bool:
        """True only when URL, token and room are all configured."""
        return bool(self.url and self.token and self.room)

    def report(self, text: str) -> bool:
        """Send ``text`` as an ``m.text`` event; True iff the homeserver took it."""
        if not self.enabled:
            logger.debug("Matrix reporting disabled: PREDICTIVE_AGENT_MATRIX_* incomplete")
            return False
        try:
            room_id = self._room_id or self._resolve_alias()
            if not room_id:
                return False
            txn = uuid4().hex
            endpoint = (
                f"{self.url}/_matrix/client/v3/rooms/"
                f"{urllib.parse.quote(room_id, safe='')}/send/m.room.message/{txn}"
            )
            request = urllib.request.Request(
                endpoint,
                data=json.dumps({"msgtype": "m.text", "body": text}).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         # Tuwunel answers M_MISSING_TOKEN for query-param auth
                         "Authorization": "Bearer " + self.token},
                method="PUT",
            )
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                status = response.status
            if not 200 <= status < 300:
                logger.warning("Matrix send to %s returned HTTP %d", self.room, status)
                return False
            return True
        except Exception as e:  # noqa: BLE001 — feature flag: never raise into the loop
            # urllib may embed the full URL (and thus the token) in some error
            # strings, e.g. ValueError "unknown url type: '<endpoint>'".
            logger.warning("Matrix send to %s failed: %s",
                           self.room, str(e).replace(self.token, "***"))
            return False

    def _resolve_alias(self) -> str:
        """``#alias:homeserver`` → ``!room_id`` via the directory API (cached)."""
        endpoint = (
            f"{self.url}/_matrix/client/v3/directory/room/"
            f"{urllib.parse.quote(self.room, safe='')}"
            f"?{urllib.parse.urlencode({'access_token': self.token})}"
        )
        request = urllib.request.Request(endpoint, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = json.loads(response.read().decode("utf-8"))
        room_id = data.get("room_id") if isinstance(data, dict) else None
        if not room_id:
            logger.warning("Matrix directory lookup for %s returned no room_id", self.room)
            return ""
        self._room_id = room_id
        return room_id
