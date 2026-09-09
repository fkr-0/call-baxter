//! Pure scheduler lease semantics for the Rust Baxter parity program.
//!
//! This crate intentionally has no durable database writer, no subprocess executor, no async
//! scheduler loop, and no retry mechanism. The public storage port describes the atomic mutations
//! a later single-writer implementation must provide; this phase only supplies in-memory
//! implementations from tests.

use std::fmt;
use std::sync::{Arc, Mutex, mpsc};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

pub const LOST_LEASE_ERROR: &str = "schedule execution lease lost before completion";
const MIN_EXECUTION_LEASE: Duration = Duration::from_secs(1);
const DEFAULT_MIN_EXECUTION_LEASE: Duration = Duration::from_secs(300);
const MIN_HEARTBEAT: Duration = Duration::from_millis(50);
const DEFAULT_MAX_HEARTBEAT: Duration = Duration::from_secs(30);

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Timestamp(i64);

impl Timestamp {
    pub const fn from_unix_micros(micros: i64) -> Self {
        Self(micros)
    }

    pub const fn as_unix_micros(self) -> i64 {
        self.0
    }

    pub fn saturating_add(self, duration: Duration) -> Self {
        let micros = i128::try_from(duration.as_micros()).unwrap_or(i128::MAX);
        let value = i128::from(self.0).saturating_add(micros);
        Self(clamp_i128_to_i64(value))
    }

    fn elapsed_since(self, earlier: Self) -> Option<Duration> {
        let delta = i128::from(self.0) - i128::from(earlier.0);
        if delta < 0 {
            return None;
        }
        let micros = u64::try_from(delta).unwrap_or(u64::MAX);
        Some(Duration::from_micros(micros))
    }
}

fn lock_heartbeat_state(
    state: &Mutex<HeartbeatState>,
) -> std::sync::MutexGuard<'_, HeartbeatState> {
    state
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HeartbeatShutdown {
    pub state: HeartbeatState,
    pub joined: bool,
}

/// RAII heartbeat worker matching Python's synchronous-work lease maintenance boundary.
///
/// The worker sleeps interruptibly between renewals, treats `Ok(false)` as definitive lease loss,
/// preserves renewal errors as warnings, and clears a prior warning after a later successful tick.
/// Shutdown wakes an idle worker immediately and waits at most `max(1s, 2 * interval)` for a tick
/// already executing, matching Python's bounded join intent. A timed-out Rust thread is detached;
/// final ownership must still be proven by schedule finalization.
pub struct LeaseHeartbeat {
    stop_tx: Option<mpsc::Sender<()>>,
    state: Arc<Mutex<HeartbeatState>>,
    thread: Option<JoinHandle<()>>,
    join_timeout: Duration,
}

impl LeaseHeartbeat {
    pub fn try_start<E, F>(interval: Duration, mut renew: F) -> std::io::Result<Self>
    where
        E: fmt::Display + Send + 'static,
        F: FnMut() -> Result<bool, E> + Send + 'static,
    {
        let interval = interval.max(MIN_HEARTBEAT);
        let join_timeout = interval
            .checked_mul(2)
            .unwrap_or(Duration::MAX)
            .max(Duration::from_secs(1));
        let (stop_tx, stop_rx) = mpsc::channel();
        let state = Arc::new(Mutex::new(HeartbeatState::default()));
        let worker_state = Arc::clone(&state);
        let thread = thread::Builder::new()
            .name("rust-baxter-lease-heartbeat".to_owned())
            .spawn(move || {
                loop {
                    match stop_rx.recv_timeout(interval) {
                        Ok(()) | Err(mpsc::RecvTimeoutError::Disconnected) => return,
                        Err(mpsc::RecvTimeoutError::Timeout) => {}
                    }

                    match renew() {
                        Ok(true) => lock_heartbeat_state(&worker_state).record_renewed(),
                        Ok(false) => {
                            lock_heartbeat_state(&worker_state).record_lost();
                            return;
                        }
                        Err(error) => lock_heartbeat_state(&worker_state)
                            .record_error(format!("{}: {error}", simple_type_name::<E>())),
                    }
                }
            })?;

        Ok(Self {
            stop_tx: Some(stop_tx),
            state,
            thread: Some(thread),
            join_timeout,
        })
    }

    pub fn state(&self) -> HeartbeatState {
        lock_heartbeat_state(&self.state).clone()
    }

