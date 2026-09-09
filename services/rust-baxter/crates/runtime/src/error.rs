use std::path::PathBuf;

use thiserror::Error;

#[derive(Debug, Error)]
pub enum RuntimeError {
    #[error(transparent)]
    Io(#[from] std::io::Error),
    #[error(transparent)]
    Sqlite(#[from] rusqlite::Error),
    #[error(transparent)]
    Store(#[from] call_baxter_store::StoreError),
    #[error(transparent)]
    Http(#[from] reqwest::Error),
    #[error(transparent)]
    Json(#[from] serde_json::Error),
    #[error(transparent)]
    Timestamp(#[from] chrono::ParseError),
    #[error("database path has no file name: {0:?}")]
    InvalidDatabasePath(PathBuf),
    #[error("required scheduler table is missing: {0}")]
    MissingSchedulerTable(&'static str),
    #[error("scheduler writer lock is already held: {0:?}")]
    SchedulerWriterConflict(PathBuf),
    #[error("scheduler projection rejected: {0}")]
    Projection(String),
    #[error("Python control plane advertises scheduler writer {actual:?}; Rust requires \"rust\"")]
    SchedulerWriterMismatch { actual: String },
    #[error("EventBus request failed: {0}")]
    EventBus(String),
    #[error("invalid scheduler configuration: {0}")]
    SchedulerConfig(String),
    #[error("scheduler task join failed: {0}")]
    Join(String),
    #[error("missing or invalid runtime environment: {0}")]
    Environment(String),
}

impl RuntimeError {
    pub fn is_writer_mismatch(&self) -> bool {
        matches!(self, Self::SchedulerWriterMismatch { .. })
    }
}

pub type Result<T> = std::result::Result<T, RuntimeError>;
