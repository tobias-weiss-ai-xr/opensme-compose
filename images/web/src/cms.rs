//! CMS access layer: login + JSON fetches against the crap-rest gateway,
//! with a short-TTL cache and stale-while-error fallback. The storefront
//! NEVER renders an error page for the homepage — a last-good snapshot
//! or a minimal scaffold is always served.
//!
//! Auth model (v1): a dedicated read-only CMS login (rendered by the
//! instance factory). Public collections use `access.anyone`, so fetches
//! also work without credentials; the token is attached when available
//! and re-acquired transparently on 401.

use serde_json::Value;
use std::collections::HashMap;
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub struct Cms {
    pub rest_url: String,
    pub email: Option<String>,
    pub password: Option<String>,
    http: reqwest::Client,
    token: Mutex<Option<String>>,
    cache: Mutex<HashMap<String, CacheEntry>>,
    ttl: Duration,
}

struct CacheEntry {
    at: Instant,
    value: Value,
}

pub struct FetchOutcome {
    pub value: Value,
    /// true when served from the last-good cache after a fetch error
    pub stale: bool,
}

impl Cms {
    pub fn new(rest_url: String, email: Option<String>, password: Option<String>, ttl_secs: u64) -> Self {
        Self {
            rest_url,
            email,
            password,
            http: reqwest::Client::builder()
                .timeout(Duration::from_secs(10))
                .build()
                .expect("reqwest client"),
            token: Mutex::new(None),
            cache: Mutex::new(HashMap::new()),
            ttl: Duration::from_secs(ttl_secs),
        }
    }

    async fn login(&self) -> Result<String, String> {
        let (email, password) = match (&self.email, &self.password) {
            (Some(e), Some(p)) => (e.clone(), p.clone()),
            _ => return Err("no CMS credentials configured".into()),
        };
        let resp = self
            .http
            .post(format!("{}/auth/users/login", self.rest_url))
            .json(&serde_json::json!({"email": email, "password": password}))
            .send()
            .await
            .map_err(|e| format!("login request: {e}"))?;
        if !resp.status().is_success() {
            return Err(format!("login status {}", resp.status()));
        }
        let body: Value = resp.json().await.map_err(|e| format!("login body: {e}"))?;
        body.get("token")
            .and_then(|t| t.as_str())
            .map(|s| s.to_string())
            .ok_or_else(|| "login response missing token".into())
    }

    async fn token(&self) -> Option<String> {
        let cached = self.token.lock().unwrap().clone();
        if let Some(t) = cached {
            return Some(t);
        }
        match self.login().await {
            Ok(t) => {
                *self.token.lock().unwrap() = Some(t.clone());
                Some(t)
            }
            Err(e) => {
                eprintln!("cms login unavailable: {e}");
                None
            }
        }
    }

    async fn get_json(&self, path: &str, query: &[(&str, &str)]) -> Result<Value, String> {
        let mut attempt = 0;
        loop {
            let mut req = self.http.get(format!("{}{}", self.rest_url, path));
            if let Some(t) = self.token().await {
                req = req.bearer_auth(&t);
            }
            req = req.query(query);
            let resp = req.send().await.map_err(|e| format!("GET {path}: {e}"))?;
            let status = resp.status();
            if status == reqwest::StatusCode::UNAUTHORIZED && attempt == 0 {
                // token expired/invalid — drop it, force a fresh login
                *self.token.lock().unwrap() = None;
                attempt += 1;
                continue;
            }
            if !status.is_success() {
                return Err(format!("GET {path} status {status}"));
            }
            return resp.json().await.map_err(|e| format!("GET {path} body: {e}"));
        }
    }

    /// Create a document (contact form). Tries unauthenticated first
    /// (inquiries `create = access.anyone`), falls back to the token.
    pub async fn create_inquiry(&self, doc: &Value) -> Result<(), String> {
        let path = "/collections/inquiries";
        let post = |token: Option<&String>| {
            let mut req = self.http.post(format!("{}{}", self.rest_url, path));
            if let Some(t) = token {
                req = req.bearer_auth(t);
            }
            req.json(doc)
        };
        let resp = post(None).send().await.map_err(|e| format!("POST {path}: {e}"))?;
        if resp.status().is_success() {
            return Ok(());
        }
        let status = resp.status();
        if status == reqwest::StatusCode::UNAUTHORIZED || status == reqwest::StatusCode::FORBIDDEN {
            if let Some(t) = self.token().await {
                let resp = post(Some(&t)).send().await.map_err(|e| format!("POST {path}: {e}"))?;
                if resp.status().is_success() {
                    return Ok(());
                }
                return Err(format!("POST {path} status {}", resp.status()));
            }
        }
        Err(format!("POST {path} status {status}"))
    }

    /// Fetch a collection (published docs only) through the TTL cache
    /// with stale-while-error semantics.
    pub async fn collection(&self, name: &str, order: &str) -> FetchOutcome {
        let key = format!("col:{name}");
        let path = format!("/collections/{name}");
        let where_json = r#"{"published":{"equals":true}}"#;
        let query = vec![
            ("where", where_json),
            ("order_by", order),
            ("limit", "100"),
            ("draft", "false"),
        ];
        self.cached(&key, &path, &query).await
    }

    /// Fetch a global (single object or {docs:[…]} depending on the
    /// gateway version) through the same cache.
    pub async fn global(&self, slug: &str) -> FetchOutcome {
        let key = format!("glob:{slug}");
        let path = format!("/globals/{slug}");
        let query: Vec<(&str, &str)> = Vec::new();
        self.cached(&key, &path, &query).await
    }

    async fn cached(&self, key: &str, path: &str, query: &[(&str, &str)]) -> FetchOutcome {
        {
            let cache = self.cache.lock().unwrap();
            if let Some(entry) = cache.get(key) {
                if entry.at.elapsed() < self.ttl {
                    return FetchOutcome { value: entry.value.clone(), stale: false };
                }
            }
        }
        match self.get_json(path, query).await {
            Ok(mut value) => {
                // tolerate both flat docs and {docs: [...]} shapes
                if let Some(docs) = value.get("docs").cloned() {
                    value = docs;
                }
                let value = value;
                self.cache.lock().unwrap().insert(key.to_string(), CacheEntry { at: Instant::now(), value: value.clone() });
                FetchOutcome { value, stale: false }
            }
            Err(e) => {
                eprintln!("cms fetch failed for {key}: {e}");
                let cache = self.cache.lock().unwrap();
                match cache.get(key) {
                    Some(entry) => FetchOutcome { value: entry.value.clone(), stale: true },
                    None => FetchOutcome { value: Value::Null, stale: true },
                }
            }
        }
    }
}

/// String field accessor tolerant of missing keys / non-string values.
pub fn js_str(v: &Value, key: &str) -> String {
    v.get(key)
        .and_then(|x| x.as_str())
        .unwrap_or("")
        .to_string()
}

/// Extract docs from a fetch outcome as a Vec<Value>.
pub fn docs(outcome: &FetchOutcome) -> Vec<Value> {
    match &outcome.value {
        Value::Array(items) => items.clone(),
        _ => Vec::new(),
    }
}
