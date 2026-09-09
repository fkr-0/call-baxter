//! Production scheduler integration for Rust Baxter.
//!
//! This crate owns only the scheduler durability domain during the first production cutover:
//! schedule reconciliation, schedule claims, scheduler backoff state, and retention cadence. Python
//! remains the EventBus/rule/action authority and is called through a one-shot HTTP adapter. The
//! shared scheduler writer lock prevents Python and Rust from becoming peer scheduler writers.

mod error;
mod eventbus;
mod service;
mod sqlite;
mod writer_lock;

pub use error::{Result, RuntimeError};
pub use eventbus::{
    DesiredSchedule, EventBusAdapter, HttpEventBusAdapter, RUST_SCHEDULER_CUTOVER_ACK,
    RetentionProjection, SCHEDULER_PROJECTION_SCHEMA, SchedulerProjection,
};
pub use service::{SchedulerRuntime, TickReport};
pub use sqlite::{SqliteSchedulerStore, SystemClock};
pub use writer_lock::{SchedulerWriterGuard, scheduler_writer_lock_path};
