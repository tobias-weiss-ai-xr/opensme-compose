#!/usr/bin/env python3
"""
tests/00-static/check_payments.py — Layer 0 gate for P2-3 payments:
Stripe credentials from the company bootstrap manifest → Invoice Ninja
payment settings, reused by the calrs deposit flow.

Why this exists (the campaign's "money loop", P2-3): a German SME needs
card payments on its invoices AND a deposit on every booking, wired to ONE
provider — a second Stripe account per service would split the money trail
and break the GoBD/DATEV reconciliation story. The company manifest is the
declaration point; scripts/bootstrap-company.py is the single entry point
that pushes the credentials into Invoice Ninja's company gateway
(Settings → Online Payments, REST `POST /api/v1/gateways`).

The contract this check pins, offline (no stack, no Stripe, no Ninja):

  R1 — Manifest schema: `payments:` is accepted (provider / deposit_%
       / deposit currency / push_payments), unknown or invalid values
       fail fast.
  R2 — Secret hygiene: the credentials NEVER travel in the manifest (a
       repo-tracked YAML is not a secret store). The plan renders only
       the env var NAMES (STRIPE_SECRET_KEY / STRIPE_PUBLISHABLE_KEY);
       the push reads the values from the operator environment; nothing
       is printed back.
  R3 — The push: `--online --push-payments` (or manifest
       `payments.push_payments: true`) queries the company gateway by its
       provider key first (query-then-create), creates a missing gateway
       with the credential config, converges drifted credentials via PUT,
       and skips an equal one — the same idempotence discipline
       check_bootstrap.py pins for the Zitadel org and check_mail_auth.py
       for the DNS records. Invoice Ninja authenticates with X-API-TOKEN
       (its own seam, _ninja_http — not a Bearer token, not X-API-Key).
  R4 — Gate closed by default: a plain --online renders the payments plan
       and performs ZERO Ninja writes (the same render-always/push-gated
       discipline as the P3-1 DNS publish). Missing credentials or a
       missing API token fail FAST with a message naming the env var.
  R5 — calrs deposit reuse: the deposit flow reuses exactly this gateway —
       the plan pins booking_source=calrs, the per-booking invoice link
       base and the deposit share/currency; calrs holds no payment keys of
       its own, and services/invoice-ninja.yml declares no STRIPE_* env
       (a dead variable would suggest otherwise). docs/payments.md
       documents the whole loop.

Both transport seams (_http for Zitadel, _ninja_http for Invoice Ninja)
are monkeypatched with recording stubs — no real network is ever touched.

Usage:  python3 tests/00-static/check_payments.py
Exit:   0 pass, 1 fail.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result, ROOT  # noqa: E402

COMPANY_SCRIPT = ROOT / "scripts" / "bootstrap-company.py"
INVOICE_YML = ROOT / "services" / "invoice-ninja.yml"
PAYMENTS_DOC = ROOT / "docs" / "payments.md"

MANIFEST_DOMAIN = "testwerk.opensme.graphwiz.ai"
NINJA_BASE = "https://invoices.testwerk.opensme.graphwiz.ai"
GATEWAY_KEY = "3b52ac4d1f0d37f5cd1c9feed3e239f7"  # Ninja's Stripe registry key
FAKE_SECRET = "sk_test_fixture"
FAKE_PUBLISHABLE = "pk_test_fixture"
FAKE_TOKEN = "ninja-api-token-fixture"

# A valid company manifest (schema: scripts/company.example.yml) with the
# P2-3 payments block and the push gate OPEN (the offline journeys push
# through the stub).
MANIFEST_PAYMENTS = f"""\
company: Testwerk GmbH
subdomain: testwerk
tenant_parent: opensme.graphwiz.ai
admins:
  - email: admin@{MANIFEST_DOMAIN}
payments:
  provider: stripe
  deposit_percentage: 30
  deposit_currency: EUR
  push_payments: true
