//! Polls ("Umfragen") HTTP surface — optional feature behind
//! POLLS_ENABLED=1: list/create/vote, picked-file upload (cloud or local
//! fallback) and local attachment serving. Split verbatim from main.rs;
//! the store/model itself lives in `polls.rs`.

use axum::{
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Json},
};
use serde::{self, Deserialize};
use std::sync::Arc;

use crate::config::AppConfig;
use crate::intercom_routes::resolve_cloud_attachment;
use crate::{events, intercom, polls, session};

#[derive(Deserialize)]
pub(crate) struct PollPost {
    // defaults: missing question/options must reach the store's clean
    // 400s ("question is empty" / "needs 2..10 options"), not a raw 422
    #[serde(default)]
    question: String,
    #[serde(default)]
    options: Vec<String>,
    /// Cloud share link (https://cloud…/s/…) — metadata snapshot only.
    #[serde(default)]
    attachment_url: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct PollVotePost {
    // i64 instead of usize: a negative option ("option": -1) must hit
    // the handler's JSON 400, not axum's raw 422 usize rejection
    option: i64,
}

#[derive(Deserialize)]
pub(crate) struct PollUploadQuery {
    question: String,
    /// JSON-encoded array of option strings (client uses encodeURIComponent).
    options: String,
    #[serde(default)]
    filename: Option<String>,
    /// Cloud share link — alternative to a picked-file upload body.
    #[serde(default)]
    attachment_url: Option<String>,
}

pub(crate) async fn handle_polls_list(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
) -> impl IntoResponse {
    match &config.polls {
        Some(store) => Json(serde_json::json!({ "polls": store.list_public(Some(&session.sub)) }))
            .into_response(),
        None => StatusCode::NOT_FOUND.into_response(),
    }
}

pub(crate) async fn handle_polls_create(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    Json(post): Json<PollPost>,
) -> impl IntoResponse {
    let Some(store) = &config.polls else {
        return StatusCode::NOT_FOUND.into_response();
    };
    let bad = |msg: &str| {
        (
            StatusCode::BAD_REQUEST,
            Json(serde_json::json!({"error": msg})),
        )
    };
    let (question, options) = match polls::validate_poll(&post.question, &post.options) {
        Ok(pair) => pair,
        Err(e) => return bad(&e).into_response(),
    };
    let attachment =
        match resolve_cloud_attachment(&config, post.attachment_url.as_deref().unwrap_or("")).await
        {
            Ok(a) => a,
            Err(e) => return bad(&e).into_response(),
        };
    let poll = store.create(question, options, attachment, Some(session.name.clone()));
    let _ = config
        .event_bus
        .publish(&events::Event::new(
            "poll.created",
            &session.sub,
            &config.opensme_domain,
            events::Visibility::Team,
            serde_json::json!({ "poll": poll.public(None) }),
        ))
        .await;
    (
        StatusCode::CREATED,
        Json(serde_json::json!({ "poll": poll.public(None) })),
    )
        .into_response()
}

/// Create a poll carrying a picked-file attachment (raw body upload).
/// With CLOUD_WEBDAV_* configured the file goes to the cloud (WebDAV PUT
/// + public share link); otherwise it falls back to the local dir.
pub(crate) async fn handle_polls_upload(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<PollUploadQuery>,
    headers: axum::http::HeaderMap,
    bytes: axum::body::Bytes,
) -> impl IntoResponse {
    let Some(store) = &config.polls else {
        return StatusCode::NOT_FOUND.into_response();
    };
    let bad = |msg: &str| {
        (
            StatusCode::BAD_REQUEST,
            Json(serde_json::json!({"error": msg})),
        )
    };
    let options: Vec<String> = match serde_json::from_str(&q.options) {
        Ok(v) => v,
        Err(_) => return bad("options must be a JSON array string").into_response(),
    };
    let (question, options) = match polls::validate_poll(&q.question, &options) {
        Ok(pair) => pair,
        Err(e) => return bad(&e).into_response(),
    };
    let attachment = if let Some(url) = q
        .attachment_url
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        match resolve_cloud_attachment(&config, url).await {
            Ok(a) => a,
            Err(e) => return bad(&e).into_response(),
        }
    } else if bytes.is_empty() {
        None
    } else {
        let filename = q
            .filename
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("upload.bin")
            .to_string();
        match &store.cloud {
            Some(cloud) => {
                let key = intercom::random_token();
                match polls::upload_to_cloud(cloud, &key, &filename, &bytes).await {
                    Ok(a) => Some(a),
                    Err(e) => return bad(&e).into_response(),
                }
            }
            None => {
                let content_type = headers
                    .get(axum::http::header::CONTENT_TYPE)
                    .and_then(|v| v.to_str().ok())
                    .unwrap_or("application/octet-stream")
                    .split(';')
                    .next()
                    .unwrap_or("application/octet-stream")
                    .trim()
                    .to_string();
                match store.save_attachment_local(&filename, &bytes) {
                    Ok((token, name)) => Some(intercom::Attachment {
                        url: format!("/api/files/{token}/{name}"),
                        name,
                        size: Some(bytes.len() as u64),
                        content_type,
                    }),
                    Err(e) => return bad(&e).into_response(),
                }
            }
        }
    };
    let poll = store.create(question, options, attachment, Some(session.name.clone()));
    let _ = config
        .event_bus
        .publish(&events::Event::new(
            "poll.created",
            &session.sub,
            &config.opensme_domain,
            events::Visibility::Team,
            serde_json::json!({ "poll": poll.public(None) }),
        ))
        .await;
    (
        StatusCode::CREATED,
        Json(serde_json::json!({ "poll": poll.public(None) })),
    )
        .into_response()
}

