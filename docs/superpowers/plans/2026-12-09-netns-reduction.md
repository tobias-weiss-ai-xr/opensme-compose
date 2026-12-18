# Plan — Docker netns reduction on openedusuite (OpenVZ numiptent budget)

Date: 2026-12-09 · Host: `opensme-vm` (openedusuite.org, OpenVZ VE, limit 2000)
Status: **EXECUTED 2026-12-09** — all four merges shipped (commits 8453a98
opensme-compose, 87fbecb1+a4014503 ansible-private). Held 1755 → 1716 while a
parallel session added +4 bridge containers the same day. Two corrections to
this plan discovered live, see “Netns reduction — result” in ansible-private
`docs/openvz-numiptent-limit.md`: (a) passengers need **explicit** aliases on
the owner endpoint (Docker does NOT auto-register them), (b) netns groups must
be recreated as one unit — lone owner recreates strand passengers (found two
pre-existing split-brained groups and repaired them).

## Problem

OpenVZ charges each network namespace (netns) with fixed iptables table
entries: **44 per netns permanently** (host-node kernel; a VE reboot never
unloads them — verified 2026-12-09), plus ~11 real per-bridge-container rules.
Live state this morning: **29 netns, 49 containers, held 1800/2000, failcnt 0**
— 200 entries of headroom ≈ 3–4 further bridge containers.

`OpenVzIptablesEntriesHigh` fires above 85 % and will keep firing (matrix
route, 4 h repeat) until the namespace count drops. **Fewer namespaces is the
only remaining lever** (see ansible-private `docs/openvz-numiptent-limit.md`).

## Solution shape

Docker already runs 6 proven `network_mode: "service:X"` groups on this host
(postgres←4, invoiceninja-web←4, notes-backend←2, portal←portal-web,
paperless←gotenberg). The plan reuses that exact pattern for four candidates
that serve localhost-only consumers or share a trust domain with an existing
owner — **no new pattern, no new port publishing**:

| # | Passenger | Owner | Why safe | Gain |
|---|-----------|-------|----------|------|
| 1 | `sogo6-redis`, `sogo6-postgres` | `sogo6-server` | only consumer is sogo6-server itself (URLs already name them); both are datastores with no inbound from others | **~110** |
| 2 | `paperless-cloud-sync` | `paperless` | rclone loop → outbound to opencloud only; no listener, no Traefik | ~55 |
| 3 | `element-web` | `synapse` (opensme-tuwunel) | browser talks to `:8008` via Traefik; element nginx :8080 has no port collisions (tuwunel listens 8008 + one ephemeral only) | ~55 |
| 4 | `sogo6-ui` | `sogo6-server` | UI :3000 vs server :5000 — no collision; healthcheck uses localhost:3000, API_PROXY_TARGET uses the container-name alias → both survive | ~55 + Traefik-label simplification |

Expected: **−4 netns, held ≈1800 → ≈1580 (≈79 %)** → `EntriesHigh` (>85 %)
goes quiet. `sogo6-server` stays a bridge service: publishing its ports on a
host-network passenger would collide with Stalwart (SMTP/IMAP) on the host IP.

### Explicitly rejected (with reasons)

- **`docker-proxy-ro`, `predictive-agent`, `dev-agent` → host network**
  (~165 gain). They mount `/var/run/docker.sock` (root-equivalent). A bridge
  netns isolates that access behind a network boundary + firewall; host mode
  exposes them directly on the public IP `192.168.42.9` (INPUT rules for 8080/ <!--nosecret-->
  8081 are `8888,8081 from <rfc1918-172.16/12>` only). Risk > 55 entries ×3. <!--nosecret-->
  Also `predictive-agent` hardcodes `127.0.0.1:8081` probes — host mode would
  silently retarget those probes at the host's own services.
- **`ollama` → host network**: `ollama-vpn.yml` overlay pins
  `192.168.42.9:11434` (VPN-IP-only bind, ufw-gated). Host mode loses the <!--nosecret-->
  per-service bind control and changes the security posture documented in
  `security(ollama): pin OLLAMA_ORIGINS…` (ddb1924). Gain 55; not worth it.
- **`sogo6-ui` alone without the server merge** — pointless; the merge is
  what makes it work (see stand-in router constraint below).
