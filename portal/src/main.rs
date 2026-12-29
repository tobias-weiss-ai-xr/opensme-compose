//! opensme-portal — HTTP server entry point.
//!
//! This file owns exactly three things: the module tree, the routing
//! table (`build_router`) and the process boot (`main`). Every handler,
//! renderer, store wiring and helper lives in its cohesive module —
//! see the `mod` list below. Behavior-preserving split of the former
//! god-module; no endpoint, header, HTML or SQL changed.

use axum::{
    routing::{delete, get, patch, post},
    Router,
};
use std::net::SocketAddr;
use std::sync::Arc;
use tracing::info;

mod ai;
mod auth;
mod cloud;
mod cloud_routes;
mod config;
mod events;
mod events_routes;
mod feeds;
mod files;
mod intercom;
mod intercom_routes;
mod landing;
mod logout;
mod metrics;
mod middleware;
mod polls;
mod polls_routes;
mod session;
mod static_assets;
mod store;
mod tasks;
mod tasks_routes;

// Crate-root re-exports so the pre-existing modules (session.rs,
// logout.rs, metrics.rs) keep resolving `crate::AppConfig` /
// `crate::load_env` unchanged.
use config::load_config;
#[cfg(test)]
pub(crate) use config::AiConfig;
pub(crate) use config::{load_env, AppConfig};

// Handlers referenced by name in the routing table below.
use ai::handle_ai_chat;
use cloud_routes::{
    handle_cloud_delete, handle_cloud_delete_file, handle_cloud_download, handle_cloud_list,
    handle_cloud_list_files, handle_cloud_mkdir, handle_cloud_mkdir_post, handle_cloud_share,
    handle_cloud_upload,
};
use events_routes::{handle_event_publish, handle_events};
use files::handle_files;
use intercom_routes::{
    handle_intercom_delete, handle_intercom_file, handle_intercom_list, handle_intercom_post,
    handle_intercom_upload,
};
use landing::{handle_announcements, handle_root, handle_services};
use middleware::{
    handle_feeds, handle_health, handle_metrics, init_logging, security_headers, shutdown_signal,
    track_metrics,
};
use polls_routes::{
    handle_polls_create, handle_polls_file, handle_polls_list, handle_polls_upload,
    handle_polls_vote,
};
use static_assets::{handle_app_js, handle_feeds_js};
use tasks_routes::{
    handle_tasks_create, handle_tasks_delete, handle_tasks_list, handle_tasks_patch,
    handle_tasks_users,
};

pub(crate) fn build_router(config: Arc<AppConfig>) -> Router {
    // NO permissive CORS layer: every browser path is same-origin (the
    // Next.js portal-web proxies /api/* server-side, and the legacy Rust UI
    // serves its own /app.js from the same origin). allow_origin(Any) here
    // previously let any website read /api/* responses whenever the backend
    // was directly reachable (e.g. a mis-exposed container port). Same-origin
    // only: no Access-Control-Allow-* headers are emitted at all.
    let router = Router::new()
        .route("/", get(handle_root))
        .route("/app.js", get(handle_app_js))
        .route("/feeds.js", get(handle_feeds_js))
        .route("/health", get(handle_health))
        .route("/api/announcements", get(handle_announcements))
        .route("/api/feeds", get(handle_feeds))
        .route("/api/auth/login", get(session::handle_login))
        .route("/api/session", get(session::handle_session))
        .route("/api/auth/callback", get(session::handle_callback))
        .route("/api/logout", post(logout::handle_logout))
        .route("/logged-out", get(logout::handle_logged_out));

    // Authenticated surfaces: intercom, polls, the service-tile catalog,
    // the AI chat proxy and their upload/file routes sit behind the
    // signed-session firewall. The public landing page and the news
    // surfaces (feeds + announcements) stay anonymous — they are public
    // content shown to every visitor. The tile catalog (/api/services) is
    // only meaningful for signed-in members: the Next.js page probes
    // /api/session first and skips the catalog fetch entirely when
    // anonymous, so the gate causes no anonymous-page breakage.
    let mut protected = Router::new()
        .route("/api/intercom", get(handle_intercom_list))
        .route("/api/intercom", post(handle_intercom_post))
        .route("/api/intercom/upload", post(handle_intercom_upload))
        .route("/api/intercom/:id", delete(handle_intercom_delete))
        .route(
            "/api/intercom/files/:token/:name",
            get(handle_intercom_file),
        )
        .route("/api/services", get(handle_services))
        .route("/api/events", get(handle_events))
        .route("/api/events/publish", post(handle_event_publish))
        // Cloud files bridge — registered UNCONDITIONALLY so a missing
        // cloud config surfaces as a clean 503 "not configured" instead
        // of a bare 404; anonymous callers are stopped by the session
        // firewall below (401 runs first, before any handler logic).
        .route(
            "/api/cloud/files",
            get(handle_cloud_list)
                .post(handle_cloud_mkdir)
                .put(handle_cloud_upload),
        )
        .route("/api/cloud/files/metadata", get(handle_cloud_list_files))
        .route("/api/cloud/files/mkdir", post(handle_cloud_mkdir_post))
        .route("/api/cloud/files/*path", delete(handle_cloud_delete_file))
        .route(
            "/api/cloud/file",
            get(handle_cloud_download).delete(handle_cloud_delete),
        )
        .route("/api/cloud/share", post(handle_cloud_share))
        .route("/api/cloud/health", get(cloud::get_health))
        // Cloud picker page (browse + upload + select; ?picker=1 turns
        // it into the cross-tab attachment picker). Session-gated like
        // the bridge it drives — anonymous callers get 401 from the
        // firewall below.
        .route("/files", get(handle_files));

    // The AI proxy is the one METERED endpoint (the operator pays per
    // upstream token) — it must sit behind the session firewall like
    // every other interactive surface, or anyone who reaches the edge
    // can run a cost-DoS with anonymous 4000-char questions. Anonymous
    // callers get 401; the cards' fetch sends cookies (same-origin), so
    // signed-in users are unaffected.
    if config.ai.is_some() {
        protected = protected.route("/api/ai/chat", post(handle_ai_chat));
    }

    if config.polls.is_some() {
        protected = protected
            .route("/api/polls", get(handle_polls_list))
            .route("/api/polls", post(handle_polls_create))
            .route("/api/polls/upload", post(handle_polls_upload))
            .route("/api/polls/:id/vote", post(handle_polls_vote))
            .route("/api/files/:token/:name", get(handle_polls_file));
    }

    // Team tasks ("Aufgaben") — same session firewall as every other
    // interactive surface: anonymous callers get 401.
    protected = protected
        .route("/api/tasks", get(handle_tasks_list))
        .route("/api/tasks", post(handle_tasks_create))
        .route("/api/tasks/users", get(handle_tasks_users))
        .route("/api/tasks/:id", patch(handle_tasks_patch))
        .route("/api/tasks/:id", delete(handle_tasks_delete));

    // The session firewall is scoped to the protected sub-router only —
    // every other route on the portal stays public.
    protected = protected.route_layer(axum::middleware::from_fn_with_state(
        config.clone(),
        session::require_session,
    ));

    router
        .merge(protected)
        .route("/metrics", get(handle_metrics))
        // Picked-file uploads arrive as raw bodies; axum's DefaultBodyLimit
        // (2 MiB) would silently 413 everything between 2 and 5 MiB before
        // the handler's own MAX_UPLOAD check could produce a clean 400.
        // One shared limit — upload routes + JSON posts live here together.
        .layer(axum::extract::DefaultBodyLimit::max(
            intercom::MAX_UPLOAD as usize + 1024,
        ))
        .layer(axum::middleware::from_fn(security_headers))
        .layer(axum::middleware::from_fn(track_metrics))
        .with_state(config)
}

/// Portal intercom: a short internal note, optionally referencing one
/// attachment from the cloud service (metadata snapshot only). `kind`
/// is the optional severity ("note" | "info" | "warn", default note).