"""

# Same manifest with the gate CLOSED (the default): render, never push.
MANIFEST_INERT = MANIFEST_PAYMENTS.replace("  push_payments: true\n", "")

# Every env knob the payments render/push reads — sanitized around each
# journey so an operator shell (ambient STRIPE_*/INVOICENINJA_* exports)
# cannot flip an assertion. Restored afterwards.
PAYMENTS_ENV_KNOBS = (
    "STRIPE_SECRET_KEY", "STRIPE_PUBLISHABLE_KEY",
    "INVOICENINJA_API_TOKEN", "INVOICENINJA_URL", "OPENSME_DOMAIN",
    "ZITADEL_PAT", "E2E_ZITADEL_PAT", "ZITADEL_DOMAIN", "IDP_URL",
    "ZITADEL_API",
)


# ── module loading / env hygiene ────────────────────────────────────────────

def _load_module():
    """Import scripts/bootstrap-company.py (dash-named, ergo importlib)."""
    spec = importlib.util.spec_from_file_location(
        "bootstrap_company_payments", str(COMPANY_SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def sanitized_env(**overrides):
    """Run the block with a deterministic payments/Zitadel environment: the
    payment knobs are REMOVED (no ambient operator shell), then the given
    overrides applied. Everything is restored on exit."""
    saved = {k: os.environ.get(k) for k in PAYMENTS_ENV_KNOBS}
    try:
        for k in PAYMENTS_ENV_KNOBS:
            os.environ.pop(k, None)
        os.environ.update(overrides)
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _write_manifest(text: str) -> Path:
    td = tempfile.mkdtemp(prefix="opensme-payments-")
    p = Path(td) / "company.yml"
    p.write_text(text, encoding="utf-8")
    return p


# ── the Invoice Ninja stub ──────────────────────────────────────────────────

class FakeNinjaApi:
    """Recording stub for the module's _ninja_http() seam: an in-memory
    Invoice Ninja company-gateway store. Answers the endpoints the
    bootstrap uses and records every call (method, url, body, api_token)
    so the journeys can pin the exact write sequence AND the auth header."""

    def __init__(self, gateways=()):
        # each gateway: {"id": str, "gateway_key": str, "config": dict}
        self.gateways = [dict(g) for g in gateways]
        self.calls = []

    def __call__(self, method, url, body=None, api_token=None, timeout=30):
        self.calls.append((method, url,
                           json.loads(json.dumps(body or {})), api_token))
        base = NINJA_BASE
        if url == f"{base}/api/v1/gateways" and method == "POST":
            gw = {"id": f"gw{len(self.gateways) + 1}", **body}
            self.gateways.append(gw)
            return 201, {"data": gw}
        if url.startswith(f"{base}/api/v1/gateways/") and method == "PUT":
            gid = url.rsplit("/", 1)[-1]
            for gw in self.gateways:
                if gw["id"] == gid:
                    gw.update(body)
                    return 200, {"data": gw}
            return 404, {"message": "not found"}
        if url == f"{base}/api/v1/gateways?gateway_key={GATEWAY_KEY}" \
                and method == "GET":
            return 200, {"data": [g for g in self.gateways
                                  if g.get("gateway_key") == GATEWAY_KEY]}
        raise AssertionError(f"unexpected Invoice Ninja transport call: "
                             f"{method} {url}")

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PUT")]


class FakeZitadelApi:
    """Recording stub for the module's _http() seam (the org step must
    still complete for --online to reach the payments step)."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, url, body=None, token=None, org=None,
                 timeout=30):
        self.calls.append((method, url))
        if url.endswith("/v2/organizations/_search"):
            return 200, {"result": []}
        if url.endswith("/v2/organizations"):
            return 201, {"id": "org-1"}
        if url.endswith("/v2/users/human"):
            return 201, {"userId": "u1"}
        raise AssertionError(f"unexpected Zitadel transport call: "
                             f"{method} {url}")


