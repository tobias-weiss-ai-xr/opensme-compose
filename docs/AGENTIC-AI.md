<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# Agentic AI in openSME — Sagas, Epics, Stories, Specs, Contracts, Tests

Agents sind keine Features, sie sind **Mitarbeiter mit privilegierten
Werkzeugen**. Deshalb folgt ihre Integration in openSME derselben Disziplin
wie die menschlichen Journeys: jede agentic Fähigkeit hängt an einer Saga
(Geschäftsbogen), wird als Epic geliefert, als User Story verifizierbar
formuliert, als OpenSpec-Capability festgeschrieben, per Contract
maschineprüfbar gemacht und auf allen Testschichten bewiesen.

**Nicht-Absichten:** kein Agent erhält freie Schreibrechte auf
Geschäftsdaten; kein Agent versendet, löscht oder commitet ohne
Mensch-Entscheid; keine Daten verlassen den Stack unanonymisiert (dev-agent
spec: strip-then-review).

---

## 1. Agent-Landschaft (Ist-Zustand)

| Agent | Rolle | Schreibmodus | Spec/Code |
|-------|-------|--------------|-----------|
| dev-agent (Go) | reaktiv: unhealthy-Erkennung, LLM-Root-Cause (opt-in, anonymisiert), Consent-gated Healing | `none` → `consent` | `openspec/specs/dev-agent*`, `internal/` |
| dev-maintenance-bot | Runbook-KB (`opensme-knowledge/*.json`), `/status /heal /diag` via pi-Extension | `consent` | `monitoring/dev-agent.yml`, `tests/00-static/check_agent.py` |
| predictive-agent | Kalman/Markov-Risk-Scoring (Vorhersage, kein Eingriff) | `none` | ROADMAP „Monitoring agents“ |
| Portal-Assistant | lokales llama.cpp (`--profile ai`), degradiert unsichtbar | `none` (read-only) | Epic D + O, `services/ai.yml` |
| taskfleet | orchestrierter Repo-Worker (isolierte Worktrees, Acceptance-Gates, Merge erst grün) | `approved` (via CI) | Taskfleet-Orchestrator, `openspec`-Workflow |

Was fehlt (und dieses Dokument strukturiert): ein gemeinsames **Contract-File**,
die **Saga-/Compensation-Disziplin für Agent-Writes**, RAG-Vertrag für
Wissen, Prompt-Injection-Tests, ein Audit-Vertrag je Agent-Aktion.

---

## 2. Agentic Sagas (AS1–AS6)

Analog zu den SME-Sagas (S1–S6, `E2E-JOURNEYS.md`) — hier fährt ein Agent
mit, der Mensch bleibt der Entscheider.

| Saga | Journey | Agents | Compensation (Saga-Pattern) |
|------|---------|--------|------------------------------|
| **AS1 Agentic operations** | Stack wird krank → Agent erkennt, diagnostiziert (Root-Cause, anonymisiert), schlägt Heal vor → Operator bestätigt → Heal läuft → Audit-Eintrag beweist alles | dev-agent, predictive-agent | Heal-Aktionen sind idempotent und read-only bis Consent; jeder Write wird protokolliert und ist rückrechenbar (z. B. recreate → vorheriger Zustand im Audit) |
| **AS2 Agentic support** | Ticket landet im Helpdesk → Agent entwirft Klassifikation + Antwort-Entwurf → Mensch approved → erst dann wird geantwortet | ticketing + LLM | Entwurf bleibt Draft bis Mensch-Commit; Verwerfen ist der Normalfall |
| **AS3 Agentic processes** | BPMN-Prozess (S2 Quote-to-cash) enthält AI-Service-Task (Entwurf/Prüfung) → Human-Approval-Task → Saga-Ziel | BPM-Engine + LLM | Approval-Task gate’t den Side-Effect; Fehlschlag des Agent-Tasks kompensiert wie ein normaler Prozessfehler (BPMN-Boundary) |
| **AS4 Agentic knowledge** | Frage im Portal → RAG über `opensme-knowledge` + seed-content → Antwort **mit Quellen**; ohne Quelle: „nicht belegt“ | Portal-Assistant | read-only; Halluzinations-Guard: quellenlose Antworten sind markiert, nicht fluß |
| **AS5 Agentic documents** | Upload in Paperless → Agent entwirft Klassifikation/Tags → Mensch bestätigt Metadaten | paperless + LLM | Metadaten bleiben Draft bis Confirm; Dokumentinhalt wird nie verändert |
| **AS6 Agentic self-maintenance** | Agent arbeitet am Repo (taskfleet/openspec) → Änderung nur als Commit mit grünen Contract-Tests → Deploy bleibt Operator-Entscheid | taskfleet, dev-agent-extensions | Merge-Gate = Testpyramide; kein Push/Deploy ohne Operator |

