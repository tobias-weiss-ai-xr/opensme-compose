//! Cloud files bridge (/api/cloud/*): thin wrappers over
//! `cloud::CloudFiles` — offline path validation first (400 before any
//! network), 503 when unconfigured, upstream errors mapped through
//! `cloud_error`. Split verbatim from main.rs; the WebDAV/OCS client
//! itself lives in `cloud.rs`.

use axum::{
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Json},
};
use serde::{self, Deserialize};
use std::sync::Arc;

use crate::cloud;
use crate::config::AppConfig;
use crate::{events, intercom, session};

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

/// One relative path (list directory / download+delete file).
#[derive(Deserialize)]
pub(crate) struct CloudPathQuery {
    #[serde(default)]
    path: String,
}

/// Parent directory + single-segment name (mkdir / upload). A blank
/// `dir` means the WebDAV base collection itself (the picker's root).
#[derive(Deserialize)]
pub(crate) struct CloudCreateQuery {
    #[serde(default)]
    path: String,
    #[serde(default)]
    name: String,
}

/// JSON body for POST /api/cloud/files/mkdir.
#[derive(Deserialize)]
pub(crate) struct CloudMkdirBody {
    path: String,
}

/// Validate a bridge path where blank = the dav root (`CloudFiles`
/// explicitly supports an empty dir for the base collection; only the
/// page and the JS bridge surface it — deeper invalid paths still 400
/// before any network call).
pub(crate) fn cloud_dir_or_root(raw: &str) -> Result<String, String> {
    if raw.trim().is_empty() {
        Ok(String::new())
    } else {
        cloud::validate_path(raw)
    }
}

/// Join a possibly-root directory with a validated name (`join` keeps
/// its dir-non-empty contract; cloud.rs is out of this task's scope).
pub(crate) fn cloud_child(dir: &str, name: &str) -> String {
    if dir.is_empty() {
        name.to_string()
    } else {
        cloud::join(dir, name)
    }
}

pub(crate) fn cloud_bad(msg: &str) -> axum::response::Response {
    (
        StatusCode::BAD_REQUEST,
        Json(serde_json::json!({ "error": msg })),
    )
        .into_response()
}

/// Every bridge route when CLOUD_WEBDAV_* is not wired up.
pub(crate) fn cloud_not_configured() -> axum::response::Response {
    (
        StatusCode::SERVICE_UNAVAILABLE,
        Json(serde_json::json!({ "error": "cloud storage not configured" })),
    )
        .into_response()
}

/// Resolve the client the CALLER may touch.
///
/// Tenancy is decided HERE, once, from the session subject: the returned
/// client is scoped to `cloud::bridge_namespace(&session.sub)`, so every
/// route below can only address paths inside the caller's own subtree. A
/// caller-supplied username is never an input (there is no on-behalf
/// parameter anywhere in the bridge), and an invalid namespace is a hard
/// `None` (503) rather than a fallback to the unscoped root.
///
/// `CLOUD_BRIDGE_SHARED_ROOT=true` restores the pre-isolation behaviour for
/// an existing pilot and is warned about at boot (main.rs).
pub(crate) fn scoped_cloud(
    config: &AppConfig,
    session: &session::Session,
) -> Option<cloud::CloudFiles> {
    let base = config.cloud.as_ref()?;
    if cloud::bridge_shared_root(|key| std::env::var(key).ok()) {
        return Some(base.clone());
    }
    let namespace = cloud::bridge_namespace(&session.sub);
    base.scoped_to(&namespace).ok()
}

/// Map a `cloud::CloudFiles` error string onto a status + JSON body:
/// upstream 404 → 404, 405/409/423 (exists/locked per RFC 4918) → 409,
/// other upstream 4xx → 400, upstream 5xx and transport failures
/// (`unreachable`) → 502 (the portal is the gateway to the internal
/// cloud host). The message itself is passed through verbatim.
pub(crate) fn cloud_error(err: &str) -> axum::response::Response {
    let status = match cloud::http_status(err) {
        Some(404) => StatusCode::NOT_FOUND,
        Some(405 | 409 | 423) => StatusCode::CONFLICT,
        Some(c) if (400..500).contains(&c) => StatusCode::BAD_REQUEST,
        Some(_) => StatusCode::BAD_GATEWAY,
        None => StatusCode::BAD_GATEWAY,
    };
    (status, Json(serde_json::json!({ "error": err }))).into_response()
}

/// MKCOL answers 405 when the collection already exists — surface that
/// as a clean 409 instead of the raw upstream text.
pub(crate) fn cloud_mkdir_error(err: &str) -> axum::response::Response {
    if err.contains("HTTP 405") {
        return (
            StatusCode::CONFLICT,
            Json(serde_json::json!({ "error": "directory already exists" })),
        )
            .into_response();
    }
    cloud_error(err)
}

