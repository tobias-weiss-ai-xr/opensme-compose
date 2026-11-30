#!/usr/bin/env python3
"""
tests/00-static/check_monitoring.py — Layer 0 validation of the suite
monitoring contract (R16).

Two live incidents on 2026-11-18 went UNDETECTED because the only host-side
watchdog (/opt/opensme-host-services-watch.sh) merely relaunches HOST-side
portal ports and nothing watched the suite itself:

  1. Opaque-token regression (R15): the zitadel-client.sh registrar
     self-clobbered accessTokenType via split oidc_config PUTs. openCloud
     then failed every login with
     'failed to verify access token: token contains an invalid number of
     segments' — for DAYS, with zero alerts. A single grep of the opencloud
     proxy logs or a check of the Zitadel event store would have caught it.
  2. Latency regression: opencloud PROPFIND /dav/spaces requests ran 12-14s
     and /graph photo fetches 10s+. The external uptime prober only checks
     status codes — durations never surfaced.

Additionally the alert channel itself was broken: exim4 was configured as
'local', so `mail -s ...` (AIDE alerts!) never left the host
('Mailing to remote domains not supported').

R16 pins the monitoring contract statically:

  M1 — scripts/suite-monitor.sh exists (the cron-driven live monitor).
  M2 — it verifies OIDC access-token type against the LIVE app config via
       the management API (oidcConfig.accessTokenType must be
       OIDC_TOKEN_TYPE_JWT for every JWKS-validating backend). The former
       event-store query was retired 2026-11-20: this Zitadel version
       silently ignores the aggregate filters in admin/v1/events/_search,
       so login churn scrolled the oidc_config event out of the window and
       C3 false-FAILED for a healthy fleet. Event-store queries must not
       come back.
  M2b — the log helper writes to stdout ONLY (the cron entry owns the
        `>> $MONITOR_LOG` redirect). A `tee -a` of the same file doubles
        every log line (observed 2026-11-20 on openedusuite.org).
  M3 — it scans opencloud logs for the opaque-token error signature.
  M4 — it enforces request latency bounds (edge probe durations + opencloud
       access-log 'duration=' values).
  M5 — it checks core container health (docker ps healthy states).
  M6 — it alerts via mail with an anti-spam cooldown state file.
  M7 — the static suite runner (run.sh) actually executes the OIDC contract
       checks (check_oidc) — the R1-R15 guard existed but was never wired
       into `make test-static`.
  M8 — the deployment docs (docs/SSO.md or scripts header) carry the cron
       line so a fresh host gets the monitor wired.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import re

from conftest import ROOT, Result


def main() -> bool:
    result = Result("suite-monitoring")

    monitor = ROOT / "scripts" / "suite-monitor.sh"

    # M1 — the monitor script exists
    if monitor.exists():
        text = monitor.read_text()
        result.ok(f"scripts/suite-monitor.sh exists ({len(text.splitlines())} lines)")
    else:
        result.fail(
            "scripts/suite-monitor.sh missing — the 2026-11-18 openCloud "
            "opaque-token outage ran for days with no detection because "
            "nothing watched the suite (R15 incident)"
        )
        print(result.summary())
        return result.failed == 0

    # M2 — OIDC token-type guard against the LIVE app config (management API)
    if ("apps/_search" in text and "accessTokenType" in text
            and "OIDC_TOKEN_TYPE_JWT" in text
            and "events/_search" not in text):
        result.ok("M2: OIDC access-token type verified from the live app "
                  "config (management API; event-store query retired — "
                  "its aggregate filters are ignored by this Zitadel "
                  "version and login churn broke the window)")
    else:
        result.fail(
            "suite-monitor.sh C3 guard is wrong (M2) — it must read "
            "oidcConfig.accessTokenType directly from apps/_search and "
            "require OIDC_TOKEN_TYPE_JWT; the admin event-store query "
            "(events/_search) must NOT return — this Zitadel version "
            "ignores its aggregate filters, so login churn scrolls the "
            "oidc_config event out of the window and C3 false-fails a "
            "healthy fleet (openedusuite.org 2026-11-19..20). The R15 "
            "failure mode (JWT flipped to OPAQUE by a follow-up "
            "oidc_config PUT) is still caught: the live config shows it."
        )

    # M2b — log helper must not append to MONITOR_LOG itself (cron does)
    if "tee -a" not in text:
        result.ok("M2b: log helper writes stdout only (cron owns the "
                  "MONITOR_LOG redirect — no doubled lines)")
    else:
        result.fail(
            "suite-monitor.sh log helper uses tee -a on MONITOR_LOG (M2b) "
            "— the cron entry ALSO appends stdout to the same file, so "
            "every line is written twice (observed on openedusuite.org "
            "2026-11-20)"
        )

    # M3 — opaque-token log signature scan
    if ("invalid number of segments" in text
            or "failed to verify access token" in text):
        result.ok("M3: opencloud opaque-token log signature scanned")
    else:
        result.fail(
            "suite-monitor.sh does not scan opencloud logs for the "
            "'failed to verify access token' signature (M3) — the R15 "
            "incident emitted exactly this error on every login"
        )

    # M4 — latency guard (edge probes + traefik edge-log durations)
    has_edge = "time_total" in text or "%{time_total}" in text
    has_edge_log = "docker logs traefik" in text
    if has_edge and has_edge_log:
        result.ok("M4: latency guarded (edge probe timing + traefik edge-log durations)")
    else:
        result.fail(
            "suite-monitor.sh lacks latency guards (M4) — PROPFIND /dav "
            "requests ran 12-14s on 2026-11-18 with no signal (external "
            "prober only checks status codes)"
        )

    # M9 — request-latency signal must come from the TRAEFIK EDGE LOG,
    # never from opencloud's own access-log durations.
    #
    # Why: the opencloud proxy accesslog (accesslog.go:40) reports
    # duration ≈ AGE OF THE UPSTREAM TCP CONNECTION (traefik keep-alive
    # pool), not request latency. Proven 2026-11-18 21:07Z: 30 parallel
    # curl requests all answered in 0.03-0.35s (client) were logged by
    # opencloud with duration=7.4-53.6s; traefik showed 0 entries ≥10s in
    # every window where opencloud claimed 15-70s requests; debug traces
    # show all internal processing in ms at the completion second.
    # Every "slow burst" (17:17/17:26/17:47 + the C5 alerts built on
    # them) was this artifact — there is no server-side cold start.
    uses_opencloud_duration = re.search(
        r"docker logs opensme-opencloud.*duration=", text, re.S
    )
    parses_edge_ms = bool(re.search(r"docker logs traefik", text)) and "ms" in text
    if uses_opencloud_duration:
        result.fail(
            "suite-monitor.sh measures request latency from the opencloud "
            "access-log duration= field (M9) — that field reports the AGE "
            "OF THE UPSTREAM TCP CONNECTION (traefik keep-alive pool), not "
            "request latency (2026-11-18 proof: client 0.03-0.35s vs "
            "logged 7.4-53.6s). Use the traefik edge log instead"
        )
    elif parses_edge_ms:
        result.ok("M9: request-latency signal = traefik edge log (not the "
                  "opencloud connection-age artifact)")
    else:
        result.fail(
            "suite-monitor.sh does not parse traefik edge-log request "
            "durations (M9) — the edge log is the only truthful client-"
            "perceived latency signal"
        )

    # M5 — container health
    if "docker ps" in text and ("health" in text or "healthy" in text):
        result.ok("M5: core container health checked")
    else:
        result.fail(
            "suite-monitor.sh lacks a container-health check (M5) — "
            "unhealthy/restarting core containers must alert"
        )

    # M6 — alerting with cooldown
    if "mail " in text and "STATE_DIR" in text:
        result.ok("M6: mail alerting with cooldown state present")
    else:
        result.fail(
            "suite-monitor.sh lacks mail alerting + cooldown state (M6) — "
            "note: exim on the host must be an 'internet' site, the 2026-11-18 "
            "'local' config silently swallowed AIDE alerts too"
        )

    # M7 — run.sh executes the OIDC contract checks
    runsh = (ROOT / "tests" / "00-static" / "run.sh").read_text()
    if "check_oidc" in runsh:
        result.ok("M7: run.sh executes check_oidc (R1-R15 wired into make test-static)")
    else:
        result.fail(
            "tests/00-static/run.sh never runs check_oidc.py — the R1-R15 "
            "OIDC contract guards were disconnected from the default suite"
        )

    # M8 — cron wiring documented
    if ("crontab" in text or "cron" in text.lower()) and "suite-monitor" in text:
        result.ok("M8: cron wiring documented in the script header")
    else:
        result.fail(
            "suite-monitor.sh header lacks the cron install line (M8) — "
            "the monitor must be schedulable on a fresh host"
        )

    # M10 — monitoring image refs must match the built nix tags exactly.
    # monitoring/nix/{dev-agent,predictive-agent,taskfleet}.nix each define
    # name+tag; nix-images.yml pushes them as
    # ghcr.io/<owner>/opensme-compose/<name>:<tag>. The compose overlays
    # (and their spec mirrors) MUST default to exactly those versioned refs
    # — a drift here silently references a package that does not exist
    # (the pre-2026-11 state: ghcr 404 on every monitoring image).
    expected = {}
    for nix_file in sorted((ROOT / "monitoring" / "nix").glob("*.nix")):
        nix_src = nix_file.read_text()
        m_name = re.search(r'name\s*=\s*"([^"]+)"', nix_src)
        m_tag = re.search(r'tag\s*=\s*"([^"]+)"', nix_src)
        if m_name and m_tag:
            expected[m_name.group(1)] = m_tag.group(1)
    owned_prefix = "ghcr.io/tobias-weiss-ai-xr/opensme-compose/"
    m10_checks = 0
    for compose_file, var in (
        ("monitoring/dev-agent.yml", "DEV_AGENT_IMAGE"),
        ("monitoring/taskfleet.yml", "TASKFLEET_IMAGE"),
        ("monitoring/predictive-agent.yml", "PREDICTIVE_AGENT_IMAGE"),
        ("monitoring/dev-agent.yml", "DEV_MAINTENANCE_BOT_IMAGE"),
        ("specs/monitoring.yml", "DEV_AGENT_IMAGE"),
        ("specs/monitoring.yml", "TASKFLEET_IMAGE"),
    ):
        text = (ROOT / compose_file).read_text()
        m = re.search(re.escape(var) + r":?-([\w./:@-]+)", text)
        if not m:
            result.fail(
                f"{compose_file} lacks a {var} default (M10) — the owned "
                "namespace versioned ref must be the default"
            )
            continue
        m10_checks += 1
        ref = m.group(1)
        if not ref.startswith(owned_prefix):
            result.fail(
                f"{compose_file}:{var} default {ref!r} is outside the "
                f"owned namespace {owned_prefix} (M10)"
            )
            continue
        img = ref[len(owned_prefix):]
        name, _, tag = img.partition(":")
        # digest-pinned refs (name:tag@sha256:…) compare the tag part only —
        # the pin is verified by the pin gate (fleet-inventory digest column).
        tag = tag.split("@", 1)[0]
        if name in expected and expected[name] != tag:
            result.fail(
                f"{compose_file}:{var} tag {tag!r} != nix tag "
                f"{expected[name]!r} for {name} (M10)"
            )
        elif name not in expected and name != "dev-maintenance-bot":
            result.fail(
                f"{compose_file}:{var} references {name!r} which has no "
                "monitoring/nix definition (M10)"
            )
        else:
            result.ok(f"M10: {compose_file}:{var} → {ref}")
    if m10_checks == 0:
        result.fail("M10: no monitoring image defaults found to verify")

    # M11 — repo-built local images must default to owned versioned refs.
    # The same discipline as M10, for the non-monitoring local builds:
    #   calrs        nix/calrs.nix      (root flake, tag <version>-openSME,
    #                                 built+pushed by nix-images.yml)
    #   vc-room      nix/vc-room.nix    (root flake, tag <version>)
    #   paperless-ngx images/paperless-oidc/Dockerfile
    #                                   (FROM upstream:<X> → tag <X>-oidc)
    #   intercom-broker intercom-broker/VERSION
    # The compose defaults (and spec mirrors) MUST point at exactly
    # ghcr.io/<owner>/opensme-compose/<name>:<tag> — a local tag (calrs:1.6.0,
    # opensme/paperless-ngx:…) is a reference no deploy can pull and keeps
    # the audit's owned-CRITICAL gate blind to an image this repo builds.
    m11_expected = {}
    for nix_file, suffix in (("nix/calrs.nix", "-openSME"), ("nix/vc-room.nix", "")):
        src = (ROOT / nix_file).read_text()
        m_name = re.search(r'^\s*name\s*=\s*"([^"]+)"', src, re.M)
        m_ver = re.search(r'version\s*=\s*"([^"]+)"', src)
        if m_name and m_ver:
            m11_expected[m_name.group(1)] = m_ver.group(1) + suffix
    m = re.search(
        r"FROM\s+ghcr\.io/paperless-ngx/paperless-ngx:([\w.-]+)",
        (ROOT / "images/paperless-oidc/Dockerfile").read_text(),
    )
    if m:
        m11_expected["paperless-ngx"] = m.group(1) + "-oidc"
    ver_file = ROOT / "intercom-broker" / "VERSION"
    if ver_file.exists():
        m11_expected["intercom-broker"] = ver_file.read_text().strip()
    m11_checks = 0
    for compose_file, var in (
        ("docker-compose.yml", "CALRS_IMAGE"),
        ("docker-compose.yml", "VC_ROOM_IMAGE"),
        ("specs/core.yml", "CALRS_IMAGE"),
        ("specs/core.yml", "VC_ROOM_IMAGE"),
        ("services/paperless.yml", "PAPERLESS_NGX_IMAGE"),
        ("specs/services.yml", "PAPERLESS_NGX_IMAGE"),
        ("services/intercom-broker.yml", "INTERCOM_BROKER_IMAGE"),
        (".env.example", "CALRS_IMAGE"),
        (".env.example", "VC_ROOM_IMAGE"),
        (".env.example", "INTERCOM_BROKER_IMAGE"),
    ):
        text = (ROOT / compose_file).read_text()
        chars = r"[-\w./:@]+"
        m = re.search(r"\$\{" + re.escape(var) + r":-(" + chars + r")", text)
        if not m:
            m = re.search(r"^" + re.escape(var) + r"=(" + chars + r")$", text, re.M)
        if not m:
            result.fail(
                f"{compose_file} lacks a {var} default (M11) — the owned "
                "namespace versioned ref must be the default"
            )
            continue
        m11_checks += 1
        ref = m.group(1)
        if not ref.startswith(owned_prefix):
            result.fail(
                f"{compose_file}:{var} default {ref!r} is outside the "
                f"owned namespace {owned_prefix} (M11)"
            )
            continue
        img = ref[len(owned_prefix):]
        name, _, tag = img.partition(":")
        tag = tag.split("@", 1)[0]
        if name not in m11_expected:
            result.fail(
                f"{compose_file}:{var} references {name!r} which has no "
                "repo build definition (M11)"
            )
        elif m11_expected[name] != tag:
            result.fail(
                f"{compose_file}:{var} tag {tag!r} != built tag "
                f"{m11_expected[name]!r} for {name} (M11)"
            )
        else:
            result.ok(f"M11: {compose_file}:{var} → {ref}")
    if m11_checks == 0:
        result.fail("M11: no local-build image defaults found to verify")

    # M12 — Docker socket isolation: only socket-proxy containers may mount
    # /var/run/docker.sock; every other consumer reaches the daemon through
    # DOCKER_HOST=tcp://…:2375 with a least-privilege grant set. A raw
    # (especially read-write) socket mount is root-equivalent on the host:
    # bind-mount :ro does NOT protect — the socket is the daemon's API and
    # still accepts POST (container create/exec) from the mounter.
    proxy_marker = "docker-socket-proxy"
    m12_failures = 0
    for compose_file in ("docker-compose.yml",
                         "monitoring/taskfleet.yml", "monitoring/dev-agent.yml",
                         "monitoring/predictive-agent.yml"):
        text = (ROOT / compose_file).read_text()
        # split into service blocks: 2-space-indented `name:` keys (the
        # previous 0-indent split produced ONE mega-block per file, which
        # made the marker check vacuous once any proxy existed in the file)
        blocks = re.split(r"\n(?=  [_a-z][-\w]*:)", text)
        saw_mount = False
        for block in blocks:
            if "/var/run/docker.sock" not in block:
                continue
            saw_mount = True
            if proxy_marker not in block:
                m12_failures += 1
                result.fail(
                    f"{compose_file}: a non-proxy service mounts the raw "
                    "docker socket (M12) — route the consumer through a "
                    "docker-socket-proxy sidecar with DOCKER_HOST=tcp://"
                )
        if compose_file.endswith("taskfleet.yml"):
            if saw_mount and proxy_marker not in text:
                pass  # already failed above
            if "DOCKER_HOST" not in text:
                m12_failures += 1
                result.fail(
                    "monitoring/taskfleet.yml: no DOCKER_HOST (M12) — the "
                    "fleet must talk to the daemon via the socket proxy"
                )
        if compose_file == "docker-compose.yml":
            # traefik's docker provider reaches the daemon through the
            # RO proxy; the raw mount must live only on the proxy sidecar
            if "providers.docker.endpoint=tcp://traefik-docker-proxy:2375" not in text:
                m12_failures += 1
                result.fail(
                    "docker-compose.yml: traefik has no socket-proxy endpoint "
                    "(M12) — add --providers.docker.endpoint=tcp://"
                    "traefik-docker-proxy:2375"
                )
    for compose_file, svc in (
        ("monitoring/dev-agent.yml", "dev-agent"),
        ("monitoring/predictive-agent.yml", "predictive-agent"),
        ("monitoring/taskfleet.yml", "taskfleet"),
    ):
        text = (ROOT / compose_file).read_text()
        m = re.search(r"\n\s+" + svc + r":\n(.*?)(?=\n[_a-z][-\w]*:|\Z)", text, re.S)
        body = m.group(1) if m else ""
        if "DOCKER_HOST=tcp://" not in body and "DOCKER_HOST: tcp://" not in body:
            m12_failures += 1
            result.fail(
                f"{compose_file}: {svc} has no DOCKER_HOST=tcp:// default "
                "(M12) — socket access must go through the proxy"
            )
    if m12_failures == 0:
        result.ok("M12: docker socket only mounted by socket-proxy sidecars; "
                  "consumers use DOCKER_HOST=tcp://")

    return result.failed == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
