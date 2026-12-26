//! Route handlers + template data plumbing.

use crate::cms::{docs, js_str, FetchOutcome};
use crate::{validate, AppState};
use askama::Template;
use axum::extract::{Form, OriginalUri, Path, State};
use axum::http::StatusCode;
use axum::response::{Html, IntoResponse, Redirect, Response};
use serde_json::Value;

// ── chrome (site settings + navigation + footer) ──────────────────

pub struct NavLink {
    pub label: String,
    pub href: String,
}

pub struct Chrome {
    pub site_name: String,
    pub tagline: String,
    pub phone: String,
    pub email: String,
    pub color: String,
    pub address_lines: Vec<String>,
    pub legal_director: String,
    pub legal_register: String,
    pub legal_vat: String,
    pub legal_note: String,
    pub nav: Vec<NavLink>,
    pub footer_links: Vec<NavLink>,
    pub footer_text: String,
}

impl Chrome {
    fn fallback(company: &str) -> Self {
        Self {
            site_name: company.to_string(),
            tagline: String::new(),
            phone: String::new(),
            email: String::new(),
            color: "#1d4ed8".into(),
            address_lines: Vec::new(),
            legal_director: String::new(),
            legal_register: String::new(),
            legal_vat: String::new(),
            legal_note: String::new(),
            nav: Vec::new(),
            footer_links: Vec::new(),
            footer_text: String::new(),
        }
    }
}

fn global_object(outcome: &FetchOutcome) -> Value {
    match &outcome.value {
        Value::Array(items) => items.first().cloned().unwrap_or(Value::Null),
        other => other.clone(),
    }
}

fn links_from(value: &Value, key: &str) -> Vec<NavLink> {
    value
        .get(key)
        .and_then(|v| v.as_array())
        .map(|items| {
            items
                .iter()
                .map(|it| NavLink {
                    label: js_str(it, "label"),
                    href: js_str(it, "href"),
                })
                .filter(|l| !l.label.is_empty() && !l.href.is_empty())
                .collect()
        })
        .unwrap_or_default()
}

async fn chrome(state: &AppState) -> Chrome {
    let settings = global_object(&state.cms.global("site_settings").await);
    let nav = global_object(&state.cms.global("navigation").await);
    let footer = global_object(&state.cms.global("footer").await);

    let mut c = Chrome::fallback(&state.company_fallback);
    if !settings.is_null() {
        let name = js_str(&settings, "company_name");
        if !name.is_empty() {
            c.site_name = name;
        }
        c.tagline = js_str(&settings, "tagline");
        c.phone = js_str(&settings, "phone");
        c.email = js_str(&settings, "contact_email");
        let color = js_str(&settings, "primary_color");
        if color.starts_with('#') {
            c.color = color;
        }
        c.address_lines = js_str(&settings, "address")
            .lines()
            .map(|l| l.trim().to_string())
            .filter(|l| !l.is_empty())
            .collect();
        c.legal_director = js_str(&settings, "managing_director");
        c.legal_register = js_str(&settings, "commercial_register");
        c.legal_vat = js_str(&settings, "vat_id");
        c.legal_note = js_str(&settings, "legal_note");
    }
    c.nav = links_from(&nav, "items");
    if c.nav.is_empty() {
        c.nav = vec![
            NavLink { label: "Start".into(), href: "/".into() },
            NavLink { label: "Leistungen".into(), href: "/leistungen".into() },
            NavLink { label: "Produkte".into(), href: "/produkte".into() },
            NavLink { label: "Kontakt".into(), href: "/kontakt".into() },
        ];
    }
    c.footer_links = links_from(&footer, "links");
    if c.footer_links.is_empty() {
        c.footer_links = vec![
            NavLink { label: "Impressum".into(), href: "/impressum".into() },
            NavLink { label: "Datenschutz".into(), href: "/datenschutz".into() },
        ];
    }
    c.footer_text = js_str(&footer, "text");
    c
}

// ── templates ─────────────────────────────────────────────────────

pub struct PageDoc {
    pub title: String,
    pub content_html: String,
}

fn find_page(pages: &[Value], slug: &str) -> Option<PageDoc> {
    pages
        .iter()
        .find(|p| js_str(p, "slug") == slug)
        .map(|p| PageDoc {
            title: js_str(p, "title"),
            content_html: js_str(p, "content"),
        })
}

#[derive(Template)]
#[template(path = "home.html")]
pub struct HomeTemplate {
    pub c: Chrome,
    pub headline: String,
    pub intro_html: String,
    pub services: Vec<ServiceCard>,
    pub products: Vec<ProductCard>,
    pub testimonials: Vec<Testimonial>,
}

pub struct ServiceCard {
    pub title: String,
    pub summary: String,
    pub href: String,
    pub price_hint: String,
}