/// GET /api/cloud/files?path=<dir> — Depth:1 listing, dirs first.
pub(crate) async fn handle_cloud_list(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<CloudPathQuery>,
) -> impl IntoResponse {
    let dir = match cloud_dir_or_root(&q.path) {
        Ok(d) => d,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    match cloud.list(&dir).await {
        Ok(entries) => (
            StatusCode::OK,
            Json(serde_json::json!({ "entries": entries })),
        )
            .into_response(),
        Err(e) => cloud_error(&e),
    }
}

/// GET /api/cloud/files/metadata?path=<dir> — list files with rich metadata
/// Returns CloudFileInfo entries with name, path, size, last_modified, etc.
pub(crate) async fn handle_cloud_list_files(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<CloudPathQuery>,
) -> impl IntoResponse {
    let dir = match cloud_dir_or_root(&q.path) {
        Ok(d) => d,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    match cloud.list_files(&dir).await {
        Ok(entries) => (
            StatusCode::OK,
            Json(serde_json::json!({ "files": entries })),
        )
            .into_response(),
        Err(e) => cloud_error(&e),
    }
}

/// POST /api/cloud/files?path=<dir>&name=<n> — mkdir (409 on exists).
pub(crate) async fn handle_cloud_mkdir(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<CloudCreateQuery>,
) -> impl IntoResponse {
    let dir = match cloud_dir_or_root(&q.path) {
        Ok(d) => d,
        Err(e) => return cloud_bad(&e),
    };
    let name = match cloud::validate_name(&q.name) {
        Ok(n) => n,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    if let Err(e) = cloud.ensure_namespace().await {
        return cloud_error(&e);
    }
    let full = cloud_child(&dir, &name);
    match cloud.mkdir(&full).await {
        Ok(()) => (
            StatusCode::CREATED,
            Json(serde_json::json!({ "path": full })),
        )
            .into_response(),
        Err(e) => cloud_mkdir_error(&e),
    }
}

/// PUT /api/cloud/files?path=<dir>&name=<n> — raw-body upload (same
/// shape as the intercom/polls picked-file routes; the global
/// DefaultBodyLimit enforces intercom::MAX_UPLOAD, re-checked here).
pub(crate) async fn handle_cloud_upload(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Query(q): axum::extract::Query<CloudCreateQuery>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    headers: axum::http::HeaderMap,
    bytes: axum::body::Bytes,
) -> impl IntoResponse {
    let dir = match cloud_dir_or_root(&q.path) {
        Ok(d) => d,
        Err(e) => return cloud_bad(&e),
    };
    let name = match cloud::validate_name(&q.name) {
        Ok(n) => n,
        Err(e) => return cloud_bad(&e),
    };
    if bytes.is_empty() {
        return cloud_bad("upload body is empty");
    }
    if bytes.len() as u64 > intercom::MAX_UPLOAD {
        return cloud_bad(&format!("upload exceeds {} bytes", intercom::MAX_UPLOAD));
    }
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    if let Err(e) = cloud.ensure_namespace().await {
        return cloud_error(&e);
    }
    let full = cloud_child(&dir, &name);
    let content_type = headers
        .get(axum::http::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("application/octet-stream")
        .split(';')
        .next()
        .unwrap_or("application/octet-stream")
        .trim()
        .to_string();
    match cloud.put(&full, &bytes, &content_type).await {
        Ok(()) => {
            let _ = config
                .event_bus
                .publish(&events::Event::new(
                    "cloud.uploaded",
                    &session.sub,
                    &config.opensme_domain,
                    events::Visibility::Recipients(vec![session.sub.clone()]),
                    serde_json::json!({ "path": full, "name": name }),
                ))
                .await;
            (
                StatusCode::CREATED,
                Json(serde_json::json!({ "path": full })),
            )
                .into_response()
        }
        Err(e) => cloud_error(&e),
    }
}

/// GET /api/cloud/file?path=<file> — binary download, content-type from
/// the cloud (fallback octet-stream), inline. Active-content extensions
/// (svg/html/…) are forced to `attachment` — same stored-XSS rule as the
/// intercom/polls file routes, since these bytes render in portal origin.
pub(crate) async fn handle_cloud_download(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<CloudPathQuery>,
) -> impl IntoResponse {
    use axum::http::header::{CONTENT_DISPOSITION, CONTENT_TYPE};
    let path = match cloud::validate_path(&q.path) {
        Ok(p) => p,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    match cloud.download(&path).await {
        Ok(file) => {
            let content_type = file
                .content_type
                .unwrap_or_else(|| "application/octet-stream".into());
            // header-safe filename (quotes/backslashes would break out
            // of the quoted-string)
            let name = path
                .rsplit('/')
                .next()
                .unwrap_or(&path)
                .replace(['"', '\\'], "");
            let disposition = if intercom::serve_inline(&name) {
                format!("inline; filename=\"{name}\"")
            } else {
                format!("attachment; filename=\"{name}\"")
            };
            (
                [
                    (CONTENT_TYPE, content_type),
                    (CONTENT_DISPOSITION, disposition),
                ],
                file.bytes,
            )
                .into_response()
        }
        Err(e) => cloud_error(&e),
    }
}

/// DELETE /api/cloud/file?path=<file> — 204 / 404 / 400.
pub(crate) async fn handle_cloud_delete(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<CloudPathQuery>,
) -> impl IntoResponse {
    let path = match cloud::validate_path(&q.path) {
        Ok(p) => p,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    match cloud.delete(&path).await {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => cloud_error(&e),
    }
}

/// POST /api/cloud/files/mkdir — create a directory via MKCOL. Requires a
/// session; the DAV client is scoped to the signed-in user. 201 on success.
pub(crate) async fn handle_cloud_mkdir_post(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    Json(body): Json<CloudMkdirBody>,
) -> impl IntoResponse {
    let path = match cloud::validate_path(&body.path) {
        Ok(p) => p,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    match cloud.create_directory(&path).await {
        Ok(()) => {
            let _ = config
                .event_bus
                .publish(&events::Event::new(
                    "cloud.mkdir",
                    &session.sub,
                    &config.opensme_domain,
                    events::Visibility::Recipients(vec![session.sub.clone()]),
                    serde_json::json!({ "path": path }),
                ))
                .await;
            StatusCode::CREATED.into_response()
        }
        Err(e) => cloud_mkdir_error(&e),
    }
}

/// DELETE /api/cloud/files/*path — delete a file via DELETE. Requires a
/// session; the DAV client is scoped to the signed-in user. 204 on success.
pub(crate) async fn handle_cloud_delete_file(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Path(path): axum::extract::Path<String>,
) -> impl IntoResponse {
    let path = match cloud::validate_path(&path) {
        Ok(p) => p,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    match cloud.delete_file(&path).await {
        Ok(()) => {
            let _ = config
                .event_bus
                .publish(&events::Event::new(
                    "cloud.deleted",
                    &session.sub,
                    &config.opensme_domain,
                    events::Visibility::Recipients(vec![session.sub.clone()]),
                    serde_json::json!({ "path": path }),
                ))
                .await;
            StatusCode::NO_CONTENT.into_response()
        }
        Err(e) => cloud_error(&e),
    }
}

/// POST /api/cloud/share?path=<file> — mint a public read-only share
/// link (OCS). This is what the picker's SELECT hands back: a share URL
/// addresses the cloud by name over https, so it passes the intercom /
/// polls attachment allowlist and the note can reference the file
/// without the portal mediating its bytes.
pub(crate) async fn handle_cloud_share(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Query(q): axum::extract::Query<CloudPathQuery>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
) -> impl IntoResponse {
    let path = match cloud::validate_path(&q.path) {
        Ok(p) => p,
        Err(e) => return cloud_bad(&e),
    };
    let Some(cloud) = scoped_cloud(&config, &session) else {
        return cloud_not_configured();
    };
    match cloud.create_share(&path).await {
        Ok(url) => {
            let _ = config
                .event_bus
                .publish(&events::Event::new(
                    "cloud.shared",
                    &session.sub,
                    &config.opensme_domain,
                    events::Visibility::Recipients(vec![session.sub.clone()]),
                    serde_json::json!({ "path": path, "url": url }),
                ))
                .await;
            (StatusCode::CREATED, Json(serde_json::json!({ "url": url }))).into_response()
        }
        Err(e) => cloud_error(&e),
    }
}

// ── Cloud picker page (GET /files) ────────────────────────────────────
//
// SSR first paint WITHOUT JS: the current directory is listed straight
// from the cloud (cloud::CloudFiles::list), dirs are plain links and
// files carry download links, so a no-JS member can browse and fetch.
// app.js enhances the same page: fresh list via /api/cloud/files,
// upload (PUT), mkdir (POST), delete (DELETE) and — the reason this
// page exists — SELECT: /files?picker=1 writes the picked file's
// canonical URL into localStorage 'cloudPickResult' and closes the tab;
// the host page (intercom card) consumes it cross-tab (same origin).
