#!/usr/bin/env python3
"""
tests/run.py — Main test runner for the spec-contract-test scaffold.

Runs all test layers in order:
  Layer 0: Static validation (YAML lint, env check, secret scan)
  Layer 1: Spec compliance (compose files match specs/)
  Layer 2: Contract validation (contracts/ rules)
  Layer 3: Smoke tests (HTTP, container health — requires running stack)
  Layer 4: Integration tests (service interactions — requires running stack)
  Layer 5: E2E tests (SSO/OIDC flows — requires running stack)
  Layer 6: Security audit

Usage:
    python3 tests/run.py                    # Run all layers
    python3 tests/run.py --layer 0          # Run only layer 0
    python3 tests/run.py --layer 0,1,2      # Run layers 0, 1, 2
    python3 tests/run.py --static           # Layers 0-2 (no running stack needed)
    python3 tests/run.py --smoke            # Layer 3 only
    python3 tests/run.py --security         # Layer 6 only
    python3 tests/run.py --e2e              # Layer 5 only (requires running stack)
    python3 tests/run.py --domain example.com  # Domain for smoke tests

Exit codes:
    0 = all tests passed
    1 = one or more tests failed
"""

import sys
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Colors
GREEN = "\033[0;32m"
RED = "\033[0;31m"
YELLOW = "\033[1;33m"
BLUE = "\033[0;34m"
BOLD = "\033[1m"
NC = "\033[0m"

