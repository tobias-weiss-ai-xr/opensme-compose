#!/usr/bin/env python3
"""
tests/00-static/check_calendar_depth.py — P3-3 calendar depth gate.

Campaign P3-3 ("Calendar depth"): the internal Radicale CalDAV store stops
being a single-tenant booking drop-box and becomes a shared calendar backend
— WITHOUT widening what the public booking page can see. The wiring contract
(enablement landed in T-302a as the `services/radicale.yml` overlay) must
stay intact offline — no stack, no calrs build:

  1. radicale  — the overlay turns on an explicit RIGHTS FILE
                 (rights.type = from_file, /config/rights): default-deny
                 rules keep the calrs booking principal in full control and
                 add two shared trees — RESOURCE ROOMS (`rooms/…`) and
                 PER-ORG GROUP CALENDARS (`org-<org>/…`) — read-only for
                 every authenticated user; predefined collections bootstrap
                 a real VCALENDAR (calendar RESOURCETYPE) into every NEW
                 principal so rooms/org calendars work without a client-side
                 MKCALENDAR.
  2. calrs     — patch 0002 (Radicale `<C:calendar />` resourcetype parser
                 fix) stays present and referenced: shared rooms/org
                 calendars are discovered by the same parser, so losing the
                 patch blanks every CalDAV source again.
  3. sogo6     — the sogo6 mirror subscribes the store as a CalDAV (not ICS)
                 source on the /dav/booking/main/ COLLECTION href with the
                 Radicale booking credentials (scripts/provision-sogo-caldav.sh).
  4. tile      — the calendar tile contract is untouched: `calendar` still
                 routes the calrs booking surface, `calendar-radicale` stays
                 excluded from the catalog (rooms/org calendars are consumed
                 by calendar clients — never a tile of their own), and
                 portal + portal-web keep receiving CALENDAR_URL.
  5. docs      — docs/calendar.md documents the depth feature (rights file,
                 rooms/org trees, resourcetype bootstrap, privacy contract)
                 and docs/README.md keeps indexing it (docs-as-contract).

Usage:  python3 tests/00-static/check_calendar_depth.py
Exit:   0 pass, 1 fail. Wired into tests/run.py Layer 0.
"""

import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

OVERLAY = ROOT / "services" / "radicale.yml"
COMPOSE = ROOT / "docker-compose.yml"
TILES = ROOT / "contracts" / "tiles.yml"
PATCH = ROOT / "images" / "calrs" / "patches" / "0002-caldav-radicale-resourcetype.patch"
CALRS_README = ROOT / "images" / "calrs" / "README.md"
SOGO_PROVISION = ROOT / "scripts" / "provision-sogo-caldav.sh"
DOC = ROOT / "docs" / "calendar.md"
DOC_INDEX = ROOT / "docs" / "README.md"


def rights_blocks(content: str) -> dict[str, str]:
    """Split a radicale rights file into {section_name: section_text}."""
    blocks: dict[str, str] = {}
    current = None
    for line in content.splitlines():
        if line.startswith("[") and line.rstrip().endswith("]"):
            current = line.strip()[1:-1]
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {name: "\n".join(lines) for name, lines in blocks.items()}


