//! Cloud picker page (GET /files): SSR-first file browser — breadcrumb,
//! rows and chrome are server-rendered so the page works without JS;
//! app.js enhances it (fresh list, upload, mkdir, delete, SELECT).
//! Split verbatim from main.rs; markup is unchanged.

use axum::{
    extract::State,
    http::StatusCode,
    response::{Html, IntoResponse},
};
use serde::{self, Deserialize};
use std::sync::Arc;

use crate::cloud;
use crate::cloud_routes::cloud_dir_or_root;
use crate::config::AppConfig;
use crate::session;
use crate::landing::html_escape;

/// /files query: current directory (`path`, blank = dav root) plus the
/// picker flag (`picker=1` → selection hands the URL back to the opener
/// instead of just browsing).
#[derive(Deserialize)]
pub(crate) struct CloudFilesPageQuery {
    #[serde(default)]
    path: String,
    #[serde(default)]
    picker: Option<String>,
}

/// Build a portal link with form-urlencoded query params (reqwest's
/// `Url` — already a dependency, so no encoder crate comes in).
pub(crate) fn portal_link(path: &str, params: &[(&str, String)]) -> String {
    let mut url = reqwest::Url::parse("https://portal.internal").expect("static base");
    url.set_path(path);
    {
        let mut pairs = url.query_pairs_mut();
        for (k, v) in params {
            pairs.append_pair(k, v);
        }
    }
    match url.query() {
        Some(q) => format!("{path}?{q}"),
        None => path.to_string(),
    }
}

/// /files link for `dir`, preserving picker mode (deep-linkable: the
/// browser URL always carries the full state — reload/back just works).
pub(crate) fn files_link(dir: &str, picker: bool) -> String {
    let mut params: Vec<(&str, String)> = Vec::new();
    if !dir.is_empty() {
        params.push(("path", dir.to_string()));
    }
    if picker {
        params.push(("picker", "1".to_string()));
    }
    portal_link("/files", &params)
}

/// Portal download-bridge link for a file (no-JS row action).
pub(crate) fn cloud_file_link(rel: &str) -> String {
    portal_link("/api/cloud/file", &[("path", rel.to_string())])
}

/// Human size for a file row (mirrors app.js' humanSize / the intercom
/// SSR formatting).
pub(crate) fn cloud_fmt_size(size: Option<u64>) -> String {
    match size {
        None => "—".to_string(),
        Some(b) if b < 1024 => format!("{b} B"),
        Some(b) if b < 1024 * 1024 => format!("{:.1} KB", b as f64 / 1024.0),
        Some(b) => format!("{:.1} MB", b as f64 / (1024.0 * 1024.0)),
    }
}

/// Breadcrumb trail: root link + one link per ancestor segment, current
/// segment as plain text. Every href is a deep link back into the same
/// place on the /files page (picker flag preserved).
pub(crate) fn render_cloud_trail(dir: &str, picker: bool) -> String {
    let mut out = format!(
        r#"<a href="{}">☁ Cloud-Dateien</a>"#,
        files_link("", picker)
    );
    let mut acc = String::new();
    for seg in dir.split('/').filter(|s| !s.is_empty()) {
        if !acc.is_empty() {
            acc.push('/');
        }
        acc.push_str(seg);
        let label = html_escape(seg);
        if acc == dir {
            out.push_str(&format!(
                r#"<span class="cf-sep" aria-hidden="true">›</span><span class="cf-here">{label}</span>"#
            ));
        } else {
            out.push_str(&format!(
                r#"<span class="cf-sep" aria-hidden="true">›</span><a href="{}">{label}</a>"#,
                files_link(&acc, picker)
            ));
        }
    }
    out
}

