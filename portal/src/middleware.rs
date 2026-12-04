//! Cross-cutting server plumbing: security headers, Prometheus request
//! instrumentation, health/metrics/feeds endpoints and the process
//! lifecycle (logging init, graceful-shutdown signal). Split verbatim
//! from main.rs.

use axum::{
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Json},
};
use std::sync::Arc;
use tokio::signal;
use tracing::{info, warn};

use crate::config::AppConfig;
use crate::metrics;

pub(crate) async fn handle_health() -> impl IntoResponse {
    Json(serde_json::json!({"status": "ok"}))
}

/// Prometheus scrape endpoint (text exposition format).
pub(crate) async fn handle_metrics() -> impl IntoResponse {
    match metrics::global().render() {
        Ok(body) => (
            StatusCode::OK,
            [(
                axum::http::header::CONTENT_TYPE,
                "text/plain; version=0.0.4; charset=utf-8",
            )],
            body,
        ),
        Err(e) => {
            warn!(%e, "metrics render failed");
            (
                StatusCode::INTERNAL_SERVER_ERROR,
                [(
                    axum::http::header::CONTENT_TYPE,
                    "text/plain; charset=utf-8",
                )],
                format!("metrics gather error: {e}"),
            )
        }
    }
}

/// Same-origin news columns: server-side RSS aggregation (see feeds.rs).
/// Always 200 — a broken upstream yields an empty column, never an error.
pub(crate) async fn handle_feeds(State(config): State<Arc<AppConfig>>) -> impl IntoResponse {
    Json(serde_json::json!({ "columns": config.feed_fetcher.snapshot().await }))
}

/// Security headers on every response (belt-and-braces with the CSP meta
/// tag in the HTML — headers also cover the JSON API responses).
pub(crate) async fn security_headers(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> axum::response::Response {
    let mut res = next.run(request).await;
    let h = res.headers_mut();
    h.insert("x-content-type-options", "nosniff".parse().unwrap());
    h.insert("x-frame-options", "DENY".parse().unwrap());
    // HSTS: the portal is served TLS-only (traefik redirects :80 → :443),
    // so telling browsers to refuse plain-http for a year is always safe
    // here — and it covers the JSON API responses too.
    h.insert(
        "strict-transport-security",
        "max-age=31536000; includeSubDomains".parse().unwrap(),
    );
    h.insert(
        "referrer-policy",
        "strict-origin-when-cross-origin".parse().unwrap(),
    );
    h.insert(
        "content-security-policy",
        "default-src 'self'; style-src 'unsafe-inline'; img-src 'self' data:; script-src 'self'; connect-src 'self'"
            .parse()
            .unwrap(),
    );
    res
}

/// Prometheus instrumentation for every served request: one counter
/// increment + one latency observation, labelled by method, matched route
/// and status code (see metrics.rs).
pub(crate) async fn track_metrics(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> axum::response::Response {
    let start = std::time::Instant::now();
    let method = request.method().to_string();
    // MatchedPath is populated by routing before router-level middleware
    // runs, so the route label is the route pattern, not the raw URI.
    let route = request
        .extensions()
        .get::<axum::extract::MatchedPath>()
        .map(|p| p.as_str().to_string())
        .unwrap_or_else(|| request.uri().path().to_string());
    let response = next.run(request).await;
    metrics::global().record_request(
        &method,
        &route,
        response.status().as_u16(),
        start.elapsed().as_secs_f64(),
    );
    response
}

pub(crate) async fn shutdown_signal() {
    let ctrl_c = async {
        signal::ctrl_c()
            .await
            .expect("failed to install Ctrl+C handler");
    };

    let terminate = async {
        signal::unix::signal(signal::unix::SignalKind::terminate())
            .expect("failed to install SIGTERM handler")
            .recv()
            .await;
    };

    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }

    info!("shutdown signal received, starting graceful shutdown");
}

pub(crate) fn init_logging() {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "opensme_portal=info,tower_http=info".into()),
        )
        .init();
}
