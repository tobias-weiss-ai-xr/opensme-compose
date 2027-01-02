#!/usr/bin/env python3
"""
tests/00-static/check_mutations.py — mutation tests for the static suite.

The coverage guard (check_suite_coverage.py) proves every check is *wired*;
this meta-check proves every critical check has *teeth*: for each declared
mutation it breaks a real repo file in an isolated shadow copy, runs the
targeted check against it, and requires the check to FAIL.

A mutation that leaves the target check green means one of:
  - the invariant it encodes is no longer enforced (weakened/removed logic);
  - the file that check reads changed shape (fragment renamed, config moved)
    so the check now scans a dead path.
Either way the suite is lying about protecting that invariant, and this
check goes red so the exact pair (file, invariant) gets re-anchored.

Safety: every mutation runs against a THROWAWAY shadow tree under
TMPDIR/opensme-mut-* — real files are never touched. The shadow is a full
copy: repo root content is read verbatim via symlink farms on
symlink-capable systems; on systems without symlinks we copy the few files
each check actually reads (the MUTATIONS table declares them).

Usage:  python3 tests/00-static/check_mutations.py
Exit:   0 all mutations detected; 1 a mutation went undetected.
"""

import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result

ROOT = Path(__file__).resolve().parents[2]

# ─────────────────────────────────────────────────────────────────────────────
# Mutation table.
#
# Each entry: a single textual mutation applied to one real repo file, plus
# the check that must FAIL when the mutation is present. Mutations must be
# minimal — flip one character, keyword, or line — exactly what a sloppy
# future edit would accidentally do.
#
# Fields:
#   name      short label
#   file      repo-relative file to mutate (must exist)
#   old/new   exact text replacement (old must appear exactly once)
#   check     repo-relative check script that must exit non-zero
#   why       what invariant this mutation guards (failure message)
# ─────────────────────────────────────────────────────────────────────────────
MUTATIONS = [
    {
        "name": "image-audit-digest-pin-reverted",
        "file": "scripts/image_security_audit.py",
        "old": '    if "@sha256:" in image:',
        "new": '    if image.startswith("sha256:"):  # BROKEN: pre-fix form',
        "check": "tests/00-static/check_image_audit.py",
        "why": "the 2026-12-05 digest-detection fix: startswith('sha256:') "
              "never matches repo:tag@sha256:…, so every digest-pinned image "
              "was reported untagged (FAIL) and the real exposure was masked",
    },
    {
        "name": "compliance-report-first-match",
        "file": "scripts/compliance.py",
        "old": "    p = int(passed[-1]) if passed else 0",
        "new": "    p = int(passed[0]) if passed else 0",
        "check": "tests/00-static/check_compliance_report.py",
        "why": "the 2026-12-05 last-summary fix: re.findall([0]) records the "
              "FIRST test block's count (34), not the suite Total (55) — a "
              "daily report that under-reports hides regressions",
    },
    {
        "name": "einvoice-parser-xml-mime-dropped",
        "file": "images/paperless-oidc/einvoice-xml-parser/opensme_einvoice_xml/__init__.py",
        "old": '    "text/xml": ".xml",\n    "application/xml": ".xml",',
        "new": '    "text/xml": ".xml",  # BROKEN: application/xml dropped',
        "check": "tests/00-static/check_einvoice_xml_parser.py",
        "why": "the 2026-12-23 live-discovery fix: paperless 3.6 rejects "
              "text/xml AND application/xml uploads (libmagic sniffs the "
              "upload as text/xml, but some clients send application/xml) — "
              "dropping either mime silently re-breaks UBL intake",
    },
    {
        "name": "polling-env-name-reverted",
        "file": "services/paperless.yml",
        "old": "      PAPERLESS_CONSUMER_POLLING_INTERVAL: \"30\"",
        "new": "      PAPERLESS_CONSUMER_POLLING: \"30\"  # BROKEN: pre-3.x name",
        "check": "tests/00-static/check_einvoice_xml_parser.py",
        "why": "the 2026-12-23 live-discovery fix: paperless-ngx 3.x renamed "
              "the polling knob; the old PAPERLESS_CONSUMER_POLLING is "
              "silently ignored and the consumer falls back to inotify, "
              "which never fires across the bind mount on Virtuozzo kernels "
              "(dropped files sat unconsumed for hours)",
    },
    {
        "name": "sso-check-sql-quote-doubling-dropped",
        "file": "scripts/sso-check.sh",
        "old": "idp_login_domain//\\'/\\'\\'",
        "new": 'idp_login_domain',
        "check": "tests/00-static/check_sso_check_escaping.py",
        "why": "the 2026-12-05 SQL-literal fix: an env-controlled domain with "
              "a single quote breaks or alters the psql probe query",
    },
    {
        "name": "zitadel-service-user-pin-dropped",
        "file": "idm/zitadel.yml",
        "old": "    user: \"1000\"\n    # FQDN hostname: zitadel's SMTP client EHLOs with os.Hostname(); the",
        "new": "    # FQDN hostname: zitadel's SMTP client EHLOs with os.Hostname(); the",
        "check": "tests/00-static/check_boot.py",
        "why": "the 2026-12-15 SSO-outage fix: the zitadel image declares "
              "User: zitadel (a NAME) unresolvable in the container passwd on "
              "runc hosts — without the numeric service pin the container is "
              "unrestartable ('unable to find user zitadel') and the edge "
              "excludes it from routing (SSO 404s)",
    },
    {
        "name": "stalwart-ban-periods-dropped",
        "file": "mail/stalwart/provision.sh",
        "old": "\\\"scanBanPeriod\\\":3600000,\\\"loiterBanPeriod\\\":3600000,\\\"authBanPeriod\\\":86400000,\\\"abuseBanPeriod\\\":86400000",
        "new": "",
        "check": "tests/00-static/check_stalwart_autoban.py",
        "why": "the 2026-12-15 mail.home 502 fix: without ban periods every "
              "auto-ban is permanent, so one port-scan of the Docker bridge "
              "gateway locks out ALL routing until an admin clears it by hand",
    },
    {
        "name": "sogo6-router-rule-unquoted",
        "file": "mail/sogo6.yml",
        "old": "traefik.http.routers.sogo6-ui.rule=Host(`${SOGO_DOMAIN:-webmail.home.opensme.graphwiz.ai}`)",
        "new": "traefik.http.routers.sogo6-ui.rule=Host(${SOGO_DOMAIN:-webmail.home.opensme.graphwiz.ai})",
        "check": "tests/00-static/check_boot.py",
        "why": "the 2026-12-15 fix: an unquoted Host(...) rule is parsed by "
              "traefik as a 'not defined' domain -> the router is created but "
              "permanently DISABLED and the vhost 404s (sogo6-ui on "
              "openedusuite.org)",
    },
    {
        "name": "vc-room-host-rule-unquoted",
        "file": "docker-compose.yml",
        "old": "traefik.http.routers.vc-room.rule=Host(`${VC_DOMAIN:-vc.opensme.graphwiz.ai}`)",
        "new": "traefik.http.routers.vc-room.rule=Host(${VC_DOMAIN:-vc.opensme.graphwiz.ai})",
        "check": "tests/00-static/check_vc_meetings.py",
        "why": "the P3-4 vc gate: an unquoted Host(...) rule is parsed by "
              "traefik v2 as a 'not defined' domain -> the vc-room router "
              "is created but permanently DISABLED and the Meet tile/booking "
              "room links 404 (same failure class as sogo6-router-rule-"
              "unquoted); the backtick-quoted form must stay pinned",
    },
    {
        "name": "status-vhost-host-rule-unquoted",
        "file": "services/status-page.yml",
        "old": "traefik.http.routers.status.rule=Host(`status.${OPENSME_DOMAIN:-opensme.graphwiz.ai}`)",
        "new": "traefik.http.routers.status.rule=Host(${OPENSME_DOMAIN:-opensme.graphwiz.ai})",
        "check": "tests/00-static/check_status_page.py",
        "why": "the P4-4 status gate: an unquoted Host(...) rule is parsed by "
              "traefik v2 as a 'not defined' domain -> the status router is "
              "created but permanently DISABLED and the customer-facing "
              "status feed vhost 404s (same failure class as sogo6-router-"
              "rule-unquoted / vc-room-host-rule-unquoted); the backtick-"
              "quoted form must stay pinned",
    },
    {
        "name": "fleet-maintenance-inhibit-rule-dropped",
        "file": "monitoring/alertmanager.yml",
        "old": "- source_matchers:",
        "new": "# BROKEN: maintenance-window inhibit rule dropped",
        "check": "tests/00-static/check_fleetops.py",
        "why": "the P5-5 fleet gate: without the maintenance-window inhibit "
              "rule every planned customer upgrade pages the central "
              "on-call with the tenant's own alert storm (and the "
              "equal: [org] scoping that keeps ONE customer's window from "
              "silencing OTHER customers is gone with it)",
    },
    {
        "name": "ticketing-host-rule-unquoted",
        "file": "services/ticketing.yml",
        "old": "traefik.http.routers.ticketing.rule=Host(`help.${OPENSME_DOMAIN:-opensme.graphwiz.ai}`)",
        "new": "traefik.http.routers.ticketing.rule=Host(${OPENSME_DOMAIN:-opensme.graphwiz.ai})",
        "check": "tests/00-static/check_ticketing.py",
        "why": "the P4-1 ticketing gate: an unquoted Host(...) rule is parsed "
              "by traefik v2 as a 'not defined' domain -> the ticketing "
              "router is created but permanently DISABLED and the Support "
              "tile's help.* vhost 404s (same failure class as sogo6-"
              "router-rule-unquoted / vc-room-host-rule-unquoted / status-"
              "vhost-host-rule-unquoted); the backtick-quoted form must "
              "stay pinned",
    },
    {
        "name": "shop-host-rule-unquoted",
        "file": "services/store.yml",
        "old": "traefik.http.routers.store.rule=Host(`${SHOP_DOMAIN:-shop.${OPENSME_DOMAIN:-opensme.graphwiz.ai}}`)",
        "new": "traefik.http.routers.store.rule=Host(${SHOP_DOMAIN:-shop.${OPENSME_DOMAIN:-opensme.graphwiz.ai}})",
        "check": "tests/00-static/check_shop.py",
        "why": "the P4-2 shop gate: an unquoted Host(...) rule is parsed "
              "by traefik v2 as a 'not defined' domain -> the store "
              "router is created but permanently DISABLED and the "
              "customer-facing shop.* vhost 404s (same failure class as "
              "sogo6-router-rule-unquoted / vc-room-host-rule-unquoted / "
              "status-vhost-host-rule-unquoted / ticketing-host-rule-"
              "unquoted); the backtick-quoted form must stay pinned",
    },
    {
        "name": "cms-host-rule-unquoted",
        "file": "services/cms.yml",
        "old": "traefik.http.routers.cms.rule=Host(`www.${OPENSME_DOMAIN:-opensme.graphwiz.ai}`) && (PathPrefix(`/admin`) || PathPrefix(`/api`))",
        "new": "traefik.http.routers.cms.rule=Host(${OPENSME_DOMAIN:-opensme.graphwiz.ai}) && (PathPrefix(`/admin`) || PathPrefix(`/api`))",
        "check": "tests/00-static/check_cms.py",
        "why": "the P4-2 CMS gate: an unquoted Host(...) rule is parsed by "
              "traefik v2 as a 'not defined' domain -> the cms router is "
              "created but permanently DISABLED and the public Website "
              "tile's www.* vhost 404s (same failure class as sogo6-"
              "router-rule-unquoted / vc-room-host-rule-unquoted / status-"
              "vhost-host-rule-unquoted / ticketing-host-rule-unquoted); "
              "the backtick-quoted form must stay pinned",
    },
    {
        "name": "web-priority-collapsed",
        "file": "services/web.yml",
        "old": "- \"traefik.http.routers.web.priority=50\"",
        "new": "- \"traefik.http.routers.web.priority=1\"",
        "check": "tests/00-static/check_web.py",
        "why": "the storefront gate: the cms router's PathPrefix(/admin||/api) "
              "scope keeps the admin surface on cms; the explicit priority "
              "is the deterministic ordering that keeps the catch-all below "
              "it — collapsing web priority below rule-length defaults "
              "re-opens undefined routing on the shared www vhost",
    },
    {
        "name": "web-image-registry-pinned",
        "file": "services/web.yml",
        "old": "image: ${WEB_IMAGE:-opensme/web:0.1.0}",
        "new": "image: ${WEB_IMAGE:-ghcr.io/opensme/web:latest}",
        "check": "tests/00-static/check_web.py",
        "why": "the storefront image is LOCALLY BUILT from images/web — a "
              "registry default (worse: :latest) would pull an image that "
              "does not exist / silently drift; the local tag pin must stay",
    },
    {
        "name": "surveys-host-rule-unquoted",
        "file": "services/limesurvey.yml",
        "old": "traefik.http.routers.surveys.rule=Host(`${SURVEYS_DOMAIN:-surveys.${OPENSME_DOMAIN:-opensme.graphwiz.ai}}`)",
        "new": "traefik.http.routers.surveys.rule=Host(${SURVEYS_DOMAIN:-surveys.${OPENSME_DOMAIN:-opensme.graphwiz.ai}})",
        "check": "tests/00-static/check_surveys.py",
        "why": "the P4-3 surveys gate (check_surveys.py): an unquoted Host(...) "
              "rule leaves the surveys router permanently disabled (404 vhost)"
    },
    {
        "name": "factory-dns-dmarc-dropped",
        "file": "scripts/factory-dns.py",
        "old": "    return [edge_record(m), *website_record(m), spf, dmarc, dkim_row(m, dom)]",
        "new": "    return [edge_record(m), *website_record(m), spf, dkim_row(m, dom)]",
        "check": "tests/00-static/check_factory_dns.py",
        "why": "the P5-1 cert+DNS glue gate (check_factory_dns.py): a factory "
              "tenant rendered without the _dmarc record scores as spam on "
              "every invoice mail — the record-set assertion must go red "
              "when a row silently disappears from plan()"
    },
    {
        "name": "own-domain-host-rule-unquoted",
        "file": "scripts/instance-factory.py",
        "old": '            rule += f" || Host(`{own}`)"',
        "new": '            rule += f" || Host({own})"  # BROKEN: unquoted Host()',
        "check": "tests/00-static/check_owndomains.py",
        "why": "the P5-3 own-domain gate (check_owndomains.py): an unquoted "
              "Host(...) rule is parsed by traefik v2 as a 'not defined' "
              "domain -> the tenant portal router is created but permanently "
              "DISABLED and the customer's own-domain vhost 404s (same "
              "failure class as sogo6/vc/surveys); the backtick-quoted form "
              "of the appended own-domain host must stay pinned",
    },
    {
        "name": "factory-volume-prefix-dropped",
        "file": "scripts/instance-factory.py",
        "old": '"volumes": {ref: {"name": f"{sub}-{ref}"} for ref in sorted(used_vols)}}',
        "new": '"volumes": {ref: {"name": f"{ref}"} for ref in sorted(used_vols)}}  # BROKEN: no <sub>- prefix',
        "check": "tests/00-static/check_factory_core.py",
        "why": "the P5-1 factory gate: tenants may share one host CT, so a "
              "named volume without the '<sub>-' prefix collides across "
              "customers — tenant B's postgres data would land in tenant "
              "A's container (storage crosstalk); the volume-prefix "
              "assertion in check_factory_core.py (and the factory "
              "selftest) must go red",
    },
    {
        "name": "factory-tenant-net-name-unprefixed",
        "file": "scripts/instance-factory.py",
        "old": 'networks[INTERNAL_NET_KEY] = {"name": f"{sub}-net",',
        "new": 'networks[INTERNAL_NET_KEY] = {"name": f"{INTERNAL_NET_KEY}",  # BROKEN: shared fleet-wide net name',
        "check": "tests/00-static/check_factory_isolation.py",
        "why": "the P5-1 isolation guard: two tenants on one host CT whose "
              "internal networks both resolve to the bare 'opensme-net' "
              "would attach to the SAME docker network — cross-tenant "
              "container reachability; the pairwise network-disjointness "
              "assertion in check_factory_isolation.py (alpha vs beta "
              "render) must go red",
    },
    {
        "name": "factory-host-netns-sfu-included",
        "file": "scripts/instance-factory.py",
        "old": 'EXCLUDED_SERVICES = {"traefik", "traefik-docker-proxy", "vc-livekit",\n                     "vc-room",  # vc-room depends_on vc-livekit (host SFU',
        "new": 'EXCLUDED_SERVICES = {"traefik", "traefik-docker-proxy"}  # BROKEN: host-netns SFU back in tenant projects',
        "check": "tests/00-static/check_factory_isolation.py",
        "why": "the P5-1 isolation guard: vc-livekit binds the HOST netns "
              "(7880-7882) — raw host netns is an implicit host port "
              "binding, so two tenant projects on one host CT could never "
              "both run it; re-including it must trip the zero-host-port "
              "assertion in check_factory_isolation.py",
    },
    {
        "name": "factory-env-file-dropped",
        "file": "scripts/instance-factory.py",
        "old": '    (tdir / f".env.{sub}").write_text(render_env(m, compose, edge_network))',
        "new": '    # BROKEN: .env.<sub> is never rendered — the operator must hand-write the tenant env',
        "check": "tests/00-static/check_factory_e2e.py",
        "why": "the P5-1 e2e acceptance ('second company in <1 day'): the "
              "pipeline must stand a company up with NO step outside the "
              "factory. Skipping the .env.<sub> render forces the operator "
              "to hand-write the compose env (a manual file the manifest "
              "cannot reproduce) — the offline dry-run must go red",
    },
    {
        "name": "factory-dns-cert-glue-dropped",
        "file": "scripts/factory-dns.py",
        "old": 'CERT_RESOLVER = "mytlschallenge"',
        "new": 'CERT_RESOLVER = "letsencrypt"  # BROKEN: not the fleet-edge resolver',
        "check": "tests/00-static/check_factory_e2e.py",
        "why": "the P5-1 e2e cert glue: every tenant vhost must terminate "
              "TLS on the shared fleet edge with the fleet's ACME "
              "certresolver (mytlschallenge, HTTP-01 — the same resolver "
              "mail/sogo6.yml + mail/stalwart.yml pin). factory-dns.py is "
              "the ONE source of the resolver name (instance-factory.py "
              "imports it), so flipping it there points the rendered DNS "
              "rows AND tenant routers at letsencrypt — a resolver that "
              "does not exist on the fleet edge (permanent 404) — leaving "
              "every new vhost without a certificate, so the glue "
              "assertion in check_factory_e2e.py must go red",
    },
    {
        "name": "calendar-radicale-resourcetype-dropped",
        "file": "services/radicale.yml",
        "old": "RADICALE_CONFIG_STORAGE_PREDEFINED_COLLECTIONS: '{\"calendar\": {\"tag\": \"VCALENDAR\"}}'",
        "new": "RADICALE_CONFIG_STORAGE_PREDEFINED_COLLECTIONS: '{}'",
        "check": "tests/00-static/check_calendar_depth.py",
        "why": "the P3-3 calendar gate: the predefined-collections VCALENDAR "
              "bootstrap is what gives every NEW rooms/org principal a "
              "usable calendar collection (RESOURCETYPE calendar) without a "
              "client-side MKCALENDAR — dropping the resourcetype config "
              "leaves freshly created org-<org>/rooms principals with an "
              "empty, unusable home, so the depth gate must go red",
    },
    {
        "name": "traefik-raw-docker-socket",
        "file": "docker-compose.yml",
        "old": "      # M12: socket access via traefik-docker-proxy (see provider endpoint)\n"
              "      - ./traefik/dynamic.yml:/etc/traefik/dynamic.yml:ro",
        "new": "      - /var/run/docker.sock:/var/run/docker.sock:ro\n"
              "      - ./traefik/dynamic.yml:/etc/traefik/dynamic.yml:ro",
        "check": "tests/00-static/check_monitoring.py",
        "why": "M12 root-compose completion — a raw socket mount on the "
              "edge proxy is root-equivalent on the host (:ro does not "
              "stop POSTs on the daemon API); reverting to the bind "
              "mount must fail Layer 0",
    },
    {
        "name": "sbom-baseline-flipped-early",
        "file": ".github/workflows/sbom.yml",
        "old": "  SBOM_BASELINE: \"1\"",
        "new": "  SBOM_BASELINE: \"0\"",
        "check": "tests/00-static/check_sbom_baseline_flip.py",
        "why": "flipping to strict mode while the VEX evidence still has "
              "un-triaged CRITICAL/HIGH findings would break CI at the next "
              "workflow run — the flip must track the evidence, not hope",
    },
    {
        "name": "fleet-attest-step-dropped",
        "file": ".github/workflows/sbom.yml",
        "old": 'python3 scripts/fleet-attest.py --host "$FLEET_HOST"',
        "new": "python3 /dev/null # attest skipped",
        "check": "tests/00-static/check_sbom.py",
        "why": "without attestation the live-block tier silently degrades to "
               "the whole-fleet warn-only backlog — exactly the drift class "
               "(7 services on undeclared tags) it exists to catch",
    },
    {
        "name": "fleet-attest-allowlist-reason-dropped",
        "file": "scripts/fleet-attest-allowlist.txt",
        "old": "traefik:v2.11                              # host edge proxy (profiles/system-traefik.yml is host-only)",
        "new": "traefik:v2.11",
        "check": "tests/00-static/check_sbom.py",
        "why": "the attestation allowlist is what permits a LIVE image to "
               "run outside the canonical inventory, so an entry whose "
               "inline reason is stripped (any non-comment line without "
               "`pattern # reason`) must fail the gate — an unreasoned "
               "allowlist entry is an unaudited hole in what the fleet "
               "may run, and check_sbom.py plus the fleet-attest.py "
               "missing-reason abort are the teeth that refuse it",
    },
    {
        "name": "chat-registration-token-optional",
        "file": "services/tuwunel.yml",
        "old": "TUWUNEL_REGISTRATION_TOKEN: ${CHAT_REGISTRATION_TOKEN:?CHAT_REGISTRATION_TOKEN must be set in .env}",
        "new": "TUWUNEL_REGISTRATION_TOKEN: ${CHAT_REGISTRATION_TOKEN:-}",
        "check": "tests/00-static/check_chat_tuwunel.py",
        "why": "an empty registration token turns the homeserver into an open\n"
               "signup form for whoever can reach the edge — the required-var\n"
               "shape is the gate",
    },
    {
        "name": "proof-page-redaction-off",
        "file": "scripts/render-proof.py",
        "old": "        value = RFC1918.sub(MASK, value)",
        "new": "        value = value",
        "check": "tests/00-static/check_proof_page.py",
        "why": "the proof page is PUBLICLY reachable — dropping the redaction\n"
               "pass leaks internal addresses into a page made for customers",
    },
    {
        "name": "live-gate-allowlist-ignored",
        "file": "scripts/compose_images.py",
        "old": "    if path.exists():\n        for line in path.read_text().splitlines():",
        "new": "    if False:\n        for line in path.read_text().splitlines():",
        "check": "tests/00-static/check_sbom.py",
        "why": "without the allowlist the gate aborts fleet-inventory before\n"
               "appending docs/sbom/host-images.tsv — the host-infra rows vanish\n"
               "from the canonical inventory and the whole host blast radius\n"
               "silently leaves the supply-chain gate",
    },
    {
        "name": "pipeline-rubric-tolerance-loosened",
        "file": "pipeline/validate.py",
        "old": "abs(float(declared) - recomputed) > 1e-6:",
        "new": "abs(float(declared) - recomputed) > 1e9:",
        "check": "tests/00-static/check_pipeline_rubric.py",
        "why": "fudged weighted totals would pass validation — the point of "
               "the rubric gate (validator 'checks the math — no fudging') "
               "exists precisely so leads stay evidence-scored, not vibes",
    },
    {
        "name": "host-inventory-append-dropped",
        "file": "scripts/fleet-inventory.sh",
        "old": 'HOST_IMAGES="$ROOT/docs/sbom/host-images.tsv"',
        "new": 'HOST_IMAGES="$ROOT/docs/sbom/host-images-disabled.tsv"',
        "check": "tests/00-static/check_sbom.py",
        "why": "host-infra images (traefik, promtail, radicale, node-exporter, "
               "zot) run on the fleet outside any compose file — dropping the "
               "append silently shrinks the supply-chain gate back to "
               "compose-declared images only",
    },
    {
        "name": "attested-digest-gate-dropped",
        "file": ".github/workflows/sbom.yml",
        "old": "run: python3 scripts/check_attested_digests.py",
        "new": "run: true # digest coherence dropped",
        "check": "tests/00-static/check_sbom.py",
        "why": "without the coherence gate the evidence can describe a "
               "digest the fleet no longer runs (floating minor tags move "
               "upstream between scans) — the CRITICAL/HIGH counts become "
               "stale while every other gate stays green",
    },
    {
        "name": "schedule-attestation-softened",
        "file": ".github/workflows/sbom.yml",
        "old": "live attestation required on scheduled runs",
        "new": "no attestation on this run",
        "check": "tests/00-static/check_sbom.py",
        "why": "a silent skip on schedule turns the live-block tier back "
               "into the whole-fleet warn-only backlog, on exactly the run "
               "whose ledger is supposed to keep the tier honest",
    },
    {
        "name": "live-block-flag-dropped",
        "file": ".github/workflows/sbom.yml",
        "old": "ARGS+=(--block-critical-from docs/sbom/fleet-attestations.tsv)",
        "new": "ARGS+=()",
        "check": "tests/00-static/check_sbom.py",
        "why": "build_vex would accept the ledger but never enforce it: "
               "un-triaged CRITICALs on running images go back to silent",
    },
    {
        "name": "realtime-gate-window-ungated",
        "file": "tests/05-e2e/realtime.py",
        "old": "            seen, ready = stream_frames(stream, collect_gate=collect_gate, **kwargs)",
        "new": "            seen, ready = stream_frames(stream, **kwargs)",
        "check": "tests/00-static/check_realtime_gate.py",
        "why": "CI 2026-11-30 flake 'saw [], raw_lines=64' — ungating the "
              "collection window reopens the race where B's window starts "
              "at ready and closes before the control event exists",
    },
    {
        "name": "docs-index-sso-row-removed",
        "file": "docs/README.md",
        "old": "[SSO.md](SSO.md)",
        "new": "[SSO.md](SSO_MUT.md)",
        "check": "tests/00-static/check_docs_index.py",
        "why": "docs-as-contract — dropping an index row silently orphans an operator doc",
    },
    {
        "name": "cloud-bridge-mkdir-route-removed",
        "file": "portal/src/main.rs",
        "old": '.route("/api/cloud/files/mkdir", post(handle_cloud_mkdir_post))',
        "new": '.route("/api/cloud/files/mkdir_MUT", post(handle_cloud_mkdir_post))',
        "check": "tests/00-static/check_cloud_bridge.py",
        "why": "D1-D5 — dropping the session-scoped mkdir route would leave the "
              "browser's built-in New Folder action with a 404",
    },
    {
        "name": "webdav-archive-paperless-mount-writable",
        "file": "services/paperless.yml",
        "old": "paperless-export:/data:ro",
        "new": "paperless-export:/data",
        "check": "tests/00-static/check_webdav_archive.py",
        "why": "B2 — a writable source mount would let the one-way archive "
              "overwrite Paperless' own export directory",
    },
    {
        "name": "paperless-intake-readonly-select-dropped",
        "file": "scripts/paperless-intake.sh",
        "old": "typ, data = m.select(mailbox, readonly=True)",
        "new": "typ, data = m.select(mailbox, readonly_MUTATED=True)",
        "check": "tests/00-static/check_paperless_intake.py",
        "why": "the P2-2 GoBD intake loop lives from copy semantics: losing "
              "the READ-ONLY select lets the consumer flag/delete mail in "
              "the INvoices mailbox and destroys the mail-side audit trail "
              "the 10-year retention contract depends on",
    },
    {
        "name": "live-smoke-invoice-phrase-quote-dropped",
        "file": "scripts/smoke-invoice-mail.sh",
        "old": "\"query\": '\"' + MARKER + '\"',",
        "new": "\"query\": MARKER  # BROKEN: unquoted, token-bleeds",
        "check": "tests/00-static/check_live_smokes.py",
        "why": "the 2026-12-23 false-PASS fix: paperless' Tantivy tokenizes "
              "the marker at the hyphens, so an unquoted marker query "
              "matched BACKLOG documents containing any older SMOKE marker "
              "(PASS in 1 s while the fresh probe had not even landed) — "
              "only a quoted phrase re-joins the tokens",
    },
    {
        "name": "live-smoke-invoice-sla-deadline-removed",
        "file": "scripts/smoke-invoice-mail.sh",
        "old": "DEADLINE_DEFAULT=300   # 5 min — the P2-2 intake SLA (docs/paperless-intake.md)",
        "new": "DEADLINE_DEFAULT=0     # BROKEN: the 5-min intake SLA removed",
        "check": "tests/00-static/check_live_smokes.py",
        "why": "T-704 — the invoice live smoke exists to enforce the "
              "5-minute paperless intake SLA (docs/paperless-intake.md): "
              "with the deadline zeroed every poll breaches instantly, so "
              "the in-SLA-hit fixture journey exits 3 instead of 0 and the "
              "script's own selftest default check goes red — a smoke that "
              "cannot fail on the SLA proves nothing about the ≤ 5 min "
              "indexed contract",
    },
    {
        "name": "datev-decimal-comma-dropped",
        "file": "scripts/datev-export.sh",
        "old": 'dec = f"{gross:.2f}".replace(".", ",")',
        "new": 'dec = f"{gross:.2f}"  # BROKEN: pre-fix dot-decimal form',
        "check": "tests/00-static/check_datev_export.py",
        "why": "the P2-4 bookkeeping exit lives from the DATEV CSV shape: "
              "classic DATEV Buchungsstapel amounts carry a decimal COMMA "
              "('1190,00') in a Windows-1252 payload — a dot-decimal export "
              "is rejected (or worse, mis-posted) by the Kanzlei import, so "
              "the exporter's own parse-back validation and the offline "
              "round-trip check must both go red",
    },
    {
        "name": "quote-chain-number-pattern-loosened",
        "file": "scripts/quote-invoice-chain.sh",
        "old": 'NUMBER_RE = re.compile(r"^\\d{4}-\\d{4}$")  # the rendered form both surfaces share',
        "new": 'NUMBER_RE = re.compile(r"^\\d{3,4}-\\d{1,4}$")  # BROKEN: unaligned numbering',
        "check": "tests/00-static/check_quote_chain.py",
        "why": "the P2-5 chain lives from the InvoiceNinja-aligned numbering: "
              "the Angebot surface must render exactly Ninja's "
              "$year-$counter with a 4-digit counter and yearly reset — a "
              "loosened shape (3-digit counters accepted) lets quotes and "
              "invoices drift apart, so the static pattern pin AND the "
              "offline selftest (its '2026-042' reject case) must both go red",
    },
    {
        "name": "caldav-portal-sogo-dav-disabled",
        "file": "mail/sogo.yml",
        "old": "SOGO_CALDAV_ENABLED: ${SOGO_CALDAV_ENABLED:-true}",
        "new": "SOGO_CALDAV_ENABLED: ${SOGO_CALDAV_ENABLED:-false}",
        "check": "tests/00-static/check_caldav_portal.py",
        "why": "C2 — disabling SOGo's OpenCloud CalDAV source silently breaks "
              "the documented calendar proxy",
    },
    {
        "name": "portal-cors-permissive-layer-restored",
        "file": "portal/src/main.rs",
        "old": "// NO permissive CORS layer",
        "new": "// MUT permissive CORS layer",
        "check": "tests/00-static/check_portal_cors.py",
        "why": "E2 — restoring permissive CORS would let any origin read /api/* "
              "again; the same-origin proxy is the only browser entry point",
    },
    {
        "name": "demo-env-vc-public-ip",
        "file": "docker-compose.yml",
        "old": "${VC_PUBLIC_IP:?set VC_PUBLIC_IP}",
        "new": "${VC_PUBLIC_IP_MUTATED:?set VC_PUBLIC_IP_MUTATED}",
        "check": "tests/00-static/check_demo_env.py",
        "why": "E2E boot — a fail-closed ${VAR:?} guard the demo generator does "
               "not fill aborts `docker compose up` before any container starts",
    },
    {
        "name": "interop-profiles-requirepass",
        "file": "profiles/medium.yml",
        "old": "- --requirepass\n      - ${REDIS_PASSWORD:?REDIS_PASSWORD must be set in .env}",
        "new": "- --noauth",
        "check": "tests/00-static/check_interop.py",
        "why": "§11 — profile redis-command overrides must keep requirepass",
    },
    {
        "name": "interop-notes-callback",
        "file": "scripts/zitadel-client.sh",
        "old": 'base_paths=("/api/v1.0/callback/")',
        "new": 'base_paths=("/oidc/callback/")',
        "check": "tests/00-static/check_interop.py",
        "why": "§12 — notes Zitadel callback must be the lasuite API path",
    },
    {
        "name": "interop-notes-allowed-hosts",
        "file": "services/notes.yml",
        "old": 'DJANGO_ALLOWED_HOSTS: "notes',
        "new": 'ALLOWED_HOSTS: "notes',
        "check": "tests/00-static/check_interop.py",
        "why": "§9b — impress reads DJANGO_* (django-configurations prefix)",
    },
    {
        "name": "interop-tuwunel-server-knob",
        "file": "services/tuwunel.yml",
        "old": 'TUWUNEL_SERVER_NAME: ${MATRIX_DOMAIN:-matrix.home.${OPENSME_DOMAIN:-opensme.graphwiz.ai}}',
        "new": 'TUWUNEL_SERVER_NAME: ${DOMAIN:-matrix.home.${OPENSME_DOMAIN:-opensme.graphwiz.ai}}',
        "check": "tests/00-static/check_interop.py",
        "why": "§7 — the homeserver's public identity must come from the ONE "
               "domain knob; ${DOMAIN} was precisely the 2026-10-16 desync that "
               "bounced Element to an unroutable host",
    },
    {
        "name": "slo-portal-csp-xreq",
        "file": "portal/web/src/middleware.ts",
        "old": "request: {",
        "new": "requestX: {",
        "check": "tests/00-static/check_oidc.py",
        "why": "R21 — Next's parseRequestHeaders only reads req.headers; without "
              "the CSP in the REQUEST headers the nonce never tags the inline "
              "bootstrap scripts and dynamic pages stay blank",
    },
    {
        "name": "slo-loggedout-dynamic",
        "file": "portal/web/src/app/logged-out/page.tsx",
        "old": "force-dynamic",
        "new": "force-dynamic_STRIPPED",
        "check": "tests/00-static/check_oidc.py",
        "why": "R21 — a static prerender has no per-request nonce at build time, "
              "so the nonce-CSP blocks every inline script and the R20 gallery "
              "landing would render blank",
    },
    {
        "name": "intercom-bridge-slot-share",
        "file": "portal/web/src/lib/bridge.ts",
        "old": '"share.open": ShareOpenProvider;',
        "new": '"share_open_MUT": ShareOpenProvider;',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-intercom — a renamed slot detaches every consumer; the "
              "guard must flag the missing documented slot in the contract",
    },
    {
        "name": "intercom-bridge-slot-cloud",
        "file": "portal/web/src/lib/bridge.ts",
        "old": '"cloud.pick": CloudPickProvider;',
        "new": '"cloud_pick_MUT": CloudPickProvider;',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-intercom — the shared cloud-pick slot is the attachment "
              "contract; renaming it silently orphans the picker consumers",
    },
    {
        "name": "intercom-bridge-shell-tab",
        "file": "portal/web/src/components/PortalShell.tsx",
        "old": 'setTab("notizen");',
        "new": 'setTab("dienste");',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-intercom — the share.open handler must land the visitor in "
              "the notes tab; switching elsewhere hides the prefilled composer",
    },
    {
        "name": "intercom-bridge-feed-share",
        "file": "portal/web/src/components/FeedColumn.tsx",
        "old": 'useSlot("share.open")',
        "new": 'useSlot("share_open_MUT")',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-intercom — a detached feed share source breaks the share "
              "path; the guard must flag the missing feed affordance",
    },
    {
        "name": "tasks-firewall-removed",
        "file": "portal/src/main.rs",
        "old": "session::require_session,",
        "new": "session::require_session_MUT,",
        "check": "tests/00-static/check_tasks.py",
        "why": "portal-tasks — the /api/tasks routes must sit behind the session "
              "firewall; dropping require_session exposes task CRUD anonymously",
    },
    {
        "name": "tasks-cap-evicts-open",
        "file": "portal/src/tasks.rs",
        "old": "tasks.iter().position(|t| t.status == TaskStatus::Done)",
        "new": "tasks.iter().position(|t| t.status == TaskStatus::Open)",
        "check": "tests/00-static/check_tasks.py",
        "why": "portal-tasks — the cap must evict the oldest DONE task; evicting "
              "OPEN tasks would silently delete unfinished work",
    },
    {
        "name": "tasks-author-client-supplied",
        "file": "portal/src/tasks.rs",
        "old": "pub struct TaskCreate {\n    pub title: String,",
        "new": "pub struct TaskCreate {\n    pub author: String,\n    pub title: String,",
        "check": "tests/00-static/check_tasks.py",
        "why": "portal-tasks — the author must be stamped from the session server-"
              "side; a client-supplied author field enables forged attribution",
    },
    {
        "name": "tasks-status-guard-removed",
        "file": "portal/src/tasks_routes.rs",
        "old": "if patch.status.is_some()\n        && !tasks::may_complete(&session.email, &session.name, &task)\n        && !is_admin(&config, &session)\n    {\n        return forbidden_tasks();\n    }",
        "new": "if patch.status.is_some() {\n        return forbidden_tasks();\n    }",
        "check": "tests/00-static/check_tasks.py",
        "why": "portal-tasks — status changes are restricted to assignee/author; "
              "dropping the may_complete guard lets anyone complete any task",
    },
    {
        "name": "tasks-bridge-slot-registry",
        "file": "portal/web/src/lib/bridge.ts",
        "old": '"task.create": TaskCreateProvider;',
        "new": '"task_create_MUT": TaskCreateProvider;',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-tasks — a renamed task.create slot detaches the drei "
              "sources; the guard must flag the missing documented slot",
    },
    {
        "name": "tasks-bridge-feed-consumer",
        "file": "portal/web/src/components/FeedColumn.tsx",
        "old": 'const taskProvider = useSlot("task.create");',
        "new": 'const taskProvider = useSlot("task_create_MUT");',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-tasks — a detached feed task source breaks 'Als Aufgabe "
              "anlegen' from feed cards; the guard must flag it",
    },
    {
        "name": "tasks-bridge-note-consumer",
        "file": "portal/web/src/components/IntercomPanel.tsx",
        "old": 'const taskProvider = useSlot("task.create");',
        "new": 'const taskProvider = useSlot("task_create_MUT");',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-tasks — a detached notes task source breaks 'Als Aufgabe "
              "anlegen' from team notes; the guard must flag it",
    },
    {
        "name": "tasks-bridge-cloud-consumer",
        "file": "portal/web/src/components/CloudFilePicker.tsx",
        "old": 'const taskProvider = useSlot("task.create");',
        "new": 'const taskProvider = useSlot("task_create_MUT");',
        "check": "tests/00-static/check_bridge.py",
        "why": "portal-tasks — a detached cloud task source breaks 'Als Aufgabe "
              "anlegen' from cloud file rows; the guard must flag it",
    },
    {
        "name": "slo-portal-csp-idp",
        "file": "portal/web/src/middleware.ts",
        "old": "process.env.IDP_URL",
        "new": "process.env.IDP_URL_STRIPPED",
        "check": "tests/00-static/check_oidc.py",
        "why": "R21 — the logout 303 hop to the IdP end-session is blocked by "
              "form-action 'self' unless the middleware allow-lists the "
              "IDP_URL origin (Chrome enforces form-action on redirects of "
              "form submissions)",
    },
    {
        "name": "oidc-client-ref",
        "file": "services/notes.yml",
        "old": "NOTES_OIDC_CLIENT_ID",
        "new": "NOTES_OIDC_CLIENT_ID_DROPPED",
        "check": "tests/00-static/check_oidc.py",
        "why": "R1 — every referenced OIDC client var needs a branch",
    },
    {
        "name": "sso-oc-hostgateway-pin",
        "file": "opencloud/opencloud.yml",
        "old": "      - \"${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}:${IDP_HOST_GATEWAY:-host-gateway}\"",
        "new": "      - \"${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}:203.0.113.10\"",
        "check": "tests/00-static/check_oidc.py",
        "why": "R4 — the ocis IdP backchannel must stay pinned to "
              "host-gateway (a hardcoded container IP dead-ends discovery)",
    },
    {
        "name": "sso-oc-autoprovision",
        "file": "opencloud/opencloud.yml",
        "old": 'PROXY_AUTOPROVISION_ACCOUNTS: "true"',
        "new": 'PROXY_AUTOPROVISION_ACCOUNTS: "false"',
        "check": "tests/00-static/check_oidc.py",
        "why": "R5 — external (Zitadel) users must stay autoprovisioned "
              "with the default role driver",
    },
    {
        "name": "sso-element-homeserver",
        "file": "services/element.yml",
        "old": 'ELEMENT_DEFAULT_SERVER_URL: "https://${MATRIX_DOMAIN:-matrix.home.${OPENSME_DOMAIN:-opensme.graphwiz.ai}}"',
        "new": 'ELEMENT_DEFAULT_SERVER_URL: "https://matrix.${OPENSME_DOMAIN:-opensme.graphwiz.ai}"\n      ELEMENT_HOMESERVER_NAME: matrix.opensme.graphwiz.ai',
        "check": "tests/00-static/check_oidc.py",
        "why": "R6 — element server_name must derive from "
              "ELEMENT_DEFAULT_SERVER_URL only (no second source)",
    },
    {
        "name": "sso-zitadel-login-service",
        "file": "idm/zitadel.yml",
        "old": "  zitadel-login:\n",
        "new": "  zitadel-login-disabled:\n",
        "check": "tests/00-static/check_oidc.py",
        "why": "R7 — the v4 login UI service must stay declared in "
              "idm/zitadel.yml",
    },
    {
        "name": "sso-oidc-app-tokentype",
        "file": "scripts/zitadel-client.sh",
        "old": '     accessTokenType: $tokentype,\n     responseTypes: ["OIDC_RESPONSE_TYPE_CODE"],',
        "new": '     accessTokenType: "OIDC_TOKEN_TYPE_OPAQUE",\n     responseTypes: ["OIDC_RESPONSE_TYPE_CODE"],',
        "check": "tests/00-static/check_oidc.py",
        "why": "R8 — the OIDC app must be registered with JWT access "
              "tokens; Zitadel's OPAQUE default is rejected by every "
              "JWKS-validating backend (ocis: 'invalid number of segments')",
    },
    {
        "name": "notify-digest-per-alert-mail-restored",
        "file": "scripts/suite-monitor.sh",
        "old": '        spool_alert "$key" "ALERT" "$msg"\n'
               '        log "ALERT spooled for the daily digest (per-alert mail '
               'suppressed): $key"\n'
               '        return\n',
        "new": '        log "ALERT spooled for the daily digest"\n',
        "check": "tests/00-static/check_notify_digest.py",
        "why": "P3-5 — dropping the return in the DIGEST_MODE branch falls "
               "through to the per-alert `mail` pipe: one mail per failing "
               "check per run again (a mail storm exactly when the fleet is "
               "unhealthy) on top of the digest, so the check's suppression "
               "proof (DIGEST_MODE=1 must send NO individual alert mail) "
               "must go red",
    },
    {
        "name": "suite-c3-event-store-regression",
        "file": "scripts/suite-monitor.sh",
        "old": 'JWT_APPS="${MONITOR_JWT_APPS:-${OC_OIDC_CLIENT_ID:-}}"',
        "new": 'JWT_APPS="${MONITOR_JWT_APPS:-${OC_OIDC_CLIENT_ID:-}}"\n'
               '    events=$(curl -sk -X POST "$IDP/admin/v1/events/_search" -d "{}")',
        "check": "tests/00-static/check_monitoring.py",
        "why": "M2 — the C3 guard must read oidcConfig.accessTokenType from "
              "the LIVE app config (apps/_search). The former admin "
              "event-store query false-failed a healthy fleet for a day "
              "(openedusuite.org 2026-11-19..20): this Zitadel version "
              "silently ignores the query's aggregate filters, so login "
              "churn scrolled the oidc_config event out of the window. "
              "Reinstating the events/_search query must fail Layer 0.",
    },
    {
        "name": "suite-c5-edge-latency",
        "file": "scripts/suite-monitor.sh",
        "old": 'slow=$(docker logs traefik --since "$since" 2>&1 \\\n    | grep -E \'"cloud-.*@file"\' \\',
        "new": 'slow=$(docker logs opensme-opencloud --since "$since" 2>&1 \\\n    | grep "access-log" \\\n    | grep -oE \'duration=[0-9.]+\' | head -5) \\',
        "check": "tests/00-static/check_monitoring.py",
        "why": "M9 — OpenCloud access-log durations report the AGE OF THE "
              "UPSTREAM TCP CONNECTION (Traefik keep-alive pool), not "
              "request latency (2026-11-18 phantom-alert incident: client "
              "0.03-0.35 s vs logged 7.4-53.6 s); the suite monitor must "
              "scan the Traefik edge log",
    },
    {
        "name": "sso-notes-dialer-pin",
        "file": "services/notes.yml",
        "old": "    extra_hosts:\n      - \"${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}:${IDP_HOST_GATEWAY:-host-gateway}\"",
        "new": "    # extra_hosts pin removed (mutation)",
        "check": "tests/00-static/check_oidc.py",
        "why": "R10 — a server-side IdP dialer without the host-gateway pin "
              "dies when a network alias shadows the public FQDN with the "
              "zitadel container IP (connection refused on :443; notes SSO "
              "outage 2026-11-13)",
    },
    {
        "name": "sso-notes-jwks-path",
        "file": "services/notes.yml",
        "old": 'OIDC_OP_JWKS_ENDPOINT: "https://${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}/oauth/v2/keys"',
        "new": 'OIDC_OP_JWKS_ENDPOINT: "https://${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}/.well-known/openid-configuration/jwks"',
        "check": "tests/00-static/check_oidc.py",
        "why": "R11 — Zitadel does not implement the OpenID-Connect-"
              "conventional JWKS path (404 → token validation 500s "
              "mid-login); only /oauth/v2/keys is real",
    },
    {
        "name": "sso-zitadel-alias-shadow",
        "file": "idm/zitadel.yml",
        "old": "        aliases:\n          - auth.opensme.local",
        "new": "        aliases:\n          - ${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}",
        "check": "tests/00-static/check_oidc.py",
        "why": "R12 — aliasing the PUBLIC IdP hostname makes docker's "
              "embedded DNS shadow it inside every container with the "
              "zitadel container IP (plain :8080 only) — connection "
              "refused on every server-side OIDC call (notes SSO outage "
              "2026-11-13)",
    },
    {
        "name": "webmail-sso-pin-broken",
        "file": "mail/stalwart.yml",
        "old": '      - "${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}:host-gateway"',
        "new": '      - "${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}:203.0.113.10"',
        "check": "tests/00-static/check_webmail_sso.py",
        "why": "W3 — a hardcoded test-IP IdP pin dead-ends the https :443 "
              "OIDC-discovery hop (only the host-gateway pin reaches the "
              "published edge in every topology)",
    },
    {
        "name": "webmail-sso-pin-dropped",
        "file": "mail/stalwart.yml",
        "old": '    extra_hosts:\n      - "${ZITADEL_DOMAIN:-auth.opensme.graphwiz.ai}:host-gateway"\n',
        "new": "",
        "check": "tests/00-static/check_webmail_sso.py",
        "why": "W3 — without the host-gateway pin Docker DNS can resolve "
              "the IdP name to the zitadel container (no 443 listener): "
              "Stalwart 1.x discovery dies, every XOAUTH2 login 401s "
              "(CI mail-profile 2026-12-01)",
    },
    {
        "name": "webmail-sso-directory-dropped",
        "file": "mail/stalwart/provision.sh",
        "old": '\\"@type\\":\\"Oidc\\"',
        "new": '\\"@type\\":\\"Ldap\\"',
        "check": "tests/00-static/check_webmail_sso.py",
        "why": "W1 — stalwart's directory must stay Oidc so "
              "XOAUTH2 webmail logins validate against Zitadel's userinfo "
              "endpoint (an internal directory refuses every SSO login)",
    },
    {
        "name": "webmail-sso-issuer-downgraded-to-plain-http",
        "file": "mail/stalwart/provision.sh",
        "old": '\\"issuerUrl\\":\\"https://${IDP}\\"',
        "new": '\\"issuerUrl\\":\\"http://${IDP}:8081\\"',
        "check": "tests/00-static/check_webmail_sso.py",
        "why": "W2 — Stalwart 1.x does OIDC discovery from issuerUrl and "
              "rejects an issuer that differs from the discovery document; "
              "the v0.x plain-HTTP :8081 direct hop breaks XOAUTH2 (401 "
              "challenge body on every SSO submission, CI 2026-12-01)",
    },
    {
        "name": "webmail-sso-directory-not-activated",
        "file": "mail/stalwart/provision.sh",
        "old": 'update\\":{\\"singleton\\":{\\"directoryId\\"',
        "new": 'create\\":{\\"singleton\\":{\\"directoryId\\"',
        "check": "tests/00-static/check_webmail_sso.py",
        "why": "W6 — without the x:Authentication singleton the community "
              "build authenticates against the internal directory and every "
              "webmail XOAUTH2 login 401s (CI mail-profile 2026-12-01)",
    },
    {
        "name": "webmail-sso-issuer-override-dropped",
        "file": "idm/zitadel.yml",
        "old": '      - "traefik.http.middlewares.zitadel-idp-host.headers.customrequestheaders.X-Forwarded-Proto=https"\n',
        "new": "",
        "check": "tests/00-static/check_webmail_sso.py",
        "why": "W5 — the idpplain hop must override X-Forwarded-Proto/Port or "
              "Zitadel derives the wrong issuer at userinfo (SMTP 535 "
              "'issuer does not match' on XOAUTH2 submission)",
    },
    {
        "name": "env-completeness",
        "file": ".env.example",
        "old": "REDIS_PASSWORD=CHANGEME_redis",
        "new": "REDIS_PASSWORD_DROPPED=",
        "check": "tests/00-static/check_env.py",
        "why": "env completeness — every referenced var must stay in .env.example",
    },
    {
        "name": "tiles-routed-exclusion",
        "file": "contracts/tiles.yml",
        "old": "    router: notesapp\n",
        "new": "    # DELETED notesapp router link (mutation)\n",
        "check": "tests/00-static/check_tiles.py",
        "why": "tiles catalog — the notes tile's notesapp router link must stay",
    },
    {
        "name": "netns-extra-hosts-conflict",
        "file": "mail/sogo6.yml",
        "old": '    network_mode: "service:stalwart"\n    # Restart discipline: passengers are only networked while the OWNER netns',
        "new": '    network_mode: "service:stalwart"\n    extra_hosts: ["issuer:192.0.2.1"]\n    # Restart discipline: passengers are only networked while the OWNER netns',
        "check": "tests/00-static/check_netns_discipline.py",
        "why": "R2 — extra_hosts on a network_mode service aborts container "
              "create at the daemon (seen live 2026-12-10); sogo6-redis is a "
              "passenger of stalwart since the BND-04 mail-plane merge",
    },
    {
        "name": "netns-passenger-alias-loss",
        "file": "mail/stalwart.yml",
        "old": '          - sogo6-server\n',
        "new": '          # alias deleted (mutation)\n',
        "check": "tests/00-static/check_netns_discipline.py",
        "why": "R3 — dropping an owner alias silently breaks DNS for "
              "referenced passenger names (sogo6/redis outage class); "
              "stalwart's endpoint carries the sogo6-server alias since the "
              "BND-04 merge (intercom-broker dials it at :5000)",
    },
    {
        "name": "coverage-runner-wiring",
        "file": "tests/run.py",
        "old": '"Test-suite coverage (no dead checks)", "tests/00-static/check_suite_coverage.py"',
        "new": '"Test-suite coverage (no dead checks)", "tests/00-static/check_suite_coverage_removed.py"',
        "check": "tests/00-static/check_suite_coverage.py",
        "why": "coverage guard — check_suite_coverage must stay wired",
    },
    {
        "name": "interop-idm-swap",
        "file": "contracts/interop.yml",
        "old": "idm_services: [zitadel, casdoor]",
        "new": "idm_services: [keycloak]",
        "check": "tests/00-static/check_interop.py",
        "why": "§1 — every declared IdM needs its idm/<name>.yml swap point",
    },
    {
        "name": "agent-one-shot",
        "file": "monitoring/dev-agent.yml",
        "old": '    restart: "no"',
        "new": '    restart: "always"',
        "check": "tests/00-static/check_agent.py",
        "why": "dev-maintenance-bot overlay — the acting agent must stay "
              "one-shot (restart: 'no'), not a long-running daemon",
    },
    {
        "name": "artifacts-ignore-backups",
        "file": ".gitignore",
        "old": "backups/",
        "new": "backups_dropped/",
        "check": "tests/00-static/check_artifacts.py",
        "why": "committed-artifact hygiene — the backups/ ignore rule must "
              "stay so `git add -A` cannot commit runtime dumps",
    },
    {
        "name": "backup-known-volumes",
        "file": "scripts/backup.sh",
        "old": "  camunda-data",
        "new": "  # camunda-data REMOVED (mutation)",
        "check": "tests/00-static/check_backup.py",
        "why": "backup drift guard — every stateful fragment volume must stay "
              "in backup.sh's KNOWN_VOLUMES",
    },
    {
        "name": "agent-state-in-backup",
        "file": "scripts/backup.sh",
        "old": "dev-maintenance-bot-state ",
        "new": "# VOLUME_REMOVED ",
        "check": "tests/00-static/check_agent.py",
        "why": "AH2 durability — every write-mode agent's state volume must "
              "remain in scripts/backup.sh",
    },
    {
        "name": "dev-agent-scrub-prompt-bypassed",
        "file": "monitoring/nix/dev-agent-files/dev_agent.py",
        "old": "    logs_str = scrub(logs[-2000:]) if logs else \"(no logs available)\"",
        "new": "    logs_str = logs[-2000:] if logs else \"(no logs available)\"  # BROKEN: raw logs to the LLM",
        "check": "tests/00-static/check_agent.py",
        "why": "T-444 secret scrubbing: a prompt path that bypasses scrub() "
              "re-exposes container-log secrets (credential key=value pairs, "
              "bearer tokens, URL userinfo, JWTs, private IPs, internal "
              "hostnames) to whichever LLM backend is configured; the Go bot "
              "anonymizes, so the python observer's prompt choke point must "
              "stay pinned to scrub()",
    },
    {
        "name": "dev-agent-warmup-timeout-reverted",
        "file": "monitoring/nix/dev-agent-files/dev_agent.py",
        "old": '        reply = call_llm("Hello", timeout=WARMUP_TIMEOUT)',
        "new": '        reply = call_llm("Hello", timeout=OLLAMA_TIMEOUT)  # BROKEN: warmup back on the 180s request budget',
        "check": "tests/00-static/check_agent.py",
        "why": "T-445 warmup budget: putting the startup warmup back on the "
              "180s OLLAMA_TIMEOUT request budget lets a cold LLM backend "
              "hold startup_complete hostage past the compose healthcheck's "
              "60s start-period, so every slow boot flaps the container to "
              "'unhealthy' (the DA-1 F3 / follow-up-2 failure mode) while "
              "the agent is merely starting up",
    },
    {
        "name": "dev-agent-state-volume-hardcoded",
        "file": "tests/03-smoke/check_dev_agent.sh",
        "old": '  STATE_VOL="${COMPOSE_PROJECT_NAME:-opensme-compose}_dev-maintenance-bot-state"',
        "new": '  STATE_VOL="opensme_dev-maintenance-bot-state"  # BROKEN: docker run -v auto-creates an empty volume',
        "check": "tests/00-static/check_agent.py",
        "why": "T-446 state-volume resolution: re-hardcoding the unprefixed "
              "name makes `docker run -v` silently auto-create a throwaway "
              "EMPTY volume, so the smoke check passes while reading none of "
              "the bot's persisted state. A renamed or missing volume is "
              "masked by the auto-created empty one instead of being caught",
    },
    {
        "name": "restore-applies-postgres",
        "file": "scripts/restore.sh",
        "old": 'gunzip -c "$ACTUAL_FILE"',
        "new": 'gunzip -c "$ACTUAL_FILE_MISSING"',
        "check": "tests/00-static/check_backup_restore.py",
        "why": "backup/restore round-trip — restore.sh must APPLY the "
              "postgres_ artifact, not merely mention it",
    },
    {
        "name": "restore-drill-allows-production",
        "file": "scripts/restore-drill.sh",
        "old": '[ "$DRILL_PROJECT" = "$PRODUCTION_PROJECT" ]',
        "new": '[ "$DRILL_PROJECT" = "__never_production__" ]',
        "check": "tests/00-static/check_restore_drill.py",
        "why": "P6 restore drill — a drill that CAN take the production "
              "Compose project name (opensme-compose) is a monthly safety "
              "exercise that can become the disaster itself: the scratch "
              "guard must refuse production unconditionally",
    },
    {
        "name": "gdpr-erase-row-check-disabled",
        "file": "scripts/gdpr-erase.py",
        "old": "ABORT_ON_REMAINING_ROWS = True",
        "new": "ABORT_ON_REMAINING_ROWS = False  # BROKEN: erase sails past leftover rows",
        "check": "tests/00-static/check_gdpr_erase.py",
        "why": "the P6 GDPR gate: the postgres row-count check is the "
              "Art. 17 fail-closed gate — an erase that sails on into "
              "paperless/opencloud while fleet rows still reference the "
              "subject leaves them HALF-ERASED (identity gone, data "
              "left), the worst possible Art. 17 outcome; the "
              "aborts-before-content-systems assertion in "
              "check_gdpr_erase.py must go red",
    },
    {
        "name": "export-stepup-prompt-params-dropped",
        "file": "export-service/app.py",
        "old": '    params["prompt"] = "login"\n    params["max_age"] = "0"',
        "new": '    params["prompt"] = "none"\n    params["max_age"] = "3600"',
        "check": "tests/00-static/check_export_service.py",
        "why": "the self-service GDPR export gate (Art. 15/20): the "
              "download step-up must force a FRESH Zitadel login "
              "(prompt=login and max_age=0) so an existing portal session "
              "is never enough to fetch an archive and no token is minted "
              "without a new authorization-code round trip; softening the "
              "prompt parameters turns re-authentication into session "
              "reuse, so the step-up URL assertions and the "
              "no-token-without-fresh-login assertion in "
              "check_export_service.py must go red",
    },
    {
        "name": "ci-stack-jobs-concurrency-group-dropped",
        "file": ".github/workflows/mailcow.yml",
        "old": "    concurrency:\n      group: docker-e2e-${{ github.ref }}\n      cancel-in-progress: false\n",
        "new": "",
        "check": "tests/00-static/check_ci_host_ports.py",
        "why": "the mailcow and ci.yml stack journeys each publish host :443 "
              "for their edge Traefik and hosted runners DO pack jobs onto one "
              "VM (2026-12-30: the SSO and mail jobs both died within five "
              "seconds of each other). The shared ref-scoped concurrency group "
              "is what serializes them, so dropping it must turn "
              "check_ci_host_ports.py red",
    },
    {
        "name": "ci-host-port-preflight-softened",
        "file": ".github/workflows/mailcow.yml",
        "old": "            echo \"::error:::443 is still bound after cleanup\"\n            ss -ltnp 2>/dev/null | grep ':443 ' || true\n            exit 1\n",
        "new": "            echo \"::warning:::443 still bound; hoping the boot wins the race\"\n",
        "check": "tests/00-static/check_ci_host_ports.py",
        "why": "every CI job that boots a Compose stack publishes host :443 "
              "for its edge Traefik; a leftover stack from an earlier job on "
              "the same runner makes the boot die with 'address already in "
              "use' (or drops the new routers with 'hsts@file does not "
              "exist'). The pre-flight must also FAIL when the port cannot "
              "be freed: a silent continue only moves the collision into "
              "the boot, so softening it must turn check_ci_host_ports.py red",
    },
    {
        "name": "cloud-bridge-shared-root-restored",
        "file": "portal/src/cloud_routes.rs",
        "old": "    if cloud::bridge_shared_root(|key| std::env::var(key).ok()) {\n        return Some(base.clone());\n    }",
        "new": "    return Some(base.clone());",
        "check": "tests/00-static/check_cloud_bridge.py",
        "why": "the portal cloud bridge must scope every request into the "
              "caller's own per-user namespace: the shared-root mode is an "
              "explicit, warned-about migration escape hatch. Returning the "
              "unscoped client unconditionally hands every signed-in user "
              "the whole service-account tree through /api/cloud/* and "
              "/files, so the scoping assertions in check_cloud_bridge.py "
              "must go red",
    },
    {
        "name": "cloud-bridge-namespace-fallback-to-root",
        "file": "portal/src/cloud.rs",
        "old": "        let ns = validate_namespace(namespace)?;",
        "new": "        let ns = validate_namespace(namespace).unwrap_or_default();",
        "check": "tests/00-static/check_cloud_bridge.py",
        "why": "an invalid namespace must be an ERROR, never a silent fallback "
              "to the unscoped DAV root: falling back would let a malformed or "
              "hostile namespace resolve to the shared account root, which is "
              "exactly the cross-user exposure the tenancy work removed",
    },
    {
        "name": "export-service-activation-gate-dropped",
        "file": "export-service/app.py",
        "old": '            self._json(503, not_activated_body(state["env"]))\n\n        def do_HEAD',
        "new": '            self._json(200, {"error": "activated"}); return\n\n        def do_HEAD',
        "check": "tests/00-static/check_export_service.py",
        "why": "the deployable HTTP shell must stay INERT until the OIDC "
              "login round trip and the source collectors exist: every "
              "non-healthz path answers 503 not-activated. Answering 200 "
              "would advertise a self-service export endpoint that cannot "
              "authenticate anyone and cannot collect anything, so the "
              "served-503 and no-route-claim assertions in "
              "check_export_service.py must go red",
    },
    {
        "name": "export-service-healthz-config-leak",
        "file": "export-service/app.py",
        "old": '        "missing": state["missing"],\n        "activated": state["activated"],',
        "new": '        "missing": state["missing"],\n        "values": dict(env or {}),\n        "activated": state["activated"],',
        "check": "tests/00-static/check_export_service.py",
        "why": "the liveness probe is unauthenticated by definition: it may "
              "report WHICH configuration names are missing, never a value. "
              "Echoing the environment would publish the OIDC client secret, "
              "the session secret and the download HMAC key on /healthz, so "
              "the no-configuration-value assertions must go red",
    },
    {
        "name": "export-download-token-single-use-dropped",
        "file": "export-service/app.py",
        "old": "    used_set.add(digest)",
        "new": "    pass  # BROKEN: single-use accounting dropped",
        "check": "tests/00-static/check_export_service.py",
        "why": "the self-service GDPR export gate (Art. 15/20): the "
              "one-time download token is single-use by contract — the "
              "used-set mutation is what makes a second presentation "
              "fail, so dropping it turns a one-time link into a "
              "reusable, forwardable URL to the whole personal-data "
              "archive; the reuse-rejected, used-set-mutated and "
              "second-consume-is-403 assertions in "
              "check_export_service.py must go red",
    },
    {
        "name": "export-oauth-state-not-verified",
        "file": "export-service/app.py",
        "old": '            if not state_matches(state_cookie, params.get("state", "")):',
        "new": '            if False:  # BROKEN: OAuth state comparison skipped',
        "check": "tests/00-static/check_export_service.py",
        "why": "the OIDC login round trip behind EXPORT_SELF_SERVICE_ENABLED: "
              "the callback must refuse any authorize redirect whose "
              "echoed state does not equal the HttpOnly state cookie this "
              "service set on /login. Skipping the comparison is login "
              "CSRF / session fixation: an attacker who can get the "
              "victim's browser to hit /callback with the attacker's own "
              "code (a crafted link, an embedded image, a cross-site "
              "form) mints a session the victim never asked for and "
              "binds them into the attacker's flow, and the same skip "
              "lets a download step-up state be replayed for a job it "
              "was never minted for. The tampered-state-400, "
              "no-session-on-rejection and missing-state-400 assertions "
              "in check_export_service.py must go red",
    },
    {
        "name": "export-session-signature-not-verified",
        "file": "export-service/app.py",
        "old": "    if not hmac.compare_digest(expected, tag):\n        return None",
        "new": "    if False:  # BROKEN: session HMAC verification skipped\n        return None",
        "check": "tests/00-static/check_export_service.py",
        "why": "the stateless export session cookie is only as strong as "
              "its HMAC-SHA256 tag under EXPORT_SESSION_SECRET: skipping "
              "the constant-time tag comparison is session forgery, "
              "because the payload is attacker-writable base64 JSON. "
              "Anyone who flips the tag (or mints a cookie under a "
              "guessable secret, e.g. after rotation) becomes any sub "
              "they like and can request, read and download that "
              "person's whole Art. 15 archive. The forged-cookie-401, "
              "wrong-secret-401 and verify_session-rejects-tamper "
              "assertions in check_export_service.py must go red",
    },
    {
        "name": "secret-rotation-dry-run-calls-api",
        "file": "scripts/rotate-client-secret.py",
        "old": "OFFLINE_DRY_RUN = True",
        "new": "OFFLINE_DRY_RUN = False  # BROKEN: the offline plan resolves over the wire",
        "check": "tests/00-static/check_secret_rotation.py",
        "why": "the P6 rotation gate: the --dry-run plan must be a PURE "
              "function of its input — an 'offline' plan that resolves "
              "the client over the wire is not offline (it dials the "
              "IdP, logs the query, and can hang the rotation cron); "
              "the poisoned-seam dry-run journey in "
              "check_secret_rotation.py must go red",
    },
    {
        "name": "bpmn-ai-boundary-event",
        "file": "bootstrap/bpmn/invoice-approval.bpmn",
        "old": '<boundaryEvent id="ai-categorize-error"',
        "new": '<!-- boundaryEvent id="ai-categorize-error" DISABLED -->',
        "check": "tests/00-static/check_bpmn_compensation.py",
        "why": "AF2: BPMN AI ServiceTasks must have boundaryEvent compensation handlers",
    },
    {
        "name": "outbound-secrets-regex",
        "file": "tests/06-security/llm_outbound.py",
        "old": 'r"(?:password|passwd',
        "new": 'r"(?:NEVER_MATCH',
        "check": "tests/00-static/check_outbound_patterns.py",
        "why": "AE1: the outbound-payload catalog must still detect secrets; "
              "weakening a pattern must fail check_outbound_patterns.py"
    },
    {
        "name": "boot-core-image-pinned",
        "file": "docker-compose.yml",
        "old": "image: ${TRAEFIK_IMAGE:-traefik:v3.7.13}",
        "new": "image: traefik:latest",
        "check": "tests/00-static/check_boot.py",
        "why": "boot contracts — core services must stay pinned (a bare "
              ":latest silently changes the boot/config model)",
    },
    {
        "name": "owned-local-build-namespace",
        "file": "services/paperless.yml",
        "old": "image: ${PAPERLESS_NGX_IMAGE:-ghcr.io/tobias-weiss-ai-xr/opensme-compose/paperless-ngx:3.6.2-oidc}",
        "new": "image: ${PAPERLESS_NGX_IMAGE:-opensme/paperless-ngx:3.6.2-oidc}",
        "check": "tests/00-static/check_monitoring.py",
        "why": "M11 — repo-built images must default to owned versioned "
              "refs (a local tag is unpullable by deploys and keeps the "
              "owned-CRITICAL gate blind to an image this repo builds)",
    },
    {
        "name": "bootstrap-history-ttl",
        "file": "bootstrap/bpmn/invoice-approval.bpmn",
        "old": 'operaton:historyTimeToLive="P180D"',
        "new": 'operaton:historyTimeToLive=""',
        "check": "tests/00-static/check_bootstrap.py",
        "why": "seed BPMN — every Operaton process needs a history TTL "
              "(ENGINE-12018, deploy would be rejected)",
    },
    {
        "name": "bpmn-ai-compensation",
        "file": "bootstrap/bpmn/invoice-approval.bpmn",
        "old": 'attachedToRef="ai-categorize"',
        "new": 'attachedToRef="invoice-received"',
        "check": "tests/00-static/check_bpmn_compensation.py",
        "why": "seed BPMN — an AI ServiceTask without an attached boundary "
              "event loses its compensation path (Epic AF: AI failure must "
              "fall back to human review, not block the process)",
    },
    {
        "name": "mail-backend-default",
        "file": ".env.example",
        "old": "MAIL_BACKEND=stalwart",
        "new": "MAIL_BACKEND=mailcow",
        "check": "tests/00-static/check_mail_backend.py",
        "why": "mail backend XOR — .env.example must keep stalwart as the "
              "default switch",
    },
    {
        "name": "perf-digest-pin-doc",
        "file": ".env.example",
        "old": "TRAEFIK_IMAGE_DIGEST",
        "new": "TRAEFIK_IMAGE_PIN_DROPPED",
        "check": "tests/00-static/check_perf.py",
        "why": "perf budgets — .env.example must keep the digest-pin vars "
              "documented for pinned images",
    },
    {
        "name": "notes-broker-env-name",
        "file": "services/notes.yml",
        "old": "DJANGO_CELERY_BROKER_URL: redis://:${REDIS_PASSWORD:?REDIS_PASSWORD must be set in .env}@redis:6379/0",
        "new": "CELERY_BROKER_URL: redis://:${REDIS_PASSWORD:?REDIS_PASSWORD must be set in .env}@redis:6379/0",
        "check": "tests/00-static/check_notes_broker.py",
        "why": "notes celery broker — the DJANGO_ prefix is mandatory "
              "(django-configurations ignores the bare name); renaming it "
              "must fail check_notes_broker.py",
    },
    {
        "name": "env-quote-brand-printf",
        "file": "scripts/brand.sh",
        "old": "printf '%s=\"%s\"\\n' \"$key\" \"$val\"",
        "new": "printf '%s=%s\\n' \"$key\" \"$val\"",
        "check": "tests/00-static/check_env_quote.py",
        "why": "env-quote hardening — brand.sh must emit double-quoted env "
              "values; the unquoted PORTAL_TAGLINE emission made `source "
              ".env` assign PORTAL_TAGLINE=open and EXECUTE the word "
              "`Source` ('Source: command not found' aborted calendar-setup)",
    },
    {
        "name": "cloud-mkdir-publish-removed",
        "file": "portal/src/cloud_routes.rs",
        "old": '                    "cloud.mkdir",',
        "new": '                    "cloud.mkdir-removed",',
        "check": "tests/00-static/check_event_producers.py",
        "why": "event-producers — removing the cloud.mkdir publish must fail "
               "the Layer-0 producer pin",
    },
    {
        "name": "broadcast-inline-fanout-restored",
        "file": "portal/web/src/app/api/broadcast/route.ts",
        "old": "  const queued = await forwardToBackend({",
        "new": "  const queuedx = await fanoutBroadcast(text);\n"
               "  const queued = await forwardToBackend({",
        "check": "tests/00-static/check_broadcast_consumer.py",
        "why": "broadcast-consumer — calling fanout inline instead of queuing "
               "broadcast.requested must fail the Layer-0 guard",
    },
    {
        "name": "mailcow-broadcast-host-restored-to-stalwart",
        "file": "portal/web/src/lib/broadcast.ts",
        "old": 'env.MAIL_BACKEND === "mailcow" ? "postfix-mailcow" : "stalwart"',
        "new": '"stalwart"',
        "check": "tests/00-static/check_broadcast_consumer.py",
        "why": "broadcast-consumer — the mailcow broadcast leg must resolve "
               "postfix-mailcow when MAIL_BACKEND=mailcow",
    },
    {
        "name": "polls-vote-publish-removed",
        "file": "portal/src/polls_routes.rs",
        "old": '                    "poll.voted",',
        "new": '                    "poll.voted-removed",',
        "check": "tests/00-static/check_polls_events.py",
        "why": "polls-events — removing the poll.voted publish must fail "
               "the Layer-0 guard",
    },
    {
        "name": "camunda-rest-block-service-removed",
        "file": "services/camunda.yml",
        "old": '"traefik.http.routers.camunda-rest-block.service=noop@internal"',
        "new": '"traefik.http.routers.camunda-rest-block.service=camunda"',
        "check": "tests/00-static/check_engine_rest_guard.py",
        "why": "engine-rest-guard — restoring the camunda service would expose "
               "the unauthenticated REST API on the public host",
    },
    {
        "name": "teaser-poster-path-removed",
        "file": "portal/web/src/components/TeaserVideo.tsx",
        "old": 'poster="/teaser/poster.jpg"',
        "new": 'poster="/teaser/poster-missing.jpg"',
        "check": "tests/00-static/check_teaser.py",
        "why": "teaser — pointing the video at a missing poster must fail Layer 0",
    },
    {
        "name": "docmaker-cta-href-removed",
        "file": "portal/web/src/components/DocmakerSection.tsx",
        "old": 'href="/api/auth/login"',
        "new": 'href="/api/auth/login-broken"',
        "check": "tests/00-static/check_docmaker_section.py",
        "why": "docmakerAI — a broken CTA href must fail Layer 0",
    },
    {
        "name": "website-feed-empty-state-removed",
        "file": "portal/web/src/components/FeedColumn.tsx",
        "old": "title={COPY.feedEmpty}",
        "new": "title={COPY.feedEmptyX}",
        "check": "tests/00-static/check_website_polish.py",
        "why": "website polish — removing the shared empty-state copy must fail Layer 0",
    },
    {
        "name": "events-sse-compression-exclusion",
        "file": "docker-compose.yml",
        "old": "traefik.http.middlewares.compress.compress.excludedContentTypes=text/event-stream",
        "new": "traefik.http.middlewares.compress.compress.excludedContentTypes=application/json",
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — Traefik must not compress text/event-stream; "
               "buffering/compressing SSE hides frame boundaries from "
               "EventSource and stalls live intercom/task updates",
    },
    {
        "name": "gateway-session-verification-removed",
        "file": "gateway/src/main.rs",
        "old": "    let Some(s) = session::verify_session(&state.secret, &token) else {",
        "new": "    let Some(s) = session::verify_sessionx(&state.secret, &token) else {",
        "check": "tests/00-static/check_events_gateway.py",
        "why": "events-gateway — an unverified /api/events stream must fail Layer 0",
    },
    {
        "name": "sse-resume-cursor-broken",
        "file": "portal/src/events.rs",
        "old": 'redis::cmd("XREVRANGE")',
        "new": 'redis::cmd("XRANGE")',
        "check": "tests/00-static/check_event_sync.py",
        "why": "event-sync — inverting the newest-entry peek silently drops resume cursors",
    },
    {
        "name": "events-task-delete-recipients-dropped",
        "file": "portal/src/tasks_routes.rs",
        "old": "events::Visibility::Recipients(recipients_for_task(&task, &session.sub)),",
        "new": "events::Visibility::Recipients(vec![]),",
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — the production task.deleted publish must "
               "compute recipients server-side from the task; dropping that "
               "call leaves the publish with no recipient scope and the E4 "
               "pin must catch it",
    },
    {
        "name": "events-reader-sleep-stall",
        "file": "portal/src/events.rs",
        "old": '            if tx.send(Ok(": keep-alive\\n\\n".into())).await.is_err() {\n'
               '                return;\n'
               '            }\n',
        "new": '            if tx.send(Ok(": keep-alive\\n\\n".into())).await.is_err() {\n'
               '                return;\n'
               '            }\n'
               '            tokio::time::sleep(std::time::Duration::from_secs(15)).await;\n',
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — a sleep between XREAD cycles delays every "
               "published SSE event by up to 15 s; XREAD's 1 s BLOCK already "
               "throttles the loop, so E6 must flag any reintroduced sleep",
    },
    {
        "name": "events-read-errors-swallowed",
        "file": "portal/src/events.rs",
        "old": "if errors >= 3 {",
        "new": "if false {",
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — swallowing read errors keeps the HTTP stream "
               "open while no events arrive, so the browser never resumes its "
               "poller; E7 must pin error propagation",
    },
    {
        "name": "events-ready-frame-removed",
        "file": "portal/src/events.rs",
        "old": '"event: ready\\ndata: {}\\n\\n"',
        "new": '"event: nope\\ndata: {}\\n\\n"',
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — without the ready frame the client pauses "
               "polling on headers alone and can miss an event posted before "
               "XREAD starts",
    },
    {
        "name": "events-tenant-filter-dropped",
        "file": "portal/src/events.rs",
        "old": "e.tenant == viewer.tenant && e.visibility.visible_to(viewer)",
        "new": "e.visibility.visible_to(viewer)",
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — the shared stream will carry other tenants; "
               "dropping the tenant check leaks their Team events",
    },
    {
        "name": "events-cursor-sanitize-dropped",
        "file": "portal/src/events.rs",
        "old": "sanitize_cursor(last_id)",
        "new": 'last_id.unwrap_or_else(|| "$".into())',
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — a crafted Last-Event-ID must not wedge the "
               "reader in an endless XREAD error loop",
    },
    {
        "name": "events-client-pauses-on-open",
        "file": "portal/web/src/lib/useEventStream.ts",
        "old": '    es.addEventListener("ready", () => {\n'
               '      setConnected(true);\n'
               '      dispatchEvent({ id: "sse-ready", kind: SSE_READY_KIND, payload: {} });\n'
               '    });',
        "new": '    es.onopen = () => setConnected(true);',
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — onopen fires before the backend issues XREAD; "
               "pausing polling there loses events posted in the gap",
    },
    {
        "name": "events-stale-cursor-check-dropped",
        "file": "portal/src/events.rs",
        "old": "                cursor_checked = reader.ensure_cursor_live().await;\n",
        "new": "                cursor_checked = true;\n",
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — without the tail comparison a valid-but-future "
               "Last-Event-ID returns Nil forever while still emitting ready "
               "and keeping the poller paused; E7 must pin the call site",
    },
    {
        "name": "events-update-recipients-dropped",
        "file": "portal/src/tasks_routes.rs",
        "old": '                    events::Visibility::Recipients(recipients_for_task_update(\n'
               '                        &task,\n'
               '                        &t,\n'
               '                        &session.sub,\n'
               '                    )),',
        "new": '                    events::Visibility::Recipients(recipients_for_task(&t, &session.sub)),',
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — a reassignment must still notify the previous "
               "assignee; E4 must pin the pre/post-patch recipient union",
    },
    {
        "name": "events-ready-reconcile-dropped",
        "file": "portal/web/src/components/TasksPanel.tsx",
        "old": '    if (event.kind === SSE_READY_KIND) void fullLoad();',
        "new": '    if (event.kind === "never") { /* no reconcile */ }',
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — without authoritative reload on ready, a lost "
               "delete XADD leaves stale tasks after a replay; E7 must pin "
               "the panel reconciliation",
    },
    {
        "name": "events-intercom-ready-reconcile-dropped",
        "file": "portal/web/src/components/IntercomPanel.tsx",
        "old": '    if (event.kind === SSE_READY_KIND) void fullLoad();',
        "new": '    if (event.kind === "never") { /* no reconcile */ }',
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — intercom notes need the same authoritative "
               "reload on ready as tasks; E7 must pin both panels",
    },
    {
        "name": "events-stale-cursor-comparison-flipped",
        "file": "portal/src/events.rs",
        "old": "        if newest < cursor {\n",
        "new": "        if newest > cursor {\n",
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — inverting the tail comparison keeps a future "
               "cursor instead of resetting it, wedgeing XREAD at Nil; E7 "
               "must pin the direction",
    },
    {
        "name": "events-ready-before-cursor-check",
        "file": "portal/src/events.rs",
        "old": "                    if !ready && cursor_checked {\n",
        "new": "                    if !ready {\n",
        "check": "tests/00-static/check_events.py",
        "why": "portal-events — announcing ready while the cursor check is "
               "still inconclusive pauses the poller on a possibly wedged "
               "cursor; E7 must pin the combined gate",
    },
    {
        "name": "intercom-broker-token-exchange-audience-wrong",
        "file": "contracts/intercom-broker.yml",
        "old": "  audience_kind: project_id",
        "new": "  audience_kind: client_id",
        "check": "tests/00-static/check_intercom_broker.py",
        "why": "intercom-broker — Zitadel token exchange must reduce to a "
               "project audience, not a Keycloak-style client audience; "
               "flipping it silently breaks app-target tokens",
    },
    {
        "name": "intercom-broker-public-router-enabled",
        "file": "contracts/intercom-broker.yml",
        "old": "  public_router: false",
        "new": "  public_router: true",
        "check": "tests/00-static/check_intercom_broker.py",
        "why": "intercom-broker — the broker must stay internal; a public "
               "router default would expose an unauthenticated app proxy",
    },
    {
        "name": "intercom-broker-client-auth-post",
        "file": "contracts/intercom-broker.yml",
        "old": "  client_auth_method: client_secret_basic",
        "new": "  client_auth_method: client_secret_post",
        "check": "tests/00-static/check_intercom_broker.py",
        "why": "intercom-broker — Zitadel token exchange reads client "
               "credentials from the Basic header; a POST-only client "
               "auth contract would fail with invalid_client",
    },
    {
        "name": "intercom-broker-mcp-auth-none",
        "file": "contracts/intercom-broker.yml",
        "old": "  auth: zitadel_bearer",
        "new": "  auth: none",
        "check": "tests/00-static/check_intercom_broker.py",
        "why": "intercom-broker — the MCP adapter must require a Zitadel "
               "bearer token; an unauthenticated MCP contract would expose "
               "app data",
    },
    {
        "name": "sbom-pin-allowlist-entry-removed",
        "file": "scripts/no-latest-allowlist.txt",
        "old": "ollama/ollama:latest | upstream publishes rolling tags",
        "new": "ollama/ollama:mutated | upstream publishes rolling tags",
        "check": "tests/00-static/check_sbom.py",
        "why": "SBOM pin gate — mutable images must be explicitly allowlisted; "
               "a missing allowlist entry must fail the gate, not silently rot",
    },
    {
        "name": "predictive-scrub-before-llm-removed",
        "file": "monitoring/nix/predictive-agent/predictive_agent/main_docker.py",
        "old": "            issue = scrub(issue)\n            context = scrub(context)",
        "new": "            issue = issue\n            context = context",
        "check": "tests/00-static/check_predictive_agent.py",
        "why": "predictive-agent T3 — removing the scrub() calls before external "
               "LLM calls would leak secrets/IPs/paths to the external backend; "
               "the gate must pin the scrub wiring",
    },
    {
        "name": "ruff-gate-blind-to-unused-import",
        "file": "pipeline/validate.py",
        "old": "import json",
        "new": "import json\nimport queue  # mutation-tooth: F401 bait",
        "check": "tests/00-static/check_ruff.py",
        "why": "ruff gate — if an unused import sails through, the production-"
               "Python lint is not actually wired (path, config or target list)",
    },
    {
        "name": "sbom-leak-internal-host-in-evidence",
        "file": "docs/sbom/fleet.cdx.json",
        "old": '"name": "openSME fleet",',
        "new": '"name": "openSME fleet home.internal.opensme.test",',
        "check": "tests/00-static/check_sbom.py",
        "why": "SBOM hygiene — internal hostnames in committed evidence must fail "
               "the gate, or the public artifact silently leaks infrastructure",
    },
    {
        "name": "sbom-vex-delta-regression",
        "file": "docs/sbom/vex-report.json",
        "old": "{\n      \"image\": \"ghcr.io/mailcow/postfix-tlspol:1.14.5\",\n      \"vulnerability\": \"CVE-2019-16224\",\n      \"package\": \"liblmdb0\",\n      \"installed\": \"0.9.31-1+b2\",\n      \"fixed\": \"\",\n      \"severity\": \"CRITICAL\"\n    }",
        "new": "{\n      \"image\": \"ghcr.io/mailcow/postfix-tlspol:1.14.5\",\n      \"vulnerability\": \"CVE-2019-16224\",\n      \"package\": \"liblmdb0\",\n      \"installed\": \"0.9.31-1+b2\",\n      \"fixed\": \"\",\n      \"severity\": \"CRITICAL\"\n    },\n    {\n      \"image\": \"ghcr.io/mailcow/postfix-tlspol:1.14.5\",\n      \"vulnerability\": \"CVE-2099-REGRESSION-TRIAGE\",\n      \"package\": \"liblmdb0\",\n      \"installed\": \"0.9.31-1+b2\",\n      \"fixed\": \"\",\n      \"severity\": \"CRITICAL\"\n    }",
        "check": "tests/00-static/check_sbom_vex_delta.py",
        "why": "VEX delta gate — a synthetic new untriaged CRITICAL in the committed "
               "report (not in the history ledger, not triaged) must fail the "
               "gate; baseline mode must not be able to hide a regression",
    },
    {
        "name": "sbom-vex-delta-live-high-regression",
        "file": "docs/sbom/vex-report.json",
        "old": "{\n      \"image\": \"ghcr.io/tobias-weiss-ai-xr/opensme-compose/intercom-broker:0.2.1\",\n      \"vulnerability\": \"CVE-2025-47273\",\n      \"package\": \"setuptools\",\n      \"installed\": \"70.3.0\",\n      \"fixed\": \"78.1.1\",\n      \"severity\": \"HIGH\"\n    }",
        "new": "{\n      \"image\": \"ghcr.io/tobias-weiss-ai-xr/opensme-compose/intercom-broker:0.2.1\",\n      \"vulnerability\": \"CVE-2025-47273\",\n      \"package\": \"setuptools\",\n      \"installed\": \"70.3.0\",\n      \"fixed\": \"78.1.1\",\n      \"severity\": \"HIGH\"\n    },\n    {\n      \"image\": \"ghcr.io/tobias-weiss-ai-xr/opensme-compose/intercom-broker:0.2.1\",\n      \"vulnerability\": \"CVE-2099-LIVE-HIGH-REGRESSION\",\n      \"package\": \"setuptools\",\n      \"installed\": \"70.3.0\",\n      \"fixed\": \"\",\n      \"severity\": \"HIGH\"\n    }",
        "check": "tests/00-static/check_sbom_vex_delta.py",
        "why": "VEX delta gate — a synthetic NEW untriaged HIGH on a LIVE-attested "
               "image (grafana/grafana:11.6.0, present in fleet-attestations.tsv) must fail "
               "the gate even in baseline mode: fleet-wide HIGH stays a warn-only "
               "backlog, but the live set is what the fleet actually runs, so a new "
               "HIGH there needs a disposition. (Non-live images must NOT trip it — "
               "that scoping is asserted by the checker's own live-set test path.) "
               "Anchor repointed 2026-12-28 from grafana/grafana:11.6.0 (retired "
               "by the nix-built grafana:13.3.1-nix-flake — its scan findings left "
               "the fresh report) to intercom-broker:0.2.1, a still-live attested "
               "image with a HIGH finding block — the anchor must be a real finding "
               "block of a still-live image."},
    {
        "name": "sbom-triage-kernel-header-justification-dropped",
        "file": "sbom-triage.json",
        "old": "      \"notes\": \"Debian linux-libc-dev 6.12.122-1 on ghcr.io/open-webui/open-webui:v0.14.3, CVE-2013-7445: the package contains kernel headers only (under /usr/include/linux, the kernel ABI for compiling) and no kernel image and no kernel module; a container runs the HOST kernel, so the vulnerable kernel code is not present in the image (component_not_present). Tranche 1 (T-449) of the strict-mode burn-down: the (image, vulnerability) pair list was derived mechanically from the scan artifacts by scripts/sbom_strict_report.py and the argument reviewed against the Debian packaging contract. Re-validate on the next base image refresh.\"",
        "new": "      \"notes\": \"\"",
        "check": "tests/00-static/check_sbom.py",
        "why": "SBOM triage discipline (T-449) - a not_affected entry with an "
               "emptied kernel-header note is an unexplained, unaudited "
               "excuse: the note is the only record of WHY the finding left the "
               "gate counter (Debian linux-libc-dev is kernel headers only, no "
               "kernel image or module in the container filesystem, and the "
               "container runs the HOST kernel). With the note gone the entry "
               "still clears the CRITICAL/HIGH finding while saying nothing, so "
               "check_sbom.py must fail instead of trusting the bare "
               "status.",
    },
    {
        "name": "secrets-lab-key-allowlist-removed",
        "file": "tests/00-static/scan_secrets.py",
        "old": '    "traefik/certs/selfsigned.key",  # lab-only, *.lab SANs, no production use',
        "new": "    # lab-key allowlist removed (mutation)",
        "check": "tests/00-static/scan_secrets.py",
        "why": "secret-scan — the only tracked private key must stay on the "
               "explicit lab-fixture allowlist; removing the allowlist entry "
               "must fail the scanner so unreviewed keys cannot be committed",
    },
    {
        "name": "portal-ai-scrub-removed",
        "file": "portal/web/src/lib/llm.ts",
        "old": '      const text = scrub(m.text?.trim() ?? "") || "(leer)";',
        "new": '      const text = m.text?.trim() ?? ""; // scrub removed (mutation)',
        "check": "tests/00-static/check_portal_ai_privacy.py",
        "why": "AI privacy — removing the transcript scrub must fail the "
               "gate, otherwise intercom content (secrets/IPs/internal "
               "hosts) reaches the LLM upstream unredacted",
    },
    {
        "name": "config-profiles-mail-host-flip",
        "file": "scripts/config_profiles.py",
        "old": 'MAIL_HOST_PREFIX = "mail."',
        "new": 'MAIL_HOST_PREFIX = "mailx."',
        "check": "tests/00-static/check_config_profiles.py",
        "why": "P1-3 onboarding — IMAP/SMTP in every client profile must stay on "
               "mail.<mail_domain>, the one hostname the fleet certificate is "
               "synced to (scripts/sync-mail-cert.py, MX in "
               "docs/mail-deliverability.md); a flipped prefix hands phones and "
               "Thunderbird a host with neither cert nor MX and the profiles "
               "silently stop working on day one",
    },
    {
        "name": "mobile-rollout-qr-download-path-flipped",
        "file": "scripts/mobile-rollout.py",
        "old": 'DOWNLOAD_PATH = "profiles"',
        "new": 'DOWNLOAD_PATH = "profilesx"  # BROKEN: QR points at a dead path',
        "check": "tests/00-static/check_mobile_profiles.py",
        "why": "P3-2 mobile first-class — every QR on the rollout sheet must encode "
               "the tenant-web download URL the portal actually serves "
               "(https://home.<sub>.<fleet>/profiles/<artifact>, DOWNLOAD_PATH); a "
               "flipped path sends every phone scan to a 404 while the sheet text "
               "still looks plausible, so the pixel-decode asserts (independent "
               "stdlib QR decoder) must go red",
    },
    {
        "name": "company-online-idempotence-guard",
        "file": "scripts/bootstrap-company.py",
        "old": "    existing = _org_by_domain(base, token, dom)  # IDEMPOTENCE GUARD: query-then-create",
        "new": "    existing = None  # mutation: idempotence guard deleted",
        "check": "tests/00-static/check_bootstrap.py",
        "why": "P1-1 --online — the org must be queried by domain BEFORE it is "
               "created (query-then-create): deleting the guard makes every "
               "rerun re-create the company org in Zitadel and the call "
               "sequence in check_bootstrap.py goes red (idempotent rerun "
               "must skip the existing org)",
    },
    {
        "name": "xoauth-sidecar-login-bridged-as-plain",
        "file": "scripts/paperless_xoauth_sidecar.py",
        "old": '                     + b" AUTHENTICATE XOAUTH2 " + b64.encode("ascii") + CRLF)',
        "new": '                     + b" AUTHENTICATE PLAIN " + b64.encode("ascii") + CRLF)',
        "check": "tests/00-static/check_xoauth_sidecar.py",
        "why": "P2-2 unblock — the whole point of the sidecar is that the "
               "client's clear-text LOGIN is answered with SASL XOAUTH2 "
               "(Stalwart's OIDC directory answers plain auth with "
               "454 4.7.0); if the rewrite stops using the XOAUTH2 mechanism "
               "the paperless inbox is dead again and the offline journey "
               "must go red",
    },
    {
        "name": "mail-auth-spf-softfail-opened-to-all",
        "file": "scripts/bootstrap-company.py",
        "old": '    parts.append("~all")',
        "new": '    parts.append("+all")  # BROKEN: SPF opens the world',
        "check": "tests/00-static/check_mail_auth.py",
        "why": "P3-1 — the rendered SPF must soft-fail (~all): +all "
               "authorizes the ENTIRE internet to send as the company mail "
               "domain, voiding the record and putting every receiver's "
               "spam verdict back to IP-reputation luck (invoice mail → "
               "Junk again); the record-set assertions must catch the flip",
    },
    {
        "name": "mail-auth-dns-publish-gate-removed",
        "file": "scripts/bootstrap-company.py",
        "old": "        if _dns_publish_requested(m, a):",
        "new": "        if True:  # mutation: DNS publish gate deleted",
        "check": "tests/00-static/check_mail_auth.py",
        "why": "P3-1 — the DNS publish is an EXTERNAL control-plane write "
               "into a LIVE shared zone: it must only fire when the manifest "
               "opts in (publish_dns: true) or --push-dns is passed. "
               "Deleting the gate makes every plain --online company "
               "bootstrap write the zone (and, without credentials, die), "
               "so the gate-closed inertness assertion must go red",
    },
    {
        "name": "payments-ninja-gateway-idempotence-guard",
        "file": "scripts/bootstrap-company.py",
        "old": "    existing = _find_gateway(base, token, gw_key)  # IDEMPOTENCE GUARD: query-then-create",
        "new": "    existing = None  # mutation: idempotence guard deleted",
        "check": "tests/00-static/check_payments.py",
        "why": "P2-3 — the Stripe credential push must query the Invoice "
               "Ninja company gateway by its provider key BEFORE it "
               "creates (query-then-create): deleting the guard makes "
               "every rerun stack a duplicate Stripe gateway (each "
               "duplicate mints a second payment widget and splits the "
               "GoBD/DATEV money trail) and the idempotent-rerun journey "
               "in check_payments.py goes red",
    },
    {
        "name": "quota-memory-limit-dropped",
        "file": "scripts/instance-factory.py",
        "old": 'res["limits"] = dict(tier_limits[name])',
        "new": 'res["limits"] = {k: v for k, v in tier_limits[name].items() if k != "memory"}'
               '  # BROKEN: memory cap dropped',
        "check": "tests/00-static/check_quota.py",
        "why": "the P5-2 quota gate (check_quota.py): the tier's memory cap "
               "must render INTO the tenant compose verbatim — a dropped "
               "memory limit lets one customer's postgres/redis OOM every "
               "other tenant on the shared host CT, so the per-service-class "
               "limits assertion must go red when the cap silently drops",
    },
    {
        "name": "audit-cold-purge-boundary-1d",
        "file": "scripts/audit-archive.py",
        "old": "COLD_RETENTION_DAYS = 180",
        "new": "COLD_RETENTION_DAYS = 1  # BROKEN: purge boundary moved to 1d",
        "check": "tests/00-static/check_audit_tier.py",
        "why": "the P6 audit tier (check_audit_tier.py): cold audit "
               "snapshots must survive the FULL 6-month DPA retention "
               "window (Art. 28(3) DSGVO) before the purge — a boundary of "
               "1 d destroys audit evidence after one day, so the "
               "kept-cold assertion (the 90 d-old snapshot survives, the "
               "7-month-old one alone is purged) must go red",
    },
    {
        "name": "update-train-green-gate-dropped",
        "file": "scripts/bump-images.py",
        "old": "# pilot host → suite-monitor green gate → fleet",
        "new": "# pilot host → fleet  # BROKEN: green gate dropped",
        "check": "tests/00-static/check_update_train.py",
        "why": "the P5-4 update train (check_update_train.py): the rollout "
               "ORDER is the safety property — the canary pilot host runs "
               "first, then suite-monitor must be GREEN before the fleet "
               "is touched; a bump PR whose rollout line deploys straight "
               "to the fleet (green gate dropped) lets one broken image "
               "bump reach every tenant at once, so the rollout-order "
               "assertion must go red when the gate silently disappears",
    },
    {
        "name": "security-headers-dropped-from-element-vhost",
        "file": "services/element.yml",
        "old": "      - \"traefik.http.routers.element.middlewares=security-headers@docker\"\n",
        "new": "",
        "check": "tests/00-static/check_security_headers.py",
        "why": "the P6 edge security gate (check_security_headers.py): "
              "dropping the security-headers chain from ONE public vhost "
              "leaves element.* answering without Content-Security-Policy, "
              "X-Frame-Options or X-Content-Type-Options — exactly the gap "
              "this gate closes (before P6 the repo shipped exactly ONE "
              "CSP, services/invoice-ninja/nginx.conf); the per-router "
              "chaining assertion must go red when a vhost silently loses "
              "its headers",
    },
    {
        "name": "pricing-license-tier-inserted",
        "file": "docs/pricing.md",
        "old": "no paid release, no commercial variant, nothing to upgrade to",
        "new": "no paid release, but advanced administration sits behind an Enterprise license tier",
        "check": "tests/00-static/check_handbooks.py",
        "why": "the P6 pricing gate (check_handbooks.py): pricing.md must stay "
              "consulting-only — Apache-2.0 FOSS, the only thing sold is "
              "consulting, never license/open-core/edition language and never "
              "a service count (README License section is the source); a "
              "license-tier sentence reintroduces the software-shop story the "
              "project explicitly rejects, so the forbidden-language "
              "assertion must go red",
    },
]