# Test layers
LAYERS = {
    0: {
        "name": "Static validation",
        "description": "YAML lint, env check, secret scan",
        "scripts": [
            ("YAML lint", "tests/00-static/yaml_lint.py"),
            ("Env completeness", "tests/00-static/check_env.py"),
            ("Demo .env completeness", "tests/00-static/check_demo_env.py"),
            ("Secret scan", "tests/00-static/scan_secrets.py"),
            ("Committed-artifact hygiene", "tests/00-static/check_artifacts.py"),
            ("Perf & budgets", "tests/00-static/check_perf.py"),
            ("Boot contracts", "tests/00-static/check_boot.py"),
            ("E-invoice XML ingestion contract", "tests/00-static/check_einvoice_xml_parser.py"),
            ("Compose config gate", "tests/00-static/compose_config.py"),
            ("Netns discipline (R1–R4)", "tests/00-static/check_netns_discipline.py"),
            ("Platform versions (k3s/docker)", "tests/00-static/check_platform.py"),
            ("Bootstrap seed data (BPMN) + company --online (P1-1/P1-4)", "tests/00-static/check_bootstrap.py"),
            ("BPMN compensation for AI tasks", "tests/00-static/check_bpmn_compensation.py"),
            ("Backup/restore contract", "tests/00-static/check_backup_restore.py"),
            ("Mail backend switch (XOR)", "tests/00-static/check_mail_backend.py"),
            ("CI host-port concurrency", "tests/00-static/check_ci_concurrency.py"),
            ("Portal function catalog (tiles)", "tests/00-static/check_tiles.py"),
            ("Portal component bridge (intercom)", "tests/00-static/check_bridge.py"),
            ("Portal cloud-file bridge (contract)", "tests/00-static/check_cloud_bridge.py"),
            ("Portal same-origin CORS contract", "tests/00-static/check_portal_cors.py"),
            ("WebDAV archival (opt-in sidecars)", "tests/00-static/check_webdav_archive.py"),
            ("CalDAV/CardDAV portal integration", "tests/00-static/check_caldav_portal.py"),
            ("Operaton engine-rest public block", "tests/00-static/check_engine_rest_guard.py"),
            ("Docs index contract (docs-as-contract)", "tests/00-static/check_docs_index.py"),
            ("Portal real-time events (contract)", "tests/00-static/check_events.py"),
            ("Event state sync", "tests/00-static/check_event_sync.py"),
            ("Website polish and consistency", "tests/00-static/check_website_polish.py"),
            ("Feature teaser (repeatable rig)", "tests/00-static/check_teaser.py"),
            ("DocmakerAI landing section", "tests/00-static/check_docmaker_section.py"),
            ("Events gateway", "tests/00-static/check_events_gateway.py"),
            ("Portal event producers (cloud + session)", "tests/00-static/check_event_producers.py"),
            ("Broadcast event consumer", "tests/00-static/check_broadcast_consumer.py"),
    ("Polls realtime events", "tests/00-static/check_polls_events.py"),
            ("Portal team tasks (backend contract)", "tests/00-static/check_tasks.py"),
            ("Interoperability surfaces", "tests/00-static/check_interop.py"),
            ("Zitadel OIDC client registration", "tests/00-static/check_oidc.py"),
            ("Webmail SSO backchannel (stalwart)", "tests/00-static/check_webmail_sso.py"),
            ("XOAUTH2 sidecar (paperless inbox)", "tests/00-static/check_xoauth_sidecar.py"),
            ("Mail auth records (DKIM/SPF/DMARC, P3-1)", "tests/00-static/check_mail_auth.py"),
            ("Paperless intake loop (classify → GoBD archive)", "tests/00-static/check_paperless_intake.py"),
            ("Payments wiring (Stripe → InvoiceNinja + calrs deposit)", "tests/00-static/check_payments.py"),
            ("DATEV-CSV bookkeeping exit (InvoiceNinja → Kanzlei, P2-4)", "tests/00-static/check_datev_export.py"),
            ("Quote→invoice→booking chain (Angebot numbering + CalRS org ref, P2-5)", "tests/00-static/check_quote_chain.py"),
            ("Video meetings gate (vc profile + Meet tile + calrs room URL, P3-4)", "tests/00-static/check_vc_meetings.py"),
            ("Calendar depth gate (radicale rights file + rooms/org calendars, P3-3)", "tests/00-static/check_calendar_depth.py"),
            ("Ticketing gate (nosdesk + Support tile + DB/OIDC, P4-1)", "tests/00-static/check_ticketing.py"),
            ("Shop gate (raisfast store profile + Shop tile + shop.* vhost, P4-2)", "tests/00-static/check_shop.py"),
            ("CMS website gate (crap-cms + Website tile + www vhost, P4-2)", "tests/00-static/check_cms.py"),
            ("Storefront gate (www profile + priority split + internal rest gateway, redesign v1)", "tests/00-static/check_web.py"),
            ("Surveys gate (surveys profile + Umfragen tile + PUBLIC feedback template, P4-3)", "tests/00-static/check_surveys.py"),
            ("Instance factory gate (per-customer compose projects + <sub> prefixing + secretless env, P5-1)", "tests/00-static/check_factory_core.py"),
            ("Instance factory isolation guard (two tenants share zero mutable state — networks/volumes/ports, P5-1)", "tests/00-static/check_factory_isolation.py"),
            ("Instance factory e2e acceptance (second company in <1 day: offline dry-run render + plan + DNS + cert glue, no manual steps, P5-1)", "tests/00-static/check_factory_e2e.py"),
            ("Outbound LLM payload patterns", "tests/00-static/check_outbound_patterns.py"),
            ("Notes celery broker auth", "tests/00-static/check_notes_broker.py"),
            ("Intercom API broker contract", "tests/00-static/check_intercom_broker.py"),
            ("Pipeline rubric + stage machine", "tests/00-static/check_pipeline_rubric.py"),
            ("Tenant proof page contract", "tests/00-static/check_proof_page.py"),
            ("Chat: Tuwunel cutover contract", "tests/00-static/check_chat_tuwunel.py"),
            ("Suite-monitor guards (M1–M9)", "tests/00-static/check_monitoring.py"),
            ("Status page LIVE wiring (timer, vhost, tile — P4-4)", "tests/00-static/check_status_page.py"),
            ("Daily ops digest (suite-monitor + fail2ban → one mail, P3-5)", "tests/00-static/check_notify_digest.py"),
            ("Dev-maintenance-bot agent lint", "tests/00-static/check_agent.py"),
            ("Realtime SSE gate windows (flake guard)", "tests/00-static/check_realtime_gate.py"),
            ("Ruff lint for production Python dirs", "tests/00-static/check_ruff.py"),
            ("Config-profile generator (P1-3 onboarding)", "tests/00-static/check_config_profiles.py"),
            ("Mobile rollout sheet + QR codes (P3-2 mobile first-class)", "tests/00-static/check_mobile_profiles.py"),
            ("Predictive-agent privacy/parse gate", "tests/00-static/check_predictive_agent.py"),
            ("Portal AI outbound privacy gate", "tests/00-static/check_portal_ai_privacy.py"),
            ("Backup drift guard", "tests/00-static/check_backup.py"),
            ("Restore drill contract (scratch target + marker + RTO/RPO, P6)", "tests/00-static/check_restore_drill.py"),
            ("GDPR per-user export+erase (Art. 15/17: zitadel -> postgres row-check -> paperless -> opencloud cascade, fail-closed, P6)", "tests/00-static/check_gdpr_erase.py"),
            ("Self-service data export offline core (Art. 15/20: manifest v1, redaction, step-up prompt=login+max_age=0, single-use HMAC token, 72 h TTL sweeper, 24 h rate limit, 10 GiB cap, no erase route)", "tests/00-static/check_export_service.py"),
            ("Audit-log tier (14d hot loki -> 6mo cold restic snapshot archive -> purge, P6)", "tests/00-static/check_audit_tier.py"),
            ("Client-secret rotation policy (Zitadel OIDC clients: 90d cadence, generate-new + retire-old, vault-only hand-over, offline dry-run, P6)", "tests/00-static/check_secret_rotation.py"),
            ("Env-quote hardening (brand/loader)", "tests/00-static/check_env_quote.py"),
            ("Image audit unit teeth (pin/severity)", "tests/00-static/check_image_audit.py"),
            ("Compliance report contract", "tests/00-static/check_compliance_report.py"),
            ("SSO-check SQL/URL escaping", "tests/00-static/check_sso_check_escaping.py"),
            ("Stalwart auto-ban hardening", "tests/00-static/check_stalwart_autoban.py"),
            ("SBOM/VEX supply-chain gate", "tests/00-static/check_sbom.py"),
            ("SBOM baseline flip invariant", "tests/00-static/check_sbom_baseline_flip.py"),
            ("SBOM VEX delta regression gate", "tests/00-static/check_sbom_vex_delta.py"),
            ("Test-suite coverage (no dead checks)", "tests/00-static/check_suite_coverage.py"),
            ("Factory DNS + ACME cert glue (mytlschallenge, P5-1)", "tests/00-static/check_factory_dns.py"),
            ("Quota & metering gate (seats → tier caps + disk quota, P5-2)", "tests/00-static/check_quota.py"),
            ("Factory own-domains (manifest own_domain -> per-record DNS instructions CNAME/A+TXT incl. per-org DKIM selector + backtick-quoted tenant-router Host rule + mytlschallenge, P5-3)", "tests/00-static/check_owndomains.py"),
            ("Update train gate (digest-pinned image bumps + never auto-merge + canary-first rollout with suite-monitor green gate + rollback runbook, P5-4)", "tests/00-static/check_update_train.py"),
            ("Edge security headers (CSP + XCTO/XFO/RP/PP middleware chained on every public vhost + ufw/fail2ban audit script with offline selftest, P6)", "tests/00-static/check_security_headers.py"),
            ("P6 handbooks gate (operator runbook + admin guide + consulting-only pricing note: indexed, real script refs, no license-shop language, P6)", "tests/00-static/check_handbooks.py"),
            ("Fleet ops gate (per-customer org= loki label pipeline + maintenance-window inhibit + central escalation, P5-5)", "tests/00-static/check_fleetops.py"),
            ("Live-smoke verifiers (invoice-mail→paperless indexed ≤5 min + mail-auth DNS/spam-score, offline dry-run/fixture proof, P2-2/P3-1)", "tests/00-static/check_live_smokes.py"),
            ("Mutation tests (checks have teeth)", "tests/00-static/check_mutations.py"),
        ],
        "requires_stack": False,
    },
    1: {
        "name": "Spec compliance",
        "description": "Compose files match specs/",
        "scripts": [
            ("Spec validation", "tests/01-specs/validate_specs.py"),
        ],
        "requires_stack": False,
    },
    2: {
        "name": "Contract validation",
        "description": "contracts/ rules (env, ports, health, networks, security)",
        "scripts": [
            ("Contract validation", "tests/02-contracts/validate_contracts.py"),
        ],
        "requires_stack": False,
    },
    3: {
        "name": "Smoke tests",
        "description": "HTTP endpoints, container health",
        "scripts": [
            ("Smoke tests", "tests/03-smoke/run.py"),
        ],
        "requires_stack": True,
    },
    4: {
        "name": "Integration tests",
        "description": "Cross-service wiring: DB provisioning, pgbouncer, SSO issuer, live AI proxy",
        "scripts": [
            ("Cross-service integration", "tests/04-integration/run.py"),
        ],
        "requires_stack": True,
    },
    5: {
        "name": "E2E tests",
        "description": "SSO / OIDC flows over HTTP (Zitadel, portal, apps)",
        "scripts": [
            ("E2E tests (SSO etc.)", "tests/05-e2e/run.py"),
            ("Epic user-story journeys", "tests/05-e2e/stories.py"),
        ],
        "requires_stack": True,
    },
    6: {
        "name": "Security audit",
        "description": "Exposed ports, secrets, TLS, privileges",
        "scripts": [
            ("Security audit", "tests/06-security/audit.py"),
        ],
        "requires_stack": False,
    },
    9: {
        "name": "Live fleet observability contract",
        "description": "Outside-in: published mail records + DKIM parity + the probe layer (blackbox, rules, heartbeat, dashboard)",
        "scripts": [
            ("Mail deliverability (live)", "tests/06-live/mail_dns.py"),
            ("Probe layer (live)", "tests/06-live/fleet_probes.py"),
        ],
        "requires_stack": False,
    },
    8: {
        "name": "K8s deployment",
        "description": "ArgoCD, pods, deployments, images, ingress, PVC, services, Keycloak",
        "scripts": [
            ("K8s deployment", "tests/08-k8s/run.py"),
        ],
        "requires_stack": True,
    },
}


