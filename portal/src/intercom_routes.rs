//! Intercom HTTP surface: list (with ?since delta), post, picked-file
//! upload, moderation delete and attachment serving — plus the cloud
//! attachment metadata resolver shared with polls. Split verbatim from
//! main.rs; the note store/model itself lives in `intercom.rs`.

use axum::{
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Json},
};
use serde::{self, Deserialize};
use std::sync::Arc;
use std::time::Duration;

use crate::auth::{author_matches, forbidden, is_admin};
use crate::config::AppConfig;
use crate::{events, intercom, metrics, session};

/// Portal intercom: a short internal note, optionally referencing one
/// attachment from the cloud service (metadata snapshot only). `kind`
/// is the optional severity ("note" | "info" | "warn", default note).
#[derive(Deserialize)]
pub(crate) struct IntercomPost {
    // default: a missing text must hit the store's "message text is
    // empty" 400, not axum's raw 422 deserializer rejection
    #[serde(default)]
    text: String,
    #[serde(default)]
    attachment_url: Option<String>,
    #[serde(default)]
    kind: Option<String>,
}

/// Polling-friendly listing: `?since=<id>` returns only newer messages
/// (delta), no param = the full newest-first list. Response also carries
/// `latest` so clients can initialize their cursor without a second hit.
#[derive(Deserialize)]
pub(crate) struct IntercomListQuery {
    #[serde(default)]
    since: Option<u64>,
}

pub(crate) async fn handle_intercom_list(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Query(q): axum::extract::Query<IntercomListQuery>,
) -> impl IntoResponse {
    let messages = match q.since {
        Some(since) => config.intercom_store.list_since(since),
        None => config.intercom_store.list(),
    };
    Json(serde_json::json!({
        "messages": messages,
        "latest": config.intercom_store.latest_id(),
    }))
}

#[derive(Deserialize)]
pub(crate) struct IntercomUploadQuery {
    text: String,
    #[serde(default)]
    filename: Option<String>,
    #[serde(default)]
    kind: Option<String>,
}

/// File-picker upload: raw body (no multipart feature), metadata in the
/// query. Posts the note directly with the stored attachment.
pub(crate) async fn handle_intercom_upload(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<IntercomUploadQuery>,
    headers: axum::http::HeaderMap,
    bytes: axum::body::Bytes,
) -> impl IntoResponse {
    let bad = |msg: &str| {
        (
            StatusCode::BAD_REQUEST,
            Json(serde_json::json!({ "error": msg })),
        )
    };
    let text = match intercom::validate_text(&q.text) {
        Ok(t) => t,
        Err(e) => return bad(&e).into_response(),
    };
    let kind = match intercom::validate_kind(q.kind.as_deref()) {
        Ok(k) => k,
        Err(e) => return bad(&e).into_response(),
    };
    let filename = q
        .filename
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .or_else(|| {
            headers
                .get(axum::http::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok())
                .and_then(|ct| ct.rsplit('/').next())
                .map(|ext| format!("upload.{ext}"))
        })
        .unwrap_or_else(|| "upload.bin".into());
    let content_type = headers
        .get(axum::http::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("application/octet-stream")
        .split(';')
        .next()
        .unwrap_or("application/octet-stream")
        .trim()
        .to_string();
    let (token, name) = match config.intercom_store.save_attachment(&filename, &bytes) {
        Ok(pair) => pair,
        Err(e) => return bad(&e).into_response(),
    };
    let attachment = intercom::Attachment {
        url: format!("/api/intercom/files/{token}/{name}"),
        name,
        size: Some(bytes.len() as u64),
        content_type,
    };
    let msg = config
        .intercom_store
        .push(text, Some(session.name.clone()), Some(attachment), kind);
    metrics::global().inc_intercom_message();
    (
        StatusCode::CREATED,
        Json(serde_json::json!({ "message": msg })),
    )
        .into_response()
}

/// Moderation delete: remove one note by id. 204 on success (no body),
/// 404 when the id is unknown. Same session firewall as every other
/// intercom surface — only signed-in members reach this route.
pub(crate) async fn handle_intercom_delete(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Path(id): axum::extract::Path<u64>,
) -> impl IntoResponse {
    let message = config
        .intercom_store
        .list()
        .into_iter()
        .find(|m| m.id == id);
    let Some(message) = message else {
        return (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({ "error": "message not found" })),
        )
            .into_response();
    };
    if !is_admin(&config, &session) && !author_matches(&session, message.author.as_deref()) {
        return forbidden("nur Autor oder Betreiber darf Nachrichten löschen");
    }
    if config.intercom_store.delete(id) {
        let _ = config
            .event_bus
            .publish(&events::Event::new(
                "intercom.deleted",
                &session.sub,
                &config.opensme_domain,
                events::Visibility::Team,
                serde_json::json!({ "id": id }),
            ))
            .await;
        (StatusCode::NO_CONTENT, "").into_response()
    } else {
        (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({ "error": "message not found" })),
        )
            .into_response()
    }
}