# ─────────────────────────────────────────────────────────────────────────────
# Shadow-incompatible checks.
#
# A wired check that CANNOT meaningfully prove teeth via a shadow mutation
# must be declared here with a truthful reason. The coverage self-check at
# the bottom of this file requires every wired check to be either targeted
# by at least one MUTATIONS entry or documented in this set — anything in
# neither is silently dead teeth and fails the meta-test.
#
# "Shadow-incompatible" means one of:
#   * the check reads NO repo file (a mutation cannot affect its exit code —
#     mutating anything would be a no-op, not a teeth proof);
#   * the check needs tooling/state the throwaway shadow copy cannot provide
#     (mutating would still prove nothing because the run cannot be green on
#     an unmutated baseline).
#
# Keys are `tests/00-static/check_*.py` basenames; values are the one-line
# reason that explains WHY the check cannot be exercised in the shadow.
# ─────────────────────────────────────────────────────────────────────────────
SHADOW_INCOMPATIBLE = {
    "check_platform.py": (
        "platform versions are read LIVE from kubectl/ssh/docker on the "
        "orchestration hosts (check_platform.py opens no repo file), so a "
        "shadow copy changes nothing a mutation could flip red — a shadow "
        "mutation here would be a no-op, not a teeth proof."
    ),
    "check_mutations.py": (
        "is this very meta-test harness — mutating it would mutate the guard "
        "under test. Its teeth are proven by (a) every declared MUTATIONS "
        "entry being required to flip its target check RED, and (b) the "
        "full-coverage self-check at the bottom of this file, which fails "
        "whenever any wired check appears in neither MUTATIONS nor "
        "SHADOW_INCOMPATIBLE."
    ),
}


