#!/usr/bin/env python3
"""
tests/00-static/check_security_headers.py — P6 edge security-header gate.

Before this gate the repo shipped exactly ONE Content-Security-Policy
(services/invoice-ninja/nginx.conf) — every other public vhost answered with
no CSP, no X-Frame-Options, no X-Content-Type-Options. This check pins the
remedy as executable contract:

  1. EVERY public edge router (a `Host(…)` rule on the websecure entrypoint)
     carries the shared `security-headers@docker` middleware:
       - services/*.yml: each public vhost container defines the middleware
         itself AND references it from its routers (self-sufficient in both
         edge modes: built-in traefik AND the fleet/system traefik — a
         reference without a same-boot definition would make traefik DROP
         the router, the sogo6-404 failure class);
       - profiles/system-traefik.yml: the routers whose labels live in
         docker-compose.yml (portal, portal-web, portal-sse, calendar,
         calendar-dav, events-gateway, vc-room) are covered by the profile
         overlay's label merge (docker-compose.yml itself is the edge
         task's file, deliberately outside this gate's edit scope).
  2. The CSP is present and SANE — a fallback policy, not theater:
     `default-src 'self'`, `object-src 'none'`, `base-uri 'self'`,
     `frame-ancestors 'self'`, plus the SPA budget (`unsafe-inline`/
     `unsafe-eval` scripts, https/wss connect, blob:/data: workers) that
     keeps portal/Element/CryptPad/SOGo working; camera/microphone stay
     `(self)` so Element calls keep working.
  3. scripts/security-audit.sh --selftest passes: the ufw posture parser,
     the fail2ban jail parser and the live-header parser each accept a
     good fixture and REJECT a broken one — offline, no host tools.
  4. The ufw/fail2ban audit is wired into the runner and the docs
     (docs/COMPLIANCE.md security section — which docs/README.md keeps
     indexed — plus the docs/VALIDATION.md row and CHECK-INVENTORY fence).
  5. The mutation tooth exists: dropping the middleware from one public
     router must flip THIS check red (self tooth-assertion).

Usage:  python3 tests/00-static/check_security_headers.py
Exit:   0 all assertions hold; 1 any assertion fails.
"""

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

SERVICES = sorted((ROOT / "services").glob("*.yml"))
PROFILE = ROOT / "profiles" / "system-traefik.yml"
BASE = ROOT / "docker-compose.yml"
AUDIT = ROOT / "scripts" / "security-audit.sh"
RUNNER = ROOT / "tests" / "run.py"
VALIDATION = ROOT / "docs" / "VALIDATION.md"
COMPLIANCE = ROOT / "docs" / "COMPLIANCE.md"
DOC_INDEX = ROOT / "docs" / "README.md"
MUTATIONS = ROOT / "tests" / "00-static" / "check_mutations.py"
IV_START = "<!-- CHECK-INVENTORY-BEGIN -->"
IV_END = "<!-- CHECK-INVENTORY-END -->"

MW = "security-headers@docker"
MW_NAME = "security-headers"

# The single canonical middleware definition — byte-pinned in EVERY file
# that references the middleware, so identical per-container duplicates
# merge cleanly in the traefik docker provider and no edge mode ever sees
# a dangling reference (a dangling middleware reference makes traefik DROP
# the router — the permanently-404 failure class).
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; "
    "font-src 'self' data:; connect-src 'self' https: wss: ws:; "
    "media-src 'self' blob: https:; worker-src 'self' blob:; "
    "frame-src 'self' https:; frame-ancestors 'self'; object-src 'none'; "
    "base-uri 'self'; form-action 'self'"
)
DEFINES = {
    "contentTypeNosniff": "true",
    "customFrameOptionsValue": "SAMEORIGIN",
    "referrerPolicy": "strict-origin-when-cross-origin",
    "permissionsPolicy": "geolocation=(), camera=(self), microphone=(self), payment=()",
    "contentSecurityPolicy": CSP,
}

# Routers exempt from the chain, with the reason each is safe to exempt.
# Everything NOT in this set and carrying a public Host(…) rule must carry
# the middleware.
EXEMPT = {
    "dashboard": "basicauth-protected traefik admin API (auth middleware, "
                 "docker-compose.yml — the edge task's file)",
    "portal-http": ":80 entrypoint — pure https redirect, serves no content",
    "portal-rlprobe": "demo-profile rate-limit probe router, not a real vhost",
}

# Base-compose routers (labels live in docker-compose.yml, which this gate
# does not edit): on the system-traefik edge they are covered by the
# profile overlay's label merge. The gate requires each of these to have
# its middleware reference in the profile.
BASE_COMPOSE_COVERED_BY_PROFILE = {
    "portal", "portal-web", "portal-sse", "events-gateway",
    "calendar", "calendar-dav", "vc-room",
}


