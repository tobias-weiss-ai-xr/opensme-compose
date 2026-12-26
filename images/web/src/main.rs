//! opensme-web — openSME basic storefront.
//! Renders the customer website + basic shop from crap-cms content
//! (via the crap-rest JSON gateway). No client-JS, one stylesheet,
//! DE-first, stale-while-error (the homepage never breaks).

mod cms;
mod routes;
mod validate;

use axum::routing::get;
use axum::Router;
use std::net::SocketAddr;
use std::sync::Arc;

#[derive(Clone)]
pub struct AppState {
    pub cms: Arc<cms::Cms>,
    /// shown when the CMS has never been reachable (fresh install)
    pub company_fallback: String,
}

fn env_or(key: &str, default: &str) -> String {
    std::env::var(key).ok().filter(|v| !v.is_empty()).unwrap_or_else(|| default.to_string())
}

#[tokio::main]
async fn main() {
    let rest_url = env_or("REST_URL", "http://cms-rest:8080");
    let email = std::env::var("CMS_LOGIN_EMAIL").ok().filter(|v| !v.is_empty());
    let password = std::env::var("CMS_LOGIN_PASSWORD").ok().filter(|v| !v.is_empty());
    let ttl: u64 = env_or("CACHE_TTL_SECS", "60").parse().unwrap_or(60);
    let company_fallback = env_or("WEB_COMPANY_NAME", "Meine Firma");
    let bind: SocketAddr = env_or("BIND_ADDR", "0.0.0.0:8080")
        .parse()
        .expect("BIND_ADDR must be host:port");

    let state = AppState {
        cms: Arc::new(cms::Cms::new(rest_url, email, password, ttl)),
        company_fallback,
    };

    let app = Router::new()
        .route("/", get(routes::home))
        .route("/healthz", get(routes::healthz))
        .route("/assets/basic.css", get(routes::basic_css))
        .route("/produkte", get(routes::products_list))
        .route("/produkte/:slug", get(routes::product_detail))
        .route("/leistungen", get(routes::services_list))
        .route("/leistungen/:slug", get(routes::service_detail))
        .route("/kontakt", get(routes::contact_get).post(routes::contact_post))
        .route("/impressum", get(routes::impressum))
        .route("/datenschutz", get(routes::datenschutz))
        .fallback(get(routes::resolve_page))
        .with_state(state);

    eprintln!("opensme-web listening on {bind}");
    let listener = tokio::net::TcpListener::bind(bind).await.expect("bind");
    axum::serve(listener, app).await.expect("serve");
}