---

## 3. Epics & User Stories

Neue Epic-Linie (Fortsetzung von A–AC in `E2E-JOURNEYS.md`). Stories im
üblichen Stil; Akzeptanzkriterien sind direkt testbar.

### Epic AD — Agent guardrails: Macht braucht Zaun

| ID | User Story | Akzeptanzkriterium (Test) |
|----|-----------|---------------------------|
| AD1 | Als **Operator** will ich je Agent definierte Tool-/Service-Allowlists, damit kein Agent Dienste berührt, die er nicht braucht | `contracts/agents.yml` je Agent `tools`-Liste; Layer-0 prüft compose-Wiring dagegen |
| AD2 | Als **Operator** will ich Token-/Anfrage-Budgets je Agent, damit ein Loop mich nicht ruiniert | Budget-Env je Agent (`*_BUDGET_*`); bei Überschreitung: Agent pausiert selbst, Audit-Eintrag |
| AD3 | Als **Operator** will ich einen Kill-Switch pro Agent (`*_ENABLED=0`), damit ich einen Agent ohne Redeploy stilllegen kann | Flag-Test: aus → Agent loggt Disabled und tut nichts |

### Epic AE — Agent privacy: raus geht nur Anonymisiertes

| ID | User Story | Akzeptanzkriterium |
|----|-----------|--------------------|
| AE1 | Als **Datenschutzverantwortlicher** will ich beweisen, dass Secrets/Private-IPs/Hostnamen/User-Pfade jeden Outbound-Payload entfernt werden | Mock-LLM protokolliert Requests; Layer-6-Test: outbound enthält kein Secret/IP-Pattern (strip-then-review, dev-agent-privacy spec) |
| AE2 | Als **Operator** will ich Prompt-Injection-Angriffe gegen Agent-Eingaben (Tickettexte, Dateinamen) abgewehrt sehen | Hostile-Input-Korpus mit Injection-Patterns (`ignore previous`, fake tool output) → Agent verweigert/entwertet, nichts wird ausgeführt |

### Epic AF — Agent sagas: Write heißt idempotent + kompensierbar

| ID | User Story | Akzeptanzkriterium |
|----|-----------|--------------------|
| AF1 | Als **Operator** will ich, dass jede Agent-Schreibaktion einen Audit-Eintrag mit before/after hat, damit jede Änderung rückrechenbar ist | `agent_saga.py` E2E: Heal-Aktion → Audit-Zeile existiert, before-state konserviert |
| AF2 | Als **Prozess-Verantwortlicher** will ich, dass AI-Service-Tasks in BPMN fehlschlagen können, ohne die Saga zu reißen | BPMN-Boundary-Fehlschlag → Kompensationspfad läuft (Saga-S2-Smoke erweitert) |
| AF3 | Als **Operator** will ich Agent-Consent als explizite Aktion (API/Button), nie als Default | Consent-Default überall `false`; Test: ohne Consent wird kein Write ausgeführt (gerade dev-agent `allow-heal=false`) |

### Epic AG — Agent knowledge: Antworten mit Beleg

| ID | User Story | Akzeptanzkriterium |
|----|-----------|--------------------|
| AG1 | Als **Nutzer** will ich Antworten mit Quellenangabe, damit ich prüfen kann, worauf sich die Aussage stützt | RAG-Antwort ohne Treffer → „nicht belegt“ statt Erfindung |
| AG2 | Als **Datenschutzverantwortlicher** will ich, dass der Index PII-frei gebaut wird | Index-Build strippt PII (Test: Personenbezug im Index-Query-Log nicht auffindbar) |

### Epic AH — Agent observability: was tat der Agent?

| ID | User Story | Akzeptanzkriterium |
|----|-----------|--------------------|
| AH1 | Als **Operator** will ich je Agent Aktionen, Kosten (Tokens) und Entscheidungen abfragbar | `/status`-Erweiterung (pi-Extension) zeigt Aktionen + Budgetverbrauch |
| AH2 | Als **Auditor** will ich eine lückenlose Agent-Historie über Restarts | Audit-Log auf Volume, Append-only, in `backup.sh` enthalten |

---

## 4. Specs (OpenSpec-Capabilities)

