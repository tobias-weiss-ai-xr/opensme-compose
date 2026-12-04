//! Authorization helpers shared by the interactive routes: operator-admin
//! check (PORTAL_ADMIN_EMAILS), author matching for moderation deletes, and
//! the shared 403 JSON response. Split verbatim from main.rs.

use axum::{
    http::StatusCode,
    response::{IntoResponse, Json},
};

use crate::config::AppConfig;
use crate::session;

pub(crate) fn is_admin(config: &AppConfig, session: &session::Session) -> bool {
    config
        .admin_emails
        .iter()
        .any(|e| e.eq_ignore_ascii_case(session.email.trim()))
}

pub(crate) fn author_matches(session: &session::Session, author: Option<&str>) -> bool {
    author
        .map(|a| {
            let a = a.trim();
            a.eq_ignore_ascii_case(session.name.trim())
                || a.eq_ignore_ascii_case(session.email.trim())
        })
        .unwrap_or(false)
}

pub(crate) fn forbidden(msg: &str) -> axum::response::Response {
    (
        StatusCode::FORBIDDEN,
        Json(serde_json::json!({ "error": msg })),
    )
        .into_response()
}