def _run_online(mod, manifest_text, ninja, extra_args=(), env=None):
    """Run --online in-process with both transport seams stubbed.
    Returns (rc, stdout, stderr). SystemExit (die) is caught and reported
    as rc. `env` adds journey-specific knobs on top of the sanitized base
    (defaults: Zitadel PAT + Ninja token + test-mode Stripe keys)."""
    manifest = _write_manifest(manifest_text)
    mod._http = FakeZitadelApi()
    mod._ninja_http = ninja
    journey_env = {
        "ZITADEL_PAT": "test-pat",
        "ZITADEL_DOMAIN": "auth.testwerk.example",
        "INVOICENINJA_API_TOKEN": FAKE_TOKEN,
        "STRIPE_SECRET_KEY": FAKE_SECRET,
        "STRIPE_PUBLISHABLE_KEY": FAKE_PUBLISHABLE,
    }
    journey_env.update(env or {})
    err, out = io.StringIO(), io.StringIO()
    with sanitized_env(**journey_env):
        try:
            with contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(out):
                rc = mod.main([str(manifest), "--online",
                               "--skip", "sogo", "--skip", "element",
                               *extra_args])
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


# ── 1. static wiring in the bootstrap script ────────────────────────────────

def check_static_wiring(result: Result, mod) -> None:
    result.header("Layer 0: P2-3 payments wiring in bootstrap-company.py")
    if not COMPANY_SCRIPT.is_file():
        result.fail("scripts/bootstrap-company.py missing")
        return

    if "payments" in getattr(mod, "ALLOWED", []):
        result.ok("manifest schema accepts the payments block "
                  "(scripts/bootstrap-company.py ALLOWED)")
    else:
        result.fail("manifest schema does not accept a payments block — "
                    "P2-3 cannot be declared per company")

    if getattr(mod, "STRIPE_SECRET_ENV", "") == "STRIPE_SECRET_KEY" and \
            getattr(mod, "STRIPE_PUBLISHABLE_ENV", "") == \
            "STRIPE_PUBLISHABLE_KEY":
        result.ok("Stripe credential env vars pinned: STRIPE_SECRET_KEY + "
                  "STRIPE_PUBLISHABLE_KEY (read from the operator "
                  "environment, never the manifest)")
    else:
        result.fail("bootstrap must read STRIPE_SECRET_KEY / "
                    "STRIPE_PUBLISHABLE_KEY from the environment")

    gw_keys = getattr(mod, "NINJA_GATEWAY_KEYS", {})
    if isinstance(gw_keys, dict) and len(gw_keys.get("stripe") or "") == 32:
        result.ok("Invoice Ninja gateway registry maps stripe → its v5 "
                  "gateway_key (company gateway row references the "
                  "provider by key, not name)")
    else:
        result.fail("NINJA_GATEWAY_KEYS must map stripe to Invoice Ninja "
                    "v5's Stripe gateway_key")

    src = COMPANY_SCRIPT.read_text()
    if "def _ninja_http(" in src and "X-API-TOKEN" in src:
        result.ok("Invoice Ninja transport seam _ninja_http() exists and "
                  "authenticates with X-API-TOKEN (Ninja is not a Bearer/"
                  "X-API-Key provider — dedicated seam, stubbable)")
    else:
        result.fail("bootstrap needs a dedicated _ninja_http() seam using "
                    "the X-API-TOKEN header")

    if "gateways?gateway_key=" in src:
        result.ok("push queries the company gateway by provider key first "
                  "(query-then-create idempotence)")
    else:
        result.fail("push must query /api/v1/gateways?gateway_key=… before "
                    "creating (a rerun must not stack duplicate gateways)")

    if "# IDEMPOTENCE GUARD: query-then-create" in src:
        result.ok("the Ninja gateway step carries the marked idempotence "
                  "guard (mutation tooth target)")
    else:
        result.fail("the Ninja gateway query-then-create guard line "
                    "disappeared — the mutation tooth has nothing to flip")

    leaks = re.findall(r"\bs[kt]_(live|test)_[A-Za-z0-9]{20,}\b", src)
    if not leaks:
        result.ok("no credential-shaped literals in the bootstrap script "
                  "(creds travel via env, never in code)")
    else:
        result.fail(f"credential-shaped literal(s) in "
                    f"scripts/bootstrap-company.py: {leaks[:3]}")