    pub fn stop(mut self) -> HeartbeatShutdown {
        self.stop_inner()
    }

    fn stop_inner(&mut self) -> HeartbeatShutdown {
        if let Some(stop_tx) = self.stop_tx.take() {
            let _ = stop_tx.send(());
        }

        let mut joined = true;
        if let Some(thread) = self.thread.take() {
            let started = Instant::now();
            let deadline = started.checked_add(self.join_timeout);
            while !thread.is_finished() && deadline.is_none_or(|deadline| Instant::now() < deadline)
            {
                thread::sleep(Duration::from_millis(1));
            }
            if thread.is_finished() {
                let _ = thread.join();
            } else {
                joined = false;
                drop(thread);
            }
        }

        HeartbeatShutdown {
            state: self.state(),
            joined,
        }
    }
}

impl Drop for LeaseHeartbeat {
    fn drop(&mut self) {
        let _ = self.stop_inner();
    }
}

fn clamp_i128_to_i64(value: i128) -> i64 {
    if value > i128::from(i64::MAX) {
        i64::MAX
    } else if value < i128::from(i64::MIN) {
        i64::MIN
    } else {
        value as i64
    }
}

pub trait Clock {
    fn now(&self) -> Timestamp;
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ConfigError {
    NonPositiveInterval,
    NonFiniteSeconds { field: &'static str },
    SecondsOutOfRange { field: &'static str },
}

impl fmt::Display for ConfigError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NonPositiveInterval => formatter.write_str("schedule interval must be positive"),
            Self::NonFiniteSeconds { field } => {
                write!(formatter, "{field} must be finite")
            }
            Self::SecondsOutOfRange { field } => {
                write!(formatter, "{field} is outside Rust Duration range")
            }
        }
    }
}

impl std::error::Error for ConfigError {}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ScheduleInterval(Duration);

impl ScheduleInterval {
    pub fn from_secs(seconds: u64) -> Result<Self, ConfigError> {
        if seconds == 0 {
            return Err(ConfigError::NonPositiveInterval);
        }
        Ok(Self(Duration::from_secs(seconds)))
    }

    pub const fn duration(self) -> Duration {
        self.0
    }
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct ExecutionConfig {
    pub execution_lease_seconds: Option<f64>,
    pub execution_heartbeat_seconds: Option<f64>,
    pub error_backoff_seconds: Option<f64>,
}

impl ExecutionConfig {
    pub fn execution_lease_duration(
        &self,
        interval: ScheduleInterval,
    ) -> Result<Duration, ConfigError> {
        if let Some(configured) = self.execution_lease_seconds {
            require_finite("execution_lease_seconds", configured)?;
            return duration_from_seconds(
                "execution_lease_seconds",
                configured.max(MIN_EXECUTION_LEASE.as_secs_f64()),
            );
        }

        Ok(interval
            .duration()
            .checked_mul(2)
            .unwrap_or(Duration::MAX)
            .max(DEFAULT_MIN_EXECUTION_LEASE))
    }

    pub fn execution_heartbeat_duration(
        &self,
        lease_duration: Duration,
    ) -> Result<Duration, ConfigError> {
        let lease_third = lease_duration.as_secs_f64() / 3.0;
        let seconds = match self.execution_heartbeat_seconds {
            Some(configured) => {
                require_finite("execution_heartbeat_seconds", configured)?;
                configured.min(lease_third).max(MIN_HEARTBEAT.as_secs_f64())
            }
            None => lease_third
                .min(DEFAULT_MAX_HEARTBEAT.as_secs_f64())
                .max(MIN_HEARTBEAT.as_secs_f64()),
        };
        duration_from_seconds("execution_heartbeat_seconds", seconds)
    }

    pub fn error_backoff_duration(&self) -> Result<Option<Duration>, ConfigError> {
        let Some(seconds) = self.error_backoff_seconds else {
            return Ok(None);
        };
        require_finite("error_backoff_seconds", seconds)?;
        if seconds <= 0.0 {
            return Ok(None);
        }
        duration_from_seconds("error_backoff_seconds", seconds).map(Some)
    }
}

fn require_finite(field: &'static str, seconds: f64) -> Result<(), ConfigError> {
    if seconds.is_finite() {
        Ok(())
    } else {
        Err(ConfigError::NonFiniteSeconds { field })
    }
}

fn simple_type_name<T>() -> &'static str {
    std::any::type_name::<T>()
        .rsplit("::")
        .next()
        .unwrap_or(std::any::type_name::<T>())
}

