#!/usr/bin/env python3
"""
tests/00-static/check_webmail_sso.py — Layer 0 validation of the webmail
(stalwart) OIDC backchannel contract.

Webmail users sign in through the central IdP (Zitadel): SOGo obtains an
access token and authenticates to stalwart via SASL XOAUTH2, and stalwart
validates that token against the IdP's userinfo endpoint. The whole hop is
compose-internal, so a silent drift does not break any compose lint — the
webmail just stays empty / refuses every SSO login. This check pins the
contract statically on a fresh checkout:

  W1 — Directory type: mail/stalwart/provision.sh must create the
       Directory object with "@type":"Oidc". Any other directory has
       nothing to validate OIDC access tokens against — XOAUTH2 logins are
       refused and plain-password logins only ever see app passwords.
  W2 — Validation endpoint shape: issuerUrl must be the canonical https
       IdP issuer (https://${ZITADEL_DOMAIN}) — Stalwart 1.x does OIDC
       discovery from issuerUrl and rejects an issuer that differs from
       the discovery document; opaqueTokenValidation = "userInfo" (Zitadel
       tokens are opaque) and unscopedTokens relaxed (they carry no mail
       scopes). allowInvalidCerts accepts the per-boot self-signed edge
       cert (demo/CI stacks have no CA-signed chain).
  W3 — IdP backchannel pin: the shared compose MUST carry an extra_hosts
       '<idp>:host-gateway' pin for the IdP hostname. Since Stalwart 1.x
       the directory does OIDC discovery against the canonical https issuer
       (${ZITADEL_DOMAIN}:443); inside the compose network that name is
       ALSO aliased on the zitadel container (direct :8080 mode), so an
       unpinned dial can land on a container without any 443 listener —
       discovery dies and every XOAUTH2 login 401s (the notes-SSO outage
       class, 2026-11-13). host-gateway reaches the published :443 edge
       (demo/CI: traefik self-signed; fleet: host-network traefik). A
       hardcoded test/private IP dead-ends the hop just as badly and must
       not appear (W3 regression guard).
  W4 — Container identity: container_name must stay opensme-stalwart —
       traefik routing, healthchecks and operator runbooks refer to the
       container by this exact name.

Pure file inspection — no docker, runs on any fresh checkout.

Usage: python3 tests/00-static/check_webmail_sso.py
"""

import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT

STALWART_YML = ROOT / "mail" / "stalwart.yml"
PROVISION_SH = ROOT / "mail" / "stalwart" / "provision.sh"
ZITADEL_YML = ROOT / "idm" / "zitadel.yml"


# ── Parsing helpers ─────────────────────────────────────────────

def load_service(compose_path: Path, service: str) -> dict:
    """Return a parsed compose service block ({} if file/service missing)."""
    if not compose_path.exists():
        return {}
    data = yaml.safe_load(compose_path.read_text()) or {}
    return (data.get("services") or {}).get(service) or {}


def toml_section(text: str, section: str) -> str:
    """Return the body of a TOML `[section]` header.

    The body spans from the header line up to the next `[section.header]`
    line (or EOF), with the header itself excluded.
    """
    m = re.search(
        rf"^\[{re.escape(section)}\][^\n]*\n(.*?)(?=^\[|\Z)",
        text,
        re.M | re.S,
    )
    return m.group(1) if m else ""


# ── Rules ───────────────────────────────────────────────────────

def check_default_directory(result: Result) -> None:
    """W1 — the provisioner must keep the Oidc directory type.

    Only an oidc-type directory validates Zitadel access tokens
    (XOAUTH2/OAUTHBEARER from SOGo) against the userinfo endpoint and
    auto-provisions the principal on first login. Since Stalwart 1.x the
    directory is a JMAP object created by mail/stalwart/provision.sh.
    """
    if not PROVISION_SH.exists():
        result.fail(
            "mail/stalwart/provision.sh missing — cannot verify the "
            "webmail SSO directory (W1)"
        )
        return
    text = PROVISION_SH.read_text()
    m = re.search(r'upsert\s+Directory\s+[^\n]*', text)
    if m and r'\"@type\":\"Oidc' in m.group(0):
        result.ok("stalwart directory object is provisioned as @type=Oidc")
    else:
        result.fail(
            "mail/stalwart/provision.sh (W1): no upsert of a Directory "
            'with "@type":"Oidc" — without the oidc directory stalwart '
            "cannot validate Zitadel access tokens (XOAUTH2) and every "
            "webmail SSO login is refused"
        )

