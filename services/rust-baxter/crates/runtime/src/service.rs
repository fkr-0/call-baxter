use std::path::{Path, PathBuf};
use std::time::Duration;

use rust_baxter_scheduler::{
    RetentionPolicy, RetentionPruneResult, RunResult, Scheduler, SchedulerError,
};
use tokio::sync::watch;
use uuid::Uuid;

use crate::{
    EventBusAdapter, Result, RuntimeError, SchedulerProjection, SchedulerWriterGuard,
    SqliteSchedulerStore, SystemClock,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TickReport {
    pub retention: Option<RetentionPruneResult>,
    pub runs: Vec<RunResult>,
}

#[derive(Clone)]
pub struct SchedulerRuntime<E: EventBusAdapter> {
    database_path: PathBuf,
    eventbus: E,
    tick_interval: Duration,
}

impl<E: EventBusAdapter> SchedulerRuntime<E> {
    pub fn new(
        database_path: impl Into<PathBuf>,
        eventbus: E,
        tick_interval: Duration,
    ) -> Result<Self> {
        if tick_interval.is_zero() {
            return Err(RuntimeError::SchedulerConfig(
                "scheduler tick interval must be positive".into(),
            ));
        }
        Ok(Self {
            database_path: database_path.into(),
            eventbus,
            tick_interval,
        })
    }

    pub fn database_path(&self) -> &Path {
        &self.database_path
    }

    pub fn preflight(&self) -> Result<SchedulerProjection> {
        let projection = self.eventbus.fetch_scheduler_projection()?;
        projection.validate_for_rust()?;
        // Writable open is intentionally performed before lock acquisition so a schema problem does
        // not briefly disrupt a still-running Python scheduler during operator diagnosis.
        let _store = SqliteSchedulerStore::open(&self.database_path)?;
        Ok(projection)
    }

    pub fn run_tick(&self) -> Result<TickReport> {
        let _writer_guard = SchedulerWriterGuard::acquire(&self.database_path)?;
        self.run_tick_with_writer()
    }

    fn run_tick_with_writer(&self) -> Result<TickReport> {
        let projection = self.eventbus.fetch_scheduler_projection()?;
        projection.validate_for_rust()?;

        let mut store = SqliteSchedulerStore::open(&self.database_path)?;
        let clock = SystemClock;
        store.sync_schedules(
            &projection.schedules,
            rust_baxter_scheduler::Clock::now(&clock),
        )?;
        let schedule_names = store.enabled_schedule_names()?;
        let retention_policy = retention_policy(&projection)?;
        let mut scheduler = Scheduler::new(store, clock);
        let retention =
            map_scheduler_result(scheduler.run_retention_cleanup(&retention_policy, false))?;

        let mut runs = Vec::new();
        for name in schedule_names {
            let owner_token = format!("rust:{}:{}", std::process::id(), Uuid::new_v4().simple());
            let Some(claim) = map_scheduler_result(scheduler.try_claim(&name, owner_token))? else {
                continue;
            };
            let poller_config = scheduler.storage().poller_config(&name)?;
            let database_path = self.database_path.clone();
            let renewal_claim = claim.lease.clone();
            let eventbus = self.eventbus.clone();
            let poller = claim.poller.clone();
            let result = map_scheduler_result(scheduler.execute_claimed_with_heartbeat(
                &claim,
                move || SqliteSchedulerStore::renew_claim_once(&database_path, &renewal_claim),
                || eventbus.run_poller(&poller, &poller_config),
            ))?;
            runs.push(result);
        }

        Ok(TickReport { retention, runs })
    }

    /// Run serial scheduler ticks until shutdown.
    ///
    /// The OS writer fence is held for the complete daemon lifetime. Each blocking SQLite/HTTP tick
    /// runs on Tokio's blocking pool, leaving signal handling and timers on the async runtime. A
    /// transient tick failure is logged and retried on the next cadence; an authority mismatch is
    /// terminal so the writer fence is released and Python can take ownership after reconfiguration.
    pub async fn run(self, mut shutdown: watch::Receiver<bool>) -> Result<()> {
        let preflight_runtime = self.clone();
        tokio::task::spawn_blocking(move || preflight_runtime.preflight())
            .await
            .map_err(|error| RuntimeError::Join(error.to_string()))??;
        let _writer_guard = SchedulerWriterGuard::acquire(&self.database_path)?;

        loop {
            if *shutdown.borrow() {
                return Ok(());
            }

            let tick_runtime = self.clone();
            let tick = tokio::task::spawn_blocking(move || tick_runtime.run_tick_with_writer())
                .await
                .map_err(|error| RuntimeError::Join(error.to_string()))?;
            if let Err(error) = tick {
                if error.is_writer_mismatch() {
                    return Err(error);
                }
                eprintln!("rust-baxter scheduler tick failed: {error}");
            }

            tokio::select! {
                changed = shutdown.changed() => {
                    if changed.is_err() || *shutdown.borrow() {
                        return Ok(());
                    }
                }
                _ = tokio::time::sleep(self.tick_interval) => {}
            }
        }
    }
}

fn retention_policy(projection: &SchedulerProjection) -> Result<RetentionPolicy> {
    RetentionPolicy::new(
        projection.retention.enabled,
        Duration::from_secs(projection.retention.cleanup_interval_seconds),
        projection.retention.events_days,
        projection.retention.actions_days,
    )
    .map_err(|error| RuntimeError::SchedulerConfig(error.to_string()))
}

fn map_scheduler_result<T>(
    result: std::result::Result<T, SchedulerError<RuntimeError>>,
) -> Result<T> {
    match result {
        Ok(value) => Ok(value),
        Err(SchedulerError::Storage(error)) => Err(error),
        Err(SchedulerError::Config(error)) => Err(RuntimeError::SchedulerConfig(error.to_string())),
    }
}
