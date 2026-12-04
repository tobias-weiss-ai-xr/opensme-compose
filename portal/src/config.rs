//! Crate-wide application configuration: the `AppConfig` shared state
//! every handler reads, plus the env-driven loader that assembles it at
//! boot. Split verbatim from main.rs (behavior-preserving module split).

use std::sync::Arc;
use std::time::Duration;
use tracing::warn;

use crate::landing::{parse_announcements, Announcement};
use crate::store::{intercom_store_from_env, polls_store_from_env, tasks_store_from_env};
use crate::{cloud, events, feeds, intercom, polls, session, tasks};

#[derive(Clone)]
pub(crate) struct AppConfig {
    pub(crate) opencloud_url: String,
    pub(crate) mail_url: String,
    pub(crate) idp_url: String,
    pub(crate) ticketing_url: String,
    pub(crate) cms_url: String,
    pub(crate) shop_url: String,
    pub(crate) bpm_url: String,
    pub(crate) invoice_url: String,
    pub(crate) paperless_url: String,
    pub(crate) chat_url: String,
    pub(crate) notes_url: String,
    pub(crate) surveys_url: String,
    pub(crate) calendar_url: String,
    pub(crate) vc_url: String,
    pub(crate) portal_domain: String,
    pub(crate) opensme_domain: String,
    pub(crate) announcements: Arc<Vec<Announcement>>,
    pub(crate) ai: Option<AiConfig>,
    pub(crate) ai_client: reqwest::Client,
    pub(crate) intercom: intercom::IntercomConfig,
    pub(crate) intercom_store: Arc<intercom::IntercomStore>,
    pub(crate) task_store: Arc<tasks::TaskStore>,
    pub(crate) intercom_client: reqwest::Client,
    pub(crate) polls: Option<Arc<polls::PollStore>>,
    /// Cloud files bridge (`/api/cloud/*`): `None` (→ 503 on every
    /// bridge route) unless CLOUD_WEBDAV_URL/_USER/_PASS are all set.
    pub(crate) cloud: Option<cloud::CloudFiles>,
    pub(crate) feed_fetcher: Arc<feeds::FeedFetcher>,
    pub(crate) session: session::SessionConfig,
    pub(crate) admin_emails: Vec<String>,
    pub(crate) event_bus: events::EventBus,
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct AiConfig {
    pub(crate) api_url: String,
    pub(crate) model: String,
    pub(crate) api_key: Option<String>,
}

pub(crate) fn load_env(key: &str, default: &str) -> String {
    std::env::var(key).unwrap_or_else(|_| {
        warn!(%key, "environment variable not set, using default");
        default.to_string()
    })
}

pub(crate) fn parse_admin_emails(raw: &str) -> Vec<String> {
    raw.split(',')
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| s.to_ascii_lowercase())
        .collect()
}

pub(crate) fn load_config() -> Arc<AppConfig> {
    let ai_api_url = load_env("AI_API_URL", "");
    let ai = if ai_api_url.is_empty() {
        None
    } else {
        Some(AiConfig {
            api_url: ai_api_url,
            model: load_env("AI_MODEL", ""),
            api_key: std::env::var("AI_API_KEY").ok(),
        })
    };

    let announcements = Arc::new(parse_announcements(&load_env("PORTAL_ANNOUNCEMENTS", "")));

    let intercom_client = {
        let mut builder = reqwest::Client::builder().timeout(Duration::from_secs(15));
        // The metadata HEAD must stay on the allowlisted host: without
        // this, a 302 off the allowed cloud would make reqwest follow
        // redirects and snapshot metadata from an arbitrary host
        // (allowlist bypass). No attachment flow needs redirects.
        builder = builder.redirect(reqwest::redirect::Policy::none());
        // Egress-restricted hosts reach the cloud (attachment metadata
        // HEAD, poll uploads) only through the egress proxy — same
        // wiring as the feed client.
        if let Some(mut proxy) = feeds::proxy_from_env() {
            // Internal targets (docker-net names like opensme-opencloud)
            // must bypass the egress proxy: it cannot resolve bridge
            // names and would fail every internal http request.
            if let Some(np) = std::env::var("PORTAL_NO_PROXY")
                .ok()
                .map(|v| v.trim().to_string())
                .filter(|v| !v.is_empty())
            {
                proxy = proxy.no_proxy(reqwest::NoProxy::from_string(&np));
            }
            builder = builder.proxy(proxy);
        }
        builder.build().unwrap_or_default()
    };

    Arc::new(AppConfig {
        portal_domain: load_env("PORTAL_DOMAIN", "portal.opensme.graphwiz.ai"),
        opensme_domain: load_env("OPENSME_DOMAIN", "opensme.graphwiz.ai"),
        opencloud_url: load_env("OPENCLOUD_URL", "https://cloud.opensme.graphwiz.ai"),
        mail_url: load_env("MAIL_URL", ""),
        idp_url: load_env("IDP_URL", ""),
        ticketing_url: load_env("TICKETING_URL", ""),
        cms_url: load_env("CMS_URL", ""),
        shop_url: load_env("SHOP_URL", ""),
        bpm_url: load_env("BPM_URL", ""),
        invoice_url: load_env("INVOICE_URL", ""),
        paperless_url: load_env("PAPERLESS_URL", ""),
        chat_url: load_env("CHAT_URL", ""),
        notes_url: load_env("NOTES_URL", ""),
        surveys_url: load_env("SURVEYS_URL", ""),
        calendar_url: load_env("CALENDAR_URL", ""),
        vc_url: load_env("VC_URL", ""),
        announcements,
        ai,
        // One shared client: connection pooling, 30s default timeout.
        // 300s: CPU-served LLMs cold-load for minutes — the first chat
        // after ollama eviction must not surface as "upstream unreachable".
        ai_client: reqwest::Client::builder()
            .timeout(Duration::from_secs(300))
            .build()
            .unwrap_or_default(),
        intercom: intercom::IntercomConfig::from_env(&load_env(
            "OPENSME_DOMAIN",
            "opensme.graphwiz.ai",
        )),
        intercom_store: Arc::new(intercom_store_from_env()),
        task_store: Arc::new(tasks_store_from_env()),
        polls: polls_store_from_env(&intercom_client),
        // Cloud files bridge client — rides the shared wired client
        // (timeout, no redirects, egress proxy + internal-host bypass).
        cloud: cloud::CloudFiles::from_env().map(|c| c.with_client(intercom_client.clone())),
        session: session::SessionConfig::from_env(),
        admin_emails: parse_admin_emails(&load_env("PORTAL_ADMIN_EMAILS", "")),
        event_bus: events::EventBus::from_config(events::StreamConfig::from_env(|k| {
            let v = load_env(k, "");
            (!v.is_empty()).then_some(v)
        })),
        intercom_client,
        feed_fetcher: Arc::new(feeds::FeedFetcher::new(feeds::parse_columns(&load_env(
            "PORTAL_FEEDS",
            "",
        )))),
    })
}
