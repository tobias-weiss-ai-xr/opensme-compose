#!/usr/bin/env python3
"""
tests/00-static/check_netns_discipline.py — namespace-group safety rules (layer 0).

Born from the 2026-12-09/10 netns-reduction campaign, where every rule below
was an incident, not a theory:

  R1  A service may not declare BOTH `network_mode` and `networks`.
      docker-compose renders fine until `up` aborts with
      "mutually exclusive network_mode and networks" — seen live when the
      coexist overlay kept `networks:` for element-web after the merge.
  R2  A service with `network_mode` may not carry `extra_hosts`.
      The DAEMON rejects create ("conflicting options: custom host-to-IP
      mapping and the network mode") — seen live twice on umami-oauth2-proxy;
      the compose engine does NOT catch it, so this static gate must.
  R3  A passenger (network_mode: "service:OWNER") whose container- or
      service-name is referenced anywhere in the stack MUST have that name
      on the owner's endpoint aliases.
      Passengers get NO automatic DNS names (sogo6 lost redis for exactly
      this reason); consumers break at RUNTIME, hours after the deploy.
  R4  The netns OWNER must attach to at least one network (owners with only
      a bare `network_mode`-attached life lose every DNS name).

Chain semantics are approximated the way Compose merges: later file wins,
lists replace, mappings deep-merge. `docker compose config` remains the
authoritative gate when docker is available (compose_config.py); this test
is the docker-free backstop that CI always runs.

Usage: python3 tests/00-static/check_netns_discipline.py
Exit: 0 ok / 1 failures
"""
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from conftest import Result, ROOT  # noqa: E402

# deployment chain (mirrors roles/opensme_suite defaults; order matters)
CHAIN = [
    "docker-compose.yml", "idm/zitadel.yml", "opencloud/opencloud.yml",
    "mail/stalwart.yml", "mail/sogo6.yml", "stalwart-idpplain.yml",
    "services/camunda.yml", "services/invoice-ninja.yml", "services/paperless.yml",
    "services/notes.yml", "services/tuwunel.yml", "services/element.yml",
    "services/limesurvey.yml", "services/litellm.yml", "monitoring/dev-agent.yml",
    "monitoring/predictive-agent.yml", "monitoring/ollama.yml", "ollama-vpn.yml",
    "services/openwebui.yml", "services/ai-bot.yml", "services/intercom-broker.yml",
    "services/pipeline.yml", "prod-tuning.yml", "profiles/system-traefik.yml",
    "opensme-coexist.yml", "opensme-live.yml", "services/umami.yml",
]

NAME_TOKEN = re.compile(r"[a-z][a-z0-9-]{3,}")


def _merge(dst, src):
    for k, v in src.items() if isinstance(src, dict) else []:
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = v
    return dst


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, (list, tuple)):
        for v in node:
            yield from _strings(v)


def load_chain():
    services = {}
    for rel in CHAIN:
        p = ROOT / rel
        if not p.exists():
            continue  # role-only overlay absent from repo (drift covered elsewhere)
        doc = yaml.safe_load(p.read_text()) or {}
        _merge(services, doc.get("services") or {})
    return services


def owner_aliases(svc_doc):
    """alias set declared on any network of a service definition."""
    nets = svc_doc.get("networks")
    out = set()
    if isinstance(nets, dict):
        for cfg in nets.values():
            if isinstance(cfg, dict):
                out.update(cfg.get("aliases") or [])
    return out


def main():
    result = Result("netns discipline")
    services = load_chain()

    passengers = {}
    for name, doc in services.items():
        if not isinstance(doc, dict):
            continue
        mode = str(doc.get("network_mode") or "")
        if doc.get("networks") and mode:
            result.fail(f"R1 {name}: network_mode and networks are mutually exclusive")
        if mode and doc.get("extra_hosts"):
            result.fail(f"R2 {name}: extra_hosts cannot combine with network_mode "
                        "(daemon: conflicting options) — move the mapping to the owner")
        if mode.startswith("service:"):
            passengers[name] = mode.split(":", 1)[1]

    # every name that ANY service definition might be dialed by
    cn_of = {n: str((d or {}).get("container_name") or "") for n, d in services.items()}
    referenced = set()
    for name, doc in services.items():
        # a service's own definition mentioning ITS OWN names is not a
        # cross-service reference (overlay keys, image tags, depends_on…)
        self_names = {name, cn_of.get(name, "")}
        blob = " ".join(t for t in _strings({k: v for k, v in (doc or {}).items()
                                             if k != "container_name"})
                       for t in [t] if t)
        toks = [t for t in NAME_TOKEN.findall(blob) if t not in self_names]
        referenced.update(toks)

    for pname, owner in passengers.items():
        od = services.get(owner)
        if od is None:
            result.fail(f"R4 {pname}: network_mode owner '{owner}' not in chain")
            continue
        if not od.get("networks"):
            result.fail(f"R4 owner {owner} declares no networks — passengers "
                        "and consumers would resolve nothing")
            continue
        aliases = owner_aliases(od)
        for candidate in {cn_of.get(pname, ""), pname}:
            if candidate and candidate in referenced and candidate not in aliases:
                result.fail(
                    f"R3 {pname}: name '{candidate}' is referenced in the stack but the "
                    f"owner {owner} has no such alias — container-mode passengers get NO "
                    "automatic DNS names (sogo6/redis class); add it to the owner's "
                    "networks.<net>.aliases")

    if not result.summary():
        return 1
    result.ok(f"network_mode/extra_hosts/multinet conflicts none; "
              f"{len(passengers)} passengers alias-checked against owners")
    return 0


if __name__ == "__main__":
    sys.exit(main())