def check_userinfo_endpoint(result: Result) -> None:
    """W2 — the Oidc directory must validate opaque tokens via userinfo,
    discovered from the canonical https issuer.

    Stalwart 1.x performs OIDC discovery from issuerUrl: the discovery
    document's `issuer` is Zitadel's ExternalDomain (https://${ZITADEL_
    DOMAIN}) and stalwart refuses an issuerUrl that does not match it —
    the v0.x direct-userinfo hop (http://host:8081, traefik's internal-
    only idpplain entrypoint) therefore BREAKS the directory in 1.x (the
    401 challenge body is the symptom seen in CI). The issuer must be
    https://${IDP}; opaque tokens need userInfo validation and SOGo's
    tokens carry no mail scopes, so unscopedTokens must NOT stay at the
    default "reject".
    """
    if not PROVISION_SH.exists():
        result.fail(
            "mail/stalwart/provision.sh missing — cannot verify the "
            "userinfo endpoint (W2)"
        )
        return
    m = re.search(r'upsert\s+Directory\s+[^\n]*', PROVISION_SH.read_text())
    line = m.group(0) if m else ""
    ok_opaque = r'\"opaqueTokenValidation\":\"userInfo' in line
    ok_issuer = (r'\"issuerUrl\":\"https://${IDP}\"' in line
                 or r'\"issuerUrl\":\"https://${ZITADEL_DOMAIN}\"' in line)
    ok_unscoped = (r'\"unscopedTokens\":\"interoperable' in line
                   or r'\"unscopedTokens\":\"full' in line)
    ok_certs = r'\"allowInvalidCerts\":true' in line
    if ok_opaque and ok_issuer and ok_unscoped and ok_certs:
        result.ok(
            "directory issuer: https://${ZITADEL_DOMAIN} (canonical issuer, "
            "OIDC discovery), opaque-token validation=userinfo, unscoped "
            "tokens accepted, self-signed edge cert tolerated"
        )
        return
    if not ok_opaque:
        result.fail(
            "mail/stalwart/provision.sh (W2): directory must set "
            'opaqueTokenValidation=userinfo — Zitadel access tokens are '
            "opaque and would never validate"
        )
    if not ok_issuer:
        result.fail(
            "mail/stalwart/provision.sh (W2): issuerUrl must be the canonical "
            "https issuer https://${IDP} — Stalwart 1.x discovers from it and "
            "rejects an issuer that differs from the discovery document "
            "(the v0.x :8081 plain-HTTP direct hop breaks XOAUTH2); "
            f"found line {line[:120]!r}"
        )
    if not ok_unscoped:
        result.fail(
            "mail/stalwart/provision.sh (W2): unscopedTokens must be "
            'relaxed ("interoperable"/"full") — Zitadel tokens carry no '
            "mail scopes and the default policy rejects them"
        )
    if not ok_certs:
        result.fail(
            "mail/stalwart/provision.sh (W2): allowInvalidCerts must be true "
            "— the demo/CI edge serves a per-boot self-signed cert and "
            "discovery/userinfo over https would fail chain validation"
        )

def check_idp_backchannel_pin(result: Result) -> None:
    """W3 — the shared compose must pin the IdP hostname to host-gateway,
    and must not pin it to a fixed IP.

    Stalwart 1.x discovers from the canonical https issuer and dials
    ${ZITADEL_DOMAIN}:443; inside the compose network that name is also
    aliased on the zitadel container (which serves plain :8080 only), so
    an unpinned dial can hit a container with no 443 listener — discovery
    dies and every XOAUTH2 login 401s (the notes-SSO outage class,
    2026-11-13). The host-gateway pin reaches the published :443 edge in
    every topology (demo/CI: traefik self-signed; fleet: host-network
    traefik with the real cert). A hardcoded test/private IP dead-ends the
    hop instead.
    """
    svc = load_service(STALWART_YML, "stalwart")
    if not svc:
        result.fail(
            "mail/stalwart.yml: service 'stalwart' missing — cannot verify "
            "the IdP backchannel pin (W3)"
        )
        return
    hosts = svc.get("extra_hosts") or []
    entries = hosts.values() if isinstance(hosts, dict) else hosts
    hard = []
    pinned = False
    for e in entries:
        if not isinstance(e, str):
            continue
        if e.endswith(":host-gateway"):
            pinned = True
            continue
        # any non-host-gateway pin for the IdP host, or any literal
        # TEST-NET / RFC1918 / link-local target
        if "ZITADEL_DOMAIN" in e or re.search(
                r":(203\.0\.113\.|10\.|192\.168\.|"
                r"172\.(1[6-9]|2\d|3[01])\.|127\.)", e):
            hard.append(e)
    if hard:
        result.fail(
            "mail/stalwart.yml (W3): IdP backchannel must not be pinned to "
            "a hardcoded IP (got %r) — only the host-gateway pin is allowed; "
            "a fixed IP dead-ends the OIDC-discovery hop" % hard[0]
        )
        return
    if not pinned:
        result.fail(
            "mail/stalwart.yml (W3): missing '<${ZITADEL_DOMAIN}:"
            "host-gateway>' extra_hosts pin — without it, Docker DNS can "
            "resolve the IdP hostname to the zitadel container (no 443 "
            "listener), Stalwart 1.x OIDC discovery fails and every "
            "webmail XOAUTH2 login 401s"
        )
        return
        return
    result.ok(
        "stalwart IdP backchannel pinned to host-gateway (OIDC discovery "
        "over the published :443 edge in every topology)"
    )


