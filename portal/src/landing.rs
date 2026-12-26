//! Server-rendered landing page: the service tile catalog (gated on
//! configured URLs — contracts/tiles.yml), operator announcements, the
//! intercom/feeds SSR fragments and the anonymous/signed-in page shell.
//! Everything here is HTML-string building — no endpoint, header or SQL
//! change vs. the pre-split main.rs.

use axum::{
    extract::State,
    http::HeaderMap,
    response::{Html, IntoResponse, Json},
};
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tracing::warn;

#[cfg(test)]
use crate::config::AiConfig;
use crate::config::AppConfig;
#[cfg(test)]
use crate::polls;
use crate::{feeds, intercom, session};

/// Portal "intercom": operator-broadcast banners (info / warn).
#[derive(Clone, Debug, PartialEq, Serialize)]
pub(crate) struct Announcement {
    level: String,
    text: String,
}

#[derive(Serialize)]
pub(crate) struct Service {
    id: String,
    name: String,
    description: String,
    url: String,
}

/// Cap the banner count so a runaway env var can't balloon the page.
pub(crate) const MAX_ANNOUNCEMENTS: usize = 8;

/// HTML-escape a string to prevent XSS in rendered templates.
pub(crate) fn html_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

/// Parse PORTAL_ANNOUNCEMENTS: a JSON array of {"level": "info"|"warn",
/// "text": "…"}. Unset / empty → no banners. Invalid input is logged and
/// ignored (never break the landing page over a cosmetic feature).
pub(crate) fn parse_announcements(raw: &str) -> Vec<Announcement> {
    if raw.trim().is_empty() {
        return Vec::new();
    }
    #[derive(Deserialize)]
    struct RawAnnouncement {
        level: Option<String>,
        text: String,
    }
    match serde_json::from_str::<Vec<RawAnnouncement>>(raw) {
        Ok(items) => items
            .into_iter()
            .filter(|a| !a.text.trim().is_empty())
            .map(|a| Announcement {
                level: if a.level.as_deref() == Some("warn") {
                    "warn".to_string()
                } else {
                    "info".to_string()
                },
                text: a.text,
            })
            .take(MAX_ANNOUNCEMENTS)
            .collect(),
        Err(e) => {
            warn!(%e, "invalid PORTAL_ANNOUNCEMENTS json — ignoring");
            Vec::new()
        }
    }
}

