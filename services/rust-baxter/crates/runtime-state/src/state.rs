use std::collections::BTreeSet;
use std::error::Error;
use std::sync::{Arc, Mutex, RwLock};

use rust_baxter_core::RuleSpec;
use rust_baxter_plugin_protocol::{CapabilityManifest, ValidateProtocol};
use thiserror::Error;

use crate::schedule::{
    ScheduleConfigSnapshot, ScheduleReconcileEffect, ScheduleReconcilePlan, ScheduleSpec,
};

/// Stable identity of an already-normalized runtime configuration.
///
/// The digest is supplied by the normalization/loading layer because this crate deliberately does
/// not parse YAML, expand environment variables, or inspect secrets. Preparation requires lowercase
/// 64-character SHA-256 hex form.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NormalizedConfigIdentity {
    resolved_path: Option<String>,
    normalized_sha256: String,
}

impl NormalizedConfigIdentity {
    pub fn new(resolved_path: Option<String>, normalized_sha256: impl Into<String>) -> Self {
        Self {
            resolved_path,
            normalized_sha256: normalized_sha256.into(),
        }
    }

    pub fn resolved_path(&self) -> Option<&str> {
        self.resolved_path.as_deref()
    }

    pub fn normalized_sha256(&self) -> &str {
        &self.normalized_sha256
    }
}

/// One validated external-helper capability manifest plus its pinned manifest digest.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PluginCapability {
    manifest_digest: String,
    manifest: CapabilityManifest,
}

impl PluginCapability {
    pub fn new(manifest_digest: impl Into<String>, manifest: CapabilityManifest) -> Self {
        Self {
            manifest_digest: manifest_digest.into(),
            manifest,
        }
    }

    pub fn manifest_digest(&self) -> &str {
        &self.manifest_digest
    }

    pub fn manifest(&self) -> &CapabilityManifest {
        &self.manifest
    }
}

/// Immutable plugin/capability registry from one published revision.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CapabilityRegistrySnapshot {
    plugins: Arc<[PluginCapability]>,
}

impl CapabilityRegistrySnapshot {
    fn new(plugins: Vec<PluginCapability>) -> Self {
        Self {
            plugins: plugins.into(),
        }
    }

    pub fn plugins(&self) -> &[PluginCapability] {
        &self.plugins
    }
}

/// Immutable normalized rule projection from one published revision.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct RuleSnapshot {
    rules: Arc<[RuleSpec]>,
}

impl RuleSnapshot {
    fn new(rules: Vec<RuleSpec>) -> Self {
        Self {
            rules: rules.into(),
        }
    }

    pub fn rules(&self) -> &[RuleSpec] {
        &self.rules
    }
}

/// Raw replacement data. It is never visible through readers until preparation and commit succeed.
#[derive(Clone, Debug)]
pub struct RuntimeCandidate {
    pub config: NormalizedConfigIdentity,
    pub plugins: Vec<PluginCapability>,
    pub rules: Vec<RuleSpec>,
    pub schedules: Vec<ScheduleSpec>,
}

/// One immutable published runtime revision.
#[derive(Clone, Debug, PartialEq)]
pub struct RuntimeSnapshot {
    revision: u64,
    config: NormalizedConfigIdentity,
    registry: CapabilityRegistrySnapshot,
    rules: RuleSnapshot,
    schedules: ScheduleConfigSnapshot,
}

impl RuntimeSnapshot {
    pub fn revision(&self) -> u64 {
        self.revision
    }

    pub fn config(&self) -> &NormalizedConfigIdentity {
        &self.config
    }

    pub fn registry(&self) -> &CapabilityRegistrySnapshot {
        &self.registry
    }

    pub fn rules(&self) -> &RuleSnapshot {
        &self.rules
    }

    pub fn schedules(&self) -> &ScheduleConfigSnapshot {
        &self.schedules
    }
}

#[derive(Debug)]
struct SnapshotContents {
    config: NormalizedConfigIdentity,
    registry: CapabilityRegistrySnapshot,
    rules: RuleSnapshot,
    schedules: ScheduleConfigSnapshot,
}

/// Fully validated replacement plus its pure schedule-reconciliation plan.
///
/// Fields are private so callers cannot manufacture a prepared value or publish it directly.
#[derive(Debug)]
pub struct PreparedRuntimeCandidate {
    base_revision: u64,
    contents: SnapshotContents,
    schedule_plan: ScheduleReconcilePlan,
}