def main() -> int:
    depth = Result("calendar-depth")
    depth.header("Layer 0: P3-3 calendar depth gate (radicale rights file "
                 "+ rooms/org calendars + calrs 0002 + sogo6 DAV source)")

    def check(cond, msg):
        (depth.ok if cond else depth.fail)(msg)

    overlay = {}
    if OVERLAY.exists():
        try:
            overlay = yaml.safe_load(OVERLAY.read_text()) or {}
        except yaml.YAMLError as exc:
            depth.fail(f"services/radicale.yml does not parse: {exc}")

    # ── 1. radicale: rights file + resourcetype bootstrap ────────────────
    depth.info("Check 1: radicale rights file + group-calendar/room wiring "
               "(services/radicale.yml)")
    svc = (overlay.get("services") or {}).get("calendar-radicale") or {}
    check(bool(svc), "services/radicale.yml overlays calendar-radicale")
    env = svc.get("environment") or {}
    check(env.get("RADICALE_CONFIG_RIGHTS_TYPE") == "from_file",
          "rights backend is from_file (owner_only cannot express shared "
          "rooms/org trees)")
    check(env.get("RADICALE_CONFIG_RIGHTS_FILE") == "/config/rights",
          "rights file is mounted at /config/rights")
    predefined_raw = env.get("RADICALE_CONFIG_STORAGE_PREDEFINED_COLLECTIONS") or ""
    try:
        predefined = json.loads(predefined_raw) if predefined_raw else {}
    except json.JSONDecodeError:
        predefined = {}
        depth.fail("RADICALE_CONFIG_STORAGE_PREDEFINED_COLLECTIONS is not "
                   "valid JSON (radicale validates it at config load)")
    cal_collection = (predefined.get("calendar") or {}) \
        if isinstance(predefined, dict) else {}
    check(cal_collection.get("tag") == "VCALENDAR",
          "predefined collections bootstrap a VCALENDAR (calendar "
          "RESOURCETYPE) into every NEW principal — rooms/org calendars are "
          "usable without a client-side MKCALENDAR")
    configs = svc.get("configs") or []
    cfg_mount = next((c for c in configs
                      if isinstance(c, dict)
                      and c.get("source") == "radicale-rights"), None)
    check(cfg_mount is not None and cfg_mount.get("target") == "/config/rights",
          "the radicale-rights compose config is mounted at /config/rights")
    rights_content = ((overlay.get("configs") or {})
                      .get("radicale-rights") or {}).get("content") or ""
    blocks = rights_blocks(rights_content)
    check("[calrs-booking]" in rights_content
          and "permissions: RrwW" in blocks.get("calrs-booking", ""),
          "rights: the calrs booking principal keeps FULL control of its "
          "tree (discovery + write-back + MKCALENDAR keep working)")
    check("${RADICALE_USER" in blocks.get("calrs-booking", ""),
          "rights: the calrs booking rule stays pinned to ${RADICALE_USER} "
          "(the htpasswd login scripts/calendar-setup.sh seeds)")
    own = blocks.get("own-principal", "")
    check(bool(own) and "permissions: RrwW" in own,
          "rights: every authenticated principal manages its own tree "
          "(rooms/org calendars are provisionable via plain CalDAV)")
    shared = blocks.get("shared-rooms-and-orgs", "")
    check("rooms" in shared and "org-" in shared,
          "rights: a shared-rooms-and-orgs rule covers RESOURCE ROOMS "
          "(rooms/…) and PER-ORG GROUP CALENDARS (org-<org>/…)")
    check(re.search(r"^permissions: r$", shared, re.M) is not None,
          "rights: the shared rooms/org trees are READ-ONLY for other "
          "authenticated users (r implies free/busy; writes stay with the "
          "owning principal)")
    check(re.search(r"^permissions:", shared, re.M) is not None
          and not re.search(r"^permissions: .*[RwW]", shared, re.M),
          "rights: the shared rule grants no read/write escalation "
          "(privacy contract: shared trees expose events/free-busy only to "
          "logged-in clients, never to the public booking page)")

    # ── 2. calrs: patch 0002 (resourcetype parser) present + referenced ──
    depth.info("Check 2: calrs patch 0002 (Radicale resourcetype parser)")
    check(PATCH.exists(),
          "images/calrs/patches/0002-caldav-radicale-resourcetype.patch "
          "is present")
    patch = PATCH.read_text() if PATCH.exists() else ""
    check("has_calendar_resourcetype" in patch,
          "patch 0002 replaces the brittle substring match with "
          "has_calendar_resourcetype() (accepts Radicale's spaced "
          "`<C:calendar />` form — without it calrs discovers ZERO "
          "calendars on this store)")
    check("resourcetype" in patch.lower(),
          "patch 0002 pins the calendar RESOURCETYPE detection shared by "
          "booking tree AND rooms/org calendars")
    calrs_readme = CALRS_README.read_text() if CALRS_README.exists() else ""
    check("0002-caldav-radicale-resourcetype.patch" in calrs_readme,
          "images/calrs/README.md references patch 0002 in the build recipe")

    # ── 3. sogo6: the store is a CalDAV (REPORT) source, not an ICS fetch ─
    depth.info("Check 3: sogo6 Radicale DAV source "
               "(scripts/provision-sogo-caldav.sh)")
    sogo = SOGO_PROVISION.read_text() if SOGO_PROVISION.exists() else ""
    check(bool(sogo), "scripts/provision-sogo-caldav.sh exists")
    check('source_type": "caldav"' in sogo,
          "the sogo6 external-calendar subscription is created as CalDAV "
          "(REPORT calendar-query — Radicale 403s GET on collections)")
    check("source_type='caldav'" in sogo,
          "the provisioner repairs/verifies the CalDAV sync_config row "
          "(credentials are create-only in the sogo6 API)")
    check("/dav/booking/main/" in sogo,
          "the subscription targets the /dav/booking/main/ calendar "
          "COLLECTION href (REPORT on the bare /booking/ home returns an "
          "empty multistatus)")
    check("RADICALE_USER" in sogo and "RADICALE_PASSWORD" in sogo,
          "the subscription carries the Radicale booking credentials "
          "(RADICALE_USER/RADICALE_PASSWORD)")

    # ── 4. tile: the Calendar tile contract is untouched ─────────────────
    depth.info("Check 4: calendar tile contract (contracts/tiles.yml)")
    tiles = yaml.safe_load(TILES.read_text()) if TILES.exists() else {}
    entry = next((e for e in (tiles.get("catalog") or [])
                  if e.get("id") == "calendar"), None)
    check(entry is not None, "contracts/tiles.yml keeps the calendar entry")
    if entry:
        check(entry.get("tile") == "Calendar", "the tile is named 'Calendar'")
        check(entry.get("url_env") == "CALENDAR_URL",
              "the tile resolves CALENDAR_URL")
        check(entry.get("service") == "calendar"
              and entry.get("router") == "calendar",
              "the tile routes the calrs booking surface (rooms/org "
              "calendars are never a tile)")
    excluded = {e.get("id") for e in (tiles.get("excluded") or [])}
    check("calendar-radicale" in excluded,
          "calendar-radicale stays excluded from the catalog (internal "
          "CalDAV store behind the calendar tile)")
    compose_text = COMPOSE.read_text() if COMPOSE.exists() else ""
    compose = {}
    if compose_text:
        try:
            compose = yaml.safe_load(compose_text) or {}
        except yaml.YAMLError as exc:
            depth.fail(f"docker-compose.yml does not parse: {exc}")
    for service in ("portal", "portal-web"):
        cenv = (compose.get("services") or {}).get(service, {}).get("environment") or {}
        check("CALENDAR_URL" in cenv,
              f"{service} receives CALENDAR_URL (the Calendar tile resolves)")

    # ── 5. docs: docs/calendar.md documents the depth contract ───────────
    depth.info("Check 5: docs/calendar.md (docs-as-contract)")
    doc = DOC.read_text() if DOC.exists() else ""
    check(bool(doc), "docs/calendar.md exists")
    for token, why in (
        ("services/radicale.yml", "the doc names the overlay that adds the depth"),
        ("from_file", "the doc documents the rights backend"),
        ("default-deny", "the doc states the first-match/no-match-denied semantics"),
        ("rooms", "the doc names the resource-rooms tree"),
        ("org-", "the doc names the per-org group-calendar trees"),
        ("VCALENDAR", "the doc documents the predefined-collection "
                      "resourcetype bootstrap"),
        ("0002", "the doc references calrs patch 0002 (resourcetype parser)"),
        ("provision-sogo-caldav.sh", "the doc names the sogo6 CalDAV "
                                     "subscription provisioner"),
        ("free/busy", "the doc keeps the free/busy-only privacy contract"),
        ("check_calendar_depth.py", "the doc names the gate that enforces it"),
        ("calendar-radicale-resourcetype-dropped", "the doc names the "
                                                   "mutation tooth"),
    ):
        check(token in doc, f"docs/calendar.md: {why}")

    index = DOC_INDEX.read_text() if DOC_INDEX.exists() else ""
    check("calendar.md" in index,
          "docs/README.md keeps indexing docs/calendar.md (docs-as-contract)")

    return 0 if depth.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
