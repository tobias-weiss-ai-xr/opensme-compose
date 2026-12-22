#!/usr/bin/env bash
#
# surveys-template.sh — P4-3 standard PUBLIC customer-feedback survey.
#
# The Umfragen service (LimeSurvey CE, services/limesurvey.yml, opt-in
# `surveys` profile) is the suite's ONE tile whose respondent surface is
# deliberately PUBLIC: an activated survey link
# (https://surveys.<OPENSME_DOMAIN>/index.php/<sid>) is answered
# anonymously — no login, no SSO, no participant tokens. The admin side
# (survey authoring, the RemoteControl JSON-RPC API) stays INTERNAL and
# rides the suite-local SURVEYS_ADMIN_USER/SURVEYS_ADMIN_PASSWORD
# credentials — never Zitadel, never the tenant session.
#
# This script owns the STANDARD public feedback template
# (`customer-feedback-v1`) and makes creating it on a deployment an
# idempotent one-liner:
#
#   ./scripts/surveys-template.sh --render                # print the survey definition (offline)
#   ./scripts/surveys-template.sh --check d.json          # validate a definition against the contract ('-' = stdin)
#   ./scripts/surveys-template.sh --selftest              # offline round-trip: contract green,
#                                                         # every violation red, idempotence proven
#   ./scripts/surveys-template.sh --apply                 # create it on the deployment (idempotent:
#                                                         # query-then-create by title → rerun = no-op)
#
# Idempotence: --apply lists the surveys first (list_surveys) and only
# creates the template when no survey carries its pinned title yet — a
# second run (or a rerun after a partial create) reports the existing sid
# and changes NOTHING. On create it walks the RemoteControl API:
# add_survey → add_group ×2 → add_question ×6 → set_survey_properties
# (public/anonymous settings) → activate_survey → release_session_key.
#
# Contract (validated offline by --check/--selftest, see docs/surveys.md):
#   T*  identity   — template id `customer-feedback-v1`, pinned title
#                    `Ihr Feedback zur openSME Suite`, language `de`, sid
#                    100000..999999 (SURVEYS_TEMPLATE_SID overrides, default 100001)
#   P*  public     — access.public + anonymous MUST be true, tokens_required
#                    and SSO MUST be false; the participant-table knobs
#                    (allowpublicregistration/tokenanswerspersistence) stay
#                    "N", and anonymized=Y strips respondent IPs at source
#                    (DSGVO — only togglable before activation, which
#                    --apply's set-properties-then-activate order guarantees)
#   I*  internal   — admin rides SURVEYS_ADMIN_USER/SURVEYS_ADMIN_PASSWORD,
#                    RPC path /admin/remotecontrol, RPC disabled by default;
#                    the definition NEVER carries credential VALUES
#   Q*  questions  — 2 groups, 6 questions, LS types 5/Y/T only (creatable
#                    via RemoteControl without .lsq imports), unique codes,
#                    at least one mandatory question
#
# Credential/URL resolution (first hit wins) — same convention as
# scripts/limesurvey-rpc.sh:
#   1. LS_USER / LS_PASSWORD / LS_RPC_URL / LS_SURVEYS_URL environment
#   2. SURVEYS_ADMIN_USER / SURVEYS_ADMIN_PASSWORD / SURVEYS_URL environment
#   3. deployed compose env file (LS_ENV_FILE, default
#      /opt/opensme-compose/compose/.env; read-only fallback, secrets are
#      never echoed)
#
# Requirements: bash + python3 (stdlib only — no curl, no jq, no deps).
# Offline modes (--render/--check/--selftest) never touch the network;
# gate: tests/00-static/check_surveys.py (Layer 0).

set -euo pipefail

SURVEYS_PY="$(cat <<'SURVEYS_PY_EOF'
"""Embedded stdlib-only engine of surveys-template.sh (offline validator +
RemoteControl apply). Passed via -c so stdin stays free for `--check -`."""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

# ── the template identity (T*) ───────────────────────────────────────────────
TEMPLATE_ID = "customer-feedback-v1"
SURVEY_TITLE = "Ihr Feedback zur openSME Suite"
SURVEY_LANG = "de"
SURVEY_FORMAT = "G"                 # all-in-one page format
SURVEY_ID_DEFAULT = 100001          # canonical sid (limesurvey-rpc.sh examples use the 100000 range)
RPC_PATH = "/admin/remotecontrol"
ENV_FILE = os.environ.get("LS_ENV_FILE", "/opt/opensme-compose/compose/.env")

