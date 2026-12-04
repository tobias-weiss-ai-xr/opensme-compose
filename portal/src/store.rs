//! Storage glue: the JSON-persisted stores (intercom notes, team tasks,
//! polls) and their env-driven wiring (data paths, attachment dirs,
//! feature flags). Split verbatim from main.rs.

use std::path::PathBuf;
use std::sync::Arc;

use crate::{cloud, intercom, polls, tasks};

/// Team-notes persistence layout: INTERCOM_DATA_PATH holds the JSON store,
/// picked-file uploads live in "attachments/" next to it.
pub(crate) fn intercom_store_from_env() -> intercom::IntercomStore {
    match std::env::var("INTERCOM_DATA_PATH") {
        Ok(path) if !path.trim().is_empty() => {
            let path = PathBuf::from(path.trim());
            let dir = path.parent().map(|p| p.to_path_buf()).unwrap_or_default();
            let attachments = dir.join("attachments");
            if let Err(e) = std::fs::create_dir_all(&attachments) {
                // Usually a volume ownership problem (portal runs as uid 1000);
                // notes still work, picked-file uploads will 400 until fixed.
                tracing::warn!(%e, dir = %attachments.display(), "cannot create intercom attachments dir — file picker uploads will fail");
            }
            intercom::IntercomStore::open(Some(path), Some(attachments))
        }
        _ => intercom::IntercomStore::default(),
    }
}

/// Team-tasks persistence: TASKS_DATA_PATH holds the JSON store; the cap
/// comes from TASKS_MAX_TASKS (clamped 10..=MAX_TASKS, default MAX_TASKS).
pub(crate) fn tasks_store_from_env() -> tasks::TaskStore {
    let max = std::env::var(tasks::ENV_MAX_TASKS)
        .ok()
        .and_then(|v| v.trim().parse::<usize>().ok())
        .map(|n| n.clamp(10, tasks::MAX_TASKS))
        .unwrap_or(tasks::MAX_TASKS);
    match std::env::var(tasks::ENV_DATA_PATH) {
        Ok(path) if !path.trim().is_empty() => {
            tasks::TaskStore::open(Some(PathBuf::from(path.trim())), max)
        }
        _ => tasks::TaskStore::open(None, max),
    }
}

pub(crate) fn polls_store_from_env(http: &reqwest::Client) -> Option<Arc<polls::PollStore>> {
    let enabled = std::env::var("POLLS_ENABLED")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false);
    if !enabled {
        return None;
    }
    let path = std::env::var("POLLS_DATA_PATH")
        .ok()
        .map(|p| p.trim().to_string())
        .filter(|p| !p.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/data/polls.json"));
    let dir = path.parent().map(|p| p.to_path_buf()).unwrap_or_default();
    let attachments = dir.join("attachments");
    if let Err(e) = std::fs::create_dir_all(&attachments) {
        tracing::warn!(%e, dir = %attachments.display(), "cannot create polls attachments dir — local uploads will fail");
    }
    // Cloud uploads ride the same wired client as the rest of the portal
    // (timeout, no redirects, egress proxy with internal-host bypass).
    let cloud = cloud::CloudFiles::from_env().map(|c| c.with_client(http.clone()));
    tracing::info!(cloud = cloud.is_some(), "polls feature enabled");
    Some(Arc::new(polls::PollStore::open(
        Some(path),
        Some(attachments),
        cloud,
    )))
}
