use std::collections::BTreeMap;
use std::error::Error;
use std::sync::Arc;

use serde_json::{Map, Value};

/// One normalized configured schedule.
#[derive(Clone, Debug, PartialEq)]
pub struct ScheduleSpec {
    pub name: String,
    pub poller: String,
    pub interval_seconds: u64,
    pub enabled: bool,
    pub config: Map<String, Value>,
}

impl ScheduleSpec {
    pub fn new(
        name: impl Into<String>,
        poller: impl Into<String>,
        interval_seconds: u64,
        enabled: bool,
        config: Map<String, Value>,
    ) -> Self {
        Self {
            name: name.into(),
            poller: poller.into(),
            interval_seconds,
            enabled,
            config,
        }
    }
}

/// Immutable, deterministic configured-schedule projection.
///
/// Python's SQLite sync processes duplicate names in list order with `ON CONFLICT ... UPDATE`, so
/// the final occurrence wins. This snapshot normalizes the same way and stores names lexically.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ScheduleConfigSnapshot {
    schedules: Arc<[ScheduleSpec]>,
}

impl ScheduleConfigSnapshot {
    pub(crate) fn normalize(schedules: Vec<ScheduleSpec>) -> Self {
        let mut by_name = BTreeMap::new();
        for schedule in schedules {
            by_name.insert(schedule.name.clone(), schedule);
        }
        Self {
            schedules: by_name.into_values().collect::<Vec<_>>().into(),
        }
    }

    pub fn schedules(&self) -> &[ScheduleSpec] {
        &self.schedules
    }

    pub fn is_empty(&self) -> bool {
        self.schedules.is_empty()
    }
}

/// Pure plan prepared before any schedule persistence effect is attempted.
///
/// The desired projection is complete replacement state. A durable adapter must apply the same
/// semantic transaction as Python `Database.sync_schedules`: upsert every desired row and disable
/// every durable row whose name is absent from `desired`.
#[derive(Clone, Debug, PartialEq)]
pub struct ScheduleReconcilePlan {
    desired: ScheduleConfigSnapshot,
}

impl ScheduleReconcilePlan {
    pub(crate) fn new(desired: ScheduleConfigSnapshot) -> Self {
        Self { desired }
    }

    pub fn desired(&self) -> &ScheduleConfigSnapshot {
        &self.desired
    }
}

/// Side-effect boundary for schedule reconciliation.
///
/// Implementations that write durable state must be all-or-nothing: returning `Err` means no part
/// of the plan was committed. This crate intentionally provides no SQLite implementation; Rust is
/// not granted a second durable-writer role by this API.
pub trait ScheduleReconcileEffect {
    type Error: Error + Send + Sync + 'static;

    fn apply(&mut self, plan: &ScheduleReconcilePlan) -> Result<(), Self::Error>;
}
