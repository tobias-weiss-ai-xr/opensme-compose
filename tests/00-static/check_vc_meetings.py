#!/usr/bin/env python3
"""
tests/00-static/check_vc_meetings.py — P3-4 video meetings gate.

Campaign P3-4 ("Meetings"): the vc profile turns the stack into a
self-hosted video-meeting service — the LiveKit SFU (vc-livekit) plus the
minimal token-mint/room UI (vc-room), surfaced as the portal **Meet** tile
and wired into the public booking calendar so every booking renders its
OWN join URL. The wiring contract (enablement landed in T-301a) must stay
intact offline — no stack, no LiveKit, no calrs build:

  1. compose   — vc-livekit and vc-room render under the `vc` profile;
                 vc-room carries the docker-provider router labels on
                 opensme-net (backtick-quoted Host rule — an unquoted
                 Host() is parsed by traefik v2 as 'not defined', the
                 router is created permanently disabled and the vhost
                 404s), while host-networked vc-livekit stays
                 `traefik.enable=false` (the sanctioned disable — a
                 host-netns container has no opensme-net IP to target).
  2. tile      — contracts/tiles.yml keeps the vc catalog entry resolving
                 VC_URL/VC_DOMAIN (service/router vc-room, host_prefix
                 vc), with vc-livekit excluded (media plane is
                 path-routed on the same host, never a router target);
                 portal + portal-web receive VC_URL so the Meet tile
                 actually resolves.
  3. calrs     — CALRS_VC_URL is declared in .env.example, consumed by
                 the calendar service, and images/calrs
                 patches/0003-livekit-room-url.patch is present: the
                 `{uid}` location template turns one event type into one
                 room per booking (confirmation page, e-mail and the
                 ICS `LOCATION:` written back to CalDAV).
  4. docs      — docs/meetings.md documents the feature (profile, tile,
                 per-booking room URL, edge recap) and docs/README.md
                 indexes it (docs-as-contract).

Usage:  python3 tests/00-static/check_vc_meetings.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

COMPOSE = ROOT / "docker-compose.yml"
TILES = ROOT / "contracts" / "tiles.yml"
ENV_EXAMPLE = ROOT / ".env.example"
PATCH = ROOT / "images" / "calrs" / "patches" / "0003-livekit-room-url.patch"
DOC = ROOT / "docs" / "meetings.md"
DOC_INDEX = ROOT / "docs" / "README.md"

RFC1918 = re.compile(
    r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b")

# The docker-provider router labels vc-room must carry. The Host rule is
# BACKTICK-QUOTED on purpose: `Host(`${VC_DOMAIN:-…}`)` — unquoted Host()
# crashes/disables traefik v2 routing (same failure class as sogo6).
VC_ROOM_HOST_RULE = (
    "traefik.http.routers.vc-room.rule="
    "Host(`${VC_DOMAIN:-vc.opensme.graphwiz.ai}`)"
)
VC_ROOM_LABELS = {
    "router enabled": "traefik.enable=true",
    "docker-provider network pinned to opensme-net":
        "traefik.docker.network=opensme-net",
    "backtick-quoted Host rule": VC_ROOM_HOST_RULE,
    "websecure entrypoint":
        "traefik.http.routers.vc-room.entrypoints=websecure",
    "TLS on": "traefik.http.routers.vc-room.tls=true",
    "fleet certresolver (mytlschallenge)":
        "traefik.http.routers.vc-room.tls.certresolver=mytlschallenge",
    "loadbalancer port 8090":
        "traefik.http.services.vc-room.loadbalancer.server.port=8090",
}


def main() -> int:
    room = Result("vc-meetings")
    room.header("Layer 0: P3-4 video meetings gate (vc profile + Meet tile "
                "+ calrs per-booking room URL)")

    def check(cond, msg):
        (room.ok if cond else room.fail)(msg)

    compose_text = COMPOSE.read_text() if COMPOSE.exists() else ""
    compose = {}
    if compose_text:
        try:
            compose = yaml.safe_load(compose_text) or {}
        except yaml.YAMLError as exc:
            room.fail(f"docker-compose.yml does not parse: {exc}")

    services = compose.get("services") or {}

    # ── 1. compose: vc profile renders both services ─────────────────────
    room.info("Check 1: vc-livekit + vc-room under the vc profile")
    livekit = services.get("vc-livekit") or {}
    vcroom = services.get("vc-room") or {}
    check(bool(livekit), "docker-compose.yml declares vc-livekit")
    check(bool(vcroom), "docker-compose.yml declares vc-room")
    check("vc" in (livekit.get("profiles") or []),
          "vc-livekit renders under the vc profile")
    check("vc" in (vcroom.get("profiles") or []),
          "vc-room renders under the vc profile")
    check(livekit.get("network_mode") == "host",
          "vc-livekit runs host-networked (OpenVZ: bridge cannot carry "
          "WebRTC media)")
    check(livekit.get("labels") and "traefik.enable=false" in livekit["labels"],
          "vc-livekit is explicitly traefik.enable=false (sanctioned "
          "disable — host netns has no opensme-net IP to target)")
    check("opensme-net" in (vcroom.get("networks") or []),
          "vc-room joins opensme-net (no new docker networks)")
    labels = vcroom.get("labels") or []
    for why, label in VC_ROOM_LABELS.items():
        check(label in labels, f"vc-room label: {why}")
    check("rule=Host(${VC_DOMAIN" not in compose_text,
          "no unquoted Host(${VC_DOMAIN…}) rule in compose "
          "(unquoted Host() leaves the router permanently disabled)")

    # ── 2. tile: the Meet tile resolves VC_URL/VC_DOMAIN ─────────────────
    room.info("Check 2: vc tile contract (contracts/tiles.yml)")
    tiles = yaml.safe_load(TILES.read_text()) if TILES.exists() else {}
    entry = next((e for e in (tiles.get("catalog") or [])
                  if e.get("id") == "vc"), None)
    check(entry is not None, "contracts/tiles.yml keeps the vc catalog entry")
    if entry:
        check(entry.get("tile") == "Meet", "the tile is named 'Meet'")
        check(entry.get("url_env") == "VC_URL",
              "the tile resolves VC_URL")
        check(entry.get("domain_env") == "VC_DOMAIN",
              "the tile resolves VC_DOMAIN (own vhost, file-routed "
              "signaling paths)")
        check(entry.get("host_prefix") == "vc",
              "host_prefix stays vc")
        check(entry.get("service") == "vc-room"
              and entry.get("router") == "vc-room",
              "the tile routes through vc-room (the opensme-net router "
              "target — not the host-networked SFU)")
    excluded = {e.get("id") for e in (tiles.get("excluded") or [])}
    check("vc-livekit" in excluded,
          "vc-livekit stays excluded from the catalog (media plane behind "
          "the vc tile, never a router target)")
    for svc in ("portal", "portal-web"):
        env = (services.get(svc) or {}).get("environment") or {}
        check("VC_URL" in env,
              f"{svc} receives VC_URL (the Meet tile resolves)")

    # ── 3. calrs: per-booking room URL (patch 0003) ──────────────────────
    room.info("Check 3: calrs per-booking room URL (patch 0003)")
    env_example = ENV_EXAMPLE.read_text() if ENV_EXAMPLE.exists() else ""
    for var in ("CALRS_VC_URL", "VC_URL", "VC_DOMAIN"):
        check(re.search(rf"^{var}=", env_example, re.M) is not None,
              f".env.example declares {var}")
    cal_env = (services.get("calendar") or {}).get("environment") or {}
    check("CALRS_VC_URL" in cal_env,
          "the calendar service receives CALRS_VC_URL (drives the "
          "event-type form's video helper)")
    check(PATCH.exists(),
          "images/calrs/patches/0003-livekit-room-url.patch is present")
    patch = PATCH.read_text() if PATCH.exists() else ""
    check("{uid}" in patch,
          "patch 0003 implements the {uid} location template")
    check("resolve_location" in patch,
          "patch 0003 resolves the template per booking (room-safe uid)")
    check("CALRS_VC_URL" in patch,
          "patch 0003 reads the video origin from CALRS_VC_URL")

    # ── 4. docs: docs/meetings.md exists and is indexed ──────────────────
    room.info("Check 4: docs/meetings.md (docs-as-contract)")
    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/meetings.md exists")
    for token, why in (
        ("vc-livekit", "the doc names the SFU service"),
        ("vc-room", "the doc names the room/token UI service"),
        ("vc-livekit-sec", "the doc names the file router that carries "
                           "signaling"),
        ("`vc`", "the doc names the enabling profile"),
        ("opensme-net", "the doc pins vc-room's network"),
        ("VC_URL", "the doc documents the tile URL env"),
        ("VC_DOMAIN", "the doc documents the vhost env"),
        ("CALRS_VC_URL", "the doc documents the calrs video-origin env"),
        ("{uid}", "the doc documents the per-booking room template"),
        ("0003", "the doc names calrs patch 0003"),
        ("Meet", "the doc names the portal tile"),
        ("backtick", "the doc warns about unquoted Host() rules"),
        ("check_vc_meetings.py", "the doc names the gate that enforces it"),
        ("](vc.md)", "the doc links the operator deep-dive"),
    ):
        check(token in doc, f"docs/meetings.md: {why}")
    check(not RFC1918.search(doc),
          "no RFC1918 literals in docs/meetings.md (not even in comments)")

    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("meetings.md" in index,
          "docs/README.md indexes docs/meetings.md (docs-as-contract)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