SKIP_SUBTREES = {
    "portal/target",           # rust build artifacts (3.2 GB, never read)
    "portal/web/node_modules", # portal deps (673 MB, never read)
    "portal/web/.next",        # next.js build output (158 MB, never read)
    "backups",                 # volume dumps (24 MB, never read)
    "openspec",                # spec/change artifacts (checks only need contracts/)
    "mail/mailcow-dockerized", # vendored compose subtree (49 MB, only mail/*.yml is read)
    "docs/sbom/artifacts",     # per-image raw SBOMs+scans (~440 MB, the SBOM
                               # checks read only the small committed JSONs;
                               # copying this per tooth caused the timeout)
    "docs/sbom/vex-report-history",  # append-only ledger, never read by checks
}


def _should_skip(rel: Path) -> bool:
    """True if this repo-relative path lies under a SKIP_SUBTREE prefix."""
    rel_s = rel.as_posix()
    return any(rel_s == sk or rel_s.startswith(sk + "/") for sk in SKIP_SUBTREES)


def build_shadow(mutation: dict) -> Path:
    """Create an isolated copy of the repo with mutation applied.

    A real copy (minus SKIP_SUBTREES) is used instead of symlinks because
    every check derives ROOT via ``Path(__file__).resolve().parents[2]`` —
    a symlinked check would resolve to the original repo and the mutation
    would be invisible. Only the mutated file is edited; the check then
    runs against the throwaway copy, so real files stay intact.
    """
    tmp = Path(tempfile.mkdtemp(prefix="opensme-mut-"))
    _copy_tree(ROOT, tmp, Path())  # start rel at repo-root so skips match
    dst = tmp / mutation["file"]
    text = dst.read_text()
    old = mutation["old"]
    if text.count(old) == 0 and mutation["file"] == "docker-compose.yml":
        # the base entry is an include: wrapper — the mutated service
        # definition lives in a compose-*.yml fragment; resolve it there
        import compose_base
        frag = compose_base.find_file_containing(old)
        assert frag is not None, (
            f"{mutation['name']}: old text found neither in "
            f"docker-compose.yml nor any compose-*.yml fragment: {old!r}"
        )
        mutation = {**mutation, "file": frag.relative_to(ROOT).as_posix()}
        dst = tmp / frag.relative_to(ROOT)
        text = dst.read_text()
    assert text.count(old) == 1, (
        f"{mutation['name']}: old text must match exactly once "
        f"(found {text.count(old)}): {old!r}"
    )
    mutated = text.replace(old, mutation["new"])
    assert mutated != text, (
        f"{mutation['name']}: replacement produced no change — mutation is "
        "a no-op"
    )
    dst.write_text(mutated)
    return tmp


