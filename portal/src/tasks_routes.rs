//! Team-tasks HTTP surface ("Aufgaben"): list/create/patch/delete plus
//! the assignee dropdown, with the author/assignee/admin permission rules
//! and the SSE recipient computation. Split verbatim from main.rs; the
//! store/model itself lives in `tasks.rs`.

use axum::{
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Json},
};
use serde::{self, Deserialize};
use std::sync::Arc;

use crate::auth::{forbidden, is_admin};
use crate::config::AppConfig;
use crate::{events, session, tasks};

#[derive(Deserialize)]
pub(crate) struct TasksListQuery {
    #[serde(default)]
    filter: Option<String>,
    #[serde(default)]
    since: Option<u64>,
}

pub(crate) fn task_json(t: &tasks::Task) -> serde_json::Value {
    serde_json::to_value(t).unwrap_or(serde_json::Value::Null)
}

/// Authors and assignees are identified by email in the store, while the auth
/// layer supplies the OIDC `sub`. Both are listed so the SSE viewer filter
/// (which checks sub, email and display name) reaches every real recipient;
/// the acting user's `sub` is included so they always see their own write.
pub(crate) fn recipients_for_task(t: &tasks::Task, actor_sub: &str) -> Vec<String> {
    let mut ids = vec![actor_sub.to_string(), t.author.clone(), t.assignee.clone()];
    ids.retain(|id| !id.trim().is_empty());
    ids.dedup();
    ids
}

/// A patch can reassign a task away from someone. That previous assignee must
/// still receive `task.updated` — otherwise, with polling paused by a healthy
/// SSE stream, their UI keeps showing the old assignment indefinitely.
pub(crate) fn recipients_for_task_update(
    old: &tasks::Task,
    new: &tasks::Task,
    actor_sub: &str,
) -> Vec<String> {
    let mut ids = recipients_for_task(old, actor_sub);
    for id in recipients_for_task(new, actor_sub) {
        if !ids.contains(&id) {
            ids.push(id);
        }
    }
    ids
}

pub(crate) fn bad_request(msg: String) -> axum::response::Response {
    (
        StatusCode::BAD_REQUEST,
        Json(serde_json::json!({ "error": msg })),
    )
        .into_response()
}

pub(crate) fn forbidden_tasks() -> axum::response::Response {
    (
        StatusCode::FORBIDDEN,
        Json(serde_json::json!({ "error": "nur Zuständiger oder Autor darf Aufgaben abschließen oder löschen" })),
    )
        .into_response()
}

pub(crate) async fn handle_tasks_list(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Query(q): axum::extract::Query<TasksListQuery>,
) -> impl IntoResponse {
    let me = vec![session.email.clone(), session.name.clone()];
    let all = match q.since {
        Some(since) => config.task_store.list_since(since),
        None => config.task_store.list(),
    };
    let filtered = tasks::apply_filter(&all, q.filter.as_deref().unwrap_or("all"), &me);
    Json(serde_json::json!({
        "tasks": filtered,
        "latest": config.task_store.latest_id(),
    }))
}

pub(crate) async fn handle_tasks_create(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    Json(input): Json<tasks::TaskCreate>,
) -> impl IntoResponse {
    // Author is stamped from the session — never client-supplied.
    let author = if session.email.trim().is_empty() {
        session.name.clone()
    } else {
        session.email.clone()
    };
    match config.task_store.create(input, author) {
        Ok(t) => {
            let _ = config
                .event_bus
                .publish(&events::Event::new(
                    "task.created",
                    &session.sub,
                    &config.opensme_domain,
                    events::Visibility::Recipients(recipients_for_task(&t, &session.sub)),
                    serde_json::json!({ "task": task_json(&t) }),
                ))
                .await;
            (StatusCode::CREATED, Json(task_json(&t))).into_response()
        }
        Err(e) => bad_request(e),
    }
}

pub(crate) async fn handle_tasks_patch(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Path(id): axum::extract::Path<u64>,
    Json(patch): Json<tasks::TaskPatch>,
) -> impl IntoResponse {
    use axum::response::IntoResponse;
    let Some(task) = config.task_store.get(id) else {
        return (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({ "error": "Aufgabe nicht gefunden" })),
        )
            .into_response();
    };
    // Completion/deletion and reassignment are restricted to author,
    // assignee, or an operator admin. Anyone may edit title/description/
    // due/priority but not steal ownership to bypass the completion rule.
    if patch.assignee.is_some()
        && !tasks::may_complete(&session.email, &session.name, &task)
        && !is_admin(&config, &session)
    {
        return forbidden("nur Autor oder Zuständiger darf Aufgaben umverteilen");
    }
    if patch.status.is_some()
        && !tasks::may_complete(&session.email, &session.name, &task)
        && !is_admin(&config, &session)
    {
        return forbidden_tasks();
    }
    match config.task_store.patch(id, patch) {
        Ok(t) => {
            let _ = config
                .event_bus
                .publish(&events::Event::new(
                    "task.updated",
                    &session.sub,
                    &config.opensme_domain,
                    events::Visibility::Recipients(recipients_for_task_update(
                        &task,
                        &t,
                        &session.sub,
                    )),
                    serde_json::json!({ "task": task_json(&t) }),
                ))
                .await;
            Json(task_json(&t)).into_response()
        }
        Err(tasks::PatchError::NotFound) => (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({ "error": "Aufgabe nicht gefunden" })),
        )
            .into_response(),
        Err(tasks::PatchError::Invalid(e)) => bad_request(e),
    }
}

pub(crate) async fn handle_tasks_delete(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
    axum::extract::Path(id): axum::extract::Path<u64>,
) -> impl IntoResponse {
    use axum::response::IntoResponse;
    let Some(task) = config.task_store.get(id) else {
        return (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({ "error": "Aufgabe nicht gefunden" })),
        )
            .into_response();
    };
    if !tasks::may_complete(&session.email, &session.name, &task) && !is_admin(&config, &session) {
        return forbidden_tasks();
    }
    if config.task_store.delete(id) {
        let _ = config
            .event_bus
            .publish(&events::Event::new(
                "task.deleted",
                &session.sub,
                &config.opensme_domain,
                events::Visibility::Recipients(recipients_for_task(&task, &session.sub)),
                serde_json::json!({ "id": id, "task": task_json(&task) }),
            ))
            .await;
        (StatusCode::NO_CONTENT, "").into_response()
    } else {
        (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({ "error": "Aufgabe nicht gefunden" })),
        )
            .into_response()
    }
}

/// Known team members for the assignee dropdown: note authors + task
/// authors/assignees, distinct and sorted. No IdM call.
pub(crate) async fn handle_tasks_users(
    State(config): State<Arc<AppConfig>>,
    axum::extract::Extension(session): axum::extract::Extension<session::Session>,
) -> impl IntoResponse {
    let note_authors: Vec<String> = config
        .intercom_store
        .list()
        .iter()
        .filter_map(|m| m.author.clone())
        .collect();
    let mut users = tasks::users_from(&config.task_store.list(), &note_authors);
    for me in [session.email.trim(), session.name.trim()] {
        if !me.is_empty() && !users.iter().any(|u| u.eq_ignore_ascii_case(me)) {
            users.push(me.to_string());
        }
    }
    users.sort();
    Json(serde_json::json!({ "users": users }))
}