Existierend: `dev-agent`, `dev-agent-compose`, `dev-agent-extensions`,
`dev-agent-knowledge`, `dev-agent-privacy`, `agent-guardrails`,
`agent-knowledge`, `agent-assistant`, `agent-saga`, `agent-self-maintenance`
(AS6-Gate = Opt-in, nicht default: nur mit `AGENTIC_STRICT=1` erzwingend; sonst
dokumentierend und nie rot — `tests/00-static/check_agentic.py`, `make agentic-gate`),
`agent-feedback` (HITL-Sichtbarkeit `GET /drafts`, Ablehnung mit Grund als
first-class Outcome, abfragbares `GET /feedback`-Aggregat, Major-Flag,
Loop-Closure: aktuelle Rejections fließen anonymisiert in den LLM-Kontext).

## 5. Contract — `contracts/agents.yml`

Vorhanden, analog `contracts/tiles.yml`: je Agent ein Eintrag
`name, compose_service, tools[], write_mode(none|draft|consent|approved),
consent_env, kill_switch_env, privacy{strip[]}, compensation{on_failure},
invariants[]`. Statischer Check (`check_agent.py`) validiert: Contract ↔
compose (env-Flags verdrahtet, consent default false, Mounts read-only,
keine Ports, one-shot für Consent-Writer) ↔ Specs. *Kein Agent ohne
Contract-Zeile.*

## 6. Tests (Pyramide je Epic)

| Layer | Was | Wo |
|-------|-----|----|
| 0 static | agents.yml-Konsistenz, dev-agent-Wiring (read-only docker.sock, restart no), KB-Schema | `check_agents.py` (erweitern) |
| 4/5 e2e | Offline: `ai_mock.py`; live lokal: `ai_journey.py` (Epic O) | bestehend |
| 5 e2e neu | `agent_saga.py`: AS1-Krank→Diagnose→Consent→Heal→Audit; AS2-Draft-Flow am Mock; Injection-Versuche | neu |
| 6 security | Outbound-Hygiene (AE1), Management-Exposure der Agent-APIs | `audit.py` erweitern |
| 7 bench | LLM-Latenz/Tokenbudget je Journey gegen Budget | `run_bench.py` Erweiterung |

## 7. Reihenfolge

1. ✅ `contracts/agents.yml` + Layer-0-Erweiterung (5 Agenten unter
   Guardrails: dev-agent, dev-maintenance-bot, predictive-agent, taskfleet,
   portal-assistant — Sabotage-geprüft).
2. ✅ `agent-guardrails`-Spec + Budget-Enforcement im dev-agent
   (Go): `DEV_AGENT_LLM_MAX_REQUESTS` per-run Outbound-Cap, Cache-Hits
   budgetfrei, Pause + evidence kind `budget` + Metrik bei Exhaust,
   Consent-Defaults off; Contract/Compose/.env verdrahtet, Layer-0 prüft
   Budget-Env.
3. ✅ `agent_saga.py` (AS1 E2E, `tests/05-e2e/agent_saga.py`, eigener
   CI-Step): fährt serve-mode-Bot + Mock (fehlschlagender Healthcheck)
   isoliert hoch, treibt die private API per docker exec — Finding
   (krank→Diagnose), Dry-run ohne Consent, echter Restart mit Consent,
   Evidence kind heal (audit), heals_total-Metrik. 11/11 Checks grün,
   teardown räumt die opensme-saga-* Container ab.
4. ✅ `agent-knowledge`/`agent-assistant` (RAG-Vertrag, Quellenpflicht):
   jede KB-Datei trägt `kb_version` (Aktualität — Loader verweigert Start
   sonst), `knowledge.Match` führt `source`+`kb_version` (source duty,
   im `/status`-JSON + PrintStatus sichtbar), Layer-0 erzwingt beides +
   PII-Freiheit + `contracts/knowledge.yml`-Regeln; 2 neue OpenSpec-Specs
   (`agent-knowledge`, `agent-assistant`). 16/16 Specs valid.
5. ✅ Generisches Draft→Approval→Commit-Gate für AS2/AS3/AS5:
   `agent-saga`-Capability + `contracts`-Semantik, am dev-agent real
   (`/draft` legt inerten Draft an, `approved:false`; `/draft/{id}/approve`
   commitet mit `kind:"commit"`-Audit; jede Stufe evidencegeloggt).
   `agent_draft_saga.py` beweist es e2e (B1–B6, 7/7 grün): Draft bleibt
   inert bis Approval, Verwerfen ist Normalfall. Fachliche Anbindung an die
   drei Empfänger (Nosdesk/Camunda/Paperless) bleibt je System ein
   eigener Turn — das Gate selbst ist bewiesen.
