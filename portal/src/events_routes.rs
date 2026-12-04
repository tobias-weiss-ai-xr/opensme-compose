//! Real-time event routes: the SSE stream (`/api/events`) and the
//! operator-only broadcast publish endpoint. Split verbatim from main.rs.

use axum::{
    extract::State,
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Json},
};
use serde::{self, Deserialize};
use std::sync::Arc;

use crate::auth::{forbidden, is_admin};
use crate::config::AppConfig;
use crate::{events, session};

#[derive(serde::Deserialize)]
pub(crate) struct EventsQuery {
    since: Option<String>,
}

/// SSE stream of real-time events. Registered on the protected subrouter, so
/// the session firewall runs first and the handler sees a verified `sub`.
pub(crate) async fn handle_events(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    headers: HeaderMap,
    axum::extract::Query(query): axum::extract::Query<EventsQuery>,
) -> impl IntoResponse {
    if config.event_bus.is_disabled() {
        return StatusCode::NO_CONTENT.into_response();
    }
    let last = headers
        .get("last-event-id")
        .and_then(|v| v.to_str().ok())
        .map(str::to_string)
        .or(query.since);
    // Stores identify authors/assignees by email (or display name), while the
    // auth layer supplies the OIDC sub. Matching all of them keeps scoped task
    // events deliverable to their real recipients; unrelated users still don't
    // match. Tenant pins the event to this deployment's stream namespace.
    let viewer = events::Viewer {
        sub: session.sub.clone(),
        email: session.email.clone(),
        name: session.name.clone(),
        tenant: config.opensme_domain.clone(),
    };
    let mut response = config.event_bus.stream(viewer, last).await;
    // Marker: proves the SSE response came from the Rust portal, not the
    // portal-web proxy — transport regressions must be attributable.
    if let Ok(hv) = axum::http::HeaderValue::from_str(&format!(
        "rust-portal bus={}",
        if config.event_bus.is_disabled() {
            "off"
        } else {
            "redis"
        }
    )) {
        response.headers_mut().insert("x-events-source", hv);
    }
    response
}

/// Queue an internal event from the same-origin portal-web route. The
/// allowlist keeps this authenticated endpoint from becoming a generic
/// cross-user event injector; every publish carries the verified session
/// subject and this deployment's tenant.
#[derive(Deserialize)]
pub(crate) struct EventPublishBody {
    kind: String,
    text: String,
}

pub(crate) async fn handle_event_publish(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    Json(body): Json<EventPublishBody>,
) -> impl IntoResponse {
    if body.kind != "broadcast.requested" {
        return StatusCode::BAD_REQUEST.into_response();
    }
    if !is_admin(&config, &session) {
        return forbidden("nur Betreiber darf Broadcasts auslösen");
    }
    let text = body.text.trim();
    if text.is_empty() || text.len() > 2000 {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let _ = config
        .event_bus
        .publish(&events::Event::new(
            &body.kind,
            &session.sub,
            &config.opensme_domain,
            events::Visibility::Team,
            serde_json::json!({ "text": text }),
        ))
        .await;
    StatusCode::ACCEPTED.into_response()
}
