<!--
SPDX-FileCopyrightText: 2026 Tobias Weiss
SPDX-License-Identifier: Apache-2.0
-->

# Architektur (arc42)

openSME ist ein **Docker-Compose-Deployment** einer self-hosted Digital
Workplace für kleine und mittlere Unternehmen. Die Architektur-Dokumentation
folgt der [arc42](https://arc42.org/)-Gliederung — die normative Detailtiefe
liegt in den ausführbaren Spezifikationen ([specs/](../specs/),
[contracts/](../contracts/)) und in der Test-Pyramide ([tests/README.md](../tests/README.md)).

## 1. Einführung & Ziele

- **Ein Stack, ein Login, ein Einstiegspunkt**: Dateien, Mail, Groupware,
  Dokumente, Chat, Ticketing, Store, Videokonferenz und lokale KI —
  integriert und *integriert haltend* durch eine Contract-Test-Pyramide, die
  Builds scheitern lässt, wenn Integrationen still brechen.
- Qualitätsziele: Datenhoheit (self-hosted), geringer Ressourcenfußdruck
  (Reservation-Budgets pro Tier), Wartbarkeit (Overlays, gepinnte Images,
  ausführbare Verträge), kein Vendor-Lock-in (Apache-2.0).
- Kein Ziel: Multi-Node/Cluster-Betrieb — SME-Fokus, vertikal skaliert.

## 2. Randbedingungen

- Docker 24+/Compose v2.2+, Linux-Host, Ports 80/443, Domain mit A-Records.
- Öffentliches Repository: keine internen Hostnamen/IPs/Secrets (CI-Gates).
- Apache-2.0; Images aus öffentlichen Registries, Kern-Pins erzwungen
  (`MUTABLE_IMAGES` dokumentiert Ausnahmen).
- OpenVZ-Kernels im Lab: UDP in Bridge-Netze ist tot — vc-livekit läuft
  daher `network_mode: host`; Builds brauchen `--network host`.

## 3. Kontextabgrenzung

Externe Systeme: Let's Encrypt (TLS), HuggingFace (einmaliger Modell-Download
bei `--profile ai`), optionale externe LLM-Endpunkte (`OLLAMA_URL`).
Administratoren/Endnutzer erreichen alles über Traefik als TLS-Edge.

## 4. Bausteinsicht