def read_text(p: Path) -> str:
    return p.read_text()


def check(room: Result, cond: bool, msg: str) -> None:
    if cond:
        room.ok(msg)
    else:
        room.fail(msg)


# ── label-scanning helpers ──────────────────────────────────────────────
def host_routers(text: str) -> set[str]:
    """Router names with a Host(…) rule in this file (public vhosts)."""
    return set(re.findall(
        r'traefik\.http\.routers\.([A-Za-z0-9-]+)\.rule=Host\(', text))


def websecure_router(text: str, name: str) -> bool:
    """True unless the router is pinned to the :80 `web` entrypoint (pure
    http→https redirect)."""
    return not re.search(
        rf'traefik\.http\.routers\.{name}\.entrypoints=web\b', text)


def middleware_ref(text: str, name: str) -> str | None:
    """The middleware list of `name`, or None if the router has none."""
    m = re.search(
        rf'traefik\.http\.routers\.{name}\.middlewares=([^"\n]*)', text)
    return m.group(1) if m else None


def defines_middleware(text: str) -> int:
    """Count of the 5 pinned header labels found verbatim in this file."""
    found = 0
    for key, val in DEFINES.items():
        label = (f'traefik.http.middlewares.{MW_NAME}.headers.'
                 f'{key}={val}')
        if label in text:
            found += 1
    return found


def audit_public_file(room: Result, rel: Path) -> None:
    """Every public Host(…) router in one file must reference MW, and the
    file must carry the full pinned middleware definition (define+use on
    the same container — self-sufficient in both edge modes)."""
    text = read_text(rel)
    routers = {r for r in host_routers(text)
               if r not in EXEMPT and websecure_router(text, r)}
    if not routers:
        return
    defined = defines_middleware(text)
    check(room, defined == len(DEFINES),
          f"{rel.name}: defines the full pinned security-headers middleware "
          f"({defined}/{len(DEFINES)} headers)")
    for name in sorted(routers):
        chain = middleware_ref(text, name)
        carries = chain is not None and MW in [m.strip() for m in
                                               chain.split(",")]
        check(room, carries,
              f"{rel.name}: router `{name}` chains the security-headers "
              f"middleware" if carries else
              f"{rel.name}: PUBLIC router `{name}` has NO security-headers "
              f"middleware (middlewares={chain!r}) — CSP gap on a live vhost")


