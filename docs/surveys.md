# Surveys / customer feedback (P4-3)

Status: adopted into the core stack (`services/limesurvey.yml`, service
`limesurvey`, enabled with the opt-in `surveys` profile). The compose
fragment, the **Umfragen** tile and the edge contract are green and gated
by Layer 0; the standard public feedback survey is created by one
idempotent script — `scripts/surveys-template.sh`.

This is the **feature view**: how customers give feedback — a PUBLIC
survey link — and how the team runs the tool. The gate that pins all of
it offline is `tests/00-static/check_surveys.py` (Layer 0).

## What a user gets

1. **Portal tile "Umfragen"** — `SURVEYS_URL` renders the tile on the Rust
   portal (`contracts/tiles.yml`, catalog entry `surveys`); the tile
   target is service `limesurvey` behind the `surveys` router.
   `SURVEYS_URL` is declared in `.env.example`; empty = tile hidden.
2. **Surveys under their own vhost** — `https://surveys.<OPENSME_DOMAIN>`
   serves LimeSurvey CE (question types, branching logic, multilingual
   surveys, tokens/invitations, CSV/SPSS/R export).
3. **The standard public feedback survey** — `scripts/surveys-template.sh
   --apply` creates the template `customer-feedback-v1`
   ("Ihr Feedback zur openSME Suite", 2 groups, 6 questions, 5-point /
   yes-no / long-text) and **activates** it, so the respondent link is
   immediately shareable — with `anonymized=Y` set before activation, so
   respondent IPs are never stored.

## Public vs. internal — who needs what

This is the one surface of the suite whose *end-user* side is deliberately
**public**, while its administration stays **internal**:

| Surface | Who | Authentication |
|---|---|---|
| Respondent link `surveys.<OPENSME_DOMAIN>/index.php/<sid>` | anyone the link is shared with (customers, workshop attendees) | **PUBLIC — no login and no SSO, no participant tokens.** Anonymous **and IP-free** responses: the template sets `anonymized=Y` before activation, so LimeSurvey drops the respondent's IP address at source — a public form that logged IPs would collect personal data it never needs (DSGVO). `allowpublicregistration`/`tokenanswerspersistence` stay `N` so no half-enabled token mode re-gates the link |
| Admin UI (authoring, results, export) | the operator/team | **INTERNAL** — LimeSurvey's own login, provisioned from `SURVEYS_ADMIN_USER`/`SURVEYS_ADMIN_PASSWORD` (suite-local credentials, only effective on first start) |
| RemoteControl JSON-RPC API (`/admin/remotecontrol`) | scripts (`scripts/limesurvey-rpc.sh`, `surveys-template.sh`) | **INTERNAL** — admin credentials; the JSON RPC interface is **disabled by default** in the community image. Enable per deployment with `scripts/limesurvey-rpc.sh enable-rpc` (patches `config.php` — lost on container recreate, re-run after upgrades/recreates) |

The tile catalog itself is signed-in portal content (`contracts/tiles.yml`
preamble) — the *tile* is visible to signed-in members, the *survey link*
it opens works for anonymous respondents. That split is the point of
P4-3: feedback comes from people who never log in.

## Enable it (operator)

```bash
# .env: SURVEYS_URL=https://surveys.<OPENSME_DOMAIN> (or set SURVEYS_DOMAIN)
#       SURVEYS_DB_PASSWORD=…   SURVEYS_ADMIN_PASSWORD=…
COMPOSE_PROFILES="default,surveys" docker compose up -d limesurvey
# JSON-RPC on (needed by the scripts; config.php is lost on recreate):
scripts/limesurvey-rpc.sh enable-rpc --restart
# the standard public feedback survey (idempotent — rerun = no-op):
# (password comes from the env var SURVEYS_ADMIN_PASSWORD, never a literal here)
SURVEYS_ADMIN_PASSWORD="$SURVEYS_ADMIN_PASSWORD" scripts/surveys-template.sh --apply
```

`--apply` is **idempotent by title**: it lists the surveys first
(`list_surveys`) and only creates the template when none carries the
pinned title yet — a rerun (or a run against an already-provisioned
deployment) reports the existing sid and changes nothing. On create it
walks the RemoteControl API `add_survey → add_group ×2 → add_question ×6
→ set_survey_properties → activate_survey → release_session_key` and
prints the resulting public respondent link. The canonical sid is
`100001` (override with `SURVEYS_TEMPLATE_SID` if taken).

## Validate / adapt offline

```bash
scripts/surveys-template.sh --render                    # the definition JSON
scripts/surveys-template.sh --render | scripts/surveys-template.sh --check -
scripts/surveys-template.sh --selftest                  # contract green, every violation red,
                                                        # create vs no-op idempotence proven
```

`--check` enforces the template contract: identity (pinned id + title —
the idempotence key), public access (anonymous, no tokens, no SSO,
participant-table knobs closed, respondent IPs stripped via
`anonymized=Y` — togglable only before activation, which the apply order
`set_survey_properties → activate_survey` guarantees), internal admin
(env-referenced credentials only — the definition never carries a
credential value), and the question set (LS types `5`/`Y`/`T` —
creatable via RemoteControl without `.lsq` imports — unique codes, at
least one mandatory question). To fork the survey, fork the template id
with it; the title stays the lookup key of the stock template.

## Data & ops

* Survey definitions + responses live in the suite PostgreSQL
  (`limesurvey_db`, `pg_dumpall` in `scripts/backup.sh`); uploaded files
  live in the `limesurvey-uploads` volume (tarred by `backup.sh`).
* `limesurvey-cloud-sync` (same `surveys` profile) mirrors uploads to
  OpenCloud → `Umfragen/LimeSurvey` every minute via the shared WebDAV
  account; it idles when `CLOUD_WEBDAV_URL` is unset.
* Upgrades: bump `LIMESURVEY_TAG` in `.env`, then
  `docker compose up -d limesurvey` — schema migrations run on first
  request. Re-run `limesurvey-rpc.sh enable-rpc` after container
  recreates/upgrades.

## Edge recap

| Concern | Contract |
|---|---|
| vhost | `surveys.<OPENSME_DOMAIN>` — **backtick-quoted** `Host(\`${SURVEYS_DOMAIN:-surveys.${OPENSME_DOMAIN:-…}\`)}` rule (unquoted Host() = router created permanently disabled, vhost 404s) |
| entrypoint / TLS | `websecure` + `tls=true` + `letsencrypt` resolver |
| network | `opensme-net` service attach (docker-provider); the cloud-sync sidecar shares the service netns (`network_mode: service:limesurvey`) |
| backend port | `8080` (`URL_FORMAT=path`, `LISTEN_PORT=8080`) |
| health | container healthcheck curls `http://127.0.0.1:8080/` |
| DB | `limesurvey_db` / `limesurvey_user`, password fail-closed via `SURVEYS_DB_PASSWORD` |

## Gate

`tests/00-static/check_surveys.py` (Layer 0, offline) asserts the whole
contract above: the `surveys` profile render (service + cloud-sync
sidecar), the labels incl. the Host quoting, healthcheck/volume/limits,
the fail-closed DB password, the tiles.yml `Umfragen` entry, the
template script (public/no-token/no-SSO contract, query-then-create
idempotence, offline `--selftest`/`--render`/`--check` runs), the
docs wiring (this file + docs/README.md + the VALIDATION inventory), the
DSGVO anonymization (`anonymized=Y` pinned in script, rendered
definition and this doc) and the mutation tooth. Tooth
`surveys-host-rule-unquoted` in `tests/00-static/check_mutations.py`
proves the quoting assertion bites.