def run_script(name: str, script_path: str, domain: str = "localhost",
               e2e: bool = False) -> tuple[bool, str]:
    """Run a test script and return (success, output)."""
    full_path = ROOT / script_path
    if not full_path.exists():
        return False, f"{script_path} not found"

    cmd = [sys.executable, str(full_path)]
    # Smoke always targets the local port. E2E and integration, by contrast,
    # resolve the domain themselves from .env (OPENSME_DOMAIN) unless the
    # caller was explicit — passing the default "localhost" would hide a
    # demo-domain .env, so only append a domain argument when --domain was
    # given. Note the two call conventions: smoke/e2e take it positionally,
    # integration takes --domain as a flag. Every stack-gated layer must
    # see the same resolved domain, or a --domain run would validate smoke
    # against one host and integration against another (silent skew).
    domain_explicit = "--domain" in sys.argv or "-d" in sys.argv \
        or "--domain=" in " ".join(sys.argv[1:])
    if "smoke" in script_path:
        cmd.append(domain)
    elif "e2e" in script_path and e2e:
        cmd.append(domain)
    elif "integration" in script_path and domain_explicit:
        cmd += ["--domain", domain]

    # Mutation tests are themselves a subprocess farm (a full shadow-copy
    # of the repo per wired check, each check run as its own python): a 120s
    # static cap lets them flap red on slower hosts. e2e gets the same
    # headroom for the same reason.
    timeout = 900 if ("e2e" in script_path or "mutations" in script_path) else 120
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(ROOT),
        )
        output = result.stdout
        if result.stderr:
            output += "\n" + result.stderr
        return result.returncode == 0, output
    except subprocess.TimeoutExpired:
        return False, f"{script_path} timed out"
    except Exception as e:
        return False, f"{script_path}: {e}"