6. ✅ AS6 Agentic self-maintenance — Repo-Arbeits-Governance als
   **Opt-in-Fähigkeit (nicht default)**: `agent-self-maintenance`-Capability
   + `tests/00-static/check_agentic.py` + `make agentic-gate`. Merge-Gate =
   Testpyramide (jeder e2e-Journey ∈ `ci.yml` ∪ `mailcow.yml`, kein
   Phantom-Verweis). Änderung nur als Commit mit grüner Pyramide; Push/Deploy
   bleibt Operator-Entscheid (dieser gesamte Ablauf beweist es de facto).
   Verhalten: `AGENTIC_STRICT` ungesetzt/0 → dokumentierend, Exit immer 0
   (bricht nie, reguläre Layer-0-Suite unberührt, nicht in `run.sh`);
   `AGENTIC_STRICT=1`/`--strict` → erzwingt, Exit 1 bei Verstoß (Allowlist
   für Support-Module + dokumentierte Nicht-CI-Journeys). 18/18 Specs valid.
7. ✅ Feedback-Loop + HITL für Major-Entscheidungen (`agent-feedback`):
   `GET /drafts` (der Mensch sieht, worüber er entscheidet),
   `POST /draft/{id}/reject` mit Pflicht-Grund (Ablehnung ist final —
   approven einer abgelehnten Draft → 409, nie commit; Grund bleibt auf der
   Draft, nie im Evidence-Log), `GET /feedback`-Aggregat (Counts + Gründe,
   neueste zuerst), `major:true`-Flag (auditiert als "(major)"), und die
   Schleife schließt: die 3 letzten Rejections fließen anonymisiert in den
   LLM-Prompt (Teil des Cache-Keys → neues Feedback invalidiert). Operator-
   Oberfläche in der pi-Extension: `/drafts`, `/approve <id>` (mit Confirm),
   `/reject <id> <grund>`, `/feedback`. E2E:
   `agent_draft_saga.py` B1–B6 + C1–C7 (14/14 grün; C7 = Restart-Dauerhaftigkeit:
   Drafts, States und Rejection-Reasons überleben `docker restart` — der
   Compose-Sidecar persistiert auf Named Volume). Draft-Metriken
   (`dev_agent_drafts_pending/major_pending/approved_total/rejected_total`)
   machen den Loop im Dashboard sichtbar. Queue-Hygiene: `DEV_AGENT_DRAFT_TTL`
   (opt-in, default aus) expiret veraltete *pendings* — sichere Richtung, nie
   Commit, auditiert als `expire`, Legacy-Drafts ohne `created_at` nie. 19/19
   Specs valid.

---

## 8. Autonomous log investigation (Loki triage + Matrix reporting)

Der predictive-agent (v4.2, `write_mode: none`) beantwortet optional eine
zweite Frage neben *ist der Container krank*: *worüber beschweren sich die
Logs eigentlich* (AS1 — erkennen und anonymisiert diagnostizieren, der
Mensch entscheidet). Der Loop läuft im selben Reconcile-Thread, liest Loki
und verändert nichts am Stack; seine Ergebnisse landen in `/history`, im
Log und — falls konfiguriert — in einem Matrix-Raum. Code:
`monitoring/nix/predictive-agent/predictive_agent/{loki_collector,matrix_reporter,main_docker}.py`,
Wiring: `monitoring/predictive-agent.yml`.

**Der Loop.** Ist `PREDICTIVE_AGENT_LOKI_URL` gesetzt und
`PREDICTIVE_AGENT_LOKI_SCAN > 0`, fragt der Agent alle `LOKI_SCAN` Sekunden
(geprüft nach jedem Reconcile-Zyklus) Loki nach **Fehler-Clustern je
Service** — `sum by(service)(count_over_time(… |~ "error|panic|fatal|…"
[LOKI_WINDOW]))`, Matcher (case-insensitiv): error, panic, fatal, exception,
traceback, refused, timed out, unauthorized, forbidden sowie 500/502/503/504.
Je Cluster holt er eine Beispielzeile (neueste der letzten 30 min, max. 400
Zeichen), reduziert sie auf ihre **Message-Shape** (Hex-IDs und Zahlen →
`#`, erste 8 Wörter) und hasht `service|shape` zur Signatur. Eine in den
letzten **24 h** bereits gemeldete Signatur wird unterdrückt — ein
geschwätziger Bug kostet eine Analyse, nicht einen pro Scan —, solange ihr
Zähler nicht um Faktor 10 gewachsen ist (Unterdrückungszustand:
`$PREDICTIVE_AGENT_STATE/loki/loki_seen.json`). Höchstens 5 neue Cluster pro
Scan laufen durch **dieselbe Scrub+LLM-Pipeline** wie die
Unhealthy-Container-Analyse: bei externen Backends (saia/tud/openai)
redigiert der AE1-Scrubber Secrets, private IPs, interne Hostnamen und
Nutzerpfade, bevor etwas den Stack verlässt; lokales Ollama ist ausgenommen.
Ohne LLM bleibt es bei einer Log-Zeile.