impl PreparedRuntimeCandidate {
    pub fn base_revision(&self) -> u64 {
        self.base_revision
    }

    pub fn schedule_plan(&self) -> &ScheduleReconcilePlan {
        &self.schedule_plan
    }
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum PrepareError {
    #[error("normalized config identity must be a lowercase 64-character SHA-256 digest")]
    InvalidConfigIdentity,
    #[error("plugin {helper_name:?} has an invalid manifest digest")]
    InvalidManifestDigest { helper_name: String },
    #[error("plugin manifest {helper_name:?} is invalid: {reason}")]
    InvalidPluginManifest { helper_name: String, reason: String },
    #[error("duplicate plugin helper name: {0}")]
    DuplicatePlugin(String),
    #[error("duplicate {kind} capability name across plugins: {name}")]
    DuplicateCapability { kind: &'static str, name: String },
    #[error("invalid rule {rule_id:?}: {message}")]
    InvalidRule { rule_id: String, message: String },
    #[error("duplicate rule id: {0}")]
    DuplicateRule(String),
    #[error("rule variables are not yet supported by the Rust core: {0}")]
    UnsupportedRuleVariables(String),
    #[error("schedule name must contain at least one character")]
    EmptyScheduleName,
    #[error("schedule {schedule_name:?} poller must contain at least one character")]
    EmptySchedulePoller { schedule_name: String },
    #[error("schedule {schedule_name:?} interval_seconds must be greater than zero")]
    InvalidScheduleInterval { schedule_name: String },
}

#[derive(Debug, Error)]
pub enum CommitError<E>
where
    E: Error + Send + Sync + 'static,
{
    #[error(
        "prepared runtime is stale: based on revision {prepared_revision}, current revision is {current_revision}"
    )]
    StaleCandidate {
        prepared_revision: u64,
        current_revision: u64,
    },
    #[error("runtime revision overflow at {current_revision}")]
    RevisionOverflow { current_revision: u64 },
    #[error("schedule reconciliation failed: {0}")]
    ScheduleReconcile(#[source] E),
}

/// Process-local coordinator for immutable runtime revisions.
///
/// Readers take one short read lock only to clone the published `Arc`; registry, rules, config, and
/// schedules are therefore always from one revision. A distinct commit mutex serializes stale-check,
/// schedule reconciliation, and publication, while readers continue to observe the old snapshot
/// during preparation and reconciliation.
#[derive(Debug)]
pub struct ReloadCoordinator {
    published: RwLock<Arc<RuntimeSnapshot>>,
    commit_gate: Mutex<()>,
}

impl ReloadCoordinator {
    /// Validate and publish initial process state at revision zero.
    ///
    /// Initial durable schedule bootstrap is intentionally outside this reload coordinator.
    pub fn new(initial: RuntimeCandidate) -> Result<Self, PrepareError> {
        let contents = validate_candidate(initial)?;
        let snapshot = Arc::new(snapshot_from_contents(0, contents));
        Ok(Self {
            published: RwLock::new(snapshot),
            commit_gate: Mutex::new(()),
        })
    }

    /// Obtain one immutable coherent runtime revision.
    pub fn snapshot(&self) -> Arc<RuntimeSnapshot> {
        self.published
            .read()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .clone()
    }

    /// Validate a complete replacement and prepare its pure schedule plan without publishing it.
    pub fn prepare_reload(
        &self,
        replacement: RuntimeCandidate,
    ) -> Result<PreparedRuntimeCandidate, PrepareError> {
        let base_revision = self.snapshot().revision();
        let contents = validate_candidate(replacement)?;
        let schedule_plan = ScheduleReconcilePlan::new(contents.schedules.clone());
        Ok(PreparedRuntimeCandidate {
            base_revision,
            contents,
            schedule_plan,
        })
    }