# ── 2. compose must NOT carry dead Stripe env ───────────────────────────────

def check_invoice_compose(result: Result) -> None:
    result.header("Layer 0: invoice-ninja.yml stays free of Stripe env")
    if not INVOICE_YML.is_file():
        result.fail("services/invoice-ninja.yml missing")
        return
    try:
        data = yaml.safe_load(INVOICE_YML.read_text())
    except yaml.YAMLError as e:
        result.fail(f"services/invoice-ninja.yml: invalid YAML: {e}")
        return

    stripe_env = []
    for name, svc in (data.get("services") or {}).items():
        env = (svc or {}).get("environment") or {}
        pairs = env.items() if isinstance(env, dict) else \
            [tuple(e.split("=", 1)) for e in env if isinstance(e, str)]
        for k, v in pairs:
            if "STRIPE" in str(k).upper() or "STRIPE" in str(v or "").upper():
                stripe_env.append(f"{name}:{k}")
    if stripe_env:
        result.fail(f"compose declares STRIPE_* env ({stripe_env[:3]}) — "
                    "dead config: Ninja keeps gateway settings per company "
                    "in its DB; creds are pushed by bootstrap-company.py "
                    "(--push-payments), see docs/payments.md")
    else:
        result.ok("no STRIPE_* env in any invoiceninja service — payments "
                  "are per-company, pushed by the bootstrap")

    head = INVOICE_YML.read_text()
    if "docs/payments.md" in head and "bootstrap-company.py" in head:
        result.ok("invoice-ninja.yml documents the P2-3 flow (creds pushed "
                  "by bootstrap-company.py, calrs deposit reuse)")
    else:
        result.fail("invoice-ninja.yml must document the P2-3 payments "
                    "flow (docs/payments.md + bootstrap-company.py) so the "
                    "no-env contract is discoverable")


# ── 3. manifest schema + secret-free plan (offline) ─────────────────────────