- **Anything that changes published ports or adds `aliases:` churn** — Docker
  auto-registers each passenger's container- and service-name as aliases on
  the owner's endpoint (verified live: `opensme-invoiceninja-web aliases:
  [… invoiceninja-db opensme-invoiceninja …]`), so **manual aliases are not
  needed** and name resolution survives the merge inside and outside the
  netns (verified from a foreign netns: ollama resolves `invoiceninja-db`).
- **Traefik label moves for element/sogo6-ui**: Traefik **v2.11** resolves
  `container:`-mode passengers by inspecting the owner's IP
  (`config.go:343 IsContainer` branch) — labels may stay where they are.
  The portal-web "labels must move to owner" lesson predates this; do not
  cargo-cult it, but keep it as the fallback if a router 404s.

## Constraints discovered during research (why the plan looks like this)

1. **Two repos own the truth.** Compose files come from the `opensme-compose`
   checkout on the host (NOT a git repo — rsync'd; currently 17 commits behind
   the workstation clone) and are *overwritten* by `ansible-private
   roles/opensme_suite` for: `mail/sogo6.yml` (`files/mail-sogo6.yml`),
   `prod-tuning.yml`, `opensme-live.yml`, `ollama-vpn.yml`,
   `opensme-coexist.yml` (template), `stalwart-idpplain.yml`,
   `services/tuwunel.d/broker.yaml`. → `element.yml` + `paperless.yml` edits go
   to the **repo only**; `sogo6.yml` edits go to **repo + role file** (identical
   today, verified by diff).
2. **Webmail is NOT served by Traefik's docker provider.** The fleet traefik
   "deterministically ignores opensme-sogo6-ui" (role comment); the route is a
   **file-provider stand-in** whose backend IP is re-pinned from
   `docker inspect opensme-sogo6-ui` in **three** places: converge task
   `Resolve webmail backend IP` (main.yaml ~510), `webmail-sogo-redirect`
   loop item (~569), and the 5-minute `opensme-standin-refresh.timer` script
   (`repin webmail-standin.yml opensme-sogo6-ui …`, `repin webmail-sogo-
   redirect.yml …`). Passenger IPs vanish on merge → **all three must
   re-target `opensme-sogo6-server`** (or the route 502s within 5 min).
3. **`opensme-coexist.yml.j2` re-declares `element-web` and `synapse` labels**
   (fleet resolver `mytlschallenge`, `traefik.docker.network=opensme-net`).
   Later overlays merge labels for the same container — for `container:`-mode
   containers compose merge semantics for `networks:` on the *service* key
   need checking (the passenger's own `network_mode` wins; overlay
   `networks:` on a passenger service is ignored/invalid → verify in Task 2's
   config step, remove the overlay `networks:` line if compose errors).
4. **`opensme-post-reboot.service` is a self-disarmed one-off** — there is no
   general "bring everything back in dependency order" automation. Manual
   start order after any breakage: traefik → postgres → zitadel → … (AGENTS.md).
5. **Budget arithmetic**: 27 own-netns containers hold 1800 (avg ≈60 with
   published ports). Each conversion returns 44 (tax) + its own rules (~11–16
   if published). Estimate −220 for the four merges; measure, don't promise.
6. `deploy.resources` limits are ignored under plain compose (no swarm) —
   memory/CPU behaviour is unchanged by a merge.

## Execution (one phase, in this order — each phase ends at a stable fleet)

**Phase 0 — prep (no fleet impact)**
- P0.1 Update host compose checkout from the repo (17 commits behind; the
  delta touches ci/workflows + ollama OLLAMA_ORIGINS — confirm no overlay
  conflicts), or at minimum apply Tasks 2–3 files via the deploy path.
- P0.2 Record baseline: `held`, netns count, per-container entry estimate,
  `docker ps -a` list, vhost probe set (the 10 domains), alert states.

**Phase 1 — cheap merges (sogo6 db layer + cloud-sync)**
- T1 `sogo6-redis` + `sogo6-postgres` → `network_mode: "service:sogo6-server"`
  (repo **and** `roles/opensme_suite/files/mail-sogo6.yml`), drop their
  `networks:` keys.
- T2 `paperless-cloud-sync` → `network_mode: "service:paperless-ngx"` (repo
  only).
- Verify: compose config renders; recreate ONLY the four containers; sogo6
  healthchecks green; webmail login 200; paperless healthy; held dropped ≥150.

**Phase 2 — matrix edge (element into tuwunel's netns)**
- T3 `element-web` → `network_mode: "service:synapse"` (repo `element.yml`);
  check `opensme-coexist.yml.j2` element block: remove/keep `networks:`
  accordingly (constraint 3); labels stay (v2.11 container-mode resolution).
- T4 Re-create synapse first, then element. Verify: `matrix.<domain>/_matrix`
  via traefik 200/401; element page loads; WebSocket upgrade works; OIDC
  login round-trip through Zitadel; `opensme-standin` unaffected.

**Phase 3 — webmail edge (sogo6-ui into sogo6-server) + ansible stand-in re-target**
- T5 Role edits first (so the next converge doesn't 502 the route):
  - `files/mail-sogo6.yml`: sogo6-ui gets `network_mode: "service:sogo6-server"`,
    drops `networks:` (keep `traefik.docker.network=opensme-net` label).
  - `tasks/main.yaml`: `Resolve webmail backend IP` → inspect
    `opensme-sogo6-server` port 5000? **No** — stand-in points at :3000
    (the UI). Passenger port lives in the server's netns → the stand-in URL
    becomes `http://<sogo6-server ip>:3000`. Change the inspect target to
    `opensme-sogo6-server` and the `repin` lines likewise.
  - `opensme-standin-refresh.sh.j2`: both `repin webmail-*` lines →
    `opensme-sogo6-server`.