/// Serve a picked-file attachment. Body from disk, content-type from the
/// stored snapshot; never trusts the request path beyond token+name.
pub(crate) async fn handle_intercom_file(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Path((token, name)): axum::extract::Path<(String, String)>,
) -> impl IntoResponse {
    use axum::http::header::{CACHE_CONTROL, CONTENT_DISPOSITION, CONTENT_TYPE};
    match config.intercom_store.read_attachment(&token, &name) {
        Some((bytes, ct)) => {
            // Active content (svg/html/xml…) is never inline: it would
            // run attacker JS in the portal's own origin (stored XSS).
            let disposition = if intercom::serve_inline(&name) {
                format!("inline; filename=\"{name}\"")
            } else {
                format!("attachment; filename=\"{name}\"")
            };
            // Token-addressed immutable content — safe to cache hard.
            // `private`: the route is session-gated, shared caches must
            // never store it.
            (
                [
                    (CONTENT_TYPE, ct),
                    (CONTENT_DISPOSITION, disposition),
                    (
                        CACHE_CONTROL,
                        "private, max-age=31536000, immutable".to_string(),
                    ),
                ],
                bytes,
            )
                .into_response()
        }
        None => StatusCode::NOT_FOUND.into_response(),
    }
}

// ── Polls (Umfragen) — optional feature behind POLLS_ENABLED=1 ────────

/// Resolve an "attachment from the cloud" URL into a metadata snapshot:
/// SSRF/allowlist guards + HEAD + Content-Disposition/Length/Type. The
/// file itself stays in the cloud — the portal never mediates bodies.
pub(crate) async fn resolve_cloud_attachment(
    config: &AppConfig,
    raw: &str,
) -> Result<Option<intercom::Attachment>, String> {
    let raw = raw.trim();
    if raw.is_empty() {
        return Ok(None);
    }
    let url = intercom::validate_attachment_url(raw, &config.intercom)?;
    let head = config
        .intercom_client
        .head(&url)
        .timeout(Duration::from_secs(10))
        .send()
        .await;
    let head = match head {
        Ok(r) if r.status().is_success() => r,
        Ok(r) => {
            return Err(format!(
                "attachment source answered HTTP {}",
                r.status().as_u16()
            ))
        }
        Err(_) => return Err("attachment source unreachable".to_string()),
    };
    let hdr = |name: &axum::http::HeaderName| {
        head.headers()
            .get(name)
            .and_then(|v| v.to_str().ok())
            .map(|s| s.to_string())
    };
    let size = head
        .headers()
        .get(axum::http::header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.parse().ok());
    Ok(Some(intercom::parse_attachment_metadata(
        &url,
        hdr(&axum::http::header::CONTENT_TYPE).as_deref(),
        size,
        hdr(&axum::http::header::CONTENT_DISPOSITION).as_deref(),
    )))
}

pub(crate) async fn handle_intercom_post(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    Json(post): Json<IntercomPost>,
) -> impl IntoResponse {
    use axum::response::IntoResponse;

    let bad = |msg: &str| {
        (
            StatusCode::BAD_REQUEST,
            Json(serde_json::json!({ "error": msg })),
        )
    };

    let text = match intercom::validate_text(&post.text) {
        Ok(t) => t,
        Err(e) => return bad(&e).into_response(),
    };

    let kind = match intercom::validate_kind(post.kind.as_deref()) {
        Ok(k) => k,
        Err(e) => return bad(&e).into_response(),
    };
    if (kind == intercom::KIND_INFO || kind == intercom::KIND_WARN) && !is_admin(&config, &session)
    {
        return forbidden("nur Betreiber darf Info/Warn-Banner posten");
    }

    let attachment =
        match resolve_cloud_attachment(&config, post.attachment_url.as_deref().unwrap_or("")).await
        {
            Ok(a) => a,
            Err(e) => return bad(&e).into_response(),
        };

    let msg = config
        .intercom_store
        .push(text, Some(session.name.clone()), attachment, kind);
    metrics::global().inc_intercom_message();
    let _ = config
        .event_bus
        .publish(&events::Event::new(
            "intercom.created",
            &session.sub,
            &config.opensme_domain,
            events::Visibility::Team,
            serde_json::json!({ "message": &msg }),
        ))
        .await;
    (
        StatusCode::CREATED,
        Json(serde_json::json!({ "message": msg })),
    )
        .into_response()
}
