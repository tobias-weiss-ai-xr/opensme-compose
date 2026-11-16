# 2026-11-16 opencloud healthcheck failure & fresh-recreate outcome

Host: `195.90.216.140` — main openSME-compose project (the `compose` project),
repo checkout at `/opt/opensme-compose/compose`.

## Symptom

`opensme-opencloud` was `Up (unhealthy)`:

```
sudo docker inspect -f {{.State.Health.Status}} opensme-opencloud
unhealthy          (FailingStreak was 995)
```

The healthcheck exec fails inside runc with:

```
openat etc/group: path escapes from parent
```

(each healthcheck attempt ExitCode `-1` with that one-line output). The
service itself is reachable and serves HTTP **200** via the standin
(HTTPS) route:

```
curl -sk -o /dev/null -w '%{http_code}' https://cloud.home.opensme.graphwiz.ai/
200
```

## Investigation — which compose project / files

Labels on the container carry the compose provenance:

```
sudo docker inspect opensme-opencloud --format '{{json .Config.Labels}}'
```

- `com.docker.compose.project` = `compose`
- `com.docker.compose.project.working_dir` = `/opt/opensme-compose/compose`
- `com.docker.compose.project.config_files` =
  `/opt/opensme-compose/compose/docker-compose.yml`,
  `.../idm/zitadel.yml`, `.../opencloud/opencloud.yml`,
  `.../mail/stalwart.yml`, `.../mail/sogo6.yml`,
  `.../stalwart-idpplain.yml`, `.../services/camunda.yml`,
  `.../services/invoice-ninja.yml`, `.../services/paperless.yml`,
  `.../services/notes.yml`, `.../services/synapse.yml`,
  `.../services/element.yml`, `.../services/limesurvey.yml`,
  `.../services/litellm.yml`, `.../monitoring/ollama.yml`,
  `.../services/openwebui.yml`, `.../services/ai-bot.yml`,
  `.../prod-tuning.yml`, `.../profiles/system-traefik.yml`,
  `.../opensme-coexist.yml`, `.../opensme-live.yml`
- `com.docker.compose.service` = `opencloud`

## Action taken (recreate EXACTLY ONCE)

From the project working dir (as root — `/opt/opensme-compose/compose` is
root-owned, `weiss` has no direct exec permission, so the command was run via
`sudo bash -c 'cd /opt/opensme-compose/compose && docker compose …'`):

```sh
sudo bash -c 'cd /opt/opensme-compose/compose && docker compose \
  -f docker-compose.yml -f idm/zitadel.yml -f opencloud/opencloud.yml \
  -f mail/stalwart.yml -f mail/sogo6.yml -f stalwart-idpplain.yml \
  -f services/camunda.yml -f services/invoice-ninja.yml \
  -f services/paperless.yml -f services/notes.yml \
  -f services/synapse.yml -f services/element.yml \
  -f services/limesurvey.yml -f services/litellm.yml \
  -f monitoring/ollama.yml -f services/openwebui.yml \
  -f services/ai-bot.yml -f prod-tuning.yml \
  -f profiles/system-traefik.yml -f opensme-coexist.yml \
  -f opensme-live.yml up -d --force-recreate opencloud'
```

Compose output (RC=0):

```
 Container opensme-postgres  Running
 Container opensme-opencloud  Recreate
 Container opensme-opencloud  Recreated
 Container opensme-postgres  Waiting
 Container opensme-postgres  Healthy
 Container opensme-opencloud  Starting
 Container opensme-opencloud  Started
```

Container was recreated on schedule: `StartedAt` changed from
`2026-11-15T22:20:33Z` to `2026-11-16T06:39:34Z`, `RestartCount` = 0.

## Verification after 180 s wait

quirk persists after fresh recreate; healthcheck exec is broken
platform-side; serving verified via standin route.

```
sudo docker inspect -f '{{.State.Health.Status}}|{{.State.StartedAt}}|{{.RestartCount}}' opensme-opencloud
unhealthy|2026-11-16T06:39:34.721426125Z|0

sudo docker inspect -f '{{json .State.Health.Log}}' opensme-opencloud
[{"Start":"2026-11-16T07:40:35.006010663+01:00","ExitCode":-1,"Output":"openat etc/group: path escapes from parent"},
 ... (every subsequent check identical, ExitCode -1) ...]

curl -sk -o /dev/null -w '%{http_code}' https://cloud.home.opensme.graphwiz.ai/
200
```

## Root cause

This is an OpenVZ containerd-snapshotter quirk: the container's rootfs is a
`containerd`/`runc` snapshot on an OpenVZ-backed host, and the healthcheck
`exec` cannot `openat` on `etc/group` — runc reports
`openat etc/group: path escapes from parent`. It is an artifact of the
platform's snapshotter, not of the opencloud image, compose file, or health
command. A single fresh container recreate did **not** clear it — the faulty
`openat` behaviour reproduced immediately in the healthcheck of the newly
created container.

## Status / recommended follow-up

- Do **not** keep re-running `--force-recreate`; the recreate was performed
  exactly once and did not help.
- The healthcheck exec is broken platform-side (OpenVZ snapshotter), while
  the actual service is healthy at the application layer — HTTP 200 via the
  standin HTTPS route.
- Track at the infrastructure/host level (kernel/container-runtime/snapshotter
  upgrade or host migration) to clear the runc `path escapes from parent`
  failure; after that, recreate once more so the healthcheck can pass and the
  container reports `healthy`.
```