pub(crate) async fn handle_polls_vote(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Path(id): axum::extract::Path<u64>,
    Json(post): Json<PollVotePost>,
) -> impl IntoResponse {
    let Some(store) = &config.polls else {
        return StatusCode::NOT_FOUND.into_response();
    };
    if post.option < 0 {
        return (
            StatusCode::BAD_REQUEST,
            Json(serde_json::json!({ "error": "option must be >= 0" })),
        )
            .into_response();
    }
    match store.vote(id, post.option as usize, Some(&session.sub)) {
        Ok(poll) => {
            let _ = config
                .event_bus
                .publish(&events::Event::new(
                    "poll.voted",
                    &session.sub,
                    &config.opensme_domain,
                    events::Visibility::Team,
                    serde_json::json!({ "poll": poll.public(None) }),
                ))
                .await;
            Json(serde_json::json!({
                "poll": poll.public(Some(&session.sub))
            }))
            .into_response()
        }
        Err(e) => {
            // "already voted" is a conflict (the poll state is fine, the
            // request just cannot be applied) — clients show a friendly
            // hint instead of a generic 400.
            let status = if e.contains("already voted") {
                StatusCode::CONFLICT
            } else {
                StatusCode::BAD_REQUEST
            };
            (status, Json(serde_json::json!({"error": e}))).into_response()
        }
    }
}

/// Serve a local-fallback poll attachment (same guards as intercom).
pub(crate) async fn handle_polls_file(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Path((token, name)): axum::extract::Path<(String, String)>,
) -> impl IntoResponse {
    use axum::http::header::{CACHE_CONTROL, CONTENT_DISPOSITION, CONTENT_TYPE};
    let Some(store) = &config.polls else {
        return StatusCode::NOT_FOUND.into_response();
    };
    match store.read_attachment_local(&token, &name) {
        Some((bytes, ct)) => {
            // Same active-content rule as intercom (shared mime helper).
            let disposition = if intercom::serve_inline(&name) {
                format!("inline; filename=\"{name}\"")
            } else {
                format!("attachment; filename=\"{name}\"")
            };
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

// ── Cloud files bridge (/api/cloud/*) ────────────────────────────────
//
// Thin wrappers over `cloud::CloudFiles`: relative paths/names are
// validated offline FIRST (400 before any network call — the pure
// helpers live in cloud.rs and are unit-tested there), a missing cloud
// config answers 503, and upstream errors are mapped through
// `cloud_error` (404/409/400/502 passthrough). The routes live in the
// `protected` router, so anonymous callers get 401 from the session
// firewall before any of this runs. Absolute paths under the dav root
// are built by the module's encoder from these relative inputs —
// callers never supply `remote.php/...` text.