def main():
    import argparse
    parser = argparse.ArgumentParser(description="openSME test runner")
    parser.add_argument("--layer", type=str, default=None,
                        help="Comma-separated layer numbers (e.g. 0,1,2)")
    parser.add_argument("--static", action="store_true",
                        help="Run only static layers (0-2, no running stack)")
    parser.add_argument("--smoke", action="store_true",
                        help="Run only smoke tests (layer 3)")
    parser.add_argument("--security", action="store_true",
                        help="Run only security audit (layer 6)")
    parser.add_argument("--e2e", action="store_true",
                        help="Run only e2e tests (layer 5, requires running stack)")
    parser.add_argument("--live-mail", action="store_true",
                        help="Outside-in deliverability probe against the live fleet (RUN_LIVE=1)")
    parser.add_argument("--k8s", action="store_true",
                        help="Run only k8s deployment tests (layer 8)")
    parser.add_argument("--domain", type=str, default="localhost",
                        help="Domain for smoke tests (default: localhost)")
    args = parser.parse_args()

    # Determine which layers to run
    if args.static:
        layers_to_run = [0, 1, 2]
    elif args.smoke:
        layers_to_run = [3]
    elif args.security:
        layers_to_run = [6]
    elif args.e2e:
        layers_to_run = [5]
    elif args.live_mail:
        layers_to_run = [9]
    elif args.k8s:
        layers_to_run = [8]
    elif args.layer:
        layers_to_run = [int(x) for x in args.layer.split(",")]
    else:
        layers_to_run = [0, 1, 2, 3, 4, 6]  # 5 (E2E) & 8 (k8s) stay opt-in:
        # E2E needs Zitadel PAT + fully provisioned stores (long, ~420s),
        # k8s needs kubectl + a cluster. Layer 4 (integration) self-skips
        # per-service when a part isn't running — same contract as smoke.

    print(f"\n{BOLD}╔══════════════════════════════════════════════════════════════╗{NC}")
    print(f"{BOLD}║  openSME — Spec / Contract / Test Scaffold             ║{NC}")
    print(f"{BOLD}╚══════════════════════════════════════════════════════════════╝{NC}")
    print(f"\n  Domain: {BLUE}{args.domain}{NC}")
    print(f"  Layers: {BLUE}{', '.join(str(layer) for layer in layers_to_run)}{NC}")

    total_pass = 0
    total_fail = 0
    layer_results = {}

    for layer_num in sorted(layers_to_run):
        layer = LAYERS.get(layer_num)
        if not layer:
            print(f"\n{YELLOW}Layer {layer_num}: unknown{NC}")
            continue

        print(f"\n{BOLD}═══ Layer {layer_num}: {layer['name']} ═══{NC}")
        print(f"{BLUE}    {layer['description']}{NC}")

        if layer["requires_stack"]:
            # Check if stack is running
            # Layer 8 checks kubectl, not docker compose
            if layer_num == 8:
                try:
                    ps = subprocess.run(
                        ["kubectl", "cluster-info", "--request-timeout=10s"],
                        capture_output=True, text=True, timeout=15,
                    )
                    if ps.returncode != 0:
                        print(f"  {YELLOW}⚠ kubectl not reachable — skipping layer {layer_num}{NC}")
                        layer_results[layer_num] = "skipped"
                        continue
                except Exception:
                    print(f"  {YELLOW}⚠ kubectl not available — skipping layer {layer_num}{NC}")
                    layer_results[layer_num] = "skipped"
                    continue
            else:
                try:
                    ps = subprocess.run(
                        ["docker", "compose", "ps", "--format", "{{.Name}}"],
                        capture_output=True, text=True, timeout=10,
                        cwd=str(ROOT)
                    )
                    if not ps.stdout.strip():
                        print(f"  {YELLOW}⚠ Stack not running — skipping layer {layer_num}{NC}")
                        layer_results[layer_num] = "skipped"
                        continue
                except Exception:
                    print(f"  {YELLOW}⚠ Cannot check Docker — skipping layer {layer_num}{NC}")
                    layer_results[layer_num] = "skipped"
                    continue

        if not layer["scripts"]:
            print(f"  {YELLOW}⚠ Layer {layer_num} not yet implemented{NC}")
            layer_results[layer_num] = "not-implemented"
            continue

        layer_pass = 0
        layer_fail = 0
        for script_name, script_path in layer["scripts"]:
            print(f"\n  {BOLD}── {script_name} ──{NC}")
            e2e_explicit = "--domain" in sys.argv or "-d" in sys.argv
            ok, output = run_script(script_name, script_path, args.domain,
                                    e2e=e2e_explicit)
            print(output.rstrip())
            if ok:
                layer_pass += 1
            else:
                layer_fail += 1

        total_pass += layer_pass
        total_fail += layer_fail
        layer_results[layer_num] = "pass" if layer_fail == 0 else "fail"

    # Summary
    print(f"\n{BOLD}╔══════════════════════════════════════════════════════════════╗{NC}")
    print(f"{BOLD}║  Summary                                                    ║{NC}")
    print(f"{BOLD}╠══════════════════════════════════════════════════════════════╣{NC}")
    for layer_num in sorted(layers_to_run):
        status = layer_results.get(layer_num, "not-run")
        icon = {"pass": f"{GREEN}✓{NC}", "fail": f"{RED}✗{NC}",
                "skipped": f"{YELLOW}○{NC}", "not-implemented": f"{YELLOW}○{NC}",
                "not-run": f"{BLUE}—{NC}"}.get(status, f"{BLUE}?{NC}")
        layer = LAYERS.get(layer_num, {})
        name = layer.get("name", f"Layer {layer_num}")
        print(f"  {icon} Layer {layer_num}: {name}")

    # Total line stays PLAIN TEXT (no ANSI codes): gate scripts and CI
    # summary parsers grep it verbatim, e.g. `[0-9]+ passed, *0 failed` —
    # color codes between "passed" and "," would break that contract.
    print(f"\n  Total: {total_pass} passed, {total_fail} failed")
    print(f"{BOLD}╚══════════════════════════════════════════════════════════════╝{NC}")

    return total_fail == 0


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