def _copy_tree(src: Path, dst: Path, _rel: Path | None = None) -> None:
    """Deep-copy src into dst, skipping declared bulky subtrees.

    ``_rel`` is the child's repo-relative path (fed through recursion) so
    SKIP_SUBTREES prefixes are matched against the real on-disk location.
    """
    for child in sorted(src.iterdir()):
        rel = (_rel / child.name) if _rel is not None else child
        if _should_skip(rel):
            continue
        out = dst / child.name
        if child.is_symlink():
            # dangling/host-relative symlinks are never read by the checks;
            # skip rather than break the shadow copy. MUST be tested before
            # is_dir(): is_dir() follows symlinks, so a symlink that resolves
            # to a directory would recurse into itself (e.g. a gitignored
            # node_modules symlink) until ELOOP.
            continue
        if child.is_dir():
            out.mkdir(parents=True, exist_ok=True)
            _copy_tree(child, out, rel)
        else:
            try:
                shutil.copy2(child, out)
            except (PermissionError, OSError):
                # unreadable residuals in vendored subtrees (e.g. mode 000)
                # are never read by any targeted check; skip them
                continue


def run_check(shadow: Path, check_rel: str) -> int:
    """Run a check against the shadow tree; returns exit code."""
    env = dict(os.environ)
    # conftest computes ROOT from __file__, so pointing at the shadow's
    # copy of a check gives the shadow ROOT automatically.
    full = shadow / check_rel
    if not full.exists():
        return 99  # phantom reference — nobody can pass that
    proc = subprocess.run(
        [sys.executable, str(full)],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(shadow),
        env=env,
    )
    return proc.returncode