Vollständige Bausteine mit Begründungen: [README — What's inside](../README.md#whats-inside)
und [README — Architecture (Mermaid)](../README.md#architecture).
Schichtenlogik der Compose-Files:

```
docker-compose.yml (Kern: Traefik, PostgreSQL, Redis, Memcached, Portal,
                    VC: livekit-server + vc-room)
  + idm/*.yml            Identität (Zitadel, alternativ Casdoor)
  + opencloud/*.yml      Files/Office (OpenCloud + World-Office) +
                          SeaweedFS-S3 (Produktion)
  + mail/*.yml           Stalwart SMTP/IMAP + SOGo Groupware
  + services/*.yml       optionale Fachdienste (Profile: workflow, invoice,
                          archive, notes, support, cms, calendar, chat,
                          surveys, store, cryptpad, paperless, ai, …)
  + monitoring/*.yml     Agents (beobachten, vorhersagen, heilen, orchestrieren)
  + profiles/*.yml       Tier- und Demo-Ressourcen Overrides (letzter gewinnt)
```

Zwei selbstgebaute Images ergänzen Upstream-Lücken (je mit `images/`-Ordner,
Patch und README): `ghcr.io/tobias-weiss-ai-xr/opensme-compose/paperless-ngx:3.5.1-oidc`
(allauth-OIDC-Provider in INSTALLED_APPS — Stock-Image lädt ihn nie; 2026-11
auf 3.5.1 rebased) und `…/calrs:1.6.0-openSME` (OIDC-SSO in der
SQLite-`auth_config`, per Admin-API aktiviert). Seit 2026-11-30 baut CI alle
repo-eigenen Images und pushed sie in den owned-ghcr-Namespace
(`opensme-compose/*`), die Compose-Defaults referenzieren exakt diese
versionierten Refs (M11).

## 5. Laufzeitsicht

Boot-Reihenfolge via `depends_on` + Healthchecks; das Portal `:8080`
antwortet sofort, Dienste kommen gesund hoch und erscheinen auf der Landing
Page. Die E2E-Journeys in [tests/05-e2e/](../tests/05-e2e/) verifizieren die
tatsächlichen Login-Durchgänge automatisiert über HTTP — inklusive der
signierten SSO-Roundtrips gegen Invoice, Paperless, Operaton und Synapse
(Epic J in `stories.py`), die denselben Zitadel-v2-Session-API-Weg nutzen wie
die Login-UI. In CI, nicht per Screenshot; Details in
[E2E-JOURNEYS.md](E2E-JOURNEYS.md).

## 6. Verteilungssicht

Ein Host, ein `opensme-net`-Bridge-Netzwerk (keine published Ports außer
80/443; Ausnahme: VC wegen OpenVZ als `network_mode: host`), benannte
Volumes pro Dienst, PostgreSQL mit per-service Rollen, PgBouncer als
Connection-Pooler. Backup: `scripts/backup.sh` (PG-Dump + Volumes, 7 Tage
Retention).

## 7. Querschnittliche Konzepte

- **SSO-first**: OIDC über Zitadel; der Portal-Proxy und alle SSO-Dienste
  teilen eine Identität. Neu provisionierte SSO-Nutzer brauchen Defaults
  pro App — bei Paperless z. B. Gruppe `oidc-users`
  (`PAPERLESS_SOCIAL_ACCOUNT_DEFAULT_GROUPS` + idempotentes
  `scripts/provision-paperless-perms.sh`), sonst 403 auf jeder API.
- **Contracts, not hope**: Specs → Contracts → Boot-Contracts → E2E; die
  statische Suite (`tests/run.py --static`) ist Build-Gate.
- **Ressourcen-Budgets**: `deploy.resources` mit CI-erzwungenen
  Reservation-Summen pro Tier.
- **Datenschutz in den Agents**: Strip-then-Review-Anonymisierung vor jedem
  LLM-Kontakt; Healing nur mit explizitem Consent.
- **Funktionskatalog (Portal-Tiles)**: Das Portal zeigt genau die
  SME-Geschäftsfunktionen (OpenCloud, Webmail, Workflow, Invoice,
  Archive, Chat, Notes, Support, Website, Shop, Calendar) — jede nur wenn
  ihre URL konfiguriert ist, keine Infrastruktur-Tiles (IdP, World-Office,
  Mail-Backend). Contract: `contracts/tiles.yml`, geprüft von
  `tests/00-static/check_tiles.py`.
- **Interoperabilität (Saga-Mechanismen)**: Jeder Saga-Schritt reitet auf
  einem deklarierten Contract — OIDC-IdM-Swappbarkeit (Zitadel ↔
  Casdoor), interne SMTP-Submission über Stalwart (Invoice, OpenCloud),
  Share-Link-Shape über Intercom-Host-Allowlist, http(s)-only Feeds mit
  Graceful Degradation, REST-only Prozess-Engine ohne geteilte DB,
  Quote-to-Cash als Komposition öffentlicher APIs (Invoice-Exports →
  BPMN-Freigabe → DMS-Ingest). Contract: `contracts/interop.yml`,
  geprüft von `tests/00-static/check_interop.py`; Saga-Smoke:
  `tests/05-e2e/saga_smoke.py`.
- **Komponenten-Bridge (portal-intercom)**: Portal-Web-Komponenten
  integrieren sich nie gegenseitig, sondern über einen typisierten
  Provider-Registry (`portal/web/src/lib/bridge.ts`) mit zwei Slots —
  `share.open` („Ins Team teilen“: Text+URL/Cloud-Link in die
  Notizen-Vorlage; Quellen: Feed, Cloud-Dateiauswahl) und `cloud.pick`
  (eine geteilte Cloud-Dateiauswahl für Notizen- und Umfragen-Komposer;
  „In Cloud ablegen“ macht lokale Dateien explizit dauerhaft über den
  bestehenden `PUT /api/cloud/files`-Pfad). Hosts rendern deklarative
  Slots; ohne registrierten Provider verschwinden die Aktionen
  (fail-soft, SSR-sicher, kein Peer-Import). Geprüft von
  `tests/00-static/check_bridge.py` inkl. Mutationen.
- **Team-Aufgaben (portal-tasks)**: Portal-eigener Aufgaben-Tab
  („Aufgaben“) — ein Team-Backlog, bewusst ohne externen Task-Dienst.
  CRUD hinter der Session-Firewall (`/api/tasks*`; 401 anonym, 403 für
  ID/Status-Fremdeingriffe), Author wird serverseitig aus der Session
  gestempelt, Fälligkeit/Priorität serverseitig validiert, Persistenz
  atomar (tmp+rename) mit Cap 500 (älteste erledigte zuerst; offene
  Aufgaben werden nie evakuiert). Der Bridge-Slot `task.create`
  („Als Aufgabe anlegen“) verbindet Feed-Karten, Team-Notizen und
  Cloud-Dateizeilen mit dem Aufgaben-Formular — Titel + Quellen-Link
  werden vorbefüllt, der Shell wechselt in den Aufgaben-Tab
  (fail-soft, kein Peer-Import). Live-Delta-Polling über `?since=`
  wie beim Intercom-Slot. Backend-Contract statisch gepinnt von
  `tests/00-static/check_tasks.py`, Bridge-Flächen von
  `tests/00-static/check_bridge.py` — jeweils inkl. Mutationen.
- **Echtzeit-Ereignisse (portal-events)**: Der Rust-Portal schreibt
  Intercom- und Aufgaben-Änderungen als `Event` mit serverseitiger
  `Visibility` (`Team` oder `Recipients`) per `XADD` in einen Redis-Stream
  (`opensme:events`, `EVENTS_ENABLED=1`). Jede SSE-Verbindung liest mit
  eigenem `XREAD`-Cursor ab `Last-Event-ID` (sonst `$`) — keine Consumer
  Groups, kein geteilter Offset, kein Client-lesbarer Empfängerfilter.
  `GET /api/events` liegt hinter der Session-Firewall; der Next.js-Proxy
  reicht nur Session-Cookie und `Last-Event-ID` durch und gibt den
  Upstream-`ReadableStream` unverändert zurück (same-origin EventSource,
  CSP `connect-src 'self'`). Traefik nimmt `text/event-stream` von der
  Kompression aus, damit Frame-Grenzen erhalten bleiben; ohne
  `EVENTS_ENABLED` (oder bei Verbindungsabbruch) bleibt der bewährte
  Polling-Fallback aktiv. Bei externem Traefik (`demo.coexist.yml` /
  `system-traefik.yml`) muss der Ausschluss in dessen Edge-Konfiguration
  separat gesetzt werden. Contract: `contracts/interop.yml` (`portal_events`),
  statisch gepinnt von `tests/00-static/check_events.py`.

## 8. Architektur-Entscheidungen

Wichtige Entscheidungen sind in den Commit-Historien und OpenSpec-Archiven
nachvollziehbar; die markantesten: Zitadel statt Keycloak+OpenLDAP
(RAM/Boot-Zeit), SeaweedFS statt MinIO (upstream tot), PostgreSQL als
gemeinsame Datenbank mit per-service Rollen, Rust/Axum-Portal statt
Nginx-Static-Seite (dynamische Karten, ⌘K, Intercom, Polls, AI-Proxy),
LiveKit+vc-room statt externem VC-Dienst (Datenhoheit), calrs+Radicale
statt kommerziellem Kalender (SSO-fähig, Kalender-Öffentlichkeit per
Radicale-ACL).

## 9. Qualitätsziele

Die Qualitätsziele sind ausführbar: Layer 0–8 der Test-Pyramide
([VALIDATION.md](VALIDATION.md)) — statische Gates in CI, Live-E2E gegen
die Zitadel-Session-API (166 Stories, 0 fehlschlagend auf dem Live-Stack),
Sicherheits-Audit, Benchmarks. Portal-interne Verträge: `cargo test`
in `portal/` (173 Tests, inkl. Upload-Guards, Dateiserver-Token-Prüfung,
Serde-Default-Verhalten).

## 10. Risiken & technische Schulden

- OpenVZ: UDP in Bridge-Netze tot → VC-Host-Mode; externe UDP-Erreichbarkeit
  des LiveKit-Ports nicht überall bewiesen (TCP-Fallback dokument).
- Paperless-Stock-Image kann OIDC nicht allein → Fork-Image nötig
  (Upstream-Design, kein Konfigurationsfehler).
- Stale-Shell-Env schlägt `.env` (`cfg()` = env > dotenv) — Doku in
  [SSO.md](SSO.md) Ops-Runbook; Stories lösen Hosts env-first + Konvention
  + Erreichbarkeitsprobe auf.

## 11. Glossar

| Begriff | Bedeutung |
|---|---|
| Portal | Rust/Axum-Frontend (`opensme-portal`, :8080) — Einstieg, Tiles, Intercom, Polls, AI-Proxy |
| IdP | Zitadel (`opensme-zitadel`), OIDC-Issuer `auth.<domain>` |
| Saga | Geschäftsreise über mehrere Dienste (S1–S6), reitet auf Contracts |
| Epic / Story | E2E-Anforderungsebene in `tests/05-e2e/stories.py` bzw. den Journey-Skripten |
| Contract | ausführbare Regel in `contracts/*.yml`, geprüft von Layer-0-Checks |
| Tier | Ressourcen-Profil `profiles/{soho,small,medium}.yml` |
| PAT | Zitadel Personal Access Token (`/machinekey/pat` im Container) für Management-API |

## 12. Offene Punkte

Siehe [ROADMAP.md](ROADMAP.md) und die OpenSpec-Changes unter
[openspec/](../openspec/) — dort liegen die geplanten, noch nicht
archivierten Architektur-Schritte.