/// Server-render the intercom list into the landing page — progressive
/// enhancement: the page is meaningful without JS; app.js re-renders
/// after each post (textContent, never innerHTML).
pub(crate) fn render_intercom(messages: &[intercom::IntercomMessage]) -> String {
    if messages.is_empty() {
        return r#"<li class="ic-empty">No notes yet — start the conversation.</li>"#.into();
    }
    messages
        .iter()
        .map(|m| {
            let text = html_escape(&m.text);
            // Kind pill: "note" (the default) stays badge-free, info/warn
            // get a fixed literal — never the raw kind string, so nothing
            // unvalidated can reach the page (app.js does the same).
            let kind = match m.kind.as_str() {
                intercom::KIND_INFO => r#"<span class="ic-kind ic-kind-info">INFO</span>"#,
                intercom::KIND_WARN => r#"<span class="ic-kind ic-kind-warn">WARN</span>"#,
                _ => "",
            };
            // Author line — escaped, muted. Local HH:MM is app.js' job
            // (no time crate in tree for SSR civil-time math).
            let meta = m
                .author
                .as_deref()
                .map(html_escape)
                .map(|a| format!(r#"<span class="ic-meta">{a}</span>"#))
                .unwrap_or_default();
            let att = match &m.attachment {
                Some(a) => {
                    let url = html_escape(&a.url);
                    let name = html_escape(&a.name);
                    let size = match a.size {
                        Some(b) if b < 1024 => format!("{b} B"),
                        Some(b) if b < 1024 * 1024 => {
                            format!("{:.1} KB", b as f64 / 1024.0)
                        }
                        Some(b) => format!("{:.1} MB", b as f64 / (1024.0 * 1024.0)),
                        None => String::new(),
                    };
                    let size_attr = if size.is_empty() {
                        String::new()
                    } else {
                        format!(" ({size})")
                    };
                    let ct = html_escape(&a.content_type);
                    format!(
                        r#"<a class="ic-att" href="{url}" target="_blank" rel="noopener noreferrer">📎 {name}{size_attr} · {ct}</a>"#
                    )
                }
                None => String::new(),
            };
            // Dismiss control — inert without JS (app.js binds the DELETE
            // call); the id is a server-side u64, so no escaping surface.
            let del = format!(
                r#"<button class="ic-del" type="button" data-id="{}" aria-label="Löschen">✕</button>"#,
                m.id
            );
            format!(r#"<li>{kind}{meta}{text}{att}{del}</li>"#)
        })
        .collect()
}

pub(crate) fn render_announcements(announcements: &[Announcement]) -> String {
    announcements
        .iter()
        .map(|a| {
            let cls = if a.level == "warn" {
                "announcement warn"
            } else {
                "announcement info"
            };
            let text = html_escape(&a.text);
            format!(r#"<div class="{cls}" role="status"><span class="pill">⚑</span> {text}</div>"#)
        })
        .collect::<Vec<_>>()
        .join("\n")
}

/// Emoji glyph for a service/func card (decorative, never user-controlled).
pub(crate) fn service_icon(id: &str) -> &'static str {
    match id {
        "opencloud" => "☁",
        "webmail" => "✉",
        "support" => "🆘",
        "website" => "🌐",
        "shop" => "🛒",
        "workflow" => "⚙",
        "invoice" => "🧾",
        "archive" => "🗄",
        "chat" => "🗨",
        "notes" => "📋",
        "surveys" => "🗳",
        "calendar" => "📅",
        "vc" => "🎥",
        _ => "🧩",
    }
}

/// One news column card per configured feed column; the client fills the
/// list from /api/feeds (CSP keeps connect-src 'self').
pub(crate) fn render_feed_cards(columns: &[feeds::FeedColumn]) -> String {
    columns
        .iter()
        .map(|c| {
            let cid = html_escape(&c.id);
            let title = html_escape(&c.title);
            format!(
                r#"<div class="feed-card"><h2>{title}</h2><ul id="feed-{cid}" aria-live="polite"><li class="loading">Lade Meldungen…</li></ul></div>"#
            )
        })
        .collect::<Vec<_>>()
        .join("\n")
}

pub(crate) fn build_landing_page(config: &AppConfig, authed: bool) -> String {
    let services = get_services(config);
    let cards: String = services
        .iter()
        .map(|s| {
            let icon = service_icon(&s.id);
            let name = html_escape(&s.name);
            let desc = html_escape(&s.description);
            let url = html_escape(&s.url);
            format!(
                r#"<a href="{url}" class="card func-card" data-pal="{name}" target="_blank" rel="noopener noreferrer">
                <span class="func-icon" aria-hidden="true">{icon}</span>
                <h3>{name}</h3>
                <p class="product">{desc}</p>
                <span class="open">Öffnen</span>
            </a>"#
            )
        })
        .collect::<Vec<_>>()
        .join("\n");

    let ai_card = if config.ai.is_some() {
        r#"<div class="card func-card ai" id="ai-card">
                <span class="func-icon" aria-hidden="true">🧠</span>
                <h3>KI-Assistent</h3>
                <p class="product">Fragen an deine Wissensbasis</p>
                <div class="ai-box">
                    <input class="ai-q" type="text" placeholder="Frage stellen…" aria-label="Frage">
                    <button class="ai-ask" type="button">Stellen</button>
                    <p class="ai-out" hidden></p>
                </div>
            </div>"#
    } else {
        ""
    };

    let ic_rendered = render_intercom(&config.intercom_store.list());
    let polls_panel = match &config.polls {
        Some(_) => r#"<section class="tab-panel" id="tab-umfragen" aria-label="Umfragen" hidden>
            <h2 class="section-title">Umfragen</h2>
            <div class="func-grid single">
                <div class="card func-card polls" id="polls-card">
                <span class="func-icon" aria-hidden="true">📊</span>
                <h3>Umfragen</h3>
                <p class="product">Team-Abstimmungen — optional mit Dokument aus der Cloud</p>
                <ul class="pl-list" id="pl-list" aria-live="polite"><li class="ic-empty">Lade Umfragen…</li></ul>
                <details class="pl-new">
                    <summary>Neue Umfrage anlegen</summary>
                    <div class="pl-box">
                        <input class="pl-question" maxlength="300" placeholder="Frage…" aria-label="Frage">
                        <textarea class="pl-options" rows="3" placeholder="Antwortoptionen — eine pro Zeile (min. 2)" aria-label="Antwortoptionen"></textarea>
                        <input class="ic-url pl-url" type="url" placeholder="Anhang aus der Cloud — geteilten Link einfügen (https://cloud…/s/…)" aria-label="Umfrage-Anhang-URL">
                        <div class="ic-actions">
                            <label class="ic-file-label" for="pl-file">📎 Datei…</label>
                            <input class="ic-file" id="pl-file" type="file" aria-label="Umfrage-Anhang" hidden>
                            <span class="ic-file-name" aria-live="polite"></span>
                            <button class="ic-send pl-create" type="button">Anlegen</button>
                        </div>
                        <p class="ic-out pl-out" hidden></p>
                    </div>
                </details>
                </div>
            </div>
        </section>"#
            .to_string(),
        None => String::new(),
    };
    let notizen_panel = format!(
        r#"<section class="tab-panel" id="tab-notizen" aria-label="Notizen" hidden>
            <h2 class="section-title">Notizen</h2>
            <div class="func-grid single">
                <div class="card func-card intercom" id="intercom-card">
                <span class="func-icon" aria-hidden="true">💬</span>
                <h3>Team-Notizen</h3>
                <p class="product">Kurze Notiz für das Team</p>
                <ul class="ic-list" id="ic-list" aria-live="polite">{ic_rendered}</ul>
                <div class="ic-box">
                    <textarea class="ic-text" rows="2" placeholder="Kurze Notiz für das Team…" aria-label="Nachricht" maxlength="2000"></textarea>
                    <input class="ic-url" type="url" placeholder="Anhang aus der Cloud — geteilten Link einfügen (https://cloud…/s/…)" aria-label="Anhang-URL">
                    <div class="ic-actions">
                        <button class="ic-cloud" type="button" title="Datei aus der Cloud auswählen">☁️ aus der Cloud</button>
                        <label class="ic-file-label" for="ic-file">📎 Datei…</label>
                        <input class="ic-file" id="ic-file" type="file" aria-label="Datei anhängen" hidden>
                        <span class="ic-file-name" aria-live="polite"></span>
                        <button class="ic-send" type="button">Senden</button>
                    </div>
                    <p class="ic-out" hidden></p>
                </div>
                </div>
            </div>
        </section>"#
    );
    let umfragen_tab = if config.polls.is_some() {
        r#"<button class="tab-btn" type="button" role="tab" data-tab="umfragen">Umfragen</button>"#
    } else {
        ""
    };

    let announcements = render_announcements(&config.announcements);
    let feed_cards = render_feed_cards(config.feed_fetcher.columns());
    let domain = html_escape(&config.opensme_domain);

    // Signed-in shell: tabs + logout form in the nav, full function grid
    // (cards + AI + polls + notes panels) in the main area.
    let user_nav = if authed {
        format!(
            r#"<button class="tab-btn is-active" type="button" role="tab" aria-selected="true" data-tab="dienste">Dienste</button>
                {umfragen_tab}
                <button class="tab-btn" type="button" role="tab" aria-selected="false" data-tab="notizen">Notizen</button>
                <form class="logout-form" method="post" action="/api/logout">
                    <button class="btn-ghost" type="submit">Abmelden</button>
                </form>"#
        )
    } else {
        // Anonymous: login CTA instead of tabs/logout — no signed-in
        // affordance may leak onto the public landing.
        r#"<a class="btn-ghost login-link" href="/api/auth/login">Anmelden</a>"#.to_string()
    };
    let main_sections = if authed {
        format!(
            r#"<section class="tab-panel is-active" id="tab-dienste" aria-label="Dienste" role="tabpanel">
            <h2 class="section-title">Dienste</h2>
            <div class="func-grid">
                {cards}
                {ai_card}
            </div>
            <h2 class="section-title">Aktuelles</h2>
            <div class="feeds">
                {feed_cards}
            </div>
        </section>
        {polls_panel}
        {notizen_panel}"#
        )
    } else {
        // Public landing (contracts/tiles.yml header): login CTA + public
        // news — the tile catalog is membership content, service links
        // never render here.
        format!(
            r#"<section class="public-landing" aria-label="Anmeldung">
            <h2 class="section-title">Willkommen bei openSME</h2>
            <p class="public-note">Die Funktionen der Suite — Cloud, Mail, Zusammenarbeit,
            Rechnungen, Workflows und mehr — stehen nach der Anmeldung zur Verfügung.</p>
            <p><a class="login-cta" href="/api/auth/login">Mit dem Betriebs-Konto anmelden</a></p>
            <h2 class="section-title">Aktuelles</h2>
            <div class="feeds">
                {feed_cards}
            </div>
        </section>"#
        )
    };
    // feeds.js loads on EVERY landing (public + signed-in) — it fills the
    // /api/feeds news lists and touches nothing else. app.js is signed-in
    // chrome only (contracts/tiles.yml: the anonymous landing never gets it).
    let script_tag = if authed {
        r#"<script src="/app.js" defer></script>
    <script src="/feeds.js" defer></script>"#
            .to_string()
    } else {
        r#"<script src="/feeds.js" defer></script>"#.to_string()
    };

    format!(
        r##"<!DOCTYPE html>
<html lang="de">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>openSME-Portal</title>
    <meta name="description" content="openSME — deine selbst gehostete Suite: Cloud, Mail, Zusammenarbeit, Identität und Workflow-Automatisierung.">
    <meta name="theme-color" content="#005CB9">
    <meta property="og:title" content="openSME-Portal">
    <meta property="og:description" content="Dein Startpunkt für alle Dienste.">
    <meta property="og:type" content="website">
    <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%23005cb9'/%3E%3Ctext x='16' y='22' font-family='system-ui,sans-serif' font-size='18' font-weight='700' fill='white' text-anchor='middle'%3EoS%3C/text%3E%3C/svg%3E">
    <meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'unsafe-inline'; img-src 'self' data:; script-src 'self'; connect-src 'self';">
    {script_tag}
    <style>
        :root {{
            --bg: #F3F5F7;
            --card: #FFFFFF;
            --border: #E2E6EA;
            --text: #22272E;
            --text-dim: #5F6B7A;
            --accent: #005CB9;
            --accent-light: #E8F1FB;
            --accent-hover: #E5732D;
            --footer-bg: #003E7C;
            --footer-text: #FFFFFF;
            --shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
            --radius: 10px;
        }}
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: "Helvetica Neue", Arial, sans-serif;
            background: var(--bg);
            color: var(--text);
            line-height: 1.6;
            min-height: 100vh;
            display: flex;
            flex-direction: column;
        }}
        .container {{ width: 100%; max-width: 1200px; margin: 0 auto; padding: 20px; }}
        main.container {{ flex: 1; }}

        /* Announcements (operator broadcast banners) */
        .announcement {{
            text-align: center;
            padding: 0.6rem 1rem;
            font-size: 0.92rem;
        }}
        .announcement .pill {{ opacity: 0.8; }}
        .announcement.info {{ background: var(--accent-light); color: var(--accent); border-bottom: 1px solid var(--border); }}
        .announcement.warn {{ background: #FFF4E5; color: #B25E00; border-bottom: 1px solid var(--border); }}

        /* Header */
        header {{ background: var(--accent); color: #fff; box-shadow: 0 2px 6px rgba(0,0,0,0.15); }}
        .header-row {{
            display: flex; align-items: center; justify-content: space-between;
            flex-wrap: wrap; gap: 16px; padding: 18px 20px;
        }}
        .brand h1 {{ font-size: 26px; margin-bottom: 2px; letter-spacing: 0.3px; }}
        .brand p {{ opacity: 0.9; font-size: 15px; }}
        .user-nav {{ display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }}
        .tab-btn {{
            background: transparent; border: 1px solid transparent; color: #fff;
            font: inherit; font-size: 14px; font-weight: 600;
            border-radius: 999px; padding: 7px 16px; cursor: pointer;
            transition: background 0.2s, color 0.2s;
        }}
        .tab-btn:hover {{ background: rgba(255,255,255,0.15); }}
        .tab-btn.is-active {{ background: #fff; color: var(--accent); }}
        .tab-panel[hidden] {{ display: none; }}
        .logout-form {{ margin-left: 10px; }}
        /* Logout must read as a solid action (not a ghost): white on
           #A93226 = 6.62:1, WCAG AA for normal text. The previous thin
           red border on the blue header only reached 1.83:1. */
        .logout-form .btn-ghost {{
            background: #A93226;
            border-color: #A93226;
            color: #fff;
        }}
        .logout-form .btn-ghost:hover {{
            background: #8E1F1F;
            border-color: #8E1F1F;
        }}
        .func-grid.single {{ grid-template-columns: minmax(220px, 420px); justify-content: center; }}
        .btn-ghost {{
            text-decoration: none; font-size: 14px; font-weight: 600;
            border-radius: 999px; padding: 7px 16px; color: #fff;
            border: 1px solid rgba(255,255,255,0.6);
            transition: background 0.2s, color 0.2s;
        }}
        .btn-ghost:hover {{ background: rgba(255,255,255,0.15); }}

        /* Sections */
        .section-title {{ color: var(--accent); font-size: 20px; margin: 26px 0 14px; }}

        /* Service + widget tiles */
        .func-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; }}
        .func-card {{
            background: var(--card); border: 1px solid var(--border);
            border-radius: var(--radius); box-shadow: var(--shadow);
            padding: 22px 18px; text-align: center;
            transition: transform 0.15s ease, box-shadow 0.15s ease;
            display: flex; flex-direction: column; gap: 2px;
        }}
        a.func-card {{ text-decoration: none; color: inherit; }}
        .func-card:hover {{ transform: translateY(-3px); box-shadow: 0 6px 14px rgba(0,0,0,0.12); }}
        .func-icon {{
            width: 50px; height: 50px; margin: 0 auto 10px;
            display: grid; place-items: center; font-size: 24px;
            background: var(--accent-light); color: var(--accent); border-radius: 14px;
        }}
        .func-card h3 {{ color: var(--accent); margin-bottom: 2px; font-size: 15px; }}
        .func-card .product {{ color: var(--text-dim); font-size: 13px; font-style: italic; flex: 1; }}
        .func-card .open {{
            display: block; margin-top: auto;
            background: var(--accent); color: #fff;
            padding: 9px 14px; border-radius: 999px;
            text-decoration: none; font-weight: 600; font-size: 14px;
        }}
        a.func-card:hover .open {{ background: var(--accent-hover); }}

        /* Feed columns */
        .feeds {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; margin: 22px 0 4px; }}
        .feed-card {{
            background: var(--card); border: 1px solid var(--border);
            border-radius: var(--radius); box-shadow: var(--shadow); padding: 16px 18px;
        }}
        .feed-card h2 {{ color: var(--accent); font-size: 16px; margin-bottom: 8px; border-bottom: 2px solid var(--accent-light); padding-bottom: 6px; }}
        .feeds ul {{ list-style: none; padding: 0; }}
        .feeds li {{ padding: 7px 0; border-bottom: 1px solid var(--border); font-size: 13.5px; }}
        .feeds li:last-child {{ border-bottom: none; }}
        .feeds li a {{ color: var(--accent); text-decoration: none; }}
        .feeds li a:hover {{ text-decoration: underline; }}
        .feeds li .date {{ color: var(--text-dim); font-size: 11.5px; display: block; margin-top: 2px; }}
        .loading, .error {{ color: var(--text-dim); font-style: italic; }}
        .error {{ color: #d32f2f; }}

        /* AI box (inside its func-card) */
        .ai-box {{ display: flex; flex-direction: column; gap: 0.6rem; margin-top: 12px; text-align: left; }}
        .ai-q {{
            background: #fff; border: 1px solid var(--border); border-radius: 6px;
            color: var(--text); padding: 8px 10px; font-size: 14px; width: 100%;
        }}
        .ai-ask {{
            align-self: flex-start; background: var(--accent); color: #fff;
            border: none; border-radius: 999px; padding: 7px 16px;
            font-size: 13px; font-weight: 600; cursor: pointer;
        }}
        .ai-ask:hover {{ background: var(--accent-hover); }}
        .ai-out {{ color: var(--text); font-size: 0.92rem; line-height: 1.55; white-space: pre-wrap; }}

        /* Intercom (team notes) */
        .ic-list {{
            list-style: none; display: flex; flex-direction: column; gap: 0.5rem;
            max-height: 16rem; overflow-y: auto; margin-top: 12px; text-align: left;
        }}
        .ic-list li {{ position: relative; color: var(--text); font-size: 0.92rem; line-height: 1.5; word-break: break-word; border-bottom: 1px solid var(--border); padding: 4px 22px 4px 0; }}
        .ic-list li:last-child {{ border-bottom: none; }}
        .ic-list .ic-meta {{ display: block; color: var(--text-muted, #888); font-size: 0.75rem; margin-bottom: 1px; }}
        .ic-list .ic-att {{ display: block; color: var(--accent); font-size: 0.85rem; text-decoration: none; }}
        .ic-list .ic-att:hover {{ text-decoration: underline; }}
        .ic-del {{
            position: absolute; top: 3px; right: 0; margin: 0; padding: 2px 5px;
            background: none; border: none; cursor: pointer; font: inherit;
            font-size: 0.78rem; line-height: 1; color: var(--text-dim);
            border-radius: 4px;
        }}
        .ic-del:hover, .ic-del:focus-visible {{ background: #A93226; color: #fff; }}
        .ic-kind {{
            display: inline-block; font-size: 0.62rem; font-weight: 700;
            letter-spacing: 0.06em; line-height: 1.5; border-radius: 999px;
            padding: 0 7px; margin-bottom: 2px;
        }}
        .ic-kind-info {{ background: var(--accent-light); color: var(--accent); }}
        .ic-kind-warn {{ background: #FFF4E5; color: #B25E00; }}
        .ic-unread {{
            display: inline-block; margin-left: 0.45rem; vertical-align: middle;
            background: var(--accent); color: #fff; border-radius: 999px;
            padding: 1px 8px; font-size: 0.68rem; font-weight: 700;
            line-height: 1.5; white-space: nowrap;
        }}
        .ic-unread[hidden] {{ display: none; }}
        /* The Notizen panel starts hidden — mirror the count on the
           always-visible tab button (light pill: readable on the blue
           header and on the white active tab alike). */
        .tab-btn .ic-unread {{ background: #FFF4E5; color: #B25E00; }}
        .ic-box {{ display: flex; flex-direction: column; gap: 0.6rem; margin-top: 0.75rem; text-align: left; }}
        .ic-text, .ic-url {{
            border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px;
            font-size: 14px; width: 100%; color: var(--text); background: #fff;
            font-family: inherit; resize: vertical;
        }}
        .ic-send {{
            align-self: flex-start; background: var(--accent); color: #fff;
            border: none; border-radius: 999px; padding: 7px 16px;
            font-size: 13px; font-weight: 600; cursor: pointer;
        }}
        .ic-send:hover {{ background: var(--accent-hover); }}
        .ic-actions {{ display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap; }}
        .ic-file-label {{
            background: var(--accent-light); color: var(--accent); border-radius: 999px;
            padding: 6px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
        }}
        .ic-file-label:hover {{ background: #d7e7f8; }}
        /* ☁️ "aus der Cloud": opens /files?picker=1 in a new tab; same
           pill styling as the file label so the row reads as one group. */
        .ic-cloud {{
            background: var(--accent-light); color: var(--accent); border: none;
            border-radius: 999px; padding: 6px 14px; font-size: 13px;
            font-weight: 600; cursor: pointer; font-family: inherit;
        }}
        .ic-cloud:hover {{ background: #d7e7f8; }}
        .ic-file-name {{ color: var(--text-dim); font-size: 0.85rem; }}
        .ic-out {{ color: var(--text-dim); font-size: 0.88rem; }}

        /* Polls (Umfragen) — optional card */
        .pl-list {{ list-style: none; padding: 0; margin: 0.5rem 0; text-align: left; display: flex; flex-direction: column; gap: 0.9rem; }}
        .poll-q {{ font-weight: 600; font-size: 0.95rem; margin-bottom: 0.4rem; }}
        .poll-att {{ display: inline-block; font-size: 0.85rem; margin-bottom: 0.4rem; }}
        .poll-opts {{ display: flex; flex-direction: column; gap: 0.35rem; }}
        .poll-opt {{
            position: relative; overflow: hidden; display: flex; align-items: center;
            justify-content: space-between; gap: 0.5rem;
            border: 1px solid var(--border); border-radius: 6px; padding: 7px 10px;
            font-size: 13px; background: #fff;
        }}
        .poll-fill {{ position: absolute; inset: 0; background: var(--accent-light); width: 0; }}
        .poll-opt > * {{ position: relative; }}
        .poll-label {{ flex: 1; text-align: left; word-break: break-word; }}
        .poll-count {{ color: var(--text-dim); font-variant-numeric: tabular-nums; white-space: nowrap; }}
        .poll-vote {{
            border: none; background: none; font: inherit; font-weight: 600;
            color: var(--accent); cursor: pointer; white-space: nowrap; padding: 0;
        }}
        .poll-vote:hover {{ text-decoration: underline; }}
        .pl-new {{ margin-top: 0.6rem; text-align: left; }}
        .pl-new summary {{ cursor: pointer; color: var(--accent); font-size: 0.9rem; font-weight: 600; }}
        .pl-box {{ display: flex; flex-direction: column; gap: 0.5rem; margin-top: 0.6rem; }}
        .pl-question, .pl-options {{
            border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px;
            font-size: 14px; width: 100%; background: #fff; font-family: inherit;
            box-sizing: border-box; resize: vertical;
        }}

        /* Quick-switch palette (Ctrl+K) */
        #palette {{
            position: fixed; inset: 0; background: rgba(0, 30, 60, 0.45);
            display: flex; align-items: flex-start; justify-content: center;
            padding-top: 14vh; z-index: 40;
        }}
        #palette[hidden] {{ display: none; }}
        .pal-box {{
            width: min(520px, 92vw); background: #fff;
            border: 1px solid var(--border); border-radius: 12px; overflow: hidden;
            box-shadow: 0 24px 64px rgba(0, 0, 0, 0.25);
        }}
        #pal-input {{
            width: 100%; background: transparent; border: none;
            border-bottom: 1px solid var(--border); color: var(--text);
            font-size: 1.05rem; padding: 0.9rem 1.1rem; outline: none;
        }}
        #pal-list {{ list-style: none; max-height: 46vh; overflow-y: auto; }}
        #pal-list li {{ padding: 0.6rem 1.1rem; color: var(--text); cursor: pointer; font-size: 0.98rem; }}
        #pal-list li.sel {{ background: var(--accent-light); color: var(--accent); }}
        #pal-list li.none {{ color: var(--text-dim); cursor: default; }}
        .pal-hint {{ padding: 0.5rem 1.1rem 0.7rem; color: var(--text-dim); font-size: 0.78rem; border-top: 1px solid var(--border); }}
        #pal-hint {{
            position: fixed; right: 1.1rem; bottom: 1.1rem;
            background: var(--accent); color: #fff; border: none;
            border-radius: 999px; font-size: 0.8rem; font-weight: 600;
            padding: 0.4rem 0.7rem; cursor: pointer; z-index: 30;
        }}
        #pal-hint:hover {{ background: var(--accent-hover); }}

        footer {{
            background: var(--footer-bg); color: var(--footer-text);
            padding: 22px 0; text-align: center; font-size: 14px; margin-top: 28px;
        }}
        footer a {{ color: var(--footer-text); text-decoration: none; opacity: 0.85; }}
        footer a:hover {{ opacity: 1; text-decoration: underline; }}
        footer .row {{ margin-top: 8px; }}

        @media (max-width: 640px) {{
            .header-row {{ flex-direction: column; align-items: flex-start; }}
            .brand h1 {{ font-size: 22px; }}
        }}
    </style>
</head>
<body>
    {announcements}
    <header>
        <div class="container header-row">
            <div class="brand">
                <h1>openSME</h1>
                <p>Dein Startpunkt für alle Dienste</p>
            </div>
            <nav class="user-nav" aria-label="Navigation">
                {user_nav}
            </nav>
        </div>
    </header>
    <main class="container">
        {main_sections}
    </main>
    <footer>
        <div class="container">
            <p>openSME — die selbst gehostete Suite für kleine und mittlere Unternehmen.</p>
            <p class="row">Support &amp; Consulting: <a href="mailto:hello@graphwiz.ai">hello@graphwiz.ai</a> &middot; {domain}</p>
        </div>
    </footer>
</body>
</html>"##
    )
}

/// Return only services that have a non-default URL (i.e. actually configured).
pub(crate) fn get_services(config: &AppConfig) -> Vec<Service> {
    let mut services = Vec::new();

    // Catalog functions only — infrastructure (identity/auth, embedded
    // editors, mail backends) never gets a tile; see openspec capability
    // portal-catalog.

    // OpenCloud — only if URL differs from the raw default
    if !config.opencloud_url.is_empty() {
        services.push(Service {
            id: "opencloud".into(),
            name: "OpenCloud".into(),
            description: "Cloud storage, file sharing and teamwork".into(),
            url: config.opencloud_url.clone(),
        });
    }

    // Webmail — only if explicitly configured (not empty)
    if !config.mail_url.is_empty() {
        services.push(Service {
            id: "webmail".into(),
            name: "Webmail".into(),
            description: "Email, calendar and contacts".into(),
            url: config.mail_url.clone(),
        });
    }

    // Helpdesk — only if explicitly configured (not empty)
    if !config.ticketing_url.is_empty() {
        services.push(Service {
            id: "support".into(),
            name: "Support".into(),
            description: "Helpdesk — tickets and knowledge base".into(),
            url: config.ticketing_url.clone(),
        });
    }

    // Website CMS — only if explicitly configured (not empty)
    if !config.cms_url.is_empty() {
        services.push(Service {
            id: "website".into(),
            name: "Website".into(),
            description: "Content management — pages, news and blog".into(),
            url: config.cms_url.clone(),
        });
    }

    // Store — only if explicitly configured (not empty)
    if !config.shop_url.is_empty() {
        services.push(Service {
            id: "shop".into(),
            name: "Shop".into(),
            description: "Storefront — products, cart and checkout".into(),
            url: config.shop_url.clone(),
        });
    }

    // Workflow (Operaton) — only if explicitly configured (not empty)
    if !config.bpm_url.is_empty() {
        services.push(Service {
            id: "workflow".into(),
            name: "Workflow".into(),
            description: "BPMN process engine — Cockpit, Tasklist and REST API".into(),
            url: config.bpm_url.clone(),
        });
    }

    // Invoice (Invoice Ninja) — only if explicitly configured (not empty)
    if !config.invoice_url.is_empty() {
        services.push(Service {
            id: "invoice".into(),
            name: "Invoice".into(),
            description: "Invoicing — quotes, invoices and payments".into(),
            url: config.invoice_url.clone(),
        });
    }

    // Archive (Paperless-ngx) — only if explicitly configured (not empty)
    if !config.paperless_url.is_empty() {
        services.push(Service {
            id: "archive".into(),
            name: "Archive".into(),
            description: "Document archive — full-text searchable records".into(),
            url: config.paperless_url.clone(),
        });
    }

    // Chat (Element/Synapse) — only if explicitly configured (not empty)
    if !config.chat_url.is_empty() {
        services.push(Service {
            id: "chat".into(),
            name: "Chat".into(),
            description: "Team messaging — channels and direct messages".into(),
            url: config.chat_url.clone(),
        });
    }

    // Notes (Impress) — only if explicitly configured (not empty)
    if !config.notes_url.is_empty() {
        services.push(Service {
            id: "notes".into(),
            name: "Notes".into(),
            description: "Shared notes — links and snippets for the team".into(),
            url: config.notes_url.clone(),
        });
    }

    // Surveys (LimeSurvey CE) — only if explicitly configured (not empty)
    if !config.surveys_url.is_empty() {
        services.push(Service {
            id: "surveys".into(),
            name: "Surveys".into(),
            description: "Online surveys — LimeSurvey".into(),
            url: config.surveys_url.clone(),
        });
    }

    // Calendar (calrs booking) — only if explicitly configured (not empty)
    if !config.calendar_url.is_empty() {
        services.push(Service {
            id: "calendar".into(),
            name: "Calendar".into(),
            description: "Video consultations — book a slot".into(),
            url: config.calendar_url.clone(),
        });
    }

    // VC (LiveKit meetings) — only if explicitly configured (not empty)
    if !config.vc_url.is_empty() {
        services.push(Service {
            id: "vc".into(),
            name: "Meet".into(),
            description: "Video meetings — self-hosted".into(),
            url: config.vc_url.clone(),
        });
    }

    services
}

pub(crate) async fn handle_root(
    State(config): State<Arc<AppConfig>>,
    headers: HeaderMap,
) -> impl IntoResponse {
    // Session-aware landing: the tile grid is membership content
    // (contracts/tiles.yml, decision 2026-11-01) — anonymous visitors get
    // the login CTA + public news only, never service links or the
    // logout affordance. A stale/garbage cookie simply reads as anonymous.
    let authed = session::cookie_value(&headers, session::PORTAL_SESSION_COOKIE)
        .and_then(|tok| session::verify_session(&config.session, &tok))
        .is_some();
    let html = build_landing_page(&config, authed);
    Html(html)
}

pub(crate) async fn handle_services(State(config): State<Arc<AppConfig>>) -> impl IntoResponse {
    let services = get_services(&config);
    Json(serde_json::json!({ "services": services }))
}

pub(crate) async fn handle_announcements(
    State(config): State<Arc<AppConfig>>,
) -> impl IntoResponse {
    Json(serde_json::json!({ "announcements": config.announcements.as_ref() }))
}

// Same-origin news columns: server-side RSS aggregation (see feeds.rs).

#[cfg(test)]
mod tests {
    use super::*;

    use crate::tests::cfg_with;

    #[test]
    fn announcements_empty_for_unset_or_blank() {
        assert!(parse_announcements("").is_empty());
        assert!(parse_announcements("   ").is_empty());
    }

    #[test]
    fn announcements_parse_valid() {
        let raw = r#"[{"level":"warn","text":"Maintenance tonight"},{"text":"Welcome"}]"#;
        let got = parse_announcements(raw);
        assert_eq!(got.len(), 2);
        assert_eq!(got[0].level, "warn");
        assert_eq!(got[1].level, "info"); // default level
    }

    #[test]
    fn announcements_invalid_json_ignored() {
        assert!(parse_announcements("not json").is_empty());
        assert!(parse_announcements(r#"{"level":"info"}"#).is_empty()); // not an array
    }

    #[test]
    fn announcements_capped_and_blank_filtered() {
        let mut raw = String::from("[");
        for i in 0..20 {
            if i > 0 {
                raw.push_str(", ");
            }
            raw.push_str(&format!("{{\"text\":\"m{i}\"}}"));
        }
        raw.push_str(", {\"text\":\"   \"}]"); // 20 valid + 1 blank
        assert_eq!(parse_announcements(&raw).len(), MAX_ANNOUNCEMENTS);
    }

    #[test]
    fn announcements_rendered_escaped() {
        let a = Announcement {
            level: "info".into(),
            text: "<script>alert(1)</script> & \"quotes\"".into(),
        };
        let html = render_announcements(&[a]);
        assert!(html.contains("&lt;script&gt;"));
        assert!(!html.contains("<script>"));
        assert!(html.contains("&amp;"));
        assert!(html.contains("&quot;"));
    }

    #[test]
    fn ticketing_card_gated_on_url() {
        let with = get_services(&cfg_with("https://help.example", None, ""));
        assert!(with.iter().any(|s| s.name == "Support"));

        let without = get_services(&cfg_with("", None, ""));
        assert!(!without.iter().any(|s| s.name == "Support"));
    }

    #[test]
    fn cms_and_shop_cards_gated_on_url() {
        let mut c = cfg_with("", None, "");
        assert!(!get_services(&c).iter().any(|s| s.name == "Website"));
        assert!(!get_services(&c).iter().any(|s| s.name == "Shop"));

        c.cms_url = "https://www.example".into();
        c.shop_url = "https://shop.example".into();
        let services = get_services(&c);
        assert!(services.iter().any(|s| s.name == "Website"));
        assert!(services.iter().any(|s| s.name == "Shop"));
    }

    #[test]
    fn bpm_card_gated_on_url() {
        let mut c = cfg_with("", None, "");
        assert!(!get_services(&c).iter().any(|s| s.name == "Workflow"));

        c.bpm_url = "https://bpm.example".into();
        let services = get_services(&c);
        assert!(services.iter().any(|s| s.name == "Workflow"));
        assert!(services.iter().any(|s| s.description.contains("BPMN")));
    }

    #[test]
    fn identity_and_worldoffice_never_tiled() {
        // Infrastructure exclusion (portal-catalog spec): auth is SSO
        // plumbing (idp_url may be set for redirects), WorldOffice is an
        // embedded editor inside OpenCloud — neither ever becomes a tile.
        let c = cfg_with("", None, "");
        let services = get_services(&c);
        assert!(!services.iter().any(|s| s.id == "identity"));
        assert!(!services.iter().any(|s| s.id == "worldoffice"));
        assert!(!services.iter().any(|s| s.name == "Identity"));
        assert!(!services.iter().any(|s| s.name == "WorldOffice"));
    }

    #[test]
    fn invoice_archive_chat_notes_gated_on_url() {
        let mut c = cfg_with("", None, "");
        for name in ["Invoice", "Archive", "Chat", "Notes"] {
            assert!(!get_services(&c).iter().any(|s| s.name == name));
        }

        c.invoice_url = "https://invoice.example".into();
        c.paperless_url = "https://docs.example".into();
        c.chat_url = "https://chat.example".into();
        c.notes_url = "https://notes.example".into();
        let services = get_services(&c);
        assert!(services.iter().any(|s| s.name == "Invoice"));
        assert!(services.iter().any(|s| s.name == "Archive"));
        assert!(services.iter().any(|s| s.name == "Chat"));
        assert!(services.iter().any(|s| s.name == "Notes"));
    }

    #[test]
    fn service_ids_are_stable_unique_and_complete() {
        // Fully-configured portal: every card carries a stable id.
        let c = AppConfig {
            mail_url: "https://mail.example".into(),
            ticketing_url: "https://help.example".into(),
            cms_url: "https://www.example".into(),
            shop_url: "https://shop.example".into(),
            bpm_url: "https://bpm.example".into(),
            invoice_url: "https://invoice.example".into(),
            paperless_url: "https://docs.example".into(),
            chat_url: "https://chat.example".into(),
            notes_url: "https://notes.example".into(),
            surveys_url: "https://grist.example".into(),
            calendar_url: "https://calendar.example".into(),
            vc_url: "https://vc.example".into(),
            ..cfg_with("", None, "")
        };
        let services = get_services(&c);
        assert_eq!(services.len(), 13, "all thirteen catalog cards configured");

        let ids: Vec<&str> = services.iter().map(|s| s.id.as_str()).collect();
        assert!(
            ids.iter().all(|id| !id.is_empty()),
            "every service needs an id: {ids:?}"
        );
        let unique: std::collections::HashSet<&str> = ids.iter().copied().collect();
        assert_eq!(
            unique.len(),
            ids.len(),
            "service ids must be unique: {ids:?}"
        );
        assert!(ids.contains(&"opencloud"));
        assert!(ids.contains(&"webmail"));
        assert!(ids.contains(&"workflow"));
        assert!(ids.contains(&"invoice"));
        assert!(ids.contains(&"archive"));
        assert!(ids.contains(&"chat"));
        assert!(ids.contains(&"notes"));
        assert!(ids.contains(&"surveys"));
        assert!(!ids.contains(&"identity"));
        assert!(!ids.contains(&"worldoffice"));
    }

    #[test]
    fn ai_card_and_page_wiring() {
        let ai = AiConfig {
            api_url: "http://vllm:8000".into(),
            model: "test-model".into(),
            api_key: None,
        };
        let html = build_landing_page(&cfg_with("", Some(ai.clone()), ""), true);
        assert!(html.contains("id=\"ai-card\""));

        let plain = build_landing_page(&cfg_with("", None, ""), true);
        assert!(!plain.contains("id=\"ai-card\""));
    }

    #[test]
    fn announcements_rendered_into_page() {
        let html = build_landing_page(
            &cfg_with("", None, r#"[{"level":"warn","text":"planned outage"}]"#),
            true,
        );
        assert!(html.contains("class=\"announcement warn\""));
        assert!(html.contains("planned outage"));
    }

    #[test]
    fn fast_switch_marker_on_cards() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        assert!(html.contains("data-pal="));
        assert!(html.contains("/app.js"));
    }

    #[test]
    fn head_carries_favicon_and_meta() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        // Inline SVG favicon (data URI — CSP allows img-src data:)
        assert!(html.contains("rel=\"icon\""));
        assert!(html.contains("data:image/svg+xml"));
        // Social / search metadata
        assert!(html.contains("name=\"description\""));
        assert!(html.contains("og:title"));
        assert!(html.contains("name=\"theme-color\""));
    }

    #[test]
    fn html_escape_covers_angle_brackets() {
        assert_eq!(html_escape("<b>"), "&lt;b&gt;");
    }

    #[test]
    fn landing_page_mentions_opensme() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        assert!(html.to_lowercase().contains("opensme"));
        assert!(html.contains("lang=\"de\""));
    }

    #[test]
    fn landing_page_renders_feed_cards_per_configured_column() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        // Default columns are rendered server-side; the client fills the
        // lists from /api/feeds (no network needed for the shell).
        assert!(html.contains("id=\"feed-startup\""));
        assert!(html.contains("id=\"feed-markt\""));
        assert!(html.contains("id=\"feed-legal\""));
        assert!(html.contains(">Startup</h2>"));
        assert!(html.contains("Aktuelles"));
        assert!(html.contains("Lade Meldungen"));
        assert!(html.contains("func-card"));
    }

    #[test]
    fn intercom_card_always_on_page() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        assert!(html.contains("id=\"intercom-card\""));
        assert!(html.contains("ic-send"));
    }

    #[test]
    fn tab_bar_has_dienste_notizen_and_logout() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        // Dienste + Notizen tabs always present
        assert!(html.contains("data-tab=\"dienste\""));
        assert!(html.contains("data-tab=\"notizen\""));
        // Umfragen tab is optional (gated on polls config) — absent here
        assert!(!html.contains("data-tab=\"umfragen\""));
        // Logout always rendered (POST /api/logout)
        assert!(html.contains("action=\"/api/logout\""));
        assert!(html.contains("method=\"post\""));
        assert!(html.contains("Abmelden"));
    }

    #[test]
    fn anonymous_landing_hides_tiles_and_signedin_chrome() {
        // contracts/tiles.yml, decision 2026-11-01: the tile catalog is
        // membership content — the anonymous landing shows login CTA +
        // public news, never service links or the logout affordance.
        let html = build_landing_page(&cfg_with("", None, ""), false);
        assert!(html.contains("href=\"/api/auth/login\""));
        assert!(html.contains("Anmelden"));
        // public news stays
        assert!(html.contains("Aktuelles"));
        assert!(html.contains("id=\"feed-startup\""));
        // signed-in chrome must NOT leak
        assert!(!html.contains("Abmelden"));
        assert!(!html.contains("action=\"/api/logout\""));
        // tile markup only — CSS class selectors legitimately mention
        // func-card, so assert on the generated tile anchor instead
        assert!(!html.contains("class=\"card func-card\""));
        assert!(!html.contains("data-pal="));
        assert!(!html.contains("id=\"ai-card\""));
        assert!(!html.contains("id=\"intercom-card\""));
        assert!(!html.contains("id=\"tab-notizen\""));
    }

    #[test]
    fn anonymous_landing_loads_public_feed_script() {
        // The public page is static shell + server-rendered news; the lists
        // are then filled by feeds.js from /api/feeds (anonymous endpoint).
        // app.js (tabs, intercom, polls, AI) must NOT load — it would only
        // fire authenticated fetches that answer 401.
        let html = build_landing_page(&cfg_with("", None, ""), false);
        assert!(html.contains("/feeds.js"));
        assert!(!html.contains("/app.js"));
    }

    #[test]
    fn umfragen_tab_gated_on_polls_config() {
        let plain = build_landing_page(&cfg_with("", None, ""), true);
        assert!(!plain.contains("data-tab=\"umfragen\""));
        assert!(!plain.contains("id=\"tab-umfragen\""));

        let mut c = cfg_with("", None, "");
        c.polls = Some(Arc::new(polls::PollStore::open(None, None, None)));
        let html = build_landing_page(&c, true);
        assert!(html.contains("data-tab=\"umfragen\""));
        assert!(html.contains("id=\"tab-umfragen\""));
        assert!(html.contains("id=\"polls-card\""));
    }

    #[test]
    fn widget_cards_moved_out_of_service_grid() {
        // Widgets live in their own tab panels, AFTER the services grid —
        // the Dienste section never contains intercom/polls markup.
        let mut c = cfg_with("", None, "");
        c.polls = Some(Arc::new(polls::PollStore::open(None, None, None)));
        let html = build_landing_page(&c, true);
        let grid = html.find("func-grid").expect("services grid");
        let notizen = html.find("id=\"tab-notizen\"").expect("notizen panel");
        let umfragen = html.find("id=\"tab-umfragen\"").expect("umfragen panel");
        let intercom = html.find("id=\"intercom-card\"").expect("intercom widget");
        let polls = html.find("id=\"polls-card\"").expect("polls widget");
        assert!(
            intercom > notizen,
            "intercom-card must be inside the Notizen panel"
        );
        assert!(
            polls > umfragen,
            "polls-card must be inside the Umfragen panel"
        );
        assert!(html[..grid].find("intercom-card").is_none());
        assert!(html[..grid].find("polls-card").is_none());
    }

    #[test]
    fn logout_button_has_solid_high_contrast_style() {
        // White-on-#A93226 = 6.62:1 (WCAG AA); the button must NOT regress
        // to a thin red border on blue (1.83:1) or a transparent ghost
        // (white 3.56:1 on the border — both fail AA).
        let html = build_landing_page(&cfg_with("", None, ""), true);
        // Render output: format! already collapsed {{ }} → { }
        let css = &html[html.find(".logout-form { margin-left").expect("logout css")..];
        assert!(css.contains("background: #A93226"), "solid red fill");
        assert!(css.contains("border-color: #A93226"), "border matches fill");
        assert!(
            !css.contains("border-color: #E9573F"),
            "old low-contrast border gone"
        );
        assert!(css.contains("color: #fff"), "white text on the fill");
    }

    #[test]
    fn dienste_tab_is_default_active() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        assert!(html.contains("class=\"tab-panel is-active\""));
        // Notizen panel starts hidden (aria-label sits between id and hidden)
        let notizen = html.find("id=\"tab-notizen\"").expect("notizen panel");
        assert!(html[notizen..].starts_with(r#"id="tab-notizen" aria-label="Notizen" hidden"#));
    }

    #[test]
    fn intercom_messages_rendered_escaped_into_page() {
        let cfg = cfg_with("", None, "");
        cfg.intercom_store.push(
            "note <script>alert(1)</script>".into(),
            None,
            None,
            intercom::KIND_NOTE.into(),
        );
        let att = intercom::parse_attachment_metadata(
            "https://cloud.example/s/f.pdf",
            Some("application/pdf"),
            Some(2048),
            Some("attachment; filename=\"Rechnung<script>.pdf\""),
        );
        cfg.intercom_store.push(
            "see attached".into(),
            None,
            Some(att),
            intercom::KIND_NOTE.into(),
        );
        let html = build_landing_page(&cfg, true);
        assert!(!html.contains("<script>alert(1)"));
        assert!(html.contains("&lt;script&gt;alert(1)&lt;/script&gt;"));
        assert!(html.contains("Rechnung&lt;script&gt;.pdf"));
        assert!(html.contains("2.0 KB"));
        assert!(html.contains("application/pdf"));
    }

    #[test]
    fn intercom_renders_kind_badges_and_delete_buttons() {
        let cfg = cfg_with("", None, "");
        cfg.intercom_store.push(
            "plain note".into(),
            Some("Ana".into()),
            None,
            intercom::KIND_NOTE.into(),
        );
        cfg.intercom_store.push(
            "maintenance hint".into(),
            Some("Ben".into()),
            None,
            intercom::KIND_INFO.into(),
        );
        cfg.intercom_store.push(
            "cert expiring".into(),
            None,
            None,
            intercom::KIND_WARN.into(),
        );
        let html = build_landing_page(&cfg, true);
        let start = html.find(r#"<ul class="ic-list""#).expect("ic-list ul");
        let end = start + html[start..].find("</ul>").expect("closing ul");
        let list = &html[start..end];
        // info/warn carry a fixed-label pill (never the raw kind string)
        assert!(list.contains(r#"<span class="ic-kind ic-kind-info">INFO</span>"#));
        assert!(list.contains(r#"<span class="ic-kind ic-kind-warn">WARN</span>"#));
        // "note" stays badge-free: exactly the two pills above
        assert_eq!(list.matches(r#"class="ic-kind "#).count(), 2);
        // one dismiss control per message, id echoed, no-JS-safe label
        assert_eq!(list.matches(r#"class="ic-del""#).count(), 3);
        assert!(list.contains(
            r#"<button class="ic-del" type="button" data-id="2" aria-label="Löschen">✕</button>"#
        ));
        // Attributes must not leak literal backslashes (raw-string escaping
        // bug that used to break the class/href of the SSR list items).
        assert!(!list.contains("\\"), "no literal backslash in the list");
        assert!(list.contains(r#"<span class="ic-meta">"#));
        // CSS for the three affordances ships with the page (format!
        // collapses the doubled braces, so the served selector is ".x {")
        for selector in [
            ".ic-del {",
            ".ic-del:hover, .ic-del:focus-visible {",
            ".ic-kind {",
            ".ic-kind-info {",
            ".ic-kind-warn {",
            ".ic-unread {",
            ".ic-unread[hidden] {",
        ] {
            assert!(html.contains(selector), "missing css: {selector}");
        }
    }

    // ── In-process HTTP contract tests (tower oneshot — no sockets) ────
    #[test]
    fn intercom_card_carries_cloud_picker_button_and_css() {
        let html = build_landing_page(&cfg_with("", None, ""), true);
        assert!(html.contains(
            r#"<button class="ic-cloud" type="button" title="Datei aus der Cloud auswählen">☁️ aus der Cloud</button>"#
        ));
        // styling ships with the page (format! collapses doubled braces)
        assert!(html.contains(".ic-cloud {"));
        // the button sits inside the Notizen card's action row, next to
        // the URL input + file label + send button
        let start = html.find(r#"<div class="ic-box">"#).expect("ic-box");
        let end = html[start..]
            .find(r#"</div>"#)
            .map(|i| start + i)
            .expect("ic-box end");
        let box_html = &html[start..end];
        for marker in ["ic-url", "ic-cloud", "ic-file-label", "ic-send"] {
            assert!(box_html.contains(marker), "missing {marker} in ic-box");
        }
    }

    // ── Property-based tests (proptest) ───────────────────────────────
    use proptest::prelude::*;

    proptest! {
        /// Any input string must parse without panicking, stay capped,
        /// normalize levels and drop blank texts.
        #[test]
        fn prop_announcements_parser_is_total(
            raw in ".*",
        ) {
            let got = parse_announcements(&raw);
            prop_assert!(got.len() <= MAX_ANNOUNCEMENTS);
            prop_assert!(got.iter().all(|a| a.level == "info" || a.level == "warn"));
            prop_assert!(got.iter().all(|a| !a.text.trim().is_empty()));
        }

        /// Escaped output must never contain raw angle brackets —
        // the XSS invariant, checked over arbitrary attacker input.
        #[test]
        fn prop_html_escape_strips_angle_brackets(s in ".*") {
            let escaped = html_escape(&s);
            prop_assert!(!escaped.contains('<'));
            prop_assert!(!escaped.contains('>'));
        }

        /// Parser vs. model: valid entries survive in order (capped),
        /// blanks are dropped, unknown levels normalize to info.
        #[test]
        fn prop_announcements_matches_model(
            items in proptest::collection::vec((proptest::bool::ANY, "[a-zA-Z0-9 ]{0,30}"), 0..12),
        ) {
            let raw = serde_json::to_string(&items.iter()
                .map(|(warn, text)| serde_json::json!({
                    "level": if *warn { "warn" } else { "curious" },
                    "text": text,
                }))
                .collect::<Vec<_>>()
            ).unwrap();
            let got = parse_announcements(&raw);
            let model: Vec<(bool, String)> = items.iter()
                .filter(|(_, t)| !t.trim().is_empty())
                .take(MAX_ANNOUNCEMENTS)
                .map(|(w, t)| (*w, t.clone()))
                .collect();
            prop_assert_eq!(got.len(), model.len());
            for (a, (warn, text)) in got.iter().zip(&model) {
                prop_assert_eq!(&a.text, text);
                prop_assert_eq!(a.level == "warn", *warn);
            }
        }
    }

    // ── Intercom HTTP contract (in-process) ─────────────────────────
}