/// One row of the SSR file grid — markup mirrors exactly what app.js'
/// row() builds (createElement/textContent), so the JS re-render after
/// a fetch is visually identical to the SSR paint.
pub(crate) fn render_cloud_row(dir: &str, entry: &cloud::CloudEntry, picker: bool) -> String {
    let name = html_escape(&entry.name);
    let rel = if dir.is_empty() {
        entry.name.clone()
    } else {
        format!("{dir}/{}", entry.name)
    };
    let rel_attr = html_escape(&rel);
    if entry.is_dir {
        let href = html_escape(&files_link(&rel, picker));
        format!(
            r#"<li class="cf-row cf-dir"><a class="cf-main" href="{href}"><span class="cf-icon" aria-hidden="true">📁</span><span class="cf-name">{name}</span><span class="cf-size">Ordner</span></a><span class="cf-actions"><button class="cf-del" type="button" data-path="{rel_attr}" data-name="{name}" data-is-dir="1" aria-label="Löschen">🗑</button></span></li>"#
        )
    } else {
        let size = html_escape(&cloud_fmt_size(entry.size));
        let dl = html_escape(&cloud_file_link(&rel));
        format!(
            r#"<li class="cf-row cf-file"><span class="cf-main"><span class="cf-icon" aria-hidden="true">📄</span><span class="cf-name">{name}</span><span class="cf-size">{size}</span></span><span class="cf-actions"><a class="cf-dl" href="{dl}">Download</a><button class="cf-select" type="button" data-path="{rel_attr}" data-name="{name}">Auswählen</button><button class="cf-del" type="button" data-path="{rel_attr}" data-name="{name}" data-is-dir="0" aria-label="Löschen">🗑</button></span></li>"#
        )
    }
}

