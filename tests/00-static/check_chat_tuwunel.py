#!/usr/bin/env python3
"""check_chat_tuwunel.py — the Synapse→Tuwunel cutover contract (Layer 0).

Guards the decisions that make the swap invisible to every consumer: the
service KEY stays `synapse` (DNS + broker contract + router), the image is
version-pinned (no floating :latest — the no-latest gate alone would not
catch :latest-* style drift), auth is token-gated (registration token is a
required-var, not an empty default), federation is off (tenant-internal),
the appservice directory mount is read-only, and the probes match reality
(matrix_sso disabled until the OIDC follow-up; matrix_versions defined).
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import Result  # noqa: E402
import yaml  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    r = Result("chat-tuwunel")
    r.header("Layer 0: Tuwunel cutover contract")

    def check(name, cond):
        (r.ok if cond else (lambda m="": r.fail(m)))(name)

    f = ROOT / "services" / "tuwunel.yml"
    check("old services/synapse.yml is gone", not (ROOT / "services" / "synapse.yml").exists())
    check("services/tuwunel.yml exists", f.exists())
    if not f.exists():
        return 1
    text = f.read_text()
    doc = yaml.safe_load(text)
    svc = doc["services"]["synapse"]  # KeyError→crash is also a contract signal

    check("service key kept as 'synapse' (DNS/contract stability)", "synapse" in doc["services"])
    check("container renamed to opensme-tuwunel (honesty at docker level)",
          svc.get("container_name") == "opensme-tuwunel")
    check("image version-pinned, no floating tag",
          re.fullmatch(r"ghcr\.io/matrix-construct/tuwunel:v\d+\.\d+\.\d+", svc["image"]))
    env = svc["environment"]
    check("registration token is a REQUIRED var (no silent empty default)",
          ":?CHAT_REGISTRATION_TOKEN" in env["TUWUNEL_REGISTRATION_TOKEN"])
    check("federation disabled (tenant-internal)", env["TUWUNEL_ALLOW_FEDERATION"] == "false")
    check("server_name is the single MATRIX_DOMAIN knob",
          env["TUWUNEL_SERVER_NAME"].startswith("${MATRIX_DOMAIN"))
    check("appservice dir configured", "TUWUNEL_APPSERVICE_DIR" in env)
    mounts = svc.get("volumes", [])
    check("appservice mount is read-only",
          any(":etc/tuwunel/appservices:ro" in m or m.endswith("/tuwunel.d:/etc/tuwunel/appservices:ro")
              for m in mounts))
    check("profile chat retained", svc.get("profiles") == ["chat"])
    check("no-new-privileges inherited", "no-new-privileges:true" in svc.get("security_opt", []))
    hc = svc.get("healthcheck", {})
    check("healthcheck uses the image's own probe command",
          hc.get("test") == ["CMD", "tuwunel", "--health-check"])
    labels = "\n".join(svc.get("labels", []))
    check("matrix router labels preserved", "traefik.http.routers.matrix.rule" in labels)

    # ── observability coherence ──
    b = (ROOT / "monitoring" / "blackbox" / "blueprint.yml").read_text()
    k = (ROOT / "monitoring" / "blackbox" / "blackbox.yml").read_text()
    check("matrix_sso probe re-enabled with the OIDC provider",
          re.search(r"module: matrix_sso\n\s+enabled: true", b))
    check("matrix_zitadel redirect probe wired",
          "module: matrix_zitadel" in b and "matrix_zitadel:" in k)
    check("matrix_versions module defined", "matrix_versions:" in k)

    # ── environment documentation ──
    e = (ROOT / ".env.example").read_text()
    check("CHAT_REGISTRATION_TOKEN documented", "CHAT_REGISTRATION_TOKEN=" in e)
    check("legacy SYNAPSE_DB_PASSWORD removed from .env.example",
          "SYNAPSE_DB_PASSWORD" not in e)

    return 0 if r.summary() else 1


if __name__ == "__main__":
    sys.exit(main())
