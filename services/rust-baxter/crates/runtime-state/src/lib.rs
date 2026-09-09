#![forbid(unsafe_code)]

//! Process-local atomic runtime snapshot coordination for Rust Baxter.
//!
//! This crate is deliberately library-only. It does not parse configuration files, spawn plugin
//! processes, poll the filesystem, expose HTTP, or write durable Call Baxter state. Callers prepare
//! already-normalized replacement data, this crate validates the complete Rust-owned snapshot,
//! prepares a schedule-reconciliation plan, and only publishes after a caller-owned reconciliation
//! effect succeeds atomically.

mod file_signature;
mod schedule;
mod state;

pub use file_signature::{ConfigFileChange, FileSignature, classify_config_file_change};
pub use schedule::{
    ScheduleConfigSnapshot, ScheduleReconcileEffect, ScheduleReconcilePlan, ScheduleSpec,
};
pub use state::{
    CapabilityRegistrySnapshot, CommitError, NormalizedConfigIdentity, PluginCapability,
    PrepareError, PreparedRuntimeCandidate, ReloadCoordinator, RuleSnapshot, RuntimeCandidate,
    RuntimeSnapshot,
};