def check_manifest_schema(result: Result, mod) -> None:
    result.header("Layer 0: payments manifest schema + secret-free plan")
    env = {k: v for k, v in os.environ.items()}
    for k in PAYMENTS_ENV_KNOBS:
        env.pop(k, None)

    dry = subprocess.run(
        [sys.executable, str(COMPANY_SCRIPT), str(_write_manifest(
            MANIFEST_INERT)), "--dry-run"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env,
    )
    if dry.returncode != 0:
        result.fail(f"dry-run with a payments block exits "
                    f"{dry.returncode}: {dry.stderr.strip()}")
        return
    result.ok("payments block accepted by the manifest loader")

    try:
        plan = json.loads(dry.stdout)
    except Exception as e:
        result.fail(f"dry-run stdout is not JSON: {e}")
        return
    pay = plan.get("payments") or {}
    if pay.get("provider") == "stripe" and pay.get("gateway_key") == \
            GATEWAY_KEY:
        result.ok("plan renders the payments provider + Ninja gateway_key")
    else:
        result.fail(f"plan payments section wrong: {pay!r}")
    dep = pay.get("deposit") or {}
    if dep.get("percentage") == 30 and dep.get("currency") == "EUR":
        result.ok("plan renders the calrs deposit share (30% EUR default "
                  "overridable per manifest)")
    else:
        result.fail(f"plan deposit section wrong: {dep!r}")
    if pay.get("secret_key_env") == "STRIPE_SECRET_KEY" and \
            pay.get("publishable_key_env") == "STRIPE_PUBLISHABLE_KEY":
        result.ok("plan names the credential env vars (values never render "
                  "into the auditable plan)")
    else:
        result.fail("plan must name STRIPE_SECRET_KEY/"
                    "STRIPE_PUBLISHABLE_KEY, not carry values")
    if "sk_" not in dry.stdout and "pk_" not in dry.stdout:
        result.ok("plan is secret-free (no credential-shaped value in the "
                  "rendered JSON)")
    else:
        result.fail("plan leaked a credential-shaped value")

    for bad_manifest, marker in (
        (MANIFEST_INERT.replace("  provider: stripe\n",
                                "  provider: sepa_ssp\n", 1),
         "payments.provider"),
        (MANIFEST_INERT + "  unknown_payment_field: 1\n",
         "unknown payments key"),
        (MANIFEST_INERT.replace("  deposit_percentage: 30\n",
                                "  deposit_percentage: 0\n", 1),
         "deposit_percentage"),
        (MANIFEST_INERT.replace("  deposit_currency: EUR\n",
                                "  deposit_currency: euro\n", 1),
         "deposit_currency"),
    ):
        bad_run = subprocess.run(
            [sys.executable, str(COMPANY_SCRIPT),
             str(_write_manifest(bad_manifest)),
             "--dry-run"],
            capture_output=True, text=True, timeout=60, cwd=str(ROOT),
            env=env,
        )
        if bad_run.returncode != 0 and marker in bad_run.stderr:
            result.ok(f"invalid payments manifest fails fast ({marker})")
        else:
            result.fail(f"invalid payments manifest accepted ({marker}, "
                        f"rc={bad_run.returncode}): {bad_run.stderr.strip()}")


# ── 4. stubbed-transport journeys ───────────────────────────────────────────

def check_gateway_journeys(result: Result, mod) -> None:
    result.header("Layer 0: Invoice Ninja gateway journeys (stubbed "
                  "transports, no network)")

    # ── 4a. the push: query → create, X-API-TOKEN, creds from env ──────
    ninja = FakeNinjaApi()
    rc, out, err = _run_online(mod, MANIFEST_INERT, ninja,
                               extra_args=("--push-payments",))
    seq = [(c[0], c[1]) for c in ninja.calls]
    if rc == 0 and seq == [
        ("GET", f"{NINJA_BASE}/api/v1/gateways?gateway_key={GATEWAY_KEY}"),
        ("POST", f"{NINJA_BASE}/api/v1/gateways"),
    ]:
        result.ok("--push-payments performs the expected Ninja call "
                  "sequence (query-then-create)")
    else:
        result.fail(f"--push-payments call sequence wrong (rc={rc}): {seq!r}")
        return
    body = ninja.calls[1][2]
    if body.get("gateway_key") == GATEWAY_KEY and \
            body.get("config", {}).get("stripe_api_key") == FAKE_SECRET and \
            body.get("config", {}).get("stripe_publishable_key") == \
            FAKE_PUBLISHABLE:
        result.ok("gateway POST carries the credential config from the "
                  "operator environment (secret + publishable key)")
    else:
        result.fail(f"gateway POST config wrong: {body!r}")
    if ninja.calls[0][3] == FAKE_TOKEN and ninja.calls[1][3] == FAKE_TOKEN:
        result.ok("both Ninja calls authenticate with X-API-TOKEN "
                  "(INVOICENINJA_API_TOKEN)")
    else:
        result.fail("Ninja calls must carry the X-API-TOKEN credential")
    if FAKE_SECRET in out + err or FAKE_PUBLISHABLE in out + err:
        result.fail("push printed a credential value back")
    else:
        result.ok("credential values are never printed (secret hygiene)")

    # ── 4b. the manifest gate opens the same push ──────────────────────
    ninja = FakeNinjaApi()
    rc, _out, _err = _run_online(mod, MANIFEST_PAYMENTS, ninja)
    if rc == 0 and len(ninja.writes()) == 1:
        result.ok("manifest payments.push_payments: true opens the push "
                  "without the CLI flag")
    else:
        result.fail(f"manifest push gate did not fire (rc={rc}, writes="
                    f"{len(ninja.writes())})")

    # ── 4c. gate closed: plain --online performs zero Ninja writes ─────
    ninja = FakeNinjaApi()
    rc, _out, err = _run_online(mod, MANIFEST_INERT, ninja)
    if rc == 0 and ninja.calls == []:
        result.ok("gate closed: plain --online renders the plan and makes "
                  "ZERO Invoice Ninja calls")
    else:
        result.fail(f"gate closed but Ninja was called (rc={rc}): "
                    f"{[c[1] for c in ninja.calls]!r}")
    if "payment push not requested" in err:
        result.ok("closed gate is announced (payments plan is review-ready)")
    else:
        result.fail("closed-gate rerun no longer announces that the push "
                    "is off — the operator cannot tell plan from push")

    # ── 4d. idempotent rerun: equal gateway → query only, no writes ────
    ninja = FakeNinjaApi(gateways=[{
        "id": "gw-existing", "gateway_key": GATEWAY_KEY,
        "config": {"stripe_api_key": FAKE_SECRET,
                   "stripe_publishable_key": FAKE_PUBLISHABLE,
                   "stripe_account_id": ""}}])
    rc, out, _err = _run_online(mod, MANIFEST_INERT, ninja,
                                extra_args=("--push-payments",))
    if rc == 0 and ninja.writes() == [] and "already configured" in out:
        result.ok("idempotent rerun queries first and skips the equal "
                  "gateway (query-then-create guard)")
    else:
        result.fail(f"idempotent rerun wrote to Ninja (rc={rc}, writes="
                    f"{[c[1] for c in ninja.writes()]})")

    # ── 4e. drifted credentials → converged via PUT, no duplicate ──────
    ninja = FakeNinjaApi(gateways=[{
        "id": "gw-drift", "gateway_key": GATEWAY_KEY,
        "config": {"stripe_api_key": "sk_test_rotated_away",
                   "stripe_publishable_key": "pk_test_old",
                   "stripe_account_id": ""}}])
    rc, _out, _err = _run_online(mod, MANIFEST_INERT, ninja,
                                 extra_args=("--push-payments",))
    puts = [c for c in ninja.calls if c[0] == "PUT"]
    posts = [c for c in ninja.calls if c[0] == "POST"]
    if rc == 0 and len(puts) == 1 and not posts and \
            puts[0][2].get("config", {}).get("stripe_publishable_key") == \
            FAKE_PUBLISHABLE:
        result.ok("drifted credentials are converged via PUT (no duplicate "
                  "gateway, key rotation lands in the existing row)")
    else:
        result.fail(f"drift convergence wrong (rc={rc}, PUT={len(puts)}, "
                    f"POST={len(posts)})")

    # ── 4f. missing credentials / token fail FAST with the var named ───
    for env_over, marker in (
        ({"STRIPE_SECRET_KEY": ""}, "STRIPE_SECRET_KEY"),
        ({"STRIPE_PUBLISHABLE_KEY": ""}, "STRIPE_PUBLISHABLE_KEY"),
        ({"INVOICENINJA_API_TOKEN": ""}, "INVOICENINJA_API_TOKEN"),
    ):
        ninja = FakeNinjaApi()
        rc, _out, err = _run_online(mod, MANIFEST_INERT, ninja,
                                    extra_args=("--push-payments",),
                                    env=env_over)
        if rc != 0 and marker in err and ninja.calls == []:
            result.ok(f"missing {marker} fails fast before any Ninja call")
        else:
            result.fail(f"missing {marker} did not fail fast (rc={rc}, "
                        f"calls={len(ninja.calls)})")

    # ── 4g. --skip payments silences the whole step ────────────────────
    ninja = FakeNinjaApi()
    rc, out, err = _run_online(mod, MANIFEST_PAYMENTS, ninja,
                               extra_args=("--skip", "payments"))
    if rc == 0 and ninja.calls == [] and "calrs deposits" not in out + err:
        result.ok("--skip payments bypasses the step entirely")
    else:
        result.fail(f"--skip payments did not bypass (rc={rc}, "
                    f"calls={len(ninja.calls)})")


# ── 5. calrs deposit reuse ──────────────────────────────────────────────────

def check_calrs_deposit_reuse(result: Result, mod) -> None:
    result.header("Layer 0: calrs deposit flow reuses the same provider")
    with sanitized_env():
        try:
            plan = mod.payments_plan({
                "company": "Testwerk GmbH", "subdomain": "testwerk",
                "tenant_parent": "opensme.graphwiz.ai",
                "payments": {"provider": "stripe",
                             "deposit_percentage": 30},
            })
        except Exception as e:  # noqa: BLE001 — any failure is a red test
            result.fail(f"payments_plan() raised: {e}")
            return

    dep = plan.get("deposit") or {}
    if dep.get("booking_source") == "calrs":
        result.ok("plan pins the booking source: deposits come from calrs "
                  "bookings")
    else:
        result.fail(f"plan deposit does not pin booking_source=calrs: "
                    f"{dep!r}")
    link = dep.get("invoice_link_base") or ""
    if link == f"{plan.get('ninja_base')}/client/invoice":
        result.ok("deposit invoice links live under the Invoice Ninja "
                  "client-invitation base (per-booking link per booking)")
    else:
        result.fail(f"deposit invoice_link_base wrong: {link!r} (expected "
                    f"{plan.get('ninja_base')}/client/invoice)")
    if dep.get("percentage") == 30 and dep.get("currency") == "EUR":
        result.ok("deposit defaults: 30% of the booking price in EUR")
    else:
        result.fail(f"deposit defaults wrong: {dep!r}")

    if not PAYMENTS_DOC.is_file():
        result.fail("docs/payments.md missing — the P2-3 loop (Stripe setup, "
                    "manifest fields, calrs deposit reuse) is undocumented")
        return
    doc = PAYMENTS_DOC.read_text()
    need = ["STRIPE_SECRET_KEY", "STRIPE_PUBLISHABLE_KEY", "calrs",
            "deposit", "push-payments", "gateway_key", "INVOICENINJA_API_TOKEN"]
    missing = [n for n in need if n not in doc]
    if not missing:
        result.ok("docs/payments.md documents Stripe setup, manifest fields "
                  "and the calrs deposit reuse")
    else:
        result.fail(f"docs/payments.md missing topic(s): {missing}")
    if re.search(r"calrs[^\n]{0,200}(reus|same gateway|no keys|no payment)",
                 doc, re.I) or re.search(
                    r"(reus|same gateway|no keys|no payment)[^\n]{0,200}calrs",
                    doc, re.I):
        result.ok("docs/payments.md states the reuse contract: calrs holds "
                  "no payment keys of its own")
    else:
        result.fail("docs/payments.md must state that the calrs deposit flow "
                    "reuses the bootstrap-pushed company gateway (one "
                    "provider, no second Stripe account)")


def main() -> int:
    result = Result("payments-wiring-p2-3")
    mod = _load_module()
    if mod is None:
        result.fail("scripts/bootstrap-company.py does not import as a module")
        return 1 if not result.summary() else 1
    check_static_wiring(result, mod)
    check_invoice_compose(result)
    check_manifest_schema(result, mod)
    check_gateway_journeys(result, mod)
    check_calrs_deposit_reuse(result, mod)
    return 0 if result.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