- T6 Run converge (`ansible-playbook playbooks/opensme-suite.yaml`, tag or
  full), wait for standin-refresh, verify webmail 200 + `/SOGo` redirect.

**Phase 4 — close out**
- T7 Verify held < 1700 (alert threshold 85 % = 1700) and let the next
  collector run confirm `iptables_numiptent_held` < 1700 for 15 m →
  `EntriesHigh` resolves.
- T8 Docs: `docs/openvz-numiptent-limit.md` budget table, AGENTS.md note,
  memory_store + graphiti_store.

**Rollback (per phase)**: reverse the `network_mode` line, `docker compose
up -d <service>` — the pattern is additive; no volumes, no IPs pinned in
files except the stand-in re-targets (revert those with the same edit).
Zero-sum rule holds: never start a new bridge container before the merge lands.

## Verification commands (run after every phase)

```bash
ssh opensme-vm 'awk "/numiptent/{print \$2\"/\"\$5}" /proc/user_beancounters'
ssh opensme-vm 'ls -l /proc/[0-9]*/ns/net | awk "{print \$NF}" | sort -u | wc -l'   # 29 → 27 → 26 → 25
ssh opensme-vm 'docker ps --format "{{.Names}}\t{{.Status}}" | grep -v "Up .*healthy"'  # nothing unhealthy
for h in home auth chat cloud collabora invoices notes paperless webmail matrix; do
  curl -so /dev/null -w "%{http_code} $h\n" "https://$h.home.opensme.graphwiz.ai/"; done
ssh opensme-vm 'curl -s "http://localhost:9090/api/v1/query" --data-urlencode "query=ALERTS{alertname=\"OpenVzIptablesEntriesHigh\",alertstate=\"firing\"}"'
```

## Critical review (self-audit — read before approving)

**What makes this plan conservative:** every step is the existing
`service:` pattern; no new ports; no host-network conversions of
docker-sock agents; labels stay put where the installed Traefik provably
resolves them; per-phase rollback is one line; the alert threshold gives a
hard success criterion (1700).

**Residual risks, ranked:**
1. **Stand-in re-target lag (Phase 3)** — if the ansible edit lands after the
   container recreate, the 5-min timer re-pins the router to an empty string
   (`docker inspect` on a passenger still returns its netns IPs — actually a
   passenger HAS no NetworkSettings of its own; inspect returns the
   `network_mode` target's? **No** — inspect on a passenger returns empty
   Networks → `repin` logs "no IP … keeping $f" and keeps the STALE server
   IP, which still works because the server netns now also serves :3000).
   → Failure mode degrades gracefully, but verify explicitly in T6.
2. **compose merge of overlay `networks:` onto a passenger service** (T4,
   coexist overlay). `docker compose config` catches it pre-recreate; the
   fix is deleting one line from the template. Low blast radius.
3. **Element WebSocket through shared netns** — theoretically zero impact
   (Traefik dials the netns IP either way); tested in T4 explicitly.
4. **The host checkout is not git** — drift between repo and host can
   resurrect a removed line at the next rsync. P0.1 + "edit repo AND role
   file" discipline is the mitigation; a proper git checkout on the host is
   the real fix (out of scope here, noted).
5. **Headroom illusion** — held crept 1755→1800 during the reboot morning
   from completed starts, not new containers. Post-merge re-measure; if
   the four merges return less than ~200 (published ports keep costs), the
   alert threshold, not the budget, is the thing to revisit.

**What this plan does NOT do:** reclaim the 44-tax from host-network
containers (already host-net: monitoring trio, vc-livekit, traefik — 0 tax
each), nor touch the CI VM (1364/2000, separate decision).