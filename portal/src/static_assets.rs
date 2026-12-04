//! Static asset handlers: the legacy UI scripts served same-origin
//! (include_str! — compiled in, so the CSP `script-src 'self'` holds).
//! Split verbatim from main.rs.

use axum::response::IntoResponse;

pub(crate) async fn handle_app_js() -> impl IntoResponse {
    (
        [(
            axum::http::header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        include_str!("app.js"),
    )
}

/// Public feed filler (anonymous landing + signed-in): renders the
/// /api/feeds news lists; no session, no signed-in chrome.
pub(crate) async fn handle_feeds_js() -> impl IntoResponse {
    (
        [(
            axum::http::header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        include_str!("feeds.js"),
    )
}