def _wired_check_names() -> set[str]:
    """Every tests/00-static/check_*.py registered in tests/run.py Layer 0.

    Same conservative scan check_suite_coverage.py uses: any reference to a
    `tests/00-static/check_*.py` path in run.py counts as wired. This keeps
    the meta-test's teeth inventory in lockstep with the runner, so adding a
    wired check without a mutation (or shadow-incompat reason) goes red here
    automatically.
    """
    run_text = (ROOT / "tests" / "run.py").read_text()
    return set(re.findall(r"tests/00-static/(check_[A-Za-z0-9_]+\.py)", run_text))


def _check_full_coverage(room: Result) -> int:
    """Prove the mutation suite covers EVERY wired static check.

    A wired check that is neither targeted by a MUTATIONS entry nor declared
    in SHADOW_INCOMPATIBLE has no provable teeth: the suite would report
    green even if that check's invariant silently rotted. That is exactly the
    dead-check failure mode this meta-test exists to prevent, so an uncovered
    wired check fails the run. Returns the number of uncovered checks.
    """
    wired = _wired_check_names()
    mutated = {Path(m["check"]).name for m in MUTATIONS}
    covered = mutated | set(SHADOW_INCOMPATIBLE)
    uncovered = sorted(wired - covered)
    total = len(wired)
    count = len(wired & covered)
    print(
        f"mutation-coverage: {count}/{total} wired checks have teeth or "
        "documented shadow-incompat"
    )
    if uncovered:
        room.fail(
            "wired checks with NO mutation teeth and NO shadow-incompat "
            f"reason: {', '.join(uncovered)} — add a MUTATIONS entry that "
            "flips each red, or document a truthful reason in "
            "SHADOW_INCOMPATIBLE"
        )
    else:
        room.ok(
            f"all {total} wired checks are mutation-targeted or documented "
            "shadow-incompatible"
        )
    return len(uncovered)


