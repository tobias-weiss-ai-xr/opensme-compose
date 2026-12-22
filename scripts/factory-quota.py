#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 openSME Contributors
"""factory-quota.py — P5-2 quota & metering wiring for the instance factory.

One quota sheet per customer instance, computed OFFLINE from two inputs the
operator already maintains:

  * the company manifest (schema: scripts/company.example.yml) — `seats` is
    the commercial fact the whole quota sheet hangs off,
  * the tier profile (profiles/small.yml | profiles/medium.yml) — its
    `deploy.resources.limits` ARE the per-service-class resource caps, and
    its `x-quota` block (tier name, seat_max, disk sizes) is the ONE source
    of tier sizing.

What the sheet contains:

  * seat cap        — the manifest seats (contracted) plus the tier cap
                      (x-quota.seat_max); a manifest above the cap is
                      flagged, never silently clipped.
  * resource limits — per-service-class cpus/memory from the tier profile;
                      scripts/instance-factory.py renders exactly these into
                      the tenant compose (this module owns the tier→limits
                      mapping, the factory imports it — one source).
  * disk quota      — the heavyweight data volumes (postgres-data,
                      opencloud-data) sized by the tier profile, with loop
                      image AND LVM provisioning variants for the shared
                      host CT (render-only runbook — this script never
                      touches the host).

Render-always/publish-never: like every writer in this repo the quota sheet
and its compose overlay fragment are REVIEW artifacts — zero side effects,
no docker call, no network. The overlay fragment (docker-compose.quota.yml
shape) re-states the tier limits so an operator running the compose chain by
hand carries the same caps the factory rendered.

Usage:
    scripts/factory-quota.py company.yml [--tier small|medium] [--json]
                                         [--overlay PATH]
    scripts/factory-quota.py --selftest

`--selftest` renders the fixture tenant fully offline and validates the
quota invariants (seat cap mapping, limits round-trip into the rendered
compose, overlay fragment shape, disk rows, host_vars quota block).
"""
import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
PROFILES = ROOT / "profiles"
# Tier → profile. Dict ORDER is the seat-cap ladder: tier_for_seats walks it
# ascending and picks the first tier whose seat_max fits the manifest seats.
TIERS = {
    "small": PROFILES / "small.yml",
    "medium": PROFILES / "medium.yml",
}
DEFAULT_TIER = "small"            # a manifest without seats is a small org
X_QUOTA_KEY = "x-quota"           # compose-spec extension key in the profile
# The heavyweight data volumes (the ONLY ones disk-quota'd). Keys are the
# suite volume names; the factory prefixes them per tenant (<sub>-<vol>).
DISK_VOLUMES = ("postgres-data", "opencloud-data")
# Loop/LVM provisioning roots on the shared host CT.
DISK_IMG_ROOT = "/srv/opensme/tenants"        # loop images per tenant
DOCKER_VOL_ROOT = "/var/lib/docker/volumes"   # named volumes live here
LVM_VG = "vg-opensme"                         # host CT volume group


def die(msg, code=2):
    print(f"[factory-quota] x {msg}", file=sys.stderr)
    sys.exit(code)