/// Server-render the whole /files document. `notice` carries the
/// not-configured / unreadable / bad-path message (error styling until
/// app.js flips it green).
pub(crate) fn render_cloud_files(
    dir: &str,
    entries: &[cloud::CloudEntry],
    picker: bool,
    notice: Option<&str>,
) -> String {
    let picker_attr = if picker { "1" } else { "0" };
    let dir_attr = html_escape(dir);
    let trail = render_cloud_trail(dir, picker);
    let hint = if picker {
        "Datei auswählen — der Link wird ins Portal übernommen."
    } else {
        "Ordner im Cloud-Speicher durchsehen, Dateien hochladen und teilen."
    };
    let rows = if entries.is_empty() {
        r#"<li class="cf-empty">Dieser Ordner ist leer.</li>"#.to_string()
    } else {
        entries
            .iter()
            .map(|e| render_cloud_row(dir, e, picker))
            .collect::<Vec<_>>()
            .join("\n")
    };
    let notice_html = match notice {
        Some(n) => format!(
            r#"<p class="cf-msg" id="cf-msg" aria-live="polite">{}</p>"#,
            html_escape(n)
        ),
        None => r#"<p class="cf-msg" id="cf-msg" aria-live="polite" hidden></p>"#.to_string(),
    };
    format!(
        r##"<!DOCTYPE html>
<html lang="de">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Cloud-Dateien — openSME-Portal</title>
    <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%23005cb9'/%3E%3Ctext x='16' y='22' font-family='system-ui,sans-serif' font-size='18' font-weight='700' fill='white' text-anchor='middle'%3EoS%3C/text%3E%3C/svg%3E">
    <meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'unsafe-inline'; img-src 'self' data:; script-src 'self'; connect-src 'self';">
    <script src="/app.js" defer></script>
    <style>
        :root {{
            --bg: #F3F5F7; --card: #FFFFFF; --border: #E2E6EA;
            --text: #22272E; --text-dim: #5F6B7A;
            --accent: #005CB9; --accent-light: #E8F1FB; --accent-hover: #E5732D;
            --radius: 10px; --shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
        }}
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ font-family: "Helvetica Neue", Arial, sans-serif; background: var(--bg); color: var(--text); line-height: 1.6; }}
        .cf-page {{ max-width: 760px; margin: 0 auto; padding: 28px 20px 48px; }}
        .cf-head h1 {{ color: var(--accent); font-size: 22px; margin-bottom: 2px; }}
        .cf-sub {{ color: var(--text-dim); font-size: 0.9rem; }}
        .cf-trail {{ margin: 16px 0 10px; font-size: 0.9rem; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
        .cf-trail a {{ color: var(--accent); text-decoration: none; }}
        .cf-trail a:hover {{ text-decoration: underline; }}
        .cf-sep {{ color: var(--text-dim); }}
        .cf-here {{ font-weight: 700; word-break: break-word; }}
        .cf-tools {{
            display: flex; align-items: center; gap: 0.6rem; flex-wrap: wrap;
            background: var(--card); border: 1px solid var(--border);
            border-radius: var(--radius); padding: 10px 12px;
        }}
        .cf-file-label {{
            background: var(--accent-light); color: var(--accent); border-radius: 999px;
            padding: 6px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
        }}
        .cf-file-label:hover {{ background: #d7e7f8; }}
        .cf-btn {{
            background: var(--accent); color: #fff; border: none; border-radius: 999px;
            padding: 6px 14px; font-size: 13px; font-weight: 600; cursor: pointer; font-family: inherit;
        }}
        .cf-btn:hover {{ background: var(--accent-hover); }}
        .cf-btn-ghost {{
            background: #fff; color: var(--accent); border: 1px solid var(--accent);
            border-radius: 999px; padding: 5px 13px; font-size: 13px; font-weight: 600;
            cursor: pointer; font-family: inherit;
        }}
        .cf-btn-ghost:hover {{ background: var(--accent-light); }}
        .cf-mkdir-name {{
            border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px;
            font-size: 13px; width: 11rem; color: var(--text); font-family: inherit; background: #fff;
        }}
        .cf-file-name {{ color: var(--text-dim); font-size: 0.85rem; }}
        .cf-msg {{ margin: 10px 2px 0; font-size: 0.9rem; color: #A93226; }}
        .cf-msg.is-ok {{ color: #1B7A3D; }}
        .cf-grid {{
            list-style: none; margin-top: 12px; background: var(--card);
            border: 1px solid var(--border); border-radius: var(--radius);
            box-shadow: var(--shadow); padding: 4px 14px;
        }}
        .cf-row {{ display: flex; align-items: center; gap: 0.6rem; border-bottom: 1px solid var(--border); padding: 8px 0; }}
        .cf-row:last-child {{ border-bottom: none; }}
        .cf-main {{ display: flex; align-items: center; gap: 0.6rem; flex: 1; min-width: 0; color: inherit; text-decoration: none; }}
        a.cf-main:hover .cf-name {{ text-decoration: underline; color: var(--accent); }}
        .cf-icon {{ flex: none; }}
        .cf-name {{ flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: 0.92rem; }}
        .cf-size {{ flex: none; color: var(--text-dim); font-size: 0.8rem; }}
        .cf-actions {{ display: flex; align-items: center; gap: 0.4rem; flex: none; }}
        .cf-dl {{ color: var(--accent); font-size: 0.82rem; text-decoration: none; font-weight: 600; }}
        .cf-dl:hover {{ text-decoration: underline; }}
        .cf-select {{ background: #fff; color: var(--accent); border: 1px solid var(--accent); border-radius: 999px; padding: 3px 11px; font-size: 0.8rem; font-weight: 700; cursor: pointer; font-family: inherit; }}
        .cf-select:hover {{ background: var(--accent-light); }}
        .cf-del {{
            background: none; border: none; cursor: pointer; font: inherit;
            font-size: 0.85rem; line-height: 1; color: var(--text-dim);
            border-radius: 4px; padding: 2px 5px;
        }}
        .cf-del:hover, .cf-del:focus-visible {{ background: #A93226; color: #fff; }}
        .cf-empty {{ padding: 14px 0; color: var(--text-dim); font-size: 0.9rem; }}
        .cf-foot {{ display: flex; justify-content: space-between; margin-top: 16px; gap: 0.6rem; }}
        .cf-cancel {{ color: var(--text-dim); text-decoration: none; font-size: 0.9rem; }}
        .cf-cancel:hover {{ text-decoration: underline; }}
    </style>
</head>
<body>
<main class="cf-page" id="cloud-page" data-picker="{picker_attr}" data-path="{dir_attr}">
    <header class="cf-head">
        <h1>Cloud-Dateien</h1>
        <p class="cf-sub">{hint}</p>
    </header>
    <nav class="cf-trail" id="cf-trail" aria-label="Ordnerpfad">{trail}</nav>
    <div class="cf-tools">
        <label class="cf-file-label" for="cf-file">📎 Datei…</label>
        <input id="cf-file" type="file" aria-label="Datei zum Hochladen" hidden>
        <button class="cf-btn" id="cf-upload" type="button">Hochladen</button>
        <input class="cf-mkdir-name" id="cf-mkdir-name" type="text" placeholder="Neuer Ordner…" aria-label="Neuer Ordner">
        <button class="cf-btn-ghost" id="cf-mkdir" type="button">Neuer Ordner</button>
        <span class="cf-file-name" id="cf-file-name" aria-live="polite"></span>
    </div>
    {notice_html}
    <ul class="cf-grid" id="cf-grid">
{rows}
    </ul>
    <footer class="cf-foot">
        <a class="cf-cancel" href="/">✕ Abbrechen — zurück zum Portal</a>
        <button class="cf-btn" id="cf-done" type="button">Fertig</button>
    </footer>
</main>
</body>
</html>"##
    )
}

/// GET /files — the cloud picker page (session-gated). SSR lists the
/// current directory so the page is meaningful without JS; invalid
/// paths answer 400 with the same document + notice.
pub(crate) async fn handle_files(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<CloudFilesPageQuery>,
) -> impl IntoResponse {
    let picker = q.picker.as_deref() == Some("1");
    let (dir, entries, notice, status) = match cloud_dir_or_root(&q.path) {
        Err(e) => (String::new(), Vec::new(), Some(e), StatusCode::BAD_REQUEST),
        Ok(dir) => match crate::cloud_routes::scoped_cloud(&config, &session) {
            None => (
                dir,
                Vec::new(),
                Some("Cloud-Speicher ist nicht konfiguriert (CLOUD_WEBDAV_* fehlt).".to_string()),
                StatusCode::OK,
            ),
            Some(cloud) => match cloud.list(&dir).await {
                Ok(entries) => (dir.clone(), entries, None, StatusCode::OK),
                Err(e) => (
                    dir,
                    Vec::new(),
                    Some(format!("Cloud-Ordner nicht lesbar: {e}")),
                    StatusCode::BAD_GATEWAY,
                ),
            },
        },
    };
    let html = render_cloud_files(&dir, &entries, picker, notice.as_deref());
    (status, Html(html)).into_response()
}

// Resolve an "attachment from the cloud" URL into a metadata snapshot:
// SSRF/allowlist guards + HEAD + Content-Disposition/Length/Type. The

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn files_page_ssr_escapes_names_and_renders_rows() {
        // Pure render check with real entries: dirs link into /files
        // (picker flag preserved), files carry download + select +
        // delete, and cloud-controlled names never reach the HTML raw.
        let entries = vec![
            cloud::CloudEntry {
                name: "Verträge <2026>".into(),
                path: "/remote.php/dav/files/u/Verträge <2026>".into(),
                is_dir: true,
                size: None,
                mtime: None,
            },
            cloud::CloudEntry {
                name: "Angebot & Co.pdf".into(),
                path: "/remote.php/dav/files/u/Angebot & Co.pdf".into(),
                is_dir: false,
                size: Some(1500),
                mtime: None,
            },
        ];
        let html = render_cloud_files("Docs", &entries, true, None);
        // XSS: raw markup must never appear
        assert!(!html.contains("<2026>"));
        assert!(html.contains("Verträge &lt;2026&gt;"));
        assert!(html.contains("Angebot &amp; Co.pdf"));
        // dir row: deep link with encoded path + picker flag (& escaped
        // in the attribute, as html_escape demands)
        assert!(html.contains("href=\"/files?path=Docs%2FVertr%C3%A4ge+%3C2026%3E&amp;picker=1\""));
        // file row: download bridge link, select + delete with the
        // escaped relative path as data attribute
        assert!(html.contains("href=\"/api/cloud/file?path=Docs%2FAngebot+%26+Co.pdf\""));
        assert!(html.contains(r#"<button class="cf-select" type="button""#));
        assert!(html.contains(r#"data-path="Docs/Angebot &amp; Co.pdf""#));
        assert_eq!(html.matches(r#"class="cf-del""#).count(), 2);
        // sizes render human-readable, breadcrumb shows Docs as current
        assert!(html.contains("1.5 KB"));
        assert!(html.contains(r#"<span class="cf-here">Docs</span>"#));
        // picker mode preserved in the trail's root link
        assert!(html.contains("href=\"/files?picker=1\""));
        // empty directory → a friendly no-JS row, not an empty box
        let empty = render_cloud_files("Leer", &[], false, None);
        assert!(empty.contains("Dieser Ordner ist leer."));
    }
}