# ── docs loading ────────────────────────────────────────────────────────
def _load_module(path: Path, name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    room = Result("security-headers")
    room.header("Layer 0: P6 edge security headers "
                "(CSP/XCTO/XFO/RP/PP) + ufw/fail2ban audit wiring")

    # ── 1. services/*.yml: define + chain on every public router ──
    for f in SERVICES:
        audit_public_file(room, f)

    # ── 2. profiles/system-traefik.yml: the fleet-edge overlay ──
    prof = read_text(PROFILE)
    defined = defines_middleware(prof)
    check(room, defined == len(DEFINES),
          "profiles/system-traefik.yml: defines the full pinned "
          "security-headers middleware")
    for name in sorted(BASE_COMPOSE_COVERED_BY_PROFILE):
        chain = middleware_ref(prof, name)
        carries = chain is not None and MW in [m.strip() for m in
                                               chain.split(",")]
        check(room, carries,
              f"profiles/system-traefik.yml: base-compose router `{name}` "
              f"covered by the overlay label merge"
              if carries else
              f"profiles/system-traefik.yml: base-compose router `{name}` "
              f"NOT covered by the overlay (middlewares={chain!r})")
    check(room, middleware_ref(prof, "portal-http") is not None
          and "https-redirect@file" in (middleware_ref(prof, "portal-http")
                                        or ""),
          "profiles/system-traefik.yml: portal-http stays the :80 https "
          "redirect (exempt from the CSP chain)")

    # ── 3. CSP sanity — fallback policy, SPA budget, deny-by-default bits ──
    for token, why in (
        ("default-src 'self'", "fallback deny for unloaded resource types"),
        ("object-src 'none'", "no plugin/Flash-style embeds"),
        ("base-uri 'self'", "blocks <base> hijack of relative URLs"),
        ("frame-ancestors 'self'", "the vhost cannot be framed cross-origin"),
        ("script-src 'self' 'unsafe-inline' 'unsafe-eval'",
         "SPA script budget (Next.js/Element/CryptPad/SOGo bundles)"),
        ("connect-src 'self' https: wss: ws:",
         "same-origin + TLS endpoints (matrix homeserver, SSE streams)"),
        ("worker-src 'self' blob:", "SPA service workers/web workers"),
        ("form-action 'self'", "form posts cannot leave the origin"),
    ):
        check(room, token in CSP, f"CSP pins {token!r} ({why})")
    pp = DEFINES["permissionsPolicy"]
    check(room, "camera=(self)" in pp and "microphone=(self)" in pp,
          "Permissions-Policy keeps camera/microphone at (self) — Element "
          "calls keep working")
    check(room, "geolocation=()" in pp and "payment=()" in pp,
          "Permissions-Policy denies geolocation/payment by default")
    check(room, DEFINES["customFrameOptionsValue"] == "SAMEORIGIN",
          "X-Frame-Options: SAMEORIGIN (backstop for CSP-frame-ancestors)")
    check(room, DEFINES["contentTypeNosniff"] == "true",
          "X-Content-Type-Options: nosniff pinned")
    check(room, DEFINES["referrerPolicy"] == "strict-origin-when-cross-origin",
          "Referrer-Policy pinned")

    # ── 4. base-compose inventory: covered via profile or exempt ──
    base = read_text(BASE)
    for name in sorted(host_routers(base)):
        if name in EXEMPT:
            continue
        covered = False
        for src in SERVICES + [PROFILE]:
            chain = middleware_ref(read_text(src), name)
            if chain is not None and MW in [m.strip() for m in
                                            chain.split(",")]:
                covered = True
                break
        check(room, covered,
              f"docker-compose.yml router `{name}` carries security-headers "
              f"via the in-scope overlay/service labels"
              if covered else
              f"docker-compose.yml PUBLIC router `{name}` carries NO "
              f"security-headers middleware anywhere in scope — CSP gap")

    # ── 5. scripts/security-audit.sh: offline selftest + live surfaces ──
    check(room, AUDIT.exists(), "scripts/security-audit.sh exists")
    script = read_text(AUDIT) if AUDIT.exists() else ""
    for token in ("ufw status", "fail2ban-client status", "--selftest",
                  "content-security-policy", "x-frame-options",
                  "permissions-policy"):
        check(room, token in script.lower() or token in script,
              f"security-audit.sh audits: {token!r}")
    try:
        proc = subprocess.run(
            ["bash", str(AUDIT), "--selftest"],
            capture_output=True, text=True, timeout=60, cwd=str(ROOT))
        ok = proc.returncode == 0 and "selftest OK" in proc.stdout
        check(room, ok,
              "security-audit.sh --selftest passes offline (parsers accept "
              "good + reject broken fixtures)"
              if ok else
              "security-audit.sh --selftest FAILED\n" + proc.stdout
              + proc.stderr)
    except Exception as e:  # pragma: no cover
        room.fail(f"security-audit.sh --selftest could not run: {e}")

    # ── 6. wiring + docs ──
    runner = read_text(RUNNER)
    check(room, "tests/00-static/check_security_headers.py" in runner,
          "check_security_headers.py is wired into tests/run.py Layer 0")
    val = read_text(VALIDATION)
    fence = val.split(IV_START, 1)[1].split(IV_END, 1)[0] \
        if IV_START in val and IV_END in val else ""
    check(room, "check_security_headers.py" in fence,
          "docs/VALIDATION.md CHECK-INVENTORY fence lists "
          "check_security_headers.py")
    check(room, "check_security_headers.py" in val and
          "security-audit.sh" in val,
          "docs/VALIDATION.md documents the gate row")
    compliance = read_text(COMPLIANCE)
    for token in ("security-headers", "security-audit.sh",
                  "check_security_headers.py"):
        check(room, token in compliance,
              f"docs/COMPLIANCE.md security section names {token!r}")
    index = read_text(DOC_INDEX)
    check(room, "COMPLIANCE.md" in index,
          "docs/README.md still indexes docs/COMPLIANCE.md "
          "(docs-as-contract)")

    # ── 7. self tooth-assertion: the mutation flips THIS check red ──
    mutations = read_text(MUTATIONS)
    check(room, "check_security_headers.py" in mutations,
          "a mutation tooth targets check_security_headers.py — dropping "
          "the CSP chain from a public router would rot silently")
    cm = _load_module(MUTATIONS, "check_mutations_security_headers")
    teeth = [m for m in getattr(cm, "MUTATIONS", [])
             if Path(m.get("check", "")).name == "check_security_headers.py"]
    check(room, len(teeth) == 1,
          "exactly one MUTATIONS entry targets check_security_headers.py")
    if teeth:
        tooth = teeth[0]
        check(room, tooth.get("file") == "services/element.yml"
              and "routers.element.middlewares" in tooth.get("old", ""),
              "the tooth drops the security-headers chain from the element "
              "vhost router (services/element.yml)")

    return 0 if room.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