**Matrix-Reporting.** Sind `PREDICTIVE_AGENT_MATRIX_URL`, `_TOKEN` und
`_ROOM` alle gesetzt, wird jedes analysierte Cluster zusätzlich als
`m.text` in den Raum aus `PREDICTIVE_AGENT_MATRIX_ROOM` gepostet
(Client-Server-API v3; `#alias` oder `!room_id`; Text: Service + Zähler,
`severity`/`action`, Analyse, optional `command`). Der Reporter ist **best
effort**: 10 s Timeout, je Send eine frische Transaction-ID, ein
fehlgeschlagener Send wird geloggt (Token vorher aus dem Fehlertext
entfernt), nie geworfen — der Fund bleibt in jedem Fall in `/history`.
Gemeldet werden nur Loki-Findings, nicht die Risiko-Analysen von Containern.

| Variable | Default | Bedeutung |
|----------|---------|-----------|
| `PREDICTIVE_AGENT_LOKI_URL` | *(leer)* | Loki-Basis-URL; leer = kein Triage |
| `PREDICTIVE_AGENT_LOKI_SCAN` | `0` | Scan-Intervall in Sekunden; `0` = aus |
| `PREDICTIVE_AGENT_LOKI_HOST` | *(leer)* | Host-Label → Selector `{host="…"}`; leer → `{job=~".+"}` über alle Streams |
| `PREDICTIVE_AGENT_LOKI_WINDOW` | `30m` | LogQL-Range-Window der Fehlerzählung |
| `PREDICTIVE_AGENT_MATRIX_URL` | *(leer)* | Homeserver-Basis-URL (Client-Server-API v3) |
| `PREDICTIVE_AGENT_MATRIX_TOKEN` | *(leer)* | Access-Token eines Bot-Users, der dem Raum beigetreten ist |
| `PREDICTIVE_AGENT_MATRIX_ROOM` | *(leer)* | `#alias:homeserver` oder `!room_id:homeserver` |

**Opt-in, nicht default — empty config = silent.** Mit leerem `LOKI_URL`
oder `LOKI_SCAN=0` wird der Triage-Pfad gar nicht erst konstruiert; fehlt
ein einziger Matrix-Wert, bleibt der Reporter stumm, ohne das Netz zu
berühren. Ergebnisse sind dreiorts sichtbar: `GET /history` auf dem
Metrics-Port (`:8080`) führt die Findings mit `type: "loki-finding"`,
`service` und `sig`; das Log trägt die Zeilen `LOKI-FINDING service=…
count=… sig=… analysed` und `LOKI-FINDING service=… Matrix report
sent=True|False` (ohne LLM: `… (no LLM configured)`); und der Matrix-Raum
aus `PREDICTIVE_AGENT_MATRIX_ROOM`, sofern konfiguriert.

---

## 9. Completion

| Epic Story | Status | Landed | Artifacts |
|------------|--------|--------|-----------|
| AE1 | ✅ **Done** | 2026-03-?? | `tests/06-security/llm_outbound.py`, `audit.py` LLM outbound hygiene |
| AE2 | ✅ **Done** | 2026-03-?? | `tests/05-e2e/agent_injection.py` + CI registration, 10 injection patterns across 3 classes |
| AH1 | ✅ **Done** | 2026-03-?? | `internal/api/server.go` `/status` exposes `evidence_counts`, `llm_tokens`; `agent_saga.py` A6 gate |
| AH2 | ✅ **Done** | 2026-03-?? | `tests/00-static/check_agent.py` `check_agent_state_durability()`, mutation teeth in `check_mutations.py` |
| Layer-7 | ✅ **Done** | 2026-03-?? | `tests/07-bench/run_bench.py --agentic` (LLM journey latency + token budgets, offline mock) |
| AF2 | ✅ **Done** | 2026-11-25 | `bootstrap/bpmn/invoice-approval.bpmn` (AI ServiceTask → boundary error event → "Fallback: Mark for human review"), `tests/00-static/check_bpmn_compensation.py` (Layer-0 guard, registered in `tests/run.py`), mutations `bpmn-ai-boundary-event` + `bpmn-ai-compensation` |