fn duration_from_seconds(field: &'static str, seconds: f64) -> Result<Duration, ConfigError> {
    if !seconds.is_finite() {
        return Err(ConfigError::NonFiniteSeconds { field });
    }
    if seconds < 0.0 || seconds > Duration::MAX.as_secs_f64() {
        return Err(ConfigError::SecondsOutOfRange { field });
    }
    Ok(Duration::from_secs_f64(seconds))
}

#[derive(Debug, Clone, PartialEq)]
pub struct ScheduleSpec {
    pub name: String,
    pub poller: String,
    pub enabled: bool,
    pub interval: ScheduleInterval,
    pub execution: ExecutionConfig,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LeaseClaim {
    pub schedule_name: String,
    pub owner_token: String,
    pub claimed_at: Timestamp,
    pub lease_expires_at: Timestamp,
    pub lease_duration: Duration,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ScheduleState {
    pub spec: ScheduleSpec,
    pub last_run_at: Option<Timestamp>,
    pub claim: Option<LeaseClaim>,
    pub error_backoff_until: Option<Timestamp>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NextRunState {
    Disabled,
    WaitingUntil(Timestamp),
    BackoffUntil(Timestamp),
    Claimed {
        owner_token: String,
        lease_expires_at: Timestamp,
    },
    Due,
}

/// Mirror Python's due -> backoff -> claim ordering at one deterministic instant.
pub fn next_run_state_at(schedule: &ScheduleState, now: Timestamp) -> NextRunState {
    if !schedule.spec.enabled {
        return NextRunState::Disabled;
    }

    if let Some(last_run_at) = schedule.last_run_at {
        let next_run_at = last_run_at.saturating_add(schedule.spec.interval.duration());
        if now < next_run_at {
            return NextRunState::WaitingUntil(next_run_at);
        }
    }

    if let Some(backoff_until) = schedule.error_backoff_until {
        if now < backoff_until {
            return NextRunState::BackoffUntil(backoff_until);
        }
    }

    if let Some(claim) = &schedule.claim {
        if claim.lease_expires_at > now {
            return NextRunState::Claimed {
                owner_token: claim.owner_token.clone(),
                lease_expires_at: claim.lease_expires_at,
            };
        }
    }

    NextRunState::Due
}

pub fn next_run_state<C: Clock>(clock: &C, schedule: &ScheduleState) -> NextRunState {
    next_run_state_at(schedule, clock.now())
}

#[derive(Debug, Clone, PartialEq)]
pub struct ClaimHandle {
    pub lease: LeaseClaim,
    pub poller: String,
    pub heartbeat_interval: Duration,
    pub error_backoff_duration: Option<Duration>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum ClaimDecision {
    Claim(ClaimHandle),
    Reject(NextRunState),
}

pub fn claim_decision_at(
    schedule: &ScheduleState,
    now: Timestamp,
    owner_token: impl Into<String>,
) -> Result<ClaimDecision, ConfigError> {
    let state = next_run_state_at(schedule, now);
    if state != NextRunState::Due {
        return Ok(ClaimDecision::Reject(state));
    }

    let lease_duration = schedule
        .spec
        .execution
        .execution_lease_duration(schedule.spec.interval)?;
    let heartbeat_interval = schedule
        .spec
        .execution
        .execution_heartbeat_duration(lease_duration)?;
    let error_backoff_duration = schedule.spec.execution.error_backoff_duration()?;
    let owner_token = owner_token.into();
    Ok(ClaimDecision::Claim(ClaimHandle {
        lease: LeaseClaim {
            schedule_name: schedule.spec.name.clone(),
            owner_token,
            claimed_at: now,
            lease_expires_at: now.saturating_add(lease_duration),
            lease_duration,
        },
        poller: schedule.spec.poller.clone(),
        heartbeat_interval,
        error_backoff_duration,
    }))
}

pub fn claim_decision<C: Clock>(
    clock: &C,
    schedule: &ScheduleState,
    owner_token: impl Into<String>,
) -> Result<ClaimDecision, ConfigError> {
    claim_decision_at(schedule, clock.now(), owner_token)
}

pub fn claim_is_live_at(schedule: &ScheduleState, claim: &LeaseClaim, now: Timestamp) -> bool {
    schedule.claim.as_ref().is_some_and(|current| {
        current.owner_token == claim.owner_token && current.lease_expires_at > now
    })
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HeartbeatOutcome {
    Renewed { lease_expires_at: Timestamp },
    Lost,
}

/// Process-local state carried by a heartbeat driver while one claimed poller runs.
///
/// Python treats a renewal exception differently from a definitive `False` renewal: an exception
/// is remembered as a warning and a later tick may recover, while `False` proves that ownership is
/// lost and stops heartbeat activity. This value models that distinction without introducing a
/// background thread in the scheduler core.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct HeartbeatState {
    lost: bool,
    last_warning: Option<String>,
}

impl HeartbeatState {
    pub const fn lost(&self) -> bool {
        self.lost
    }

    pub fn last_warning(&self) -> Option<&str> {
        self.last_warning.as_deref()
    }

    pub fn record_renewed(&mut self) {
        self.last_warning = None;
    }

    pub fn record_lost(&mut self) {
        self.lost = true;
    }

    pub fn record_error(&mut self, warning: impl Into<String>) {
        if !self.lost {
            self.last_warning = Some(warning.into());
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RetentionPolicy {
    pub enabled: bool,
    pub cleanup_interval: Duration,
    pub events_days: Option<u32>,
    pub actions_days: Option<u32>,
}

impl RetentionPolicy {
    pub fn new(
        enabled: bool,
        cleanup_interval: Duration,
        events_days: Option<u32>,
        actions_days: Option<u32>,
    ) -> Result<Self, ConfigError> {
        if cleanup_interval.is_zero() {
            return Err(ConfigError::NonPositiveInterval);
        }
        Ok(Self {
            enabled,
            cleanup_interval,
            events_days,
            actions_days,
        })
    }
}

pub fn retention_cleanup_due_at(
    policy: &RetentionPolicy,
    last_cleanup_at: Option<Timestamp>,
    now: Timestamp,
    force: bool,
) -> bool {
    if !policy.enabled {
        return false;
    }
    if force {
        return true;
    }
    let Some(last_cleanup_at) = last_cleanup_at else {
        return true;
    };
    now.elapsed_since(last_cleanup_at)
        .is_some_and(|elapsed| elapsed >= policy.cleanup_interval)
}

pub fn retention_cleanup_due<C: Clock>(
    clock: &C,
    policy: &RetentionPolicy,
    last_cleanup_at: Option<Timestamp>,
    force: bool,
) -> bool {
    retention_cleanup_due_at(policy, last_cleanup_at, clock.now(), force)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct RetentionPruneResult {
    pub events_deleted: u64,
    pub actions_deleted: u64,
}

/// Atomic storage boundary for scheduler state.
///
/// A future durable implementation must re-check claim eligibility atomically inside
/// `try_claim_schedule`, must renew only when owner matches and the stored lease is strictly later
/// than `now`, and must finalize only under the same owner/strict-expiry proof. No production
/// implementation is supplied in this phase.
pub trait SchedulerStorage {
    type Error;

    fn load_schedule(&self, name: &str) -> Result<Option<ScheduleState>, Self::Error>;

    fn try_claim_schedule(&mut self, candidate: &LeaseClaim) -> Result<bool, Self::Error>;

    fn renew_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        now: Timestamp,
    ) -> Result<bool, Self::Error>;

    fn finalize_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        completed_at: Timestamp,
    ) -> Result<bool, Self::Error>;

    fn set_schedule_backoff(
        &mut self,
        schedule_name: &str,
        until: Option<Timestamp>,
    ) -> Result<(), Self::Error>;

    fn last_retention_cleanup(&self) -> Result<Option<Timestamp>, Self::Error>;

    fn prune_history(
        &mut self,
        now: Timestamp,
        policy: &RetentionPolicy,
    ) -> Result<RetentionPruneResult, Self::Error>;

    fn set_last_retention_cleanup(&mut self, now: Timestamp) -> Result<(), Self::Error>;
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SchedulerError<E> {
    Config(ConfigError),
    Storage(E),
}

impl<E> From<ConfigError> for SchedulerError<E> {
    fn from(value: ConfigError) -> Self {
        Self::Config(value)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ExecutionOutcome {
    Success { emitted_refs: Vec<String> },
    Failure { error: String },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RunResult {
    pub name: String,
    pub poller: String,
    pub emitted_refs: Vec<String>,
    pub error: Option<String>,
    pub lease_heartbeat_warning: Option<String>,
    pub lease_valid: bool,
    pub backoff_until: Option<Timestamp>,
}

pub struct Scheduler<S, C> {
    storage: S,
    clock: C,
}

impl<S, C> Scheduler<S, C> {
    pub const fn new(storage: S, clock: C) -> Self {
        Self { storage, clock }
    }

    pub const fn storage(&self) -> &S {
        &self.storage
    }

    pub fn storage_mut(&mut self) -> &mut S {
        &mut self.storage
    }

    pub const fn clock(&self) -> &C {
        &self.clock
    }

    pub fn into_parts(self) -> (S, C) {
        (self.storage, self.clock)
    }
}

impl<S: SchedulerStorage, C: Clock> Scheduler<S, C> {
    pub fn inspect(&self, name: &str) -> Result<Option<NextRunState>, SchedulerError<S::Error>> {
        let schedule = self
            .storage
            .load_schedule(name)
            .map_err(SchedulerError::Storage)?;
        Ok(schedule.map(|schedule| next_run_state(&self.clock, &schedule)))
    }

    pub fn try_claim(
        &mut self,
        name: &str,
        owner_token: impl Into<String>,
    ) -> Result<Option<ClaimHandle>, SchedulerError<S::Error>> {
        let Some(schedule) = self
            .storage
            .load_schedule(name)
            .map_err(SchedulerError::Storage)?
        else {
            return Ok(None);
        };

        let ClaimDecision::Claim(handle) = claim_decision(&self.clock, &schedule, owner_token)?
        else {
            return Ok(None);
        };

        let claimed = self
            .storage
            .try_claim_schedule(&handle.lease)
            .map_err(SchedulerError::Storage)?;
        Ok(claimed.then_some(handle))
    }

    pub fn heartbeat(
        &mut self,
        claim: &LeaseClaim,
    ) -> Result<HeartbeatOutcome, SchedulerError<S::Error>> {
        let now = self.clock.now();
        let renewed = self
            .storage
            .renew_schedule_claim(claim, now)
            .map_err(SchedulerError::Storage)?;
        Ok(if renewed {
            HeartbeatOutcome::Renewed {
                lease_expires_at: now.saturating_add(claim.lease_duration),
            }
        } else {
            HeartbeatOutcome::Lost
        })
    }

    /// Execute one heartbeat tick while preserving Python's transient-error semantics.
    ///
    /// Storage errors are converted into a warning on `state` rather than returned to the caller.
    /// A later successful renewal clears that warning. A definitive owner/expiry failure marks the
    /// heartbeat lost and subsequent ticks become no-ops.
    pub fn heartbeat_tick(&mut self, claim: &LeaseClaim, state: &mut HeartbeatState)
    where
        S::Error: fmt::Display,
    {
        if state.lost() {
            return;
        }
        match self.heartbeat(claim) {
            Ok(HeartbeatOutcome::Renewed { .. }) => state.record_renewed(),
            Ok(HeartbeatOutcome::Lost) => state.record_lost(),
            Err(SchedulerError::Storage(error)) => {
                state.record_error(format!("{}: {error}", simple_type_name::<S::Error>()));
            }
            Err(SchedulerError::Config(error)) => {
                state.record_error(format!("{}: {error}", simple_type_name::<ConfigError>()));
            }
        }
    }

    pub fn complete_run(
        &mut self,
        claim: &ClaimHandle,
        heartbeat_lost: bool,
        execution: ExecutionOutcome,
    ) -> Result<RunResult, SchedulerError<S::Error>> {
        self.complete_run_with_heartbeat(
            claim,
            &HeartbeatState {
                lost: heartbeat_lost,
                last_warning: None,
            },
            execution,
        )
    }

    pub fn complete_run_with_heartbeat(
        &mut self,
        claim: &ClaimHandle,
        heartbeat: &HeartbeatState,
        execution: ExecutionOutcome,
    ) -> Result<RunResult, SchedulerError<S::Error>> {
        let completed_at = self.clock.now();
        let finalized = self
            .storage
            .finalize_schedule_claim(&claim.lease, completed_at)
            .map_err(SchedulerError::Storage)?;

        if heartbeat.lost() || !finalized {
            return Ok(RunResult {
                name: claim.lease.schedule_name.clone(),
                poller: claim.poller.clone(),
                emitted_refs: Vec::new(),
                error: Some(LOST_LEASE_ERROR.to_owned()),
                lease_heartbeat_warning: None,
                lease_valid: false,
                backoff_until: None,
            });
        }

        match execution {
            ExecutionOutcome::Success { emitted_refs } => {
                self.storage
                    .set_schedule_backoff(&claim.lease.schedule_name, None)
                    .map_err(SchedulerError::Storage)?;
                Ok(RunResult {
                    name: claim.lease.schedule_name.clone(),
                    poller: claim.poller.clone(),
                    emitted_refs,
                    error: None,
                    lease_heartbeat_warning: heartbeat.last_warning.clone(),
                    lease_valid: true,
                    backoff_until: None,
                })
            }
            ExecutionOutcome::Failure { error } => {
                let backoff_until = claim
                    .error_backoff_duration
                    .map(|duration| completed_at.saturating_add(duration));
                if let Some(until) = backoff_until {
                    self.storage
                        .set_schedule_backoff(&claim.lease.schedule_name, Some(until))
                        .map_err(SchedulerError::Storage)?;
                }
                Ok(RunResult {
                    name: claim.lease.schedule_name.clone(),
                    poller: claim.poller.clone(),
                    emitted_refs: Vec::new(),
                    error: Some(error),
                    lease_heartbeat_warning: heartbeat.last_warning.clone(),
                    lease_valid: true,
                    backoff_until,
                })
            }
        }
    }

    /// Invoke one already-claimed synchronous poller seam and finalize it under the current lease.
    ///
    /// This deliberately accepts a caller-provided closure instead of depending on a plugin or
    /// EventBus implementation. It therefore proves scheduler orchestration while keeping external
    /// actions and durable writer authority outside this crate.
    pub fn execute_claimed<F, E>(
        &mut self,
        claim: &ClaimHandle,
        heartbeat: &HeartbeatState,
        poller: F,
    ) -> Result<RunResult, SchedulerError<S::Error>>
    where
        F: FnOnce() -> Result<Vec<String>, E>,
        E: fmt::Display,
    {
        let execution = match poller() {
            Ok(emitted_refs) => ExecutionOutcome::Success { emitted_refs },
            Err(error) => ExecutionOutcome::Failure {
                error: error.to_string(),
            },
        };
        self.complete_run_with_heartbeat(claim, heartbeat, execution)
    }

    /// Run a synchronous poller while a caller-supplied renewal operation maintains its lease.
    ///
    /// The renewal closure is deliberately independent of `self.storage`: a future durable adapter
    /// can use a separate connection/handle for heartbeat transactions while this scheduler still
    /// owns finalization. The poller is invoked exactly once; ambiguous action retry authority is
    /// not introduced here.
    pub fn execute_claimed_with_heartbeat<P, PE, R, RE>(
        &mut self,
        claim: &ClaimHandle,
        renew: R,
        poller: P,
    ) -> Result<RunResult, SchedulerError<S::Error>>
    where
        P: FnOnce() -> Result<Vec<String>, PE>,
        PE: fmt::Display,
        R: FnMut() -> Result<bool, RE> + Send + 'static,
        RE: fmt::Display + Send + 'static,
    {
        let heartbeat = match LeaseHeartbeat::try_start(claim.heartbeat_interval, renew) {
            Ok(heartbeat) => heartbeat,
            Err(error) => {
                return self.complete_run_with_heartbeat(
                    claim,
                    &HeartbeatState::default(),
                    ExecutionOutcome::Failure {
                        error: error.to_string(),
                    },
                );
            }
        };
        let execution = match poller() {
            Ok(emitted_refs) => ExecutionOutcome::Success { emitted_refs },
            Err(error) => ExecutionOutcome::Failure {
                error: error.to_string(),
            },
        };
        let shutdown = heartbeat.stop();
        self.complete_run_with_heartbeat(claim, &shutdown.state, execution)
    }

    pub fn run_retention_cleanup(
        &mut self,
        policy: &RetentionPolicy,
        force: bool,
    ) -> Result<Option<RetentionPruneResult>, SchedulerError<S::Error>> {
        let now = self.clock.now();
        let last_cleanup_at = self
            .storage
            .last_retention_cleanup()
            .map_err(SchedulerError::Storage)?;
        if !retention_cleanup_due_at(policy, last_cleanup_at, now, force) {
            return Ok(None);
        }

        let result = self
            .storage
            .prune_history(now, policy)
            .map_err(SchedulerError::Storage)?;
        self.storage
            .set_last_retention_cleanup(now)
            .map_err(SchedulerError::Storage)?;
        Ok(Some(result))
    }
}
