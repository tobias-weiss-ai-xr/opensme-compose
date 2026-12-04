//! Same-origin AI chat proxy (OpenAI-compatible upstream, mounted only
//! when AI_API_URL is set). Split verbatim from main.rs.

use axum::{
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Json},
};
use serde::{self, Deserialize};
use std::sync::Arc;

use crate::config::AppConfig;

#[derive(Deserialize)]
pub(crate) struct AiChatRequest {
    question: String,
}

#[derive(Deserialize)]
pub(crate) struct ChatChoiceMessage {
    content: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct ChatChoice {
    message: Option<ChatChoiceMessage>,
}

#[derive(Deserialize)]
pub(crate) struct ChatResponse {
    choices: Vec<ChatChoice>,
}

/// Same-origin proxy to the operator-configured OpenAI-compatible endpoint.
/// Only mounted when AI_API_URL is set (card and endpoint stay hidden
/// otherwise). Stateless by design: one question in, one answer out.
pub(crate) async fn handle_ai_chat(
    State(config): State<Arc<AppConfig>>,
    Json(req): Json<AiChatRequest>,
) -> impl IntoResponse {
    let Some(ai) = config.ai.as_ref() else {
        return (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({
                "error": "AI integration not configured"
            })),
        );
    };

    let question = req.question.trim().to_string();
    if question.is_empty() || question.len() > 4000 {
        return (
            StatusCode::BAD_REQUEST,
            Json(serde_json::json!({ "error": "question must be 1-4000 chars" })),
        );
    }

    let url = format!("{}/v1/chat/completions", ai.api_url.trim_end_matches('/'));
    let mut builder = config.ai_client.post(&url).json(&serde_json::json!({
        "model": ai.model,
        "messages": [{ "role": "user", "content": question }],
        "max_tokens": 512,
    }));
    if let Some(key) = ai.api_key.as_deref().filter(|k| !k.is_empty()) {
        builder = builder.bearer_auth(key);
    }

    match builder.send().await {
        Ok(resp) if resp.status().is_success() => match resp.json::<ChatResponse>().await {
            Ok(body) => {
                let answer = body
                    .choices
                    .first()
                    .and_then(|c| c.message.as_ref())
                    .and_then(|m| m.content.clone())
                    .unwrap_or_default();
                (
                    StatusCode::OK,
                    Json(serde_json::json!({ "answer": answer })),
                )
            }
            Err(e) => (
                StatusCode::BAD_GATEWAY,
                Json(serde_json::json!({ "error": format!("upstream decode error: {e}") })),
            ),
        },
        Ok(resp) => (
            StatusCode::BAD_GATEWAY,
            Json(serde_json::json!({
                "error": format!("upstream returned {}", resp.status())
            })),
        ),
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Json(serde_json::json!({ "error": format!("upstream unreachable: {e}") })),
        ),
    }
}