    /// Reconcile schedules first, then atomically publish exactly one complete snapshot.
    ///
    /// Any preparation error occurs before this method can be called. A stale prepared candidate,
    /// revision overflow, or reconciliation failure leaves the previously published `Arc` intact.
    /// Every successful call increments the process-local revision exactly once even when the
    /// replacement is semantically equal to the current snapshot.
    pub fn commit<E>(
        &self,
        prepared: PreparedRuntimeCandidate,
        effect: &mut E,
    ) -> Result<Arc<RuntimeSnapshot>, CommitError<E::Error>>
    where
        E: ScheduleReconcileEffect,
    {
        let _commit = self
            .commit_gate
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let current = self.snapshot();
        if current.revision() != prepared.base_revision {
            return Err(CommitError::StaleCandidate {
                prepared_revision: prepared.base_revision,
                current_revision: current.revision(),
            });
        }
        let next_revision =
            current
                .revision()
                .checked_add(1)
                .ok_or(CommitError::RevisionOverflow {
                    current_revision: current.revision(),
                })?;

        effect
            .apply(&prepared.schedule_plan)
            .map_err(CommitError::ScheduleReconcile)?;

        let next = Arc::new(snapshot_from_contents(next_revision, prepared.contents));
        *self
            .published
            .write()
            .unwrap_or_else(|poisoned| poisoned.into_inner()) = Arc::clone(&next);
        Ok(next)
    }
}

fn snapshot_from_contents(revision: u64, contents: SnapshotContents) -> RuntimeSnapshot {
    RuntimeSnapshot {
        revision,
        config: contents.config,
        registry: contents.registry,
        rules: contents.rules,
        schedules: contents.schedules,
    }
}

fn validate_candidate(candidate: RuntimeCandidate) -> Result<SnapshotContents, PrepareError> {
    if !is_lower_sha256(candidate.config.normalized_sha256()) {
        return Err(PrepareError::InvalidConfigIdentity);
    }
    validate_registry(&candidate.plugins)?;
    validate_rules(&candidate.rules)?;
    validate_schedules(&candidate.schedules)?;

    Ok(SnapshotContents {
        config: candidate.config,
        registry: CapabilityRegistrySnapshot::new(candidate.plugins),
        rules: RuleSnapshot::new(candidate.rules),
        schedules: ScheduleConfigSnapshot::normalize(candidate.schedules),
    })
}

fn validate_registry(plugins: &[PluginCapability]) -> Result<(), PrepareError> {
    let mut helpers = BTreeSet::new();
    let mut ingress = BTreeSet::new();
    let mut pollers = BTreeSet::new();
    let mut actions = BTreeSet::new();

    for plugin in plugins {
        let helper_name = plugin.manifest.helper_name.clone();
        if !is_lower_sha256(plugin.manifest_digest()) {
            return Err(PrepareError::InvalidManifestDigest { helper_name });
        }
        plugin.manifest.validate_protocol().map_err(|error| {
            PrepareError::InvalidPluginManifest {
                helper_name: helper_name.clone(),
                reason: error.to_string(),
            }
        })?;
        if !helpers.insert(helper_name.clone()) {
            return Err(PrepareError::DuplicatePlugin(helper_name));
        }
        for capability in &plugin.manifest.ingress {
            if !ingress.insert(capability.name.clone()) {
                return Err(PrepareError::DuplicateCapability {
                    kind: "ingress",
                    name: capability.name.clone(),
                });
            }
        }
        for capability in &plugin.manifest.pollers {
            if !pollers.insert(capability.name.clone()) {
                return Err(PrepareError::DuplicateCapability {
                    kind: "poller",
                    name: capability.name.clone(),
                });
            }
        }
        for capability in &plugin.manifest.actions {
            if !actions.insert(capability.name.clone()) {
                return Err(PrepareError::DuplicateCapability {
                    kind: "action",
                    name: capability.name.clone(),
                });
            }
        }
    }
    Ok(())
}

fn validate_rules(rules: &[RuleSpec]) -> Result<(), PrepareError> {
    let mut ids = BTreeSet::new();
    for rule in rules {
        rule.validate_core_slice()
            .map_err(|message| PrepareError::InvalidRule {
                rule_id: rule.id.clone(),
                message,
            })?;
        if !ids.insert(rule.id.clone()) {
            return Err(PrepareError::DuplicateRule(rule.id.clone()));
        }
        if !rule.variables.is_empty() {
            return Err(PrepareError::UnsupportedRuleVariables(rule.id.clone()));
        }
    }
    Ok(())
}

fn validate_schedules(schedules: &[ScheduleSpec]) -> Result<(), PrepareError> {
    for schedule in schedules {
        if schedule.name.is_empty() {
            return Err(PrepareError::EmptyScheduleName);
        }
        if schedule.poller.is_empty() {
            return Err(PrepareError::EmptySchedulePoller {
                schedule_name: schedule.name.clone(),
            });
        }
        if schedule.interval_seconds == 0 {
            return Err(PrepareError::InvalidScheduleInterval {
                schedule_name: schedule.name.clone(),
            });
        }
    }
    Ok(())
}

fn is_lower_sha256(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}