def check(room: Result) -> int:
    failures: list[str] = []
    _info: list[str] = []

    for mutation in MUTATIONS:
        name = mutation["name"]
        src = ROOT / mutation["file"]
        if not src.exists():
            failures.append(f"{name}: mutation source {mutation['file']} missing")

    if failures:
        for f in failures:
            room.fail(f)
        return 0 if room.summary() else 1

    # Teeth run independently (each in its own mkdtemp shadow) — run them
    # concurrently; the suite grew past its Layer-0 timeout budget linearly
    # with tooth count (104 teeth ≈ 7 min sequential).
    def _run_tooth(mutation: dict) -> tuple[str, str | None, str]:
        name = mutation["name"]
        shadow = None
        try:
            shadow = build_shadow(mutation)
            rc = run_check(shadow, mutation["check"])
        except Exception as e:
            return name, f"{name}: mutation harness error: {e}", ""
        finally:
            if shadow is not None:
                shutil.rmtree(shadow, ignore_errors=True)
        if rc == 0:
            return name, (
                f"{name}: mutation {'->'.join((mutation['old'], mutation['new']))!r} "
                f"left {mutation['check']} GREEN — the invariant "
                f"{mutation['why']} is no longer enforced (either the "
                "check logic weakened or the file shape moved)"
            ), ""
        return name, None, f"{name}: caught ({mutation['check']} rc={rc})"

    with ThreadPoolExecutor(max_workers=min(8, len(MUTATIONS) or 1)) as pool:
        for name, error, okmsg in pool.map(_run_tooth, MUTATIONS):
            if error:
                failures.append(error)
            else:
                room.ok(okmsg)

    # Full-teeth coverage: every wired check must be mutation-targeted or
    # documented shadow-incompatible. This runs AFTER the mutations so its
    # red output is attributable to coverage, not to an individual mutation.
    _check_full_coverage(room)

    for f in failures:
        room.fail(f)
    return 0 if room.summary() else 1


def main() -> int:
    room = Result("sme-mutation-tests")
    room.header(
        "Layer 0: mutation tests — every critical check has teeth "
        "(isolated shadow repo)"
    )
    return check(room)


if __name__ == "__main__":
    sys.exit(main())