# ── the PUBLIC access contract (P*) — anonymous respondents, no login ───────
# tokens_required=False is the load-bearing half: a survey without a
# participant table answers its public URL for anyone; the two LS
# properties below keep the participant-table knobs closed so no half-
# enabled token mode silently re-gates the link.
ACCESS_PUBLIC = True
ACCESS_ANONYMOUS = True
ACCESS_TOKENS_REQUIRED = False
ACCESS_SSO = False
PUBLIC_PROPERTIES = {
    "allowpublicregistration": "N",
    "tokenanswerspersistence": "N",
    "allowsave": "Y",
    # anonymized=Y makes LimeSurvey drop the respondent's IP address at
    # source — a PUBLIC feedback form that logged IPs would collect
    # personal data it never needs (DSGVO). The flag is only togglable
    # BEFORE activation; --apply sets these properties before
    # activate_survey, so the ordering already guarantees it.
    "anonymized": "Y",
}

# ── the INTERNAL admin contract (I*) ─────────────────────────────────────────
ADMIN_USER_ENV = "SURVEYS_ADMIN_USER"
ADMIN_PASSWORD_ENV = "SURVEYS_ADMIN_PASSWORD"

# ── questions (Q*) — types creatable via RemoteControl add_question ─────────
QUESTION_TYPES = {
    "5": "5-point array (5 Point Choice)",
    "Y": "yes/no",
    "T": "long free text",
}
CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,19}$")   # LS question code shape

GROUPS = [
    {
        "title": "Allgemein",
        "questions": [
            {"code": "Q1", "type": "5", "mandatory": "Y",
             "text": "Wie zufrieden sind Sie insgesamt mit der openSME Suite? "
                     "(1 = sehr unzufrieden, 5 = sehr zufrieden)"},
            {"code": "Q2", "type": "Y", "mandatory": "N",
             "text": "Würden Sie die Suite einem anderen Unternehmen weiterempfehlen?"},
            {"code": "Q3", "type": "5", "mandatory": "N",
             "text": "Wie einfach konnten Sie die Werkzeuge bedienen? "
                     "(1 = sehr schwer, 5 = sehr leicht)"},
        ],
    },
    {
        "title": "Offenes Feedback",
        "questions": [
            {"code": "Q4", "type": "T", "mandatory": "N",
             "text": "Was funktioniert aus Ihrer Sicht besonders gut?"},
            {"code": "Q5", "type": "T", "mandatory": "N",
             "text": "Was sollten wir verbessern?"},
            {"code": "Q6", "type": "T", "mandatory": "N",
             "text": "E-Mail-Adresse für eine Rückfrage (freiwillig)"},
        ],
    },
]

CREDENTIAL_KEY_RE = re.compile(r"(password|secret|token|passwort)", re.I)


def die(code, msg):
    print(f"surveys-template: {msg}", file=sys.stderr)
    sys.exit(code)


# ── definition document ──────────────────────────────────────────────────────
def render(survey_id=None):
    """The standard public feedback survey as a JSON-able document."""
    return {
        "template": TEMPLATE_ID,
        "survey": {
            "id": int(survey_id or int(
                os.environ.get("SURVEYS_TEMPLATE_SID", SURVEY_ID_DEFAULT))),
            "title": SURVEY_TITLE,
            "language": SURVEY_LANG,
            "format": SURVEY_FORMAT,
        },
        "access": {
            "public": ACCESS_PUBLIC,
            "anonymous": ACCESS_ANONYMOUS,
            "tokens_required": ACCESS_TOKENS_REQUIRED,
            "sso": ACCESS_SSO,
            "properties": dict(PUBLIC_PROPERTIES),
        },
        "admin": {
            "internal_only": True,
            "user_env": ADMIN_USER_ENV,
            "password_env": ADMIN_PASSWORD_ENV,
            "rpc_path": RPC_PATH,
            "rpc_enabled_by_default": False,
        },
        "groups": json.loads(json.dumps(GROUPS)),  # deep copy
    }