pub struct ProductCard {
    pub name: String,
    pub summary: String,
    pub href: String,
    pub price: String,
    pub buy_href: String,
    pub image: String,
}

pub struct Testimonial {
    pub author: String,
    pub role: String,
    pub quote: String,
}

fn product_card(p: &Value) -> ProductCard {
    let price_eur = p.get("price_eur").and_then(|v| v.as_f64());
    ProductCard {
        name: js_str(p, "name"),
        summary: js_str(p, "summary"),
        href: format!("/produkte/{}", js_str(p, "slug")),
        price: price_eur
            .map(|v| {
                if v.fract() == 0.0 {
                    format!("{:.0} €", v)
                } else {
                    format!("{:.2} €", v)
                }
            })
            .unwrap_or_default(),
        buy_href: js_str(p, "payment_link_url"),
        image: js_str(p, "image"),
    }
}

// ── handlers ──────────────────────────────────────────────────────

pub async fn healthz() -> &'static str {
    "ok"
}

pub async fn basic_css() -> Response {
    (
        [(axum::http::header::CACHE_CONTROL, "public, max-age=3600")],
        include_str!("../static/basic.css").to_string(),
    )
        .into_response()
}

fn home_page_content(pages: &[Value]) -> (String, String) {
    match find_page(pages, "home") {
        Some(p) => (p.title, p.content_html),
        None => (String::new(), String::new()),
    }
}

fn card_lists(state: &AppState) -> impl std::future::Future<Output = (Vec<ServiceCard>, Vec<ProductCard>, Vec<Testimonial>)> + '_ {
    let services_f = state.cms.collection("services", "sort_order");
    let products_f = state.cms.collection("products", "sort_order");
    let testimonials_f = state.cms.collection("testimonials", "sort_order");
    async move {
        let (services, products, testimonials) = tokio::join!(services_f, products_f, testimonials_f);
        let services = docs(&services)
        .iter()
        .map(|s| ServiceCard {
            title: js_str(s, "title"),
            summary: js_str(s, "summary"),
            href: format!("/leistungen/{}", js_str(s, "slug")),
            price_hint: js_str(s, "price_hint"),
        })
        .collect();
    let products = docs(&products).iter().map(product_card).collect();
    let testimonials = docs(&testimonials)
        .iter()
        .map(|t| Testimonial {
            author: js_str(t, "author"),
            role: js_str(t, "role"),
            quote: js_str(t, "quote"),
        })
        .collect();
        (services, products, testimonials)
    }
}

pub async fn home(State(state): State<AppState>) -> Response {
    let c = chrome(&state).await;
    let pages = docs(&state.cms.collection("pages", "title").await);
    let (headline, intro_html) = home_page_content(&pages);
    let (services, mut products, testimonials) = card_lists(&state).await;
    products.truncate(3);
    Html(HomeTemplate { c, headline, intro_html, services, products, testimonials }.render().unwrap_or_default()).into_response()
}

pub async fn resolve_page(State(state): State<AppState>, uri: OriginalUri) -> Response {
    let slug = uri.path().trim_matches('/').to_string();
    if slug.is_empty() {
        return Redirect::to("/").into_response();
    }
    let c = chrome(&state).await;
    let pages = docs(&state.cms.collection("pages", "title").await);
    match find_page(&pages, &slug) {
        Some(p) => {
            let t = PageTemplate { c, page: p };
            Html(t.render().unwrap_or_default()).into_response()
        }
        None => not_found(c),
    }
}

pub async fn impressum(State(state): State<AppState>) -> Response {
    let c = chrome(&state).await;
    let pages = docs(&state.cms.collection("pages", "title").await);
    let page = find_page(&pages, "impressum").unwrap_or(PageDoc {
        title: "Impressum".into(),
        content_html: String::new(),
    });
    Html(PageTemplate { c, page }.render().unwrap_or_default()).into_response()
}

pub async fn datenschutz(State(state): State<AppState>) -> Response {
    let c = chrome(&state).await;
    let pages = docs(&state.cms.collection("pages", "title").await);
    let page = find_page(&pages, "datenschutz").unwrap_or(PageDoc {
        title: "Datenschutz".into(),
        content_html: String::new(),
    });
    Html(PageTemplate { c, page }.render().unwrap_or_default()).into_response()
}

#[derive(Template)]
#[template(path = "page.html")]
pub struct PageTemplate {
    pub c: Chrome,
    pub page: PageDoc,
}

pub async fn products_list(State(state): State<AppState>) -> Response {
    let c = chrome(&state).await;
    let products = docs(&state.cms.collection("products", "sort_order").await)
        .iter()
        .map(product_card)
        .collect();
    Html(ProductsTemplate { c, products }.render().unwrap_or_default()).into_response()
}

