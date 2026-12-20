# Video meetings (P3-4)

Status: adopted into the core stack (`docker-compose.yml` services
`vc-livekit` + `vc-room`, enabled with the opt-in `vc` profile — see the
[service deep-dive](vc.md) for ports, host-networking rationale and the
live deploy recipe).

This is the **feature view**: how a customer actually meets — the portal
**Meet** tile, the booking confirmation's per-booking join link, and the
edge contract that keeps both reachable. The service internals live in
[vc.md](vc.md); this page covers the P3-4 campaign slice and the gate
that pins it.

## What a user gets

1. **Portal tile "Meet"** — `VC_URL` renders the tile on the Rust portal
   (`contracts/tiles.yml`, catalog entry `vc`); the tile target is
   `vc-room` behind the `vc` router. The tile env is declared in
   `.env.example` (`VC_URL`, `VC_DOMAIN`) and passed to `portal` and
   `portal-web`.
2. **One room per booking** — calrs event types support the location
   template `{uid}` (`images/calrs/patches/0003-livekit-room-url.patch`,
   patch 0003): at booking time the template becomes that booking's own
   room URL `https://<VC_DOMAIN>/room/<uid>`, rendered on the
   confirmation page, in the confirmation e-mail and in the ICS
   `LOCATION:` written back to CalDAV. Guests click straight into their
   room — no copied URLs, no lobby typing.
3. **Join link in invites** — the same resolved `location_value` rides
   the calendar write-back, so the meeting link lands in every surface
   the calendar feeds (booking page, mails, subscribed calendars).

Setup on the calrs side: dashboard → Event Types → Edit → **"Use
self-hosted video (one room per booking)"** (visible when `CALRS_VC_URL`
is set on the `calendar` service) fills the location field with
`{VC}/room/{uid}` in one click. `VC_URL` is the generic origin fallback;
`CALRS_VC_URL` exists so the booking calendar can point at a different
(vhost-pinned) origin than the portal tile if an operator ever needs to.

## Edge contract (what the gate pins)

| Surface | Route | Rule |
|---|---|---|
| Room UI + signaling host | `https://<VC_DOMAIN>/` | docker-label router `vc-room` on `opensme-net`, priority 10000 |
| Signaling paths `/rtc`, `/twirp` | same host, higher priority | fleet-edge **file** router `vc-livekit-sec` → `http://127.0.0.1:7880` |
| WebRTC media | UDP 7882 mux + TCP 7881 fallback | host firewall, never a traefik target |

* `vc-room` carries the docker-provider labels **on `opensme-net`** —
  including the `traefik.docker.network=opensme-net` pin, because the
  edge is attached to several networks and would otherwise resolve the
  container IP on the wrong one.
* The `Host()` rule **must stay backtick-quoted** —
  ``Host(`${VC_DOMAIN:-…}`)``. An unquoted `Host(${VC_DOMAIN:-…})` is
  parsed by traefik v2 as "not defined": the router is created but
  permanently disabled and the vhost 404s (same failure class as the
  sogo6 incident).
* `vc-livekit` is host-networked, so it has **no** `opensme-net` IP for
  the docker provider to target — it runs with the sanctioned
  `traefik.enable=false` and is reached through the file router instead.
  It is also `excluded` from the tile catalog: it is the media plane
  behind the tile, never a router target of its own.

## Enable it

```bash
# .env (all guarded in .env.example):
#   VC_DOMAIN, VC_URL, VC_PUBLIC_IP, LIVEKIT_API_SECRET
COMPOSE_PROFILES="default,vc" docker compose up -d vc-livekit vc-room
```

No new docker networks: `vc-room` joins the existing `opensme-net`,
`vc-livekit` binds the host netns directly (OpenVZ — bridge/veth cannot
carry the UDP media; full rationale in [vc.md](vc.md#networking-host-network--deliberate)).

## The gate

`tests/00-static/check_vc_meetings.py` (Layer 0, offline) pins the
contract above: both services under the `vc` profile, the backtick-quoted
router labels on `opensme-net`, the tile resolving `VC_URL`/`VC_DOMAIN`
with `vc-livekit` excluded, `CALRS_VC_URL` declared and consumed, patch
0003 present, and this document indexed in
[docs/README.md](README.md). The mutation tooth
`vc-room-host-rule-unquoted` proves the Host-quoting assertion bites
(unquoting the rule must fail Layer 0).

```bash
python3 tests/00-static/check_vc_meetings.py
```

## Out of scope (deliberate)

* **Recording** → OpenCloud upload: stretch goal, not wired (no
  recording surface in the current `vc-room` build).
* **TURN**: the host has a public IP; clients connect out. If
  restrictive client networks ever fail, enable LiveKit's embedded TURN
  instead of adding coturn (see [vc.md](vc.md)).
* **Element Call / MatrixRTC** reuse of the same SFU stays a future
  option (`wss://<VC_DOMAIN>/rtc` as `livekit_service_url`) — no new SFU
  needed.