def _load_bootstrap():
    """Import scripts/bootstrap-company.py (dash-named, hence importlib) —
    the manifest schema stays in ONE place (the factory's seam too)."""
    spec = importlib.util.spec_from_file_location(
        "bootstrap_company", str(SCRIPTS / "bootstrap-company.py"))
    if spec is None or spec.loader is None:  # pragma: no cover - layout change
        raise RuntimeError("bootstrap-company.py not found next to factory-quota.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_factory():
    """Import scripts/instance-factory.py (dash-named, hence importlib) —
    lazily, so the factory's own lazy import of THIS module never closes a
    cycle at import time (quota ↔ factory only meet at render time)."""
    spec = importlib.util.spec_from_file_location(
        "instance_factory_factory_quota", str(SCRIPTS / "instance-factory.py"))
    if spec is None or spec.loader is None:  # pragma: no cover - layout change
        raise RuntimeError("instance-factory.py not found next to factory-quota.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_manifest(path: str) -> dict:
    """The manifest as the factory sees it (schema-validated + defaults)."""
    m = _load_bootstrap().load(path)
    m.setdefault("tenant_parent", "opensme.graphwiz.ai")
    m.setdefault("mail_domain", m["subdomain"] + "." + m["tenant_parent"])
    return m


def tier_cfg(tier: str) -> dict:
    """The x-quota sizing block of a tier profile — seat_max + disk sizes."""
    path = TIERS.get(tier)
    if path is None:
        die(f"unknown tier {tier!r} — choose one of {', '.join(sorted(TIERS))}")
    if not path.is_file():
        die(f"tier profile missing: {path}")
    doc = yaml.safe_load(path.read_text()) or {}
    cfg = doc.get(X_QUOTA_KEY)
    if not isinstance(cfg, dict) or "seat_max" not in cfg:
        die(f"{path} carries no '{X_QUOTA_KEY}' sizing block "
            "(seat_max + disk) — the quota sheet would hang in the air")
    return cfg


def seat_max(tier: str) -> int:
    """The tier's seat ceiling (x-quota.seat_max)."""
    return int(tier_cfg(tier)["seat_max"])


def tier_for_seats(seats) -> str:
    """The tier that fits `seats`: the FIRST tier in TIERS order whose
    seat_max covers the count. Above every cap the ladder caps out at the
    last tier (a 200-seat org is a medium deployment plus a conversation —
    never a silently mis-sized small one)."""
    count = int(seats or 0)
    fitted = [t for t in TIERS if count <= seat_max(t)]
    return fitted[0] if fitted else list(TIERS)[-1]


def service_limits(tier: str) -> dict:
    """{service: {cpus, memory}} — the tier profile's per-service-class
    deploy.resources.limits, verbatim. Services without a limits block
    (e.g. profile-gated `donotstart` stubs) are skipped: no invented caps."""
    path = TIERS[tier]
    doc = yaml.safe_load(path.read_text()) or {}
    out = {}
    for name, svc in (doc.get("services") or {}).items():
        lim = ((svc or {}).get("deploy") or {}).get("resources") or {}
        lim = lim.get("limits")
        if isinstance(lim, dict) and lim:
            out[name] = dict(lim)
    if not out:
        die(f"{path} defines no deploy.resources.limits — nothing to quota")
    return out


def disk_rows(sub: str, tier: str) -> list:
    """Disk-quota rows for the heavyweight data volumes of ONE tenant.

    A named docker volume has no built-in size cap — the enforcement on the
    shared host CT is a sized filesystem mounted AT the volume's _data path:
    a loop image (works everywhere, even without LVM) or an LVM logical
    volume in LVM_VG. Both variants ship as render-only runbooks; this
    script never provisions anything (render-always/publish-never)."""
    sizes = tier_cfg(tier).get("disk") or {}
    rows = []
    for vol in DISK_VOLUMES:
        size = sizes.get(vol)
        if not size:
            continue
        name = f"{sub}-{vol}"  # the factory's <sub>- prefix discipline
        lv = f"{LVM_VG}/{name}"
        rows.append({
            "volume": name,
            "size": size,
            "device": f"{DISK_IMG_ROOT}/{sub}/disks/{vol}.img",
            "lv": lv,
            "target": f"{DOCKER_VOL_ROOT}/{name}/_data",
            "loop": [
                f"docker volume create {name}",
                f"truncate -s {size} {DISK_IMG_ROOT}/{sub}/disks/{vol}.img",
                f"losetup --find --show {DISK_IMG_ROOT}/{sub}/disks/{vol}.img"
                "   # prints the /dev/loopN used below",
                f"mkfs.ext4 -L {name} <loopdev>",
                f"mount <loopdev> {DOCKER_VOL_ROOT}/{name}/_data",
            ],
            "lvm": [
                f"lvcreate -L {size} -n {name} {LVM_VG}",
                f"mkfs.ext4 -L {name} {lv}",
                f"mount {lv} {DOCKER_VOL_ROOT}/{name}/_data",
            ],
        })
    return rows


def host_quota(m: dict, tier: str | None = None) -> dict:
    """The compact quota block rendered into host_vars/<sub>.yaml (the
    ansible seam): tier, seat cap, disk sizes per TENANT volume name."""
    tier = tier or tier_for_seats(m.get("seats"))
    return {
        "tier": tier,
        "seat_cap": seat_max(tier),
        "disk": {r["volume"]: r["size"] for r in disk_rows(m["subdomain"], tier)},
    }


def quota_plan(m: dict, tier: str | None = None) -> dict:
    """The full per-org quota sheet (dict, JSON-able, deterministic)."""
    tier = tier or tier_for_seats(m.get("seats"))
    seats = int(m.get("seats") or 0)
    cap = seat_max(tier)
    limits = service_limits(tier)
    return {
        "tenant": m["subdomain"],
        "company": m.get("company"),
        "seats": seats,
        "tier": tier,
        "seat_cap": cap,
        "seats_fit": seats <= cap,
        "services": limits,
        "disk": disk_rows(m["subdomain"], tier),
        "overlay": {"services": {name: {"deploy": {"resources": {"limits": lim}}}
                                 for name, lim in sorted(limits.items())}},
    }


def _dump(obj) -> str:
    """yaml-embed without PyYAML's trailing `...` document-end marker —
    scalar documents get it and it would poison concatenation/rendered
    files (the T-501a lesson)."""
    out = yaml.safe_dump(obj, sort_keys=False, default_flow_style=False,
                         allow_unicode=True, width=100).rstrip("\n")
    return "" if out == "..." else (out[:-4] if out.endswith("\n...") else out)


def overlay_text(plan: dict) -> str:
    """The compose overlay fragment (docker-compose.quota.yml shape):
    the tier limits as a `-f`-able overlay plus the x-quota provenance
    block (seat cap + disk sizes) so the artifact documents itself.
    Services the tenant bundle does not run are harmless in an overlay —
    compose merges by service name and simply never matches them."""
    sub = plan["tenant"]
    head = (
        f"# docker-compose.quota.yml — P5-2 quota overlay for tenant '{sub}'\n"
        f"# generated by scripts/factory-quota.py (tier {plan['tier']}, "
        f"seats {plan['seats']}/{plan['seat_cap']}) from the manifest + \n"
        f"# profiles/{plan['tier']}.yml — ONE sizing source with the factory "
        "render. Apply:\n"
        f"#   docker compose --project-directory <tenant dir> \\\n"
        f"#     --env-file .env.{sub} -f docker-compose.tenant.yml \\\n"
        "#     -f docker-compose.quota.yml up -d\n"
        "# Disk quota (postgres-data/opencloud-data): the sized loop/LVM\n"
        "# filesystem mounts AT the volume _data path — see the disk rows\n"
        "# of `factory-quota.py <manifest> --json` for the runbook.\n")
    return head + _dump({
        "services": plan["overlay"]["services"],
        X_QUOTA_KEY: {
            "tenant": sub,
            "tier": plan["tier"],
            "seats": plan["seats"],
            "seat_cap": plan["seat_cap"],
            "disk": {r["volume"]: r["size"] for r in plan["disk"]},
        },
    })


def quota_text(plan: dict) -> str:
    """The deterministic stdout form of the quota sheet (review-ready)."""
    sub = plan["tenant"]
    lines = [
        f"tenant        {sub}",
        f"company       {plan.get('company') or '-'}",
        f"seats         {plan['seats']} (tier cap {plan['seat_cap']}: "
        f"{'fits' if plan['seats_fit'] else 'OVER CAP — re-tier the org'})",
        f"tier          {plan['tier']} (profiles/{plan['tier']}.yml)",
        "services     (per-service-class deploy.resources.limits):",
    ]
    for name, lim in plan["services"].items():
        lines.append(f"  {name:<12} cpus={lim.get('cpus')} "
                     f"memory={lim.get('memory')}")
    lines.append("disk        (loop/LVM-backed volume quotas):")
    for row in plan["disk"]:
        lines.append(f"  {row['volume']:<28} {row['size']:>5}  "
                     f"→ mount at {row['target']}")
    return "\n".join(lines)


def assert_compose(compose: dict, plan: dict) -> list:
    """Violations of 'the rendered compose carries the tier limits'. Every
    service class the tier profile caps AND the tenant compose runs must
    carry EXACTLY the profile limits (suite defaults are overridden at
    render time, never drifted). Returns a list of complaint strings."""
    bad = []
    for name, lim in sorted(plan["services"].items()):
        svc = (compose.get("services") or {}).get(name)
        if svc is None:
            continue  # service class not part of this tenant bundle
        got = ((svc.get("deploy") or {}).get("resources") or {}).get("limits")
        if got != lim:
            bad.append(f"{name}: rendered limits {got} != tier "
                       f"{plan['tier']} limits {lim}")
    marker = compose.get(X_QUOTA_KEY) or {}
    if marker.get("tier") != plan["tier"]:
        bad.append(f"compose {X_QUOTA_KEY}.tier is {marker.get('tier')!r} "
                   f"but the plan says {plan['tier']!r}")
    if plan["seats"] and marker.get("seat_cap") != plan["seat_cap"]:
        bad.append(f"compose {X_QUOTA_KEY}.seat_cap {marker.get('seat_cap')!r} "
                   f"!= plan seat_cap {plan['seat_cap']!r}")
    return bad


# ── selftest: offline render + quota invariants ──────────────────────
def selftest() -> int:
    failures = []

    def check(name, cond, detail=""):
        tag = "PASS" if cond else "FAIL"
        print(f"[factory-quota-selftest] {tag}  {name}" +
              (f" — {detail}" if detail and not cond else ""))
        if not cond:
            failures.append(name)

    factory = _load_factory()
    fixture = ROOT / "scripts" / "company.example.yml"
    m1 = load_manifest(str(fixture))
    sub1 = m1["subdomain"]
    with tempfile.TemporaryDirectory(prefix="factory-quota-selftest-") as td:
        root = Path(td)
        t1 = factory.render(root, str(fixture))
        c1 = yaml.safe_load((t1 / "docker-compose.tenant.yml").read_text())
        hv1 = yaml.safe_load((t1 / "host_vars" / f"{sub1}.yaml").read_text())
        plan1 = quota_plan(m1)

        # seat cap from the manifest seats ────────────────────────────────
        check("seat sheet derives from the manifest seats",
              plan1["seats"] == m1["seats"] and plan1["tier"] == "small"
              and plan1["seat_cap"] == seat_max("small")
              and plan1["seats_fit"] is True)
        over = quota_plan(dict(m1, seats=10 ** 6))
        check("manifest over every cap is flagged, never clipped or stretched",
              over["seats_fit"] is False and
              over["tier"] == list(TIERS)[-1] and
              over["seat_cap"] == seat_max(list(TIERS)[-1]))
        bare = quota_plan({"company": "Bare", "subdomain": "bare"})
        check("manifest without seats defaults to the small tier",
              bare["seats"] == 0 and bare["tier"] == DEFAULT_TIER)

        # per-service-class limits come from the tier profile ─────────────
        limits = service_limits("small")
        check("tier limits are the profile deploy.resources.limits verbatim",
              limits.get("postgres") == {"cpus": "2", "memory": "1G"} and
              {"postgres", "pgbouncer", "redis", "memcached", "portal"}
              <= set(limits))

        # the rendered compose carries the limits ─────────────────────────
        bad = assert_compose(c1, plan1)
        check("rendered tenant compose carries the tier limits + x-quota "
              "marker", not bad, "; ".join(bad))

        # tier mapping actually changes the limits ────────────────────────
        m2 = dict(m1, seats=seat_max("small") + 1)
        plan2 = quota_plan(m2)
        check("seats above the small cap map to the medium tier",
              plan2["tier"] == "medium" and
              plan2["services"]["postgres"] == {"cpus": "4", "memory": "4G"})
        t2 = factory.render(root / "medium", _write_manifest(
            root / "medium", dict(m1, seats=50)))
        c2 = yaml.safe_load((t2 / "docker-compose.tenant.yml").read_text())
        bad = assert_compose(c2, plan2)
        check("a medium-tier render carries the medium limits", not bad,
              "; ".join(bad))

        # overlay fragment ────────────────────────────────────────────────
        text = overlay_text(plan1)
        frag = yaml.safe_load(text)
        check("overlay fragment parses and restates the computed limits",
              frag["services"] == plan1["overlay"]["services"] and
              frag[X_QUOTA_KEY]["tier"] == "small" and
              frag[X_QUOTA_KEY]["seat_cap"] == seat_max("small"))
        check("overlay fragment carries no '...' document-end marker",
              "\n..." not in text and not text.rstrip().endswith("..."))
        check("overlay fragment is deterministic",
              overlay_text(quota_plan(load_manifest(str(fixture)))) == text)

        # disk quota rows ─────────────────────────────────────────────────
        vols = {r["volume"] for r in plan1["disk"]}
        want = {f"{sub1}-{v}" for v in DISK_VOLUMES}
        check("disk quota covers the postgres + opencloud data volumes",
              vols == want, f"got {sorted(vols)}, want {sorted(want)}")
        med_disk = {r["volume"]: r["size"] for r in plan2["disk"]}
        check("disk sizes come from the tier profile (medium ≠ small)",
              med_disk[f"{sub1}-opencloud-data"] !=
              [r for r in plan1["disk"]
               if r["volume"] == f"{sub1}-opencloud-data"][0]["size"])
        check("every disk row ships loop + LVM provisioning variants",
              all(r.get("loop") and r.get("lvm") and r.get("size") and
                  r.get("target") for r in plan1["disk"]))

        # host_vars wiring (opensme_seats + quota block) ──────────────────
        check("host_vars carries seats + the quota block",
              hv1.get("opensme_seats") == m1["seats"] and
              hv1.get("opensme_quota", {}).get("tier") == "small" and
              hv1.get("opensme_quota", {}).get("seat_cap") == seat_max("small")
              and hv1.get("opensme_quota", {}).get("disk", {})
              .get(f"{sub1}-postgres-data"))

        # two tenants: quota volume names never collide ───────────────────
        m3 = dict(m1, subdomain="borealis", seats=3)
        t3 = factory.render(root / "borealis", _write_manifest(
            root / "borealis", m3))
        c3 = yaml.safe_load((t3 / "docker-compose.tenant.yml").read_text())
        names1 = {v.get("name") for v in (c1.get("volumes") or {}).values()}
        names3 = {v.get("name") for v in (c3.get("volumes") or {}).values()}
        clash = vols & {r["volume"] for r in disk_rows("borealis",
                                                       plan1["tier"])}
        clash |= {n for n in (names1 & names3) if n}
        check("two tenants share zero quota volume/compute names",
              not clash, str(clash))

        # sheet is JSON-able + deterministic (review artifact) ────────────
        check("quota sheet is deterministic and JSON-able",
              json.dumps(quota_plan(m1), sort_keys=True) ==
              json.dumps(quota_plan(load_manifest(str(fixture))),
                         sort_keys=True))

    if failures:
        print(f"[factory-quota-selftest] FAIL — {len(failures)} invariant(s): "
              f"{', '.join(failures)}")
        return 1
    print("[factory-quota-selftest] PASS — all quota invariants hold")
    return 0


def _write_manifest(root: Path, m: dict) -> str:
    """A throwaway manifest file (selftest fixtures)."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{m['subdomain']}.yml"
    path.write_text(yaml.safe_dump(m, sort_keys=False))
    return str(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest", nargs="?", metavar="MANIFEST",
                    help="company YAML (schema: scripts/company.example.yml)")
    ap.add_argument("--tier", choices=sorted(TIERS), default=None,
                    help="force a tier (default: inferred from manifest seats)")
    ap.add_argument("--json", action="store_true",
                    help="print the quota sheet as JSON instead of text")
    ap.add_argument("--overlay", metavar="PATH", default=None,
                    help="also write the compose overlay fragment to PATH")
    ap.add_argument("--selftest", action="store_true",
                    help="render a fixture tenant fully offline and validate "
                         "the quota invariants")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.manifest:
        ap.print_help()
        return 2
    plan = quota_plan(load_manifest(a.manifest), a.tier)
    if a.json:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
    else:
        print(quota_text(plan))
    if a.overlay:
        path = Path(a.overlay)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(overlay_text(plan))
        print(f"[factory-quota] ~ overlay fragment -> {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