#[derive(Template)]
#[template(path = "products.html")]
pub struct ProductsTemplate {
    pub c: Chrome,
    pub products: Vec<ProductCard>,
}

pub async fn product_detail(State(state): State<AppState>, Path(slug): Path<String>) -> Response {
    let c = chrome(&state).await;
    let products = docs(&state.cms.collection("products", "sort_order").await);
    let found = products.iter().find(|p| js_str(p, "slug") == slug);
    match found {
        Some(p) => {
            let card = product_card(p);
            let description_html = js_str(p, "description");
            Html(ProductTemplate { c, product: card, description_html }.render().unwrap_or_default()).into_response()
        }
        None => not_found(c),
    }
}

#[derive(Template)]
#[template(path = "product.html")]
pub struct ProductTemplate {
    pub c: Chrome,
    pub product: ProductCard,
    pub description_html: String,
}

pub async fn services_list(State(state): State<AppState>) -> Response {
    let c = chrome(&state).await;
    let services = docs(&state.cms.collection("services", "sort_order").await)
        .iter()
        .map(|s| ServiceCard {
            title: js_str(s, "title"),
            summary: js_str(s, "summary"),
            href: format!("/leistungen/{}", js_str(s, "slug")),
            price_hint: js_str(s, "price_hint"),
        })
        .collect();
    Html(ServicesTemplate { c, services }.render().unwrap_or_default()).into_response()
}

#[derive(Template)]
#[template(path = "services.html")]
pub struct ServicesTemplate {
    pub c: Chrome,
    pub services: Vec<ServiceCard>,
}

pub async fn service_detail(State(state): State<AppState>, Path(slug): Path<String>) -> Response {
    let c = chrome(&state).await;
    let services = docs(&state.cms.collection("services", "sort_order").await);
    let found = services.iter().find(|s| js_str(s, "slug") == slug);
    match found {
        Some(s) => {
            let card = ServiceCard {
                title: js_str(s, "title"),
                summary: js_str(s, "summary"),
                href: String::new(),
                price_hint: js_str(s, "price_hint"),
            };
            let description_html = js_str(s, "description");
            Html(ServiceTemplate { c, service: card, description_html }.render().unwrap_or_default()).into_response()
        }
        None => not_found(c),
    }
}

#[derive(Template)]
#[template(path = "service.html")]
pub struct ServiceTemplate {
    pub c: Chrome,
    pub service: ServiceCard,
    pub description_html: String,
}

#[derive(Template)]
#[template(path = "contact.html")]
pub struct ContactTemplate {
    pub c: Chrome,
    pub sent: bool,
    pub error: String,
}

#[derive(serde::Deserialize)]
pub struct ContactForm {
    pub name: String,
    pub email: String,
    pub phone: String,
    pub message: String,
    pub company: String,
}

pub async fn contact_get(State(state): State<AppState>, raw: axum::extract::RawQuery) -> Response {
    let c = chrome(&state).await;
    let sent = raw.0.map(|q| q.contains("sent=1")).unwrap_or(false);
    Html(ContactTemplate { c, sent, error: String::new() }.render().unwrap_or_default()).into_response()
}

pub async fn contact_post(State(state): State<AppState>, Form(form): Form<ContactForm>) -> Response {
    match validate::validate(&form.name, &form.email, &form.phone, &form.message, &form.company) {
        Err(msg) => {
            let c = chrome(&state).await;
            let html = ContactTemplate { c, sent: false, error: msg }.render().unwrap_or_default();
            (StatusCode::UNPROCESSABLE_ENTITY, Html(html)).into_response()
        }
        Ok(input) if input.spam => Redirect::to("/kontakt?sent=1").into_response(),
        Ok(input) => {
            let doc = serde_json::json!({
                "name": input.name,
                "email": input.email,
                "phone": input.phone,
                "message": input.message,
            });
            match state.cms.create_inquiry(&doc).await {
                Ok(()) => Redirect::to("/kontakt?sent=1").into_response(),
                Err(e) => {
                    eprintln!("inquiry persist failed: {e}");
                    let c = chrome(&state).await;
                    let html = ContactTemplate {
                        c,
                        sent: false,
                        error: "Ihre Nachricht konnte gerade nicht gespeichert werden. Bitte versuchen Sie es später erneut.".into(),
                    }
                    .render()
                    .unwrap_or_default();
                    (StatusCode::SERVICE_UNAVAILABLE, Html(html)).into_response()
                }
            }
        }
    }
}

#[derive(Template)]
#[template(path = "404.html")]
pub struct NotFoundTemplate {
    pub c: Chrome,
}

fn not_found(c: Chrome) -> Response {
    (StatusCode::NOT_FOUND, Html(NotFoundTemplate { c }.render().unwrap_or_default())).into_response()
}
