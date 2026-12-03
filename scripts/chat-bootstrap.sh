#!/usr/bin/env bash
# ── openSME — one-shot Tuwunel bootstrap (registration + start room) ──────
# Registers the ai-bot user (password auth, E2E_TESTUSER_PASSWORD) with the
# registration token, and creates the shared start room under the alias the
# bot resolves (MATRIX_ROOM). Idempotent: an existing login short-circuits.
# Usage: CHAT_URL=https://matrix.<domain> CHAT_REGISTRATION_TOKEN=... \
#        [MATRIX_USER=testuser] [MATRIX_PASSWORD=...] \
#        [CHAT_ROOM_ALIAS='#support:matrix.<domain>'] ./scripts/chat-bootstrap.sh
set -euo pipefail
: "${CHAT_URL:?CHAT_URL (https://matrix.example) required}"
: "${CHAT_REGISTRATION_TOKEN:?CHAT_REGISTRATION_TOKEN required}"
USER_LOCAL="${MATRIX_USER:-testuser}"
PASS="${MATRIX_PASSWORD:?MATRIX_PASSWORD required}"
ALIAS="${CHAT_ROOM_ALIAS:-#support:${CHAT_URL#https://}}"
API="$CHAT_URL/_matrix/client/v3"

login() {
  curl -sf -X POST "$API/login" -H 'Content-Type: application/json' \
    -d '{"auth":{"type":"m.login.password","identifier":{"type":"m.id.user","user":"'$USER_LOCAL'"},"password":"'$PASS'"},"initial_device_display_name":"opensme-bootstrap"}' \
    | jq -r '.access_token // empty'
}

TOKEN="$(login || true)"
if [ -z "$TOKEN" ]; then
  AUTH=$(jq -cn --arg t "$CHAT_REGISTRATION_TOKEN" '{type:"m.login.registration_token",token:$t}')
  RESP=$(curl -s -X POST "$API/register" -H 'Content-Type: application/json' -d '{
    "auth":'"$AUTH"',
    "username":"'"$USER_LOCAL"'",
    "password":"'"$PASS"'",
    "initial_device_display_name":"opensme-bootstrap"}')
  TOKEN=$(echo "$RESP" | jq -r '.access_token // empty')
  [ -n "$TOKEN" ] || { echo "chat-bootstrap: register failed: $RESP" >&2; exit 1; }
  echo "chat-bootstrap: registered @${USER_LOCAL}"
fi

WHO=$(curl -sf "$API/account/whoami" -H "Authorization: Bearer $TOKEN" | jq -r .user_id)
ROOM=$(curl -sf "$API/user/${WHO//%/%25}/rooms" -H "Authorization: Bearer $TOKEN" | jq -r '.joined_rooms[0] // empty')
if [ -z "$ROOM" ]; then
  ROOM=$(curl -s -X POST "$API/createRoom" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' \
    -d '{"name":"openSME","room_alias_name":"'"${ALIAS#\#}"'","visibility":"public","preset":"public_chat","topic":"openSME shared space"}' \
    | jq -r '.room_id')
  echo "chat-bootstrap: created room $ROOM as $ALIAS"
fi
echo "chat-bootstrap: user=$WHO room=$ROOM ($ALIAS)"