def check_container_identity(result: Result) -> None:
    """W4 — container_name must stay opensme-stalwart.

    Traefik routing, healthchecks and operator runbooks refer to the
    container by this exact name; a rename orphans all of them.
    """
    svc = load_service(STALWART_YML, "stalwart")
    if not svc:
        result.fail(
            "mail/stalwart.yml: service 'stalwart' missing — cannot verify "
            "container_name (W4)"
        )
        return
    if svc.get("container_name") == "opensme-stalwart":
        result.ok("stalwart container_name is opensme-stalwart")
    else:
        result.fail(
            "mail/stalwart.yml (W4): container_name is "
            f"{svc.get('container_name')!r}, expected 'opensme-stalwart' — "
            "traefik labels, healthchecks and runbooks refer to the "
            "container by that exact name"
        )


def check_issuer_override(result: Result) -> None:
    """W5 — the idpplain router's Host-rewrite must also override the
    forwarded proto/port.

    The v0.x directory dialled userinfo through the internal-only
    'idpplain' entrypoint (http://host:8081); Zitadel derives the expected
    access-token issuer from X-Forwarded-Proto/Port and got
    'http://host:8081' instead of the token's real iss
    (https://<ZITADEL_DOMAIN>) → PermissionDenied at userinfo → SMTP 535
    on XOAUTH2 submission. The zitadel-idp-host middleware must therefore
    set Host + X-Forwarded-Proto=https + X-Forwarded-Port=443.
    Stalwart 1.x discovers from the canonical https issuer and no longer
    needs this hop, but the fleet overlay still routes :8081 for other
    backchannels — the pins stay contractually required.
    (Verified live 2026-10-26 from CI zitadel logs.)
    """
    if not ZITADEL_YML.exists():
        result.fail("idm/zitadel.yml missing — cannot check W5")
        return
    text = ZITADEL_YML.read_text()
    need = [
        ("traefik.http.middlewares.zitadel-idp-host.headers.customrequestheaders."
         "Host="),
        ("traefik.http.middlewares.zitadel-idp-host.headers.customrequestheaders."
         "X-Forwarded-Host="),
        ("traefik.http.middlewares.zitadel-idp-host.headers.customrequestheaders."
         "X-Forwarded-Proto=https"),
        ("traefik.http.middlewares.zitadel-idp-host.headers.customrequestheaders."
         "X-Forwarded-Port=443"),
    ]
    missing = [n for n in need if n not in text]
    if missing:
        result.fail(
            "idm/zitadel.yml (W5): idpplain userinfo would fail issuer "
            "matching — zitadel-idp-host middleware missing %s (SMTP 535 "
            "'issuer does not match' at userinfo)" % ", ".join(missing)
        )
        return
    result.ok(
        "zitadel-idp-host overrides Host + X-Forwarded-Proto/Port (issuer "
        "matches the token's https origin)"
    )


def check_directory_activated(result: Result) -> None:
    """W6 — the provisioner must activate the directory server-wide.

    Per-domain Directory.directoryId is Enterprise-only; community builds
    authenticate against the x:Authentication singleton. Without the
    activation upsert, XOAUTH2 logins hit the internal directory and every
    SSO submission 401s even though the directory object exists.
    """
    if not PROVISION_SH.exists():
        result.fail("mail/stalwart/provision.sh missing — cannot verify "
                    "directory activation (W6)")
        return
    # Activation must be a PARTIAL update of the 'singleton' object: a
    # create-style SET replaces it and silently unbinds the bootstrap
    # defaultUserRoleIds — every OIDC/JIT account then lands roleless and
    # all token logins fail with reason=authenticate (fleet outage 2026-12-01).
    src = PROVISION_SH.read_text()
    activated = ('x:Authentication/set' in src
                 and 'update\\":{\\"singleton\\":{\\"directoryId\\":\\"${OIDC_ID}' in src)
    if activated:
        result.ok("x:Authentication singleton activated via partial update "
                  "(bootstrap default role bindings preserved)")
    else:
        result.fail(
            "mail/stalwart/provision.sh (W6): missing partial update of the "
            "x:Authentication singleton (update.singleton.directoryId = "
            "${OIDC_ID}) — without it the community build authenticates "
            "against the internal directory, and a create-style SET would "
            "unbind the bootstrap default roles so every token login fails "
            "with reason=authenticate"
        )


# ── Checks ─────────────────────────────────────────────────────

def main() -> bool:
    result = Result("sme-webmail-sso")
    result.header(
        "Layer 0: webmail (stalwart) SSO backchannel — oidc directory, "
        "canonical-issuer discovery, forwarded issuer override"
    )

    check_default_directory(result)
    check_userinfo_endpoint(result)
    check_directory_activated(result)
    check_idp_backchannel_pin(result)
    check_container_identity(result)
    check_issuer_override(result)

    return result.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