def _walk_credential_values(node, path=""):
    """Yield paths of keys that LOOK like credentials but carry a value.

    Env-var REFERENCES (all-caps shape, e.g. SURVEYS_ADMIN_PASSWORD) and
    LimeSurvey's Y/N property flags are names/switches, not secrets."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if CREDENTIAL_KEY_RE.search(str(key)) and isinstance(value, str) \
                    and value.strip() and value not in ("Y", "N") \
                    and not re.fullmatch(r"[A-Z0-9_]+", value.strip()):
                yield here
            yield from _walk_credential_values(value, here)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from _walk_credential_values(item, f"{path}[{i}]")


def validate(doc):
    """Return the list of contract violations (empty = definition holds)."""
    bad = []
    if not isinstance(doc, dict):
        bad.append("T0 the definition is a JSON object")
        return bad

    # ── identity (T) ─────────────────────────────────────────────────────
    if doc.get("template") != TEMPLATE_ID:
        bad.append(f"T1 template must be {TEMPLATE_ID!r} (fork the id when "
                   f"you fork the survey), got {doc.get('template')!r}")
    survey = doc.get("survey") or {}
    if survey.get("title") != SURVEY_TITLE:
        bad.append(f"T2 survey.title must stay {SURVEY_TITLE!r} — the pinned "
                   "title is what --apply's query-then-create idempotence "
                   f"matches on, got {survey.get('title')!r}")
    if survey.get("language") != SURVEY_LANG:
        bad.append(f"T3 survey.language must be {SURVEY_LANG!r}, got "
                   f"{survey.get('language')!r}")
    sid = survey.get("id")
    if not isinstance(sid, int) or not 100000 <= sid <= 999999:
        bad.append(f"T4 survey.id must be an int in 100000..999999 (the "
                   f"LimeSurvey template-sid range), got {sid!r}")
    if survey.get("format") != SURVEY_FORMAT:
        bad.append(f"T5 survey.format must be {SURVEY_FORMAT!r} (one page — "
                   f"a feedback form paginated across steps loses "
                   f"respondents), got {survey.get('format')!r}")

    # ── public access (P) ────────────────────────────────────────────────
    access = doc.get("access") or {}
    if access.get("public") is not True:
        bad.append("P1 access.public must be true — a customer-feedback "
                   "survey behind a login is unreachable for exactly the "
                   "audience it asks")
    if access.get("anonymous") is not True:
        bad.append("P2 access.anonymous must be true (responses are not "
                   "tied to suite identities)")
    if access.get("tokens_required") is not False:
        bad.append("P3 access.tokens_required must be false — a participant "
                   "table re-gates the public link")
    if access.get("sso") is not False:
        bad.append("P4 access.sso must be false — respondents need no SSO; "
                   "only the admin surface is authenticated")
    props = access.get("properties") or {}
    for key, want in PUBLIC_PROPERTIES.items():
        if props.get(key) != want:
            bad.append(f"P5 access.properties.{key} must be {want!r} (the "
                       "participant-table knobs stay closed), got "
                       f"{props.get(key)!r}")

    # ── internal admin (I) ───────────────────────────────────────────────
    admin = doc.get("admin") or {}
    if admin.get("user_env") != ADMIN_USER_ENV \
            or admin.get("password_env") != ADMIN_PASSWORD_ENV:
        bad.append(f"I1 the admin surface rides {ADMIN_USER_ENV}/"
                   f"{ADMIN_PASSWORD_ENV} (suite-local, never hardcoded "
                   "credentials), got "
                   f"{admin.get('user_env')!r}/{admin.get('password_env')!r}")
    if admin.get("rpc_path") != RPC_PATH:
        bad.append(f"I2 admin.rpc_path must be {RPC_PATH!r}, got "
                   f"{admin.get('rpc_path')!r}")
    if admin.get("internal_only") is not True:
        bad.append("I3 admin.internal_only must be true — authoring and the "
                   "RPC API are authenticated, unlike the public respondent "
                   "link")
    for path in _walk_credential_values(doc):
        bad.append(f"I4 the definition must never carry a credential VALUE "
                   f"({path}) — reference the env var instead")

    # ── questions (Q) ────────────────────────────────────────────────────
    groups = doc.get("groups")
    if not isinstance(groups, list) or not groups:
        bad.append("Q1 the definition carries at least one question group")
        return bad
    codes = []
    mandatory = 0
    for gi, group in enumerate(groups, 1):
        if not isinstance(group, dict) or not str(group.get("title") or "").strip():
            bad.append(f"Q1 group {gi} has a title")
            continue
        questions = group.get("questions")
        if not isinstance(questions, list) or not questions:
            bad.append(f"Q1 group {gi} ({group.get('title')!r}) carries at "
                       "least one question")
            continue
        for qi, q in enumerate(questions, 1):
            label = f"question {gi}.{qi}"
            code = str(q.get("code") or "")
            if not CODE_RE.match(code):
                bad.append(f"Q2 {label} ({code!r}): the question code is "
                           "alphanumeric, starts with a letter, ≤ 20 chars "
                           "(LimeSurvey SGQA shape)")
            codes.append(code)
            if q.get("type") not in QUESTION_TYPES:
                bad.append(f"Q3 {label} ({q.get('code')!r}): type must be "
                           f"one of {sorted(QUESTION_TYPES)} — the types "
                           "RemoteControl add_question can create without "
                           "an .lsq import, got "
                           f"{q.get('type')!r}")
            if q.get("mandatory") not in ("Y", "N"):
                bad.append(f"Q4 {label} ({q.get('code')!r}): mandatory is "
                           f"'Y' or 'N', got {q.get('mandatory')!r}")
            elif q.get("mandatory") == "Y":
                mandatory += 1
            text = str(q.get("text") or "").strip()
            if not text or len(text) > 1000:
                bad.append(f"Q5 {label} ({q.get('code')!r}): the question "
                           "text is non-empty and ≤ 1000 chars")
    if len(codes) != len(set(codes)):
        dupes = sorted({c for c in codes if codes.count(c) > 1})
        bad.append(f"Q2 question codes are unique, duplicated: {dupes}")
    if mandatory < 1:
        bad.append("Q6 at least one question is mandatory — a feedback form "
                   "that forces nothing collects nothing (the template pins "
                   "the overall-satisfaction question Q1)")

    # every declared group/question also shapes the create plan — count them
    n_q = sum(len(g.get("questions") or []) for g in groups)
    if n_q < 4:
        bad.append(f"Q7 the template carries at least 4 questions (the "
                   f"standard feedback set has 6), got {n_q}")
    return bad


# ── idempotence plan (query-then-create) ─────────────────────────────────────
def plan(doc, existing):
    """What --apply would do: noop when a survey with the pinned title
    exists, else the ordered RemoteControl call list to create it."""
    title = str((doc.get("survey") or {}).get("title") or "").strip().lower()
    for row in existing or []:
        if str(row.get("surveyls_title") or "").strip().lower() == title:
            return {"action": "noop", "sid": int(row.get("sid")), "calls": []}
    calls = ["add_survey"]
    for group in doc.get("groups") or []:
        calls.append("add_group")
        calls += ["add_question"] * len(group.get("questions") or [])
    calls += ["set_survey_properties", "activate_survey", "release_session_key"]
    return {"action": "create", "sid": (doc.get("survey") or {}).get("id"),
            "calls": calls}


# ── offline round-trip ───────────────────────────────────────────────────────
def selftest():
    failures = []

    def expect_ok(label, doc):
        bad = validate(doc)
        if bad:
            failures.append(f"{label}: expected GREEN, got red: {bad}")

    def expect_red(label, doc, needle):
        bad = validate(doc)
        if not bad:
            failures.append(f"{label}: expected RED (…{needle}…), was green")
        elif not any(needle in b for b in bad):
            failures.append(f"{label}: expected a violation naming "
                            f"{needle!r}, got: {bad}")

    doc = render()

    # the standard template holds
    expect_ok("standard-template", doc)

    # identity drift
    expect_red("template-id-dropped", {**doc, "template": "my-form"},
               "T1")
    expect_red("title-renamed",
               {**doc, "survey": {**doc["survey"], "title": "Feedback"}},
               "T2")

    # public access flipped off — the exact sloppy edits that silently
    # re-gate the respondent link
    expect_red("public-off",
               {**doc, "access": {**doc["access"], "public": False}}, "P1")
    expect_red("tokens-required",
               {**doc, "access": {**doc["access"], "tokens_required": True}},
               "P3")
    expect_red("sso-required",
               {**doc, "access": {**doc["access"], "sso": True}}, "P4")
    expect_red("public-registration-open",
               {**doc, "access": {**doc["access"], "properties":
                   {**doc["access"]["properties"],
                    "allowpublicregistration": "Y"}}}, "P5")
    expect_red("ip-logging-re-enabled",
               {**doc, "access": {**doc["access"], "properties":
                   {**doc["access"]["properties"], "anonymized": "N"}}},
               "P5")

    # internal admin drift
    expect_red("credentials-hardcoded",
               {**doc, "admin": {**doc["admin"], "password_env":
                   "s3cret-value"}}, "I1")
    expect_red("credential-value-embedded",
               {**doc, "admin": {**doc["admin"], "rpc_password":
                   "hunter2"}}, "I4")

    # question drift
    broken = json.loads(json.dumps(doc))
    broken["groups"][0]["questions"][0]["type"] = "X"
    expect_red("unknown-question-type", broken, "Q3")
    broken = json.loads(json.dumps(doc))
    broken["groups"][1]["questions"][1]["code"] = \
        broken["groups"][1]["questions"][0]["code"]
    expect_red("duplicate-codes", broken, "Q2")
    broken = json.loads(json.dumps(doc))
    for g in broken["groups"]:
        for q in g["questions"]:
            q["mandatory"] = "N"
    expect_red("nothing-mandatory", broken, "Q6")

    # ── idempotence: query-then-create ───────────────────────────────────
    create = plan(doc, [])
    if create["action"] != "create" or create["calls"][0] != "add_survey" \
            or "activate_survey" not in create["calls"] \
            or "set_survey_properties" not in create["calls"]:
        failures.append(f"empty deployment: expected a create plan, got "
                        f"{create}")
    if create["calls"].count("add_survey") != 1:
        failures.append("create plan adds the survey exactly once, got "
                        f"{create['calls']}")
    existing = [{"sid": doc["survey"]["id"],
                 "surveyls_title": doc["survey"]["title"], "active": "N"}]
    noop = plan(doc, existing)
    if noop["action"] != "noop" or noop["calls"]:
        failures.append(f"rerun over an existing template: expected a "
                        f"no-op plan (0 calls), got {noop}")
    other = plan(doc, [{"sid": 100002, "surveyls_title": "Andere Umfrage"}])
    if other["action"] != "create":
        failures.append("an unrelated survey must not satisfy the "
                        f"template lookup, got {other}")

    if failures:
        for f in failures:
            print(f"FAIL selftest: {f}", file=sys.stderr)
        die(1, f"--selftest failed ({len(failures)} surprise(s))")
    print("OK: selftest — template green, every contract mutation red, "
          "idempotence (create vs no-op) proven.")


# ── live apply (RemoteControl JSON-RPC; mirrors limesurvey-rpc.sh) ──────────
def resolve_env_file():
    """Deployed .env fallback (never overrides the caller's environment;
    secrets are parsed but never echoed)."""
    values = {}
    try:
        with open(ENV_FILE, encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                line = line.strip().rstrip("\r")
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                if key in (ADMIN_USER_ENV, ADMIN_PASSWORD_ENV, "SURVEYS_URL"):
                    value = value.strip().strip('"').strip("'")
                    values[key] = value
    except OSError:
        pass
    return values


def rpc(url, payload, timeout=30):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode()
    if not raw:
        die(3, "empty RPC answer — wrong credentials or the JSON-RPC "
               "interface is disabled (scripts/limesurvey-rpc.sh "
               "enable-rpc turns it on)")
    envelope = json.loads(raw)
    result = envelope.get("result")
    if isinstance(result, dict) and result.get("status"):
        die(3, f"LimeSurvey RPC: {result['status']}")
    return result


def main(argv):
    p = argparse.ArgumentParser(
        prog="surveys-template.sh",
        description="P4-3 standard PUBLIC customer-feedback survey "
                    "(idempotent RemoteControl create + offline validator)")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--render", action="store_true",
                      help="print the survey definition JSON (offline)")
    mode.add_argument("--check", metavar="FILE",
                      help="validate a definition ('-' = stdin; offline)")
    mode.add_argument("--selftest", action="store_true",
                      help="offline round-trip: contract green, every "
                           "violation red, idempotence proven")
    mode.add_argument("--apply", action="store_true",
                      help="create the template on the deployment "
                           "(idempotent query-then-create)")
    args = p.parse_args(argv)

    if args.render:
        print(json.dumps(render(), indent=2, ensure_ascii=False))
        return 0

    if args.selftest:
        selftest()
        return 0

    if args.check is not None:
        try:
            raw = sys.stdin.read() if args.check == "-" else open(
                args.check, encoding="utf-8-sig").read()
        except OSError as exc:
            die(3, f"cannot read {args.check}: {exc}")
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as exc:
            die(3, f"{args.check} is not valid JSON: {exc}")
        bad = validate(doc)
        if bad:
            for b in bad:
                print(f"FAIL {b}", file=sys.stderr)
            die(1, f"{len(bad)} contract violation(s) in {args.check}")
        print(f"OK: {doc.get('template')} holds (public feedback template, "
              f"{sum(len(g['questions']) for g in doc['groups'])} questions).")
        return 0

    # ── apply ────────────────────────────────────────────────────────────
    from_file = resolve_env_file()
    user = os.environ.get("LS_USER") or os.environ.get(ADMIN_USER_ENV) \
        or from_file.get(ADMIN_USER_ENV) or "admin"
    password = os.environ.get("LS_PASSWORD") or os.environ.get(
        ADMIN_PASSWORD_ENV) or from_file.get(ADMIN_PASSWORD_ENV) or ""
    base = os.environ.get("LS_SURVEYS_URL") or os.environ.get("SURVEYS_URL") \
        or from_file.get("SURVEYS_URL") or ""
    if not password:
        die(2, f"no password — set {ADMIN_PASSWORD_ENV} (or LS_PASSWORD)")
    if not base:
        die(2, "no URL — set SURVEYS_URL (or LS_SURVEYS_URL)")
    url = os.environ.get("LS_RPC_URL") or base.rstrip("/") + RPC_PATH
    doc = render()
    sid = doc["survey"]["id"]

    key = rpc(url, {"method": "get_session_key",
                    "params": {"username": user, "password": password},
                    "id": 1})
    try:
        existing = rpc(url, {"method": "list_surveys",
                             "params": [key], "id": 2}) or []
        step = plan(doc, existing)
        if step["action"] == "noop":
            print(f"OK: template already present (sid {step['sid']}) — "
                  "nothing to do (idempotent rerun).")
            return 0
        new_sid = rpc(url, {"method": "add_survey",
                            "params": [key, sid, doc["survey"]["title"],
                                       doc["survey"]["language"],
                                       doc["survey"]["format"]], "id": 3})
        if not isinstance(new_sid, int):
            die(3, f"add_survey did not return a sid (got {new_sid!r}) — "
                   f"is sid {sid} already taken by another survey? Set "
                   "SURVEYS_TEMPLATE_SID to a free 100000-range id.")
        for group in doc["groups"]:
            gid = rpc(url, {"method": "add_group",
                            "params": [key, new_sid, group["title"], ""],
                            "id": 4})
            for q in group["questions"]:
                rpc(url, {"method": "add_question",
                          "params": [key, new_sid, q["code"], q["text"],
                                     q["type"], gid, 0, q["mandatory"]],
                          "id": 5})
        rpc(url, {"method": "set_survey_properties",
                  "params": [key, new_sid, doc["access"]["properties"]],
                  "id": 6})
        rpc(url, {"method": "activate_survey", "params": [key, new_sid],
                  "id": 7})
        print(f"OK: created '{doc['survey']['title']}' as sid {new_sid} "
              "and ACTIVATED it — public respondent link: "
              f"{base.rstrip('/')}/index.php/{new_sid} "
              "(no login, no SSO, no tokens).")
    finally:
        try:
            rpc(url, {"method": "release_session_key", "params": [key, user],
                      "id": 99}, timeout=10)
        except Exception:  # release is best-effort cleanup
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
SURVEYS_PY_EOF
)"

# usage() greps the '#   ' help lines from the header, like limesurvey-rpc.sh.
usage() { grep '^#   ' "$0" | sed 's/^#   //'; exit 0; }

case "${1:-}" in
  -h|--help|help|'') usage ;;
  *) exec python3 -c "$SURVEYS_PY" "$@" ;;
esac