#[tokio::main]
async fn main() {
    init_logging();

    let config = load_config();
    // Loud early warning when the interactive surfaces are fail-closed
    // because the session secret is missing or still a CHANGEME placeholder.
    config.session.warn_if_closed();

    info!(
        portal_domain = %config.portal_domain,
        opensme_domain = %config.opensme_domain,
        ai_enabled = config.ai.is_some(),
        announcements = config.announcements.len(),
        polls_enabled = config.polls.is_some(),
        cloud_files = config.cloud.is_some(),
        feed_columns = config.feed_fetcher.columns().len(),
        "starting opensme-portal"
    );

    // Bridge tenancy: per-user namespaces are the default. The legacy
    // shared-root mode exposes every portal user to the whole service-account
    // tree, so it must never be silent (docs/opencloud.md, migration only).
    if config.cloud.is_some() && cloud::bridge_shared_root(|key| std::env::var(key).ok()) {
        tracing::warn!(
            "CLOUD_BRIDGE_SHARED_ROOT is enabled: every signed-in user can \
             browse the WHOLE cloud service-account tree through /api/cloud/* \
             and /files. Per-user namespaces (portal-users/<hash>) are the \
             default; unset CLOUD_BRIDGE_SHARED_ROOT after migrating files."
        );
    }

    // Startup check: log warning if opencloud env vars are set but service is unreachable
    if let Some(ref cloud) = config.cloud {
        let healthy = cloud.check_health().await;
        if !healthy {
            tracing::warn!(
                cloud_url = %cloud.dav_base,
                "opencloud env vars are set but service is unreachable (non-fatal)"
            );
        }
    }

    let app = build_router(config);

    let port: u16 = std::env::var("PORTAL_PORT")
        .ok()
        .and_then(|p| p.trim().parse().ok())
        .unwrap_or(8080);
    let addr = SocketAddr::from(([0, 0, 0, 0], port));
    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .unwrap_or_else(|e| {
            panic!("failed to bind to {addr}: {e}");
        });

    info!("listening on {addr}");

    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await
        .unwrap_or_else(|e| {
            panic!("server error: {e}");
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::http::StatusCode;

    use std::sync::Arc;
    use std::time::Duration;

    use crate::cloud;
    use crate::cloud_routes::{cloud_error, cloud_mkdir_error};
    use crate::intercom;
    use crate::landing::parse_announcements;
    use crate::{events, feeds, session, tasks};

    pub(crate) fn cfg_with(
        ticketing: &str,
        ai: Option<AiConfig>,
        announcements: &str,
    ) -> AppConfig {
        AppConfig {
            opencloud_url: "https://cloud.example".into(),
            mail_url: String::new(),
            idp_url: "https://auth.example".into(),
            ticketing_url: ticketing.into(),
            cms_url: String::new(),
            shop_url: String::new(),
            bpm_url: String::new(),
            invoice_url: String::new(),
            paperless_url: String::new(),
            chat_url: String::new(),
            notes_url: String::new(),
            surveys_url: String::new(),
            calendar_url: String::new(),
            vc_url: String::new(),
            portal_domain: "portal.example".into(),
            opensme_domain: "example".into(),
            announcements: Arc::new(parse_announcements(announcements)),
            ai,
            ai_client: reqwest::Client::new(),
            intercom: intercom::IntercomConfig {
                allowed_hosts: vec!["cloud.example".into()],
                allow_http: false,
            },
            intercom_store: Arc::new(intercom::IntercomStore::default()),
            task_store: Arc::new(tasks::TaskStore::default()),
            polls: None,
            cloud: None,
            intercom_client: reqwest::Client::new(),
            feed_fetcher: Arc::new(feeds::FeedFetcher::new(feeds::parse_columns(""))),
            admin_emails: Vec::new(),
            session: session::SessionConfig {
                idp_url: "https://auth.example".into(),
                idp_internal_url: String::new(),
                portal_domain: "portal.example".into(),
                client_id: "opensme-portal".into(),
                client_secret: "client-secret".into(),
                session_secret: b"0123456789abcdef0123456789abcdef".to_vec(),
                http: reqwest::Client::new(),
            },
            event_bus: events::EventBus::disabled(),
        }
    }
    #[tokio::test]
    async fn feeds_api_returns_columns_even_when_upstreams_dead() {
        // FeedFetcher pointed at a dead address: the endpoint must still
        // return 200 with the configured column shape (empty entries),
        // never a 5xx — a broken upstream must not break the page.
        let mut cfg = cfg_with("", None, "");
        cfg.feed_fetcher = Arc::new(feeds::FeedFetcher::new(vec![feeds::FeedColumn {
            id: "test".into(),
            title: "Test".into(),
            urls: vec!["http://127.0.0.1:1/rss".into()],
        }]));
        let resp = respond(cfg, "GET", "/api/feeds", None).await;
        assert_eq!(resp.status(), StatusCode::OK);
        let body = body_json(resp).await;
        let cols = body["columns"].as_array().expect("columns array");
        assert_eq!(cols.len(), 1);
        assert_eq!(cols[0]["id"], "test");
        assert_eq!(cols[0]["entries"].as_array().unwrap().len(), 0);
    }

    #[tokio::test]
    async fn feeds_js_served_anonymously() {
        // The public landing loads /feeds.js to fill the news lists; it is
        // a plain asset — no session required, JS content-type, and it must
        // touch nothing but /api/feeds.
        let resp = respond_anon(cfg_with("", None, ""), "GET", "/feeds.js").await;
        assert_eq!(resp.status(), StatusCode::OK);
        let ct = resp
            .headers()
            .get("content-type")
            .unwrap()
            .to_str()
            .unwrap();
        assert!(ct.starts_with("application/javascript"));
        let body = body_str(resp).await;
        assert!(body.contains("/api/feeds"));
        assert!(body.contains("feed-"));
        // No auth/session endpoints referenced by the public filler.
        assert!(!body.contains("/api/session"));
        assert!(!body.contains("/api/logout"));
    }

    #[tokio::test]
    async fn root_without_session_renders_public_landing() {
        let cfg = cfg_with("", None, "");
        let resp = respond_anon(cfg, "GET", "/").await;
        assert_eq!(resp.status(), StatusCode::OK);
        let body = body_str(resp).await;
        assert!(body.contains("login-cta"));
        assert!(!body.contains("data-pal=")); // no tile anchors
        assert!(!body.contains("Abmelden"));
    }

    // ── In-process HTTP contract tests (tower oneshot — no sockets) ────
    use axum::body::Body;
    use http_body_util::BodyExt;
    use std::sync::Mutex;
    use tower::ServiceExt;

    async fn respond_as(
        cfg: AppConfig,
        method: &str,
        uri: &str,
        json: Option<serde_json::Value>,
        sub: &str,
        name: &str,
        email: &str,
    ) -> axum::http::Response<Body> {
        // Intercom/polls live behind the signed-session firewall; the tests
        // act as an authenticated user with a freshly minted session cookie.
        let cookie = session::mint_session(&cfg.session, sub, name, email);
        let router = build_router(Arc::new(cfg));
        let builder = axum::http::Request::builder()
            .method(method)
            .uri(uri)
            .header(
                "cookie",
                format!("{}={cookie}", session::PORTAL_SESSION_COOKIE),
            );
        let request = match json {
            Some(v) => builder
                .header("content-type", "application/json")
                .body(Body::from(v.to_string()))
                .unwrap(),
            None => builder.body(Body::empty()).unwrap(),
        };
        router.oneshot(request).await.unwrap()
    }

    async fn respond(
        cfg: AppConfig,
        method: &str,
        uri: &str,
        json: Option<serde_json::Value>,
    ) -> axum::http::Response<Body> {
        respond_as(
            cfg,
            method,
            uri,
            json,
            "test-user",
            "Test User",
            "t@example",
        )
        .await
    }

    /// Anonymous variant — no session cookie, exactly what a fresh visitor
    /// sends. Used by the public-landing contract tests.
    async fn respond_anon(cfg: AppConfig, method: &str, uri: &str) -> axum::http::Response<Body> {
        let router = build_router(Arc::new(cfg));
        let request = axum::http::Request::builder()
            .method(method)
            .uri(uri)
            .body(Body::empty())
            .unwrap();
        router.oneshot(request).await.unwrap()
    }

    async fn body_json(resp: axum::http::Response<Body>) -> serde_json::Value {
        let bytes = resp.into_body().collect().await.unwrap().to_bytes();
        serde_json::from_slice(&bytes).expect("response body is JSON")
    }

    /// HTML bodies (the /files picker page) as plain text.
    async fn body_str(resp: axum::http::Response<Body>) -> String {
        let bytes = resp.into_body().collect().await.unwrap().to_bytes();
        String::from_utf8(bytes.to_vec()).expect("response body is UTF-8")
    }

    fn header(resp: &axum::http::Response<Body>, name: &str) -> String {
        resp.headers()
            .get(name)
            .expect("expected header present")
            .to_str()
            .map(str::to_string)
            .unwrap()
    }

    // ── Cloud files bridge contract tests ─────────────────────────────
    // Same in-process oneshot pattern, plus an anonymous variant (no
    // session cookie) to pin the firewall 401s and raw bodies for the
    // PUT upload route.
    async fn cloud_res(
        cfg: AppConfig,
        method: &str,
        uri: &str,
        body: Option<Vec<u8>>,
        authenticated: bool,
    ) -> axum::http::Response<Body> {
        let mut builder = axum::http::Request::builder().method(method).uri(uri);
        if authenticated {
            let cookie = session::mint_session(&cfg.session, "test-user", "Test User", "t@example");
            builder = builder.header(
                "cookie",
                format!("{}={cookie}", session::PORTAL_SESSION_COOKIE),
            );
        }
        let request = match body {
            Some(b) => builder.body(Body::from(b)).unwrap(),
            None => builder.body(Body::empty()).unwrap(),
        };
        build_router(Arc::new(cfg)).oneshot(request).await.unwrap()
    }

    async fn tasks_res(
        cfg: AppConfig,
        method: &str,
        uri: &str,
        body: Option<serde_json::Value>,
        authenticated: bool,
    ) -> axum::http::Response<Body> {
        let mut builder = axum::http::Request::builder().method(method).uri(uri);
        if authenticated {
            let cookie = session::mint_session(&cfg.session, "test-user", "Test User", "t@example");
            builder = builder.header(
                "cookie",
                format!("{}={cookie}", session::PORTAL_SESSION_COOKIE),
            );
        }
        let request = match body {
            Some(b) => builder
                .header("content-type", "application/json")
                .body(Body::from(serde_json::to_vec(&b).unwrap()))
                .unwrap(),
            None => builder.body(Body::empty()).unwrap(),
        };
        build_router(Arc::new(cfg)).oneshot(request).await.unwrap()
    }

    async fn tasks_body(resp: axum::http::Response<Body>) -> serde_json::Value {
        let bytes = resp.into_body().collect().await.unwrap().to_bytes();
        serde_json::from_slice(&bytes).unwrap()
    }

    #[tokio::test]
    async fn tasks_api_is_behind_the_session_firewall() {
        let cfg = cfg_with("", None, "");
        for (method, uri) in [
            ("GET", "/api/tasks"),
            ("POST", "/api/tasks"),
            ("GET", "/api/tasks/users"),
            ("PATCH", "/api/tasks/1"),
            ("DELETE", "/api/tasks/1"),
        ] {
            let resp = tasks_res(cfg.clone(), method, uri, None, false).await;
            assert_eq!(resp.status(), StatusCode::UNAUTHORIZED, "{method} {uri}");
        }
    }

    #[tokio::test]
    async fn tasks_crud_and_permission_rules_over_http() {
        let cfg = cfg_with("", None, "");
        // invalid create → 400, stores nothing
        let resp = tasks_res(
            cfg.clone(),
            "POST",
            "/api/tasks",
            Some(serde_json::json!({"title": "", "assignee": "bob"})),
            true,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        // create ok → 201, author stamped from session email
        let resp = tasks_res(cfg.clone(), "POST", "/api/tasks", Some(serde_json::json!({"title": "Rechnung prüfen", "assignee": "bob@firma.de", "due": "2026-12-24", "priority": "high"})), true).await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let created = tasks_body(resp).await;
        let id = created["id"].as_u64().unwrap();
        assert_eq!(created["author"], "t@example");
        assert_eq!(created["status"], "open");
        // list + filter + since
        let resp = tasks_res(cfg.clone(), "GET", "/api/tasks", None, true).await;
        let body = tasks_body(resp).await;
        assert_eq!(body["tasks"].as_array().unwrap().len(), 1);
        let resp = tasks_res(
            cfg.clone(),
            "GET",
            &format!("/api/tasks?since={id}"),
            None,
            true,
        )
        .await;
        assert_eq!(tasks_body(resp).await["tasks"].as_array().unwrap().len(), 0);
        let resp = tasks_res(cfg.clone(), "GET", "/api/tasks?filter=done", None, true).await;
        assert_eq!(tasks_body(resp).await["tasks"].as_array().unwrap().len(), 0);
        // users endpoint lists the assignee + session identity
        let resp = tasks_res(cfg.clone(), "GET", "/api/tasks/users", None, true).await;
        let users = tasks_body(resp).await["users"].as_array().unwrap().clone();
        let users: Vec<&str> = users.iter().map(|u| u.as_str().unwrap()).collect();
        assert!(users.contains(&"bob@firma.de") && users.contains(&"t@example"));
        // PATCH status by unrelated rule: session t@example is author → allowed
        let resp = tasks_res(
            cfg.clone(),
            "PATCH",
            &format!("/api/tasks/{id}"),
            Some(serde_json::json!({"status": "done"})),
            true,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);
        let done_body = tasks_body(resp).await;
        assert_eq!(done_body["status"], "done");
        assert!(done_body["done_at"].is_string());
        // invalid patch → 400
        let resp = tasks_res(
            cfg.clone(),
            "PATCH",
            &format!("/api/tasks/{id}"),
            Some(serde_json::json!({"due": "morgen"})),
            true,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        // unknown id → 404
        let resp = tasks_res(
            cfg.clone(),
            "PATCH",
            "/api/tasks/999",
            Some(serde_json::json!({"title": "x"})),
            true,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::NOT_FOUND);
        // delete by author → 204
        let resp = tasks_res(
            cfg.clone(),
            "DELETE",
            &format!("/api/tasks/{id}"),
            None,
            true,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::NO_CONTENT);
    }

    #[tokio::test]
    async fn tasks_forbidden_for_unrelated_member() {
        let cfg = cfg_with("", None, "");
        let author_cookie =
            session::mint_session(&cfg.session, "test-user", "Test User", "t@example");
        let other_cookie =
            session::mint_session(&cfg.session, "other-user", "Other User", "other@example");
        let req = |method: &str, uri: String, body: Option<serde_json::Value>, cookie: &str| {
            let mut b = axum::http::Request::builder()
                .method(method)
                .uri(uri)
                .header(
                    "cookie",
                    format!("{}={cookie}", session::PORTAL_SESSION_COOKIE),
                );
            if body.is_some() {
                b = b.header("content-type", "application/json");
            }
            match body {
                Some(v) => b.body(Body::from(serde_json::to_vec(&v).unwrap())).unwrap(),
                None => b.body(Body::empty()).unwrap(),
            }
        };
        // author creates the task
        let resp = build_router(Arc::new(cfg.clone()))
            .oneshot(req(
                "POST",
                "/api/tasks".into(),
                Some(serde_json::json!({"title": "A", "assignee": "bob@firma.de"})),
                &author_cookie,
            ))
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::CREATED);
        let id = tasks_body(resp).await["id"].as_u64().unwrap();
        // unrelated member: status change → 403, delete → 403, reassign → 403
        let resp = build_router(Arc::new(cfg.clone()))
            .oneshot(req(
                "PATCH",
                format!("/api/tasks/{id}"),
                Some(serde_json::json!({"status": "done"})),
                &other_cookie,
            ))
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);
        let resp = build_router(Arc::new(cfg.clone()))
            .oneshot(req(
                "DELETE",
                format!("/api/tasks/{id}"),
                None,
                &other_cookie,
            ))
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);
        // assignee CAN complete their own task
        let bob_cookie = session::mint_session(&cfg.session, "bob", "Bob", "bob@firma.de");
        let resp = build_router(Arc::new(cfg.clone()))
            .oneshot(req(
                "PATCH",
                format!("/api/tasks/{id}"),
                Some(serde_json::json!({"status": "done"})),
                &bob_cookie,
            ))
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::OK);
        // reassignment is author/assignee/admin-only: the unrelated member
        // is rejected…
        let resp = build_router(Arc::new(cfg.clone()))
            .oneshot(req(
                "PATCH",
                format!("/api/tasks/{id}"),
                Some(serde_json::json!({"assignee": "caro@firma.de"})),
                &other_cookie,
            ))
            .await
            .unwrap();
        assert_eq!(
            resp.status(),
            StatusCode::FORBIDDEN,
            "reassignment is not open to unrelated members"
        );
        // …while the current assignee may still hand the task on.
        let resp = build_router(Arc::new(cfg.clone()))
            .oneshot(req(
                "PATCH",
                format!("/api/tasks/{id}"),
                Some(serde_json::json!({"assignee": "caro@firma.de"})),
                &bob_cookie,
            ))
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::OK, "assignee may reassign");
    }

    fn cloud_cfg(cloud: Option<cloud::CloudFiles>) -> AppConfig {
        let mut cfg = cfg_with("", None, "");
        cfg.cloud = cloud;
        cfg
    }

    #[tokio::test]
    async fn cloud_bridge_is_behind_the_session_firewall() {
        // Anonymous callers never reach the handlers — every bridge
        // route answers 401 from the firewall, even with a bad path.
        let cfg = cloud_cfg(None);
        for (method, uri) in [
            ("GET", "/api/cloud/files?path=docs"),
            ("POST", "/api/cloud/files?path=docs&name=sub"),
            ("PUT", "/api/cloud/files?path=docs&name=a.pdf"),
            ("GET", "/api/cloud/file?path=docs/a.pdf"),
            ("DELETE", "/api/cloud/file?path=docs/a.pdf"),
        ] {
            let resp = cloud_res(cfg.clone(), method, uri, None, false).await;
            assert_eq!(resp.status(), StatusCode::UNAUTHORIZED, "{method} {uri}");
        }
    }

    #[tokio::test]
    async fn cloud_bridge_rejects_bad_paths_with_400_before_any_network() {
        // cloud = None on purpose: path/name/body validation must fire
        // BEFORE the 503 config check and long before any network call.
        // A BLANK path is valid since the picker arrived — it names the
        // dav root collection (cloud_files_bridge_lists_root_on_blank_
        // path pins that); everything else malformed still 400s here.
        let cfg = cloud_cfg(None);
        let cases: &[(&str, &str, Option<Vec<u8>>)] = &[
            // path: absolute / traversal / slash noise
            ("GET", "/api/cloud/files?path=/etc", None),
            ("GET", "/api/cloud/files?path=..", None),
            ("GET", "/api/cloud/files?path=docs/../x", None),
            ("GET", "/api/cloud/files?path=docs//x", None),
            (
                "GET",
                "/api/cloud/file?path=/remote.php/dav/files/u/x",
                None,
            ),
            ("GET", "/api/cloud/file?path=docs/", None),
            ("DELETE", "/api/cloud/file?path=", None),
            // name: missing / traversal / multi-segment
            ("POST", "/api/cloud/files?path=docs", None),
            ("POST", "/api/cloud/files?path=docs&name=..", None),
            ("POST", "/api/cloud/files?path=docs&name=a/b", None),
            ("PUT", "/api/cloud/files?path=docs&name=.", None),
            // upload: empty body (valid path+name, no bytes)
            (
                "PUT",
                "/api/cloud/files?path=docs&name=a.pdf",
                Some(Vec::new()),
            ),
        ];
        for (method, uri, body) in cases {
            let resp = cloud_res(cfg.clone(), method, uri, body.clone(), true).await;
            assert_eq!(resp.status(), StatusCode::BAD_REQUEST, "{method} {uri}");
            let b = body_json(resp).await;
            let err = b["error"].as_str().unwrap_or_default();
            assert!(
                err.starts_with("invalid cloud") || err == "upload body is empty",
                "{method} {uri} → unexpected error {err:?}"
            );
        }
    }

    #[tokio::test]
    async fn cloud_files_bridge_lists_root_on_blank_path() {
        // The picker browses the dav root: a blank `path` must flow
        // through validation to the config check (503 with cloud = None
        // — NOT the 400 the strict pre-picker validator produced), for
        // the listing AND the create routes (mkdir / upload at root).
        let cfg = cloud_cfg(None);
        for (method, uri, body) in [
            ("GET", "/api/cloud/files", None),
            ("GET", "/api/cloud/files?path=", None),
            ("GET", "/api/cloud/files?path=%20%20", None),
            ("POST", "/api/cloud/files?path=&name=sub", None),
            (
                "PUT",
                "/api/cloud/files?path=&name=a.pdf",
                Some(b"x".to_vec()),
            ),
        ] {
            let resp = cloud_res(cfg.clone(), method, uri, body, true).await;
            assert_eq!(
                resp.status(),
                StatusCode::SERVICE_UNAVAILABLE,
                "{method} {uri}"
            );
            let b = body_json(resp).await;
            assert_eq!(b["error"], "cloud storage not configured", "{method} {uri}");
        }
    }

    #[tokio::test]
    async fn cloud_share_route_gates_and_validates() {
        // Anonymous → 401 (firewall), malformed/blank path → 400 before
        // any network, missing cloud config → 503 (share minting needs
        // the OCS endpoint). This route feeds the picker's SELECT.
        let cfg = cloud_cfg(None);
        let resp = cloud_res(
            cfg.clone(),
            "POST",
            "/api/cloud/share?path=docs/a.pdf",
            None,
            false,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::UNAUTHORIZED);
        let resp = cloud_res(
            cfg.clone(),
            "POST",
            "/api/cloud/share?path=/etc",
            None,
            true,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        let b = body_json(resp).await;
        assert!(b["error"]
            .as_str()
            .unwrap_or_default()
            .starts_with("invalid cloud"));
        // A share needs a concrete file — blank (root) is not shareable.
        let resp = cloud_res(cfg.clone(), "POST", "/api/cloud/share", None, true).await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        let resp = cloud_res(cfg, "POST", "/api/cloud/share?path=docs/a.pdf", None, true).await;
        assert_eq!(resp.status(), StatusCode::SERVICE_UNAVAILABLE);
    }

    #[tokio::test]
    async fn files_page_is_session_gated() {
        // The picker page drives the cloud bridge — it sits inside the
        // protected router like every other interactive surface.
        let cfg = cloud_cfg(None);
        let resp = cloud_res(cfg, "GET", "/files", None, false).await;
        assert_eq!(resp.status(), StatusCode::UNAUTHORIZED);
    }

    #[tokio::test]
    async fn files_page_ssr_renders_chrome_and_notice_without_cloud() {
        // Signed-in, cloud unconfigured: 200 + meaningful page (header,
        // breadcrumb, tools, footer) + a visible notice — never a bare
        // error page. picker=1 must be reflected in the page state.
        let cfg = cloud_cfg(None);
        let resp = cloud_res(cfg, "GET", "/files?picker=1", None, true).await;
        assert_eq!(resp.status(), StatusCode::OK);
        let body = body_str(resp).await;
        assert!(body.contains(r#"<h1>Cloud-Dateien</h1>"#));
        assert!(body.contains(r#"id="cloud-page" data-picker="1""#));
        assert!(body.contains("nicht konfiguriert"));
        assert!(body.contains(r#"id="cf-grid""#));
        assert!(body.contains(r#"id="cf-upload""#));
        assert!(body.contains(r#"id="cf-mkdir""#));
        assert!(body.contains(r#"id="cf-done""#));
        assert!(body.contains("Abbrechen"));
    }

    #[test]
    fn cloud_bridge_scopes_every_request_to_the_caller_namespace() {
        // Tenancy comes from the SESSION SUBJECT, never from a parameter:
        // two sessions get two disjoint DAV bases, and neither base is the
        // shared root.
        std::env::remove_var("CLOUD_BRIDGE_SHARED_ROOT");
        let cfg = cloud_cfg(Some(cloud::CloudFiles::from_parts(
            "http://opensme-opencloud:9200/remote.php/dav/files/uploader".to_string(),
            "uploader".to_string(),
            "service-secret".to_string(),
            reqwest::Client::new(),
        )));
        let alice = crate::session::Session {
            sub: "sub-alice".to_string(),
            name: "alice".to_string(),
            email: "alice@example.test".to_string(),
            exp: i64::MAX,
        };
        let bob = crate::session::Session {
            sub: "sub-bob".to_string(),
            ..alice.clone()
        };
        let alice_cloud = cloud_routes::scoped_cloud(&cfg, &alice)
            .expect("a configured cloud resolves a scoped client");
        let bob_cloud =
            cloud_routes::scoped_cloud(&cfg, &bob).expect("scoped client for bob");
        let alice_ns = cloud::bridge_namespace(&alice.sub);
        let bob_ns = cloud::bridge_namespace(&bob.sub);
        assert_ne!(alice_ns, bob_ns);
        assert!(alice_cloud.dav_base.ends_with(&alice_ns));
        assert!(bob_cloud.dav_base.ends_with(&bob_ns));
        assert!(
            !alice_cloud.dav_base.ends_with("/uploader"),
            "the shared root is never the bridge base"
        );
        // The legacy escape hatch is explicit and opt-in.
        std::env::set_var("CLOUD_BRIDGE_SHARED_ROOT", "true");
        let legacy = cloud_routes::scoped_cloud(&cfg, &alice).unwrap();
        std::env::remove_var("CLOUD_BRIDGE_SHARED_ROOT");
        assert!(legacy.dav_base.ends_with("/uploader"));
        assert_eq!(legacy.namespace(), None);
    }

    #[tokio::test]
    async fn cloud_bridge_answers_503_when_cloud_is_not_configured() {
        let cfg = cloud_cfg(None); // CLOUD_WEBDAV_* absent → None
        for (method, uri, body) in [
            ("GET", "/api/cloud/files?path=docs", None),
            ("POST", "/api/cloud/files?path=docs&name=sub", None),
            (
                "PUT",
                "/api/cloud/files?path=docs&name=a.pdf",
                Some(b"x".to_vec()),
            ),
            ("GET", "/api/cloud/file?path=docs/a.pdf", None),
            ("DELETE", "/api/cloud/file?path=docs/a.pdf", None),
        ] {
            let resp = cloud_res(cfg.clone(), method, uri, body, true).await;
            assert_eq!(
                resp.status(),
                StatusCode::SERVICE_UNAVAILABLE,
                "{method} {uri}"
            );
            let b = body_json(resp).await;
            assert_eq!(b["error"], "cloud storage not configured", "{method} {uri}");
        }
    }

    #[tokio::test]
    async fn cloud_bridge_maps_upstream_errors_passthrough() {
        // Pure mapping of the exact error strings cloud.rs emits.
        let status = |e: &str| cloud_error(e).status();
        assert_eq!(
            status("GET docs/a.pdf failed: HTTP 404"),
            StatusCode::NOT_FOUND
        );
        assert_eq!(
            status("DELETE docs failed: HTTP 404"),
            StatusCode::NOT_FOUND
        );
        assert_eq!(
            status("MKCOL Docs/neu failed: HTTP 405"),
            StatusCode::CONFLICT
        );
        assert_eq!(status("PUT a.pdf failed: HTTP 409"), StatusCode::CONFLICT);
        assert_eq!(status("MKCOL a failed: HTTP 423"), StatusCode::CONFLICT);
        assert_eq!(
            status("PUT a.pdf failed: HTTP 403"),
            StatusCode::BAD_REQUEST
        );
        assert_eq!(
            status("PROPFIND docs failed: HTTP 507"),
            StatusCode::BAD_GATEWAY
        );
        assert_eq!(
            status("PROPFIND docs unreachable: connection refused"),
            StatusCode::BAD_GATEWAY
        );
        // body passes the message through verbatim
        let resp = cloud_error("GET x failed: HTTP 404");
        assert_eq!(body_json(resp).await["error"], "GET x failed: HTTP 404");

        // mkdir 405 (RFC 4918 "already exists") becomes a clean 409
        let resp = cloud_mkdir_error("MKCOL Docs/neu failed: HTTP 405");
        assert_eq!(resp.status(), StatusCode::CONFLICT);
        assert_eq!(body_json(resp).await["error"], "directory already exists");
        // every other mkdir error flows through the generic mapping
        assert_eq!(
            cloud_mkdir_error("MKCOL a failed: HTTP 404").status(),
            StatusCode::NOT_FOUND
        );
    }

    #[tokio::test]
    async fn cloud_bridge_surfaces_cloud_failures_as_502_json() {
        // CloudFiles wired to a closed local port: the bridge must
        // surface the transport failure as 502 JSON on every route —
        // no panic, no 500. No live cloud involved.
        let cfg = cloud_cfg(Some(cloud::CloudFiles::from_parts(
            "http://127.0.0.1:1/remote.php/dav/files/portal".into(),
            "u".into(),
            "p".into(),
            reqwest::Client::builder()
                .timeout(Duration::from_secs(2))
                .build()
                .unwrap(),
        )));
        for (method, uri, body) in [
            ("GET", "/api/cloud/files?path=docs", None),
            ("POST", "/api/cloud/files?path=docs&name=sub", None),
            (
                "PUT",
                "/api/cloud/files?path=docs&name=a.pdf",
                Some(b"x".to_vec()),
            ),
            ("GET", "/api/cloud/file?path=docs/a.pdf", None),
            ("DELETE", "/api/cloud/file?path=docs/a.pdf", None),
        ] {
            let resp = cloud_res(cfg.clone(), method, uri, body, true).await;
            assert_eq!(resp.status(), StatusCode::BAD_GATEWAY, "{method} {uri}");
            let b = body_json(resp).await;
            assert!(
                b["error"]
                    .as_str()
                    .unwrap_or_default()
                    .contains("unreachable"),
                "{method} {uri} → {b}"
            );
        }
    }

    #[tokio::test]
    async fn root_serves_security_headers() {
        let resp = respond(cfg_with("", None, ""), "GET", "/", None).await;
        assert_eq!(resp.status(), StatusCode::OK);
        assert_eq!(header(&resp, "x-content-type-options"), "nosniff");
        assert_eq!(header(&resp, "x-frame-options"), "DENY");
        assert_eq!(
            header(&resp, "referrer-policy"),
            "strict-origin-when-cross-origin"
        );
        let csp = header(&resp, "content-security-policy");
        assert!(csp.contains("default-src 'self'"));
        let hsts = header(&resp, "strict-transport-security");
        assert!(hsts.contains("max-age=31536000"), "hsts: {hsts}");
        assert!(hsts.contains("includeSubDomains"), "hsts: {hsts}");
    }

    #[tokio::test]
    async fn intercom_file_serving_carries_nosniff_and_disposition() {
        // Picked-file serving must carry the SAME security headers as the
        // HTML surfaces: nosniff denies browsers content-type sniffing on
        // a served attachment (completes the serve_inline/disposition
        // hardening — an octet-stream answer sniffed as html/script would
        // otherwise still run in the portal origin).
        let dir = std::env::temp_dir().join(format!(
            "ic-http-{}-{}",
            std::process::id(),
            intercom::random_token()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let mut cfg = cfg_with("", None, "");
        cfg.intercom_store = Arc::new(intercom::IntercomStore::open(None, Some(dir.clone())));
        let (token, name) = cfg
            .intercom_store
            .save_attachment("note.txt", b"body")
            .unwrap();

        // Benign extension: inline + nosniff + private immutable caching.
        let resp = respond(
            cfg.clone(),
            "GET",
            &format!("/api/intercom/files/{token}/{name}"),
            None,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);
        assert_eq!(header(&resp, "x-content-type-options"), "nosniff");
        assert_eq!(
            header(&resp, "content-disposition"),
            "inline; filename=\"note.txt\""
        );
        assert_eq!(
            header(&resp, "cache-control"),
            "private, max-age=31536000, immutable"
        );

        // Active content: forced to attachment — never inline.
        let (svg_tok, svg_name) = cfg
            .intercom_store
            .save_attachment("evil.svg", b"<svg/>")
            .unwrap();
        let resp = respond(
            cfg.clone(),
            "GET",
            &format!("/api/intercom/files/{svg_tok}/{svg_name}"),
            None,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);
        assert_eq!(header(&resp, "x-content-type-options"), "nosniff");
        assert_eq!(
            header(&resp, "content-disposition"),
            "attachment; filename=\"evil.svg\""
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn intercom_delete_moderation_404_then_204() {
        let cfg = cfg_with("", None, "");

        // Unknown id → 404 with the error body.
        let resp = respond(cfg.clone(), "DELETE", "/api/intercom/9999", None).await;
        assert_eq!(resp.status(), StatusCode::NOT_FOUND);
        let body = body_json(resp).await;
        assert_eq!(body["error"], "message not found");

        // A real post (banner kind; operator-admin only since RBAC) → 204
        // and the note is gone.
        let mut admin = cfg.clone();
        admin.admin_emails = vec!["t@example".into()];
        let resp = respond_as(
            admin.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "moderate me", "kind": "warn" })),
            "test-user",
            "Test User",
            "t@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let created = body_json(resp).await;
        assert_eq!(created["message"]["kind"], "warn");
        let id = created["message"]["id"].as_u64().expect("numeric id");

        let resp = respond_as(
            admin.clone(),
            "DELETE",
            &format!("/api/intercom/{id}"),
            None,
            "test-user",
            "Test User",
            "t@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::NO_CONTENT);
        assert_eq!(
            admin.intercom_store.list().len(),
            0,
            "deleted note must be gone from the store"
        );

        // Deleting the same id again → 404 (idempotent-ish miss).
        let resp = respond_as(
            admin,
            "DELETE",
            &format!("/api/intercom/{id}"),
            None,
            "test-user",
            "Test User",
            "t@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::NOT_FOUND);
    }

    #[tokio::test]
    async fn intercom_kind_flows_through_post_list_and_is_validated() {
        let cfg = cfg_with("", None, "");

        // Invalid kind → 400 with the exact contract message.
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "hi", "kind": "banana" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        let body = body_json(resp).await;
        assert_eq!(body["error"], "kind must be one of note, info, warn");

        // Upload route: same validation on the query param.
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom/upload?text=upload&kind=nope",
            None,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        let body = body_json(resp).await;
        assert_eq!(body["error"], "kind must be one of note, info, warn");

        // Missing kind defaults to "note"; explicit kind is kept and
        // surfaced in both list and list_since responses.
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "plain note" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let created = body_json(resp).await;
        assert_eq!(created["message"]["kind"], "note");
        let first = created["message"]["id"].as_u64().unwrap();

        let mut admin = cfg.clone();
        admin.admin_emails = vec!["t@example".into()];
        let resp = respond_as(
            admin,
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "banner", "kind": "info" })),
            "test-user",
            "Test User",
            "t@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let second = body_json(resp).await["message"]["id"].as_u64().unwrap();

        let resp = respond(cfg.clone(), "GET", "/api/intercom", None).await;
        let body = body_json(resp).await;
        let msgs = body["messages"].as_array().unwrap();
        assert_eq!(msgs.len(), 2);
        assert_eq!(msgs[0]["kind"], "info");
        assert_eq!(msgs[1]["kind"], "note");

        let resp = respond(cfg, "GET", &format!("/api/intercom?since={first}"), None).await;
        let body = body_json(resp).await;
        let msgs = body["messages"].as_array().unwrap();
        assert_eq!(msgs.len(), 1);
        assert_eq!(msgs[0]["id"], second);
        assert_eq!(msgs[0]["kind"], "info");
    }

    #[tokio::test]
    async fn intercom_delete_is_session_gated() {
        // The moderation DELETE route lives in the PROTECTED router:
        // anonymous callers get the firewall's 401, never the handler.
        let cfg = cfg_with("", None, "");
        let router = build_router(Arc::new(cfg));
        let req = axum::http::Request::builder()
            .method("DELETE")
            .uri("/api/intercom/1")
            .body(Body::empty())
            .unwrap();
        let anon = router.oneshot(req).await.unwrap();
        assert_eq!(
            anon.status(),
            StatusCode::UNAUTHORIZED,
            "anonymous moderation delete must be gated"
        );
    }

    #[tokio::test]
    async fn polls_file_serving_carries_nosniff_and_disposition() {
        // Same contract as intercom file serving: nosniff (global
        // middleware, pinned here for this route), disposition from the
        // shared serve_inline blocklist, immutable private caching.
        let dir = std::env::temp_dir().join(format!(
            "pl-http-{}-{}",
            std::process::id(),
            intercom::random_token()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let mut cfg = cfg_with("", None, "");
        cfg.polls = Some(Arc::new(polls::PollStore::open(
            None,
            Some(dir.clone()),
            None,
        )));
        let store = cfg.polls.clone().unwrap();

        let (token, name) = store.save_attachment_local("regeln.txt", b"v1").unwrap();
        let resp = respond(
            cfg.clone(),
            "GET",
            &format!("/api/files/{token}/{name}"),
            None,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);
        assert_eq!(header(&resp, "x-content-type-options"), "nosniff");
        assert_eq!(
            header(&resp, "content-disposition"),
            "inline; filename=\"regeln.txt\""
        );
        assert_eq!(
            header(&resp, "cache-control"),
            "private, max-age=31536000, immutable"
        );

        let (svg_tok, svg_name) = store.save_attachment_local("logo.svg", b"<svg/>").unwrap();
        let resp = respond(
            cfg,
            "GET",
            &format!("/api/files/{svg_tok}/{svg_name}"),
            None,
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);
        assert_eq!(header(&resp, "x-content-type-options"), "nosniff");
        assert_eq!(
            header(&resp, "content-disposition"),
            "attachment; filename=\"logo.svg\""
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn json_endpoints_carry_security_headers_too() {
        for uri in ["/health", "/api/services", "/api/announcements"] {
            let resp = respond(cfg_with("", None, ""), "GET", uri, None).await;
            assert_eq!(resp.status(), StatusCode::OK, "GET {uri}");
            assert_eq!(header(&resp, "x-content-type-options"), "nosniff", "{uri}");
        }
    }

    #[tokio::test]
    async fn services_gate_rejects_anonymous_and_serves_signed_in() {
        let cfg = cfg_with("", None, "");
        // Anonymous: the signed-session firewall rejects the tile catalog
        // (tiles are a signed-in surface; the Next.js page skips the fetch
        // entirely when no session cookie is present, so no UI breakage).
        let router = build_router(Arc::new(cfg.clone()));
        let req = axum::http::Request::builder()
            .uri("/api/services")
            .body(Body::empty())
            .unwrap();
        let anon = router.oneshot(req).await.unwrap();
        assert_eq!(
            anon.status(),
            StatusCode::UNAUTHORIZED,
            "anonymous /api/services must be gated"
        );

        // Signed-in (minted session cookie): the catalog is served.
        let resp = respond(cfg, "GET", "/api/services", None).await;
        assert_eq!(resp.status(), StatusCode::OK, "signed-in /api/services");
        let body = body_json(resp).await;
        let services = body["services"].as_array().expect("services array");
        assert!(!services.is_empty(), "tile catalog must be non-empty");
    }

    #[tokio::test]
    async fn ai_chat_route_absent_when_unconfigured() {
        // Route only mounted when AI_API_URL set — axum's default 404
        // (empty body) keeps the endpoint hidden.
        let resp = respond(
            cfg_with("", None, ""),
            "POST",
            "/api/ai/chat",
            Some(serde_json::json!({ "question": "ping" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::NOT_FOUND);
    }

    #[tokio::test]
    async fn ai_chat_rejects_empty_and_oversized_questions() {
        // unroutable upstream — validation must short-circuit before any call
        let ai = AiConfig {
            api_url: "http://127.0.0.1:1".into(),
            model: "m".into(),
            api_key: None,
        };
        let resp = respond(
            cfg_with("", Some(ai.clone()), ""),
            "POST",
            "/api/ai/chat",
            Some(serde_json::json!({ "question": "   " })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);

        let resp = respond(
            cfg_with("", Some(ai), ""),
            "POST",
            "/api/ai/chat",
            Some(serde_json::json!({ "question": "x".repeat(4001) })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
    }

    /// Spawn a throwaway OpenAI-compatible upstream on an ephemeral port.
    /// Captures the Authorization header + model field of the last call.
    async fn spawn_mock_ai(
        status: StatusCode,
        payload: &'static str,
    ) -> (String, Arc<Mutex<Option<(String, String)>>>) {
        let captured: Arc<Mutex<Option<(String, String)>>> = Arc::new(Mutex::new(None));
        let cap = captured.clone();
        let app = axum::Router::new().route(
            "/v1/chat/completions",
            axum::routing::post(move |headers: axum::http::HeaderMap, body: String| {
                let cap = cap.clone();
                async move {
                    *cap.lock().unwrap() = Some((
                        headers
                            .get("authorization")
                            .and_then(|v| v.to_str().ok())
                            .map(str::to_string)
                            .unwrap_or_default(),
                        serde_json::from_str::<serde_json::Value>(&body)
                            .ok()
                            .and_then(|v| v["model"].as_str().map(str::to_string))
                            .unwrap_or_default(),
                    ));
                    (status, payload)
                }
            }),
        );
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });
        (format!("http://{addr}"), captured)
    }

    fn cfg_with_ai(api_url: String) -> AppConfig {
        cfg_with(
            "",
            Some(AiConfig {
                api_url,
                model: "test-model".into(),
                api_key: Some("secret-key".into()),
            }),
            "",
        )
    }

    const PONG_JSON: &str = r#"{"choices":[{"message":{"content":"pong"}}]}"#;

    #[tokio::test]
    async fn ai_chat_happy_path_via_mock_upstream() {
        let (url, captured) = spawn_mock_ai(StatusCode::OK, PONG_JSON).await;
        let resp = respond(
            cfg_with_ai(url),
            "POST",
            "/api/ai/chat",
            Some(serde_json::json!({ "question": "  ping  " })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);
        let body = body_json(resp).await;
        assert_eq!(body["answer"], "pong");

        let (auth, model) = captured.lock().unwrap().clone().unwrap();
        assert_eq!(auth, "Bearer secret-key"); // API key forwarded
        assert_eq!(model, "test-model"); // configured model forwarded
                                         // question was trimmed before proxying
    }

    #[tokio::test]
    async fn ai_chat_upstream_error_maps_to_502() {
        let (url, _) = spawn_mock_ai(StatusCode::INTERNAL_SERVER_ERROR, "boom").await;
        let resp = respond(
            cfg_with_ai(url),
            "POST",
            "/api/ai/chat",
            Some(serde_json::json!({ "question": "ping" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_GATEWAY);
        let body = body_json(resp).await;
        assert!(body["error"]
            .as_str()
            .unwrap()
            .contains("upstream returned 500"));
    }

    #[tokio::test]
    async fn ai_chat_upstream_bad_json_maps_to_502() {
        let (url, _) = spawn_mock_ai(StatusCode::OK, "<html>not json</html>").await;
        let resp = respond(
            cfg_with_ai(url),
            "POST",
            "/api/ai/chat",
            Some(serde_json::json!({ "question": "ping" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_GATEWAY);
        let body = body_json(resp).await;
        assert!(body["error"].as_str().unwrap().contains("decode error"));
    }

    #[tokio::test]
    async fn intercom_post_then_list_roundtrip() {
        let cfg = cfg_with("", None, "");
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "  Team-Meet um 10  " })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let posted = body_json(resp).await;
        assert_eq!(posted["message"]["text"], "Team-Meet um 10");

        let resp = respond(cfg, "GET", "/api/intercom", None).await;
        assert_eq!(resp.status(), StatusCode::OK);
        let listed = body_json(resp).await;
        assert_eq!(listed["messages"][0]["text"], "Team-Meet um 10");
        assert!(listed["messages"][0]["id"].is_u64());
    }

    #[tokio::test]
    async fn intercom_rejects_blank_and_oversized_text() {
        let cfg = cfg_with("", None, "");
        for text in ["", "    "] {
            let resp = respond(
                cfg.clone(),
                "POST",
                "/api/intercom",
                Some(serde_json::json!({ "text": text })),
            )
            .await;
            assert_eq!(resp.status(), StatusCode::BAD_REQUEST, "text={text:?}");
        }
        let long = "x".repeat(intercom::MAX_TEXT + 1);
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": long })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        // nothing leaked into the store
        let listed = body_json(respond(cfg, "GET", "/api/intercom", None).await).await;
        assert_eq!(listed["messages"].as_array().unwrap().len(), 0);
    }

    #[tokio::test]
    async fn intercom_attachment_foreign_host_rejected_without_store_write() {
        let cfg = cfg_with("", None, "");
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({
                "text": "see attached",
                "attachment_url": "https://evil.example/s/abc"
            })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
        let err = body_json(resp).await;
        assert!(err["error"].as_str().unwrap_or("").contains("not allowed"));
        let listed = body_json(respond(cfg, "GET", "/api/intercom", None).await).await;
        assert_eq!(listed["messages"].as_array().unwrap().len(), 0);
    }

    #[tokio::test]
    async fn intercom_attachment_unreachable_upstream_is_400() {
        let cfg = cfg_with("", None, "");
        // allowlisted host but nothing answers there — the metadata HEAD
        // fails and the message is rejected (no silent text-only post).
        let resp = respond(
            cfg,
            "POST",
            "/api/intercom",
            Some(serde_json::json!({
                "text": "see attached",
                "attachment_url": "https://cloud.example/s/abc"
            })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::BAD_REQUEST);
    }

    // ── Prometheus /metrics ─────────────────────────────────────────

    async fn metrics_body() -> String {
        let resp = respond(cfg_with("", None, ""), "GET", "/metrics", None).await;
        assert_eq!(resp.status(), StatusCode::OK);
        let bytes = resp.into_body().collect().await.unwrap().to_bytes();
        String::from_utf8(bytes.to_vec()).expect("metrics body is UTF-8")
    }

    fn metric_value(body: &str, name: &str) -> u64 {
        body.lines()
            .find_map(|line| {
                let rest = line.strip_prefix(name)?.strip_prefix(' ')?;
                rest.parse().ok()
            })
            .expect("metric line present")
    }

    #[tokio::test]
    async fn metrics_endpoint_exposes_all_families() {
        // The track_metrics middleware counts a request only AFTER the handler
        // ran (counter increment happens post-next.run), so a first /metrics
        // scrape never contains itself. Make a normal request first (counted),
        // scrape once, then scrape again: the second body carries both the
        // /health hit and the /metrics scrape itself.
        let _ = respond(cfg_with("", None, ""), "GET", "/health", None).await;
        let _ = metrics_body().await; // scrape #1 (counted by scrape #2)
        let body = metrics_body().await; // scrape #2: full picture
        for name in [
            "http_requests_total",
            "http_request_duration_seconds",
            "active_sessions",
            "intercom_messages_total",
            "sso_logins_total",
            "sso_login_failures_total",
        ] {
            assert!(body.contains(name), "{name} missing from /metrics");
        }
        // an ordinary request and the /metrics scrape are both observed
        // (middleware is active on both routes)
        assert!(
            body.contains("http_requests_total{method=\"GET\",route=\"/health\",status=\"200\"}")
        );
        assert!(
            body.contains("http_requests_total{method=\"GET\",route=\"/metrics\",status=\"200\"}")
        );
    }

    #[tokio::test]
    async fn metrics_observe_regular_requests_too() {
        let resp = respond(cfg_with("", None, ""), "GET", "/health", None).await;
        assert_eq!(resp.status(), StatusCode::OK);
        let body = metrics_body().await;
        assert!(
            body.contains("http_requests_total{method=\"GET\",route=\"/health\",status=\"200\"}")
        );
    }

    #[tokio::test]
    async fn intercom_post_increments_intercom_counter() {
        let before = metric_value(&metrics_body().await, "intercom_messages_total");
        let resp = respond(
            cfg_with("", None, ""),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "count me" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let after = metric_value(&metrics_body().await, "intercom_messages_total");
        assert!(
            after > before,
            "intercom counter should increase: {before} -> {after}"
        );
    }

    // ── SSE endpoint contract ──────────────────────────────────────────
    #[tokio::test]
    async fn events_endpoint_is_behind_the_session_firewall() {
        let cfg = cfg_with("", None, "");
        let anon = respond_anon(cfg, "GET", "/api/events").await;
        assert_eq!(anon.status(), axum::http::StatusCode::UNAUTHORIZED);
    }

    #[tokio::test]
    async fn events_endpoint_returns_204_when_bus_is_disabled() {
        let cfg = cfg_with("", None, "");
        let res = respond(cfg, "GET", "/api/events", None).await;
        assert_eq!(res.status(), axum::http::StatusCode::NO_CONTENT);
    }

    #[tokio::test]
    async fn event_publish_accepts_only_allowlisted_broadcast_events() {
        let mut cfg = cfg_with("", None, "");
        cfg.event_bus = events::EventBus::memory();
        let bad = respond(
            cfg,
            "POST",
            "/api/events/publish",
            Some(serde_json::json!({"kind": "task.created", "text": "hi"})),
        )
        .await;
        assert_eq!(bad.status(), axum::http::StatusCode::BAD_REQUEST);
    }

    #[tokio::test]
    async fn team_visibility_event_reaches_every_authenticated_viewer() {
        let _cfg = cfg_with("", None, "");
        let bus = events::EventBus::memory();
        // cfg_with is immutable here; build the bus directly to assert the
        // shape emitted by the publish helper (see Step 3).
        let e = events::Event::new(
            "intercom.created",
            "alice",
            "t",
            events::Visibility::Team,
            serde_json::json!({"id": 1}),
        );
        bus.publish(&e).await.unwrap();
        let all = bus.replay(None).await.unwrap();
        assert_eq!(all[0].kind, "intercom.created");
        assert_eq!(all[0].payload["id"], 1);
        assert!(all[0].visibility.visible_to(&events::Viewer {
            sub: "bob".into(),
            email: "".into(),
            name: "".into(),
            tenant: "t".into(),
        }));
    }

    #[tokio::test]
    async fn recipient_visibility_hides_unlisted_viewers() {
        let e = events::Event::new(
            "task.created",
            "alice",
            "t",
            events::Visibility::Recipients(vec!["alice".into(), "bob".into()]),
            serde_json::json!({"id": 3, "assignee": "bob"}),
        );
        assert!(!e.visibility.visible_to(&events::Viewer {
            sub: "carol".into(),
            email: "".into(),
            name: "".into(),
            tenant: "t".into(),
        }));
    }

    #[tokio::test]
    async fn cloud_mkdir_and_delete_require_a_session() {
        let cfg = cfg_with("", None, "");
        assert_eq!(
            respond_anon(cfg, "POST", "/api/cloud/files/mkdir")
                .await
                .status(),
            axum::http::StatusCode::UNAUTHORIZED
        );
        let cfg = cfg_with("", None, "");
        assert_eq!(
            respond_anon(cfg, "DELETE", "/api/cloud/files/note.txt")
                .await
                .status(),
            axum::http::StatusCode::UNAUTHORIZED
        );
    }

    #[tokio::test]
    async fn cloud_mkdir_rejects_traversal_before_touching_the_backend() {
        let cfg = cfg_with("", None, "");
        let res = respond(
            cfg,
            "POST",
            "/api/cloud/files/mkdir",
            Some(serde_json::json!({"path": "../escape"})),
        )
        .await;
        assert_eq!(res.status(), axum::http::StatusCode::BAD_REQUEST);
    }

    #[tokio::test]
    async fn cloud_routes_report_503_without_webdav_config() {
        let cfg = cfg_with("", None, "");
        let res = respond(
            cfg,
            "POST",
            "/api/cloud/files/mkdir",
            Some(serde_json::json!({"path": "notes"})),
        )
        .await;
        assert_eq!(res.status(), axum::http::StatusCode::SERVICE_UNAVAILABLE);
        let cfg = cfg_with("", None, "");
        let res = respond(cfg, "DELETE", "/api/cloud/files/note.txt", None).await;
        assert_eq!(res.status(), axum::http::StatusCode::SERVICE_UNAVAILABLE);
    }

    #[tokio::test]
    async fn cloud_event_payload_stays_actor_scoped() {
        let bus = events::EventBus::memory();
        let e = events::Event::new(
            "cloud.uploaded",
            "alice",
            "example.org",
            events::Visibility::Recipients(vec!["alice".into()]),
            serde_json::json!({ "path": "notes/a.txt", "name": "a.txt" }),
        );
        bus.publish(&e).await.unwrap();
        let all = bus.replay(None).await.unwrap();
        assert_eq!(all[0].kind, "cloud.uploaded");
        assert_eq!(all[0].payload["path"], "notes/a.txt");
        assert!(!all[0].visibility.visible_to(&events::Viewer {
            sub: "bob".into(),
            email: "".into(),
            name: "".into(),
            tenant: "example.org".into(),
        }));
    }

    #[tokio::test]
    async fn poll_event_payload_stays_viewer_neutral() {
        let poll = polls::Poll {
            id: 7,
            question: "Lunch?".into(),
            options: vec!["Pasta".into(), "Salad".into()],
            votes: vec![1, 0],
            closed: false,
            created_at: "2026-11-27T00:00:00Z".into(),
            created_by: Some("Alice".into()),
            attachment: None,
            voted_by: vec!["alice".into()],
        };
        let payload = serde_json::json!({ "poll": poll.public(None) });
        let bus = events::EventBus::memory();
        let e = events::Event::new(
            "poll.voted",
            "alice",
            "example.org",
            events::Visibility::Team,
            payload.clone(),
        );
        bus.publish(&e).await.unwrap();
        let all = bus.replay(None).await.unwrap();
        assert_eq!(all[0].kind, "poll.voted");
        assert_eq!(all[0].payload["poll"]["votes"][0], 1);
        assert!(all[0].payload["poll"].get("voted_by").is_none());
        assert!(all[0].payload["poll"].get("voted").is_none());
        assert!(all[0].visibility.visible_to(&events::Viewer {
            sub: "bob".into(),
            email: "bob@example.org".into(),
            name: "Bob".into(),
            tenant: "example.org".into(),
        }));
    }

    #[tokio::test]
    async fn intercom_warn_requires_operator_admin() {
        let cfg = cfg_with("", None, "");
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "wartung", "kind": "warn" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);

        let mut admin = cfg_with("", None, "");
        admin.admin_emails = vec!["t@example".into()];
        let resp = respond(
            admin,
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "wartung", "kind": "warn" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
    }

    #[tokio::test]
    async fn intercom_delete_is_author_or_admin_only() {
        let cfg = cfg_with("", None, "");
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "note by test user" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let created = body_json(resp).await;
        let id = created["message"]["id"].as_u64().expect("numeric id");

        let resp = respond_as(
            cfg.clone(),
            "DELETE",
            &format!("/api/intercom/{id}"),
            None,
            "other",
            "Other User",
            "other@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);

        let resp = respond(cfg.clone(), "DELETE", &format!("/api/intercom/{id}"), None).await;
        assert_eq!(resp.status(), StatusCode::NO_CONTENT);

        let resp = respond_as(
            cfg.clone(),
            "POST",
            "/api/intercom",
            Some(serde_json::json!({ "text": "note by other user" })),
            "other",
            "Other User",
            "other@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let created = body_json(resp).await;
        let id2 = created["message"]["id"].as_u64().expect("numeric id");

        let mut admin = cfg.clone();
        admin.admin_emails = vec!["t@example".into()];
        let resp = respond_as(
            admin,
            "DELETE",
            &format!("/api/intercom/{id2}"),
            None,
            "test-user",
            "Test User",
            "t@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::NO_CONTENT);
    }

    #[tokio::test]
    async fn broadcast_request_requires_operator_admin() {
        let cfg = cfg_with("", None, "");
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/events/publish",
            Some(serde_json::json!({ "kind": "broadcast.requested", "text": "hi" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);

        let mut admin = cfg_with("", None, "");
        admin.admin_emails = vec!["t@example".into()];
        let resp = respond(
            admin,
            "POST",
            "/api/events/publish",
            Some(serde_json::json!({ "kind": "broadcast.requested", "text": "hi" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::ACCEPTED);
    }

    #[tokio::test]
    async fn task_reassignment_is_author_assignee_or_admin_only() {
        let cfg = cfg_with("", None, "");
        let resp = respond(
            cfg.clone(),
            "POST",
            "/api/tasks",
            Some(serde_json::json!({ "title": "A", "assignee": "bob@example" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::CREATED);
        let created = body_json(resp).await;
        let id = created["id"].as_u64().expect("numeric id");

        let resp = respond_as(
            cfg.clone(),
            "PATCH",
            &format!("/api/tasks/{id}"),
            Some(serde_json::json!({ "assignee": "other@example" })),
            "other",
            "Other User",
            "other@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);

        let resp = respond(
            cfg.clone(),
            "PATCH",
            &format!("/api/tasks/{id}"),
            Some(serde_json::json!({ "assignee": "bob@example" })),
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);

        let resp = respond_as(
            cfg.clone(),
            "PATCH",
            &format!("/api/tasks/{id}"),
            Some(serde_json::json!({ "status": "done" })),
            "other",
            "Other User",
            "other@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::FORBIDDEN);

        let mut admin = cfg.clone();
        admin.admin_emails = vec!["t@example".into()];
        let resp = respond_as(
            admin,
            "PATCH",
            &format!("/api/tasks/{id}"),
            Some(serde_json::json!({ "assignee": "other@example" })),
            "test-user",
            "Test User",
            "t@example",
        )
        .await;
        assert_eq!(resp.status(), StatusCode::OK);
    }
}
