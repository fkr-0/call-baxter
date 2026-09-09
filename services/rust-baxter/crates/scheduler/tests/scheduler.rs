use rust_baxter_scheduler::{
    ClaimHandle, Clock, ExecutionConfig, ExecutionOutcome, HeartbeatOutcome, HeartbeatState,
    LeaseClaim, LeaseHeartbeat, NextRunState, RetentionPolicy, RetentionPruneResult,
    ScheduleInterval, ScheduleSpec, ScheduleState, Scheduler, SchedulerStorage, Timestamp,
    claim_decision_at, next_run_state_at,
};
use std::cell::Cell;
use std::collections::BTreeMap;
use std::convert::Infallible;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;
use std::time::Duration;

#[derive(Clone)]
struct TestClock {
    now: Rc<Cell<Timestamp>>,
}

#[test]
fn claimed_poller_runs_once_while_background_heartbeat_ticks() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(
        1,
        ExecutionConfig {
            execution_lease_seconds: Some(3.0),
            execution_heartbeat_seconds: Some(0.05),
            ..ExecutionConfig::default()
        },
    ));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = claimed_handle(&mut scheduler, "owner-a");
    let renewals = Arc::new(AtomicUsize::new(0));
    let worker_renewals = Arc::clone(&renewals);
    let poller_calls = Cell::new(0usize);

    clock.set_micros(100_000);
    let result = scheduler
        .execute_claimed_with_heartbeat(
            &claim,
            move || {
                worker_renewals.fetch_add(1, Ordering::SeqCst);
                Ok::<_, Infallible>(true)
            },
            || {
                poller_calls.set(poller_calls.get() + 1);
                thread::sleep(Duration::from_millis(70));
                Ok::<_, &'static str>(vec!["evt:1".to_owned()])
            },
        )
        .unwrap();

    assert_eq!(poller_calls.get(), 1);
    assert!(renewals.load(Ordering::SeqCst) >= 1);
    assert!(result.lease_valid);
    assert_eq!(result.emitted_refs, vec!["evt:1"]);
}

#[test]
fn background_heartbeat_renews_and_stops_without_waiting_for_long_interval() {
    let calls = Arc::new(AtomicUsize::new(0));
    let worker_calls = Arc::clone(&calls);
    let heartbeat = LeaseHeartbeat::try_start(Duration::from_millis(50), move || {
        worker_calls.fetch_add(1, Ordering::SeqCst);
        Ok::<_, Infallible>(true)
    })
    .unwrap();

    for _ in 0..50 {
        if calls.load(Ordering::SeqCst) > 0 {
            break;
        }
        thread::sleep(Duration::from_millis(5));
    }
    assert!(calls.load(Ordering::SeqCst) > 0);
    let shutdown = heartbeat.stop();
    assert!(shutdown.joined);
    assert!(!shutdown.state.lost());

    let idle =
        LeaseHeartbeat::try_start(Duration::from_secs(30), || Ok::<_, Infallible>(true)).unwrap();
    let started = std::time::Instant::now();
    let idle_shutdown = idle.stop();
    assert!(idle_shutdown.joined);
    assert!(started.elapsed() < Duration::from_secs(2));
}

#[test]
fn background_heartbeat_false_renewal_marks_lease_lost() {
    let heartbeat =
        LeaseHeartbeat::try_start(Duration::from_millis(50), || Ok::<_, Infallible>(false))
            .unwrap();

    for _ in 0..50 {
        if heartbeat.state().lost() {
            break;
        }
        thread::sleep(Duration::from_millis(5));
    }
    let shutdown = heartbeat.stop();
    assert!(shutdown.joined);
    assert!(shutdown.state.lost());
}

#[test]
fn synchronous_poller_seam_maps_success_and_failure_without_retrying() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(1, ExecutionConfig::default()));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = claimed_handle(&mut scheduler, "owner-a");
    let calls = Cell::new(0usize);

    clock.set_micros(100_000);
    let success = scheduler
        .execute_claimed(&claim, &HeartbeatState::default(), || {
            calls.set(calls.get() + 1);
            Ok::<_, &'static str>(vec!["evt:1".to_owned()])
        })
        .unwrap();
    assert_eq!(calls.get(), 1);
    assert_eq!(success.emitted_refs, vec!["evt:1"]);

    clock.set_micros(1_100_000);
    let second = claimed_handle(&mut scheduler, "owner-b");
    let failed = scheduler
        .execute_claimed(&second, &HeartbeatState::default(), || {
            calls.set(calls.get() + 1);
            Err::<Vec<String>, _>("poller failed once")
        })
        .unwrap();
    assert_eq!(calls.get(), 2);
    assert_eq!(failed.error.as_deref(), Some("poller failed once"));
    assert!(failed.emitted_refs.is_empty());
}

#[test]
fn transient_heartbeat_error_warns_without_losing_lease_and_later_success_clears_warning() {
    let clock = TestClock::at(0);
    let mut inner = InMemoryStorage::default();
    inner.insert(schedule(
        1,
        ExecutionConfig {
            execution_lease_seconds: Some(3.0),
            ..ExecutionConfig::default()
        },
    ));
    let storage = FallibleRenewStorage {
        inner,
        fail_next_renewal: true,
    };
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = scheduler
        .try_claim("heartbeat", "owner-a")
        .unwrap()
        .expect("claim granted");
    let mut heartbeat = HeartbeatState::default();

    clock.set_micros(500_000);
    scheduler.heartbeat_tick(&claim.lease, &mut heartbeat);
    assert!(!heartbeat.lost());
    assert!(
        heartbeat
            .last_warning()
            .is_some_and(|warning| warning.contains("temporary database busy"))
    );

    clock.set_micros(1_000_000);
    scheduler.heartbeat_tick(&claim.lease, &mut heartbeat);
    assert!(!heartbeat.lost());
    assert_eq!(heartbeat.last_warning(), None);
}

#[test]
fn final_transient_heartbeat_error_is_reported_only_after_owned_finalization() {
    let clock = TestClock::at(0);
    let mut inner = InMemoryStorage::default();
    inner.insert(schedule(
        1,
        ExecutionConfig {
            execution_lease_seconds: Some(3.0),
            ..ExecutionConfig::default()
        },
    ));
    let storage = FallibleRenewStorage {
        inner,
        fail_next_renewal: true,
    };
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = scheduler
        .try_claim("heartbeat", "owner-a")
        .unwrap()
        .expect("claim granted");
    let mut heartbeat = HeartbeatState::default();

    clock.set_micros(500_000);
    scheduler.heartbeat_tick(&claim.lease, &mut heartbeat);
    clock.set_micros(750_000);
    let result = scheduler
        .complete_run_with_heartbeat(
            &claim,
            &heartbeat,
            ExecutionOutcome::Success {
                emitted_refs: vec!["evt:1".to_owned()],
            },
        )
        .unwrap();

    assert!(result.lease_valid);
    assert_eq!(result.emitted_refs, vec!["evt:1"]);
    assert!(
        result
            .lease_heartbeat_warning
            .as_deref()
            .is_some_and(|warning| warning.contains("temporary database busy"))
    );
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct TestStorageError(&'static str);

impl std::fmt::Display for TestStorageError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.0)
    }
}

struct FallibleRenewStorage {
    inner: InMemoryStorage,
    fail_next_renewal: bool,
}

impl SchedulerStorage for FallibleRenewStorage {
    type Error = TestStorageError;

    fn load_schedule(&self, name: &str) -> Result<Option<ScheduleState>, Self::Error> {
        Ok(self.inner.schedules.get(name).cloned())
    }

    fn try_claim_schedule(&mut self, candidate: &LeaseClaim) -> Result<bool, Self::Error> {
        Ok(self
            .inner
            .try_claim_schedule(candidate)
            .expect("infallible inner storage"))
    }

    fn renew_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        now: Timestamp,
    ) -> Result<bool, Self::Error> {
        if self.fail_next_renewal {
            self.fail_next_renewal = false;
            return Err(TestStorageError("temporary database busy"));
        }
        Ok(self
            .inner
            .renew_schedule_claim(claim, now)
            .expect("infallible inner storage"))
    }

    fn finalize_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        completed_at: Timestamp,
    ) -> Result<bool, Self::Error> {
        Ok(self
            .inner
            .finalize_schedule_claim(claim, completed_at)
            .expect("infallible inner storage"))
    }

    fn set_schedule_backoff(
        &mut self,
        schedule_name: &str,
        until: Option<Timestamp>,
    ) -> Result<(), Self::Error> {
        self.inner
            .set_schedule_backoff(schedule_name, until)
            .expect("infallible inner storage");
        Ok(())
    }

    fn last_retention_cleanup(&self) -> Result<Option<Timestamp>, Self::Error> {
        Ok(self.inner.last_retention_cleanup)
    }

    fn prune_history(
        &mut self,
        now: Timestamp,
        policy: &RetentionPolicy,
    ) -> Result<RetentionPruneResult, Self::Error> {
        Ok(self
            .inner
            .prune_history(now, policy)
            .expect("infallible inner storage"))
    }

    fn set_last_retention_cleanup(&mut self, now: Timestamp) -> Result<(), Self::Error> {
        self.inner.last_retention_cleanup = Some(now);
        Ok(())
    }
}

impl TestClock {
    fn at(micros: i64) -> Self {
        Self {
            now: Rc::new(Cell::new(Timestamp::from_unix_micros(micros))),
        }
    }

    fn set_micros(&self, micros: i64) {
        self.now.set(Timestamp::from_unix_micros(micros));
    }
}

impl Clock for TestClock {
    fn now(&self) -> Timestamp {
        self.now.get()
    }
}

#[derive(Default)]
struct InMemoryStorage {
    schedules: BTreeMap<String, ScheduleState>,
    backoff_mutations: usize,
    last_retention_cleanup: Option<Timestamp>,
    prune_calls: usize,
    prune_result: RetentionPruneResult,
}

impl InMemoryStorage {
    fn insert(&mut self, schedule: ScheduleState) {
        self.schedules.insert(schedule.spec.name.clone(), schedule);
    }

    fn state(&self, name: &str) -> &ScheduleState {
        self.schedules.get(name).expect("schedule exists")
    }

    fn state_mut(&mut self, name: &str) -> &mut ScheduleState {
        self.schedules.get_mut(name).expect("schedule exists")
    }
}

impl SchedulerStorage for InMemoryStorage {
    type Error = Infallible;

    fn load_schedule(&self, name: &str) -> Result<Option<ScheduleState>, Self::Error> {
        Ok(self.schedules.get(name).cloned())
    }

    fn try_claim_schedule(&mut self, candidate: &LeaseClaim) -> Result<bool, Self::Error> {
        let Some(schedule) = self.schedules.get_mut(&candidate.schedule_name) else {
            return Ok(false);
        };
        if next_run_state_at(schedule, candidate.claimed_at) != NextRunState::Due {
            return Ok(false);
        }
        schedule.claim = Some(candidate.clone());
        Ok(true)
    }

    fn renew_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        now: Timestamp,
    ) -> Result<bool, Self::Error> {
        let Some(schedule) = self.schedules.get_mut(&claim.schedule_name) else {
            return Ok(false);
        };
        let Some(current) = schedule.claim.as_mut() else {
            return Ok(false);
        };
        if current.owner_token != claim.owner_token || current.lease_expires_at <= now {
            return Ok(false);
        }
        current.lease_expires_at = now.saturating_add(claim.lease_duration);
        Ok(true)
    }

    fn finalize_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        completed_at: Timestamp,
    ) -> Result<bool, Self::Error> {
        let Some(schedule) = self.schedules.get_mut(&claim.schedule_name) else {
            return Ok(false);
        };
        let Some(current) = schedule.claim.as_ref() else {
            return Ok(false);
        };
        if current.owner_token != claim.owner_token || current.lease_expires_at <= completed_at {
            return Ok(false);
        }
        schedule.last_run_at = Some(completed_at);
        schedule.claim = None;
        Ok(true)
    }

    fn set_schedule_backoff(
        &mut self,
        schedule_name: &str,
        until: Option<Timestamp>,
    ) -> Result<(), Self::Error> {
        self.backoff_mutations += 1;
        if let Some(schedule) = self.schedules.get_mut(schedule_name) {
            schedule.error_backoff_until = until;
        }
        Ok(())
    }

    fn last_retention_cleanup(&self) -> Result<Option<Timestamp>, Self::Error> {
        Ok(self.last_retention_cleanup)
    }

    fn prune_history(
        &mut self,
        _now: Timestamp,
        _policy: &RetentionPolicy,
    ) -> Result<RetentionPruneResult, Self::Error> {
        self.prune_calls += 1;
        Ok(self.prune_result)
    }

    fn set_last_retention_cleanup(&mut self, now: Timestamp) -> Result<(), Self::Error> {
        self.last_retention_cleanup = Some(now);
        Ok(())
    }
}

fn schedule(interval_seconds: u64, execution: ExecutionConfig) -> ScheduleState {
    ScheduleState {
        spec: ScheduleSpec {
            name: "heartbeat".to_owned(),
            poller: "system.heartbeat".to_owned(),
            enabled: true,
            interval: ScheduleInterval::from_secs(interval_seconds).expect("positive interval"),
            execution,
        },
        last_run_at: None,
        claim: None,
        error_backoff_until: None,
    }
}

fn claimed_handle(
    scheduler: &mut Scheduler<InMemoryStorage, TestClock>,
    owner: &str,
) -> ClaimHandle {
    scheduler
        .try_claim("heartbeat", owner)
        .expect("claim call")
        .expect("claim granted")
}

#[test]
fn competing_claims_allow_only_one_live_owner() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(1, ExecutionConfig::default()));
    let mut scheduler = Scheduler::new(storage, clock.clone());

    let first = claimed_handle(&mut scheduler, "owner-a");
    assert_eq!(first.lease.owner_token, "owner-a");
    assert!(
        scheduler
            .try_claim("heartbeat", "owner-b")
            .unwrap()
            .is_none()
    );
    assert_eq!(
        scheduler
            .storage()
            .state("heartbeat")
            .claim
            .as_ref()
            .unwrap()
            .owner_token,
        "owner-a"
    );

    clock.set_micros(first.lease.lease_expires_at.as_unix_micros());
    let replacement = claimed_handle(&mut scheduler, "owner-b");
    assert_eq!(replacement.lease.owner_token, "owner-b");
}

#[test]
fn heartbeat_renews_only_a_live_owned_lease() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(
        1,
        ExecutionConfig {
            execution_lease_seconds: Some(1.0),
            ..ExecutionConfig::default()
        },
    ));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = claimed_handle(&mut scheduler, "owner-a");
    assert_eq!(claim.heartbeat_interval, Duration::from_secs_f64(1.0 / 3.0));

    clock.set_micros(500_000);
    assert_eq!(
        scheduler.heartbeat(&claim.lease).unwrap(),
        HeartbeatOutcome::Renewed {
            lease_expires_at: Timestamp::from_unix_micros(1_500_000)
        }
    );
    assert_eq!(
        scheduler
            .storage()
            .state("heartbeat")
            .claim
            .as_ref()
            .unwrap()
            .lease_expires_at,
        Timestamp::from_unix_micros(1_500_000)
    );

    clock.set_micros(1_500_000);
    assert_eq!(
        scheduler.heartbeat(&claim.lease).unwrap(),
        HeartbeatOutcome::Lost
    );
}

#[test]
fn owner_mismatch_cannot_finalize_or_publish_success_evidence() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(1, ExecutionConfig::default()));
    let mut scheduler = Scheduler::new(storage, clock);
    let claim = claimed_handle(&mut scheduler, "owner-a");
    let mut wrong = claim.clone();
    wrong.lease.owner_token = "owner-b".to_owned();

    let result = scheduler
        .complete_run(
            &wrong,
            false,
            ExecutionOutcome::Success {
                emitted_refs: vec!["evt:1".to_owned()],
            },
        )
        .unwrap();

    assert!(!result.lease_valid);
    assert!(result.emitted_refs.is_empty());
    assert_eq!(
        result.error.as_deref(),
        Some("schedule execution lease lost before completion")
    );
    assert_eq!(scheduler.storage().backoff_mutations, 0);
    assert_eq!(
        scheduler
            .storage()
            .state("heartbeat")
            .claim
            .as_ref()
            .unwrap()
            .owner_token,
        "owner-a"
    );
}

#[test]
fn lease_expiry_is_strict_for_heartbeat_and_finalization() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(
        1,
        ExecutionConfig {
            execution_lease_seconds: Some(1.0),
            ..ExecutionConfig::default()
        },
    ));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = claimed_handle(&mut scheduler, "owner-a");
    clock.set_micros(1_000_000);

    assert_eq!(
        scheduler.heartbeat(&claim.lease).unwrap(),
        HeartbeatOutcome::Lost
    );
    let result = scheduler
        .complete_run(
            &claim,
            false,
            ExecutionOutcome::Success {
                emitted_refs: vec!["evt:1".to_owned()],
            },
        )
        .unwrap();
    assert!(!result.lease_valid);
    assert!(result.emitted_refs.is_empty());
    assert!(scheduler.storage().state("heartbeat").last_run_at.is_none());
}

#[test]
fn heartbeat_lost_after_successful_poller_return_withholds_refs_and_backoff_mutation() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(1, ExecutionConfig::default()));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = claimed_handle(&mut scheduler, "owner-a");
    let sentinel = Timestamp::from_unix_micros(-1);
    scheduler
        .storage_mut()
        .state_mut("heartbeat")
        .error_backoff_until = Some(sentinel);
    clock.set_micros(100_000);

    let result = scheduler
        .complete_run(
            &claim,
            true,
            ExecutionOutcome::Success {
                emitted_refs: vec!["evt:apparently-successful".to_owned()],
            },
        )
        .unwrap();

    assert!(!result.lease_valid);
    assert!(result.emitted_refs.is_empty());
    assert_eq!(scheduler.storage().backoff_mutations, 0);
    assert_eq!(
        scheduler.storage().state("heartbeat").error_backoff_until,
        Some(sentinel)
    );
    assert_eq!(
        scheduler.storage().state("heartbeat").last_run_at,
        Some(Timestamp::from_unix_micros(100_000))
    );
}

#[test]
fn finalized_execution_failure_enters_configured_error_backoff() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(
        1,
        ExecutionConfig {
            error_backoff_seconds: Some(30.0),
            ..ExecutionConfig::default()
        },
    ));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = claimed_handle(&mut scheduler, "owner-a");
    clock.set_micros(500_000);

    let result = scheduler
        .complete_run(
            &claim,
            false,
            ExecutionOutcome::Failure {
                error: "poller failed".to_owned(),
            },
        )
        .unwrap();

    assert!(result.lease_valid);
    assert_eq!(result.error.as_deref(), Some("poller failed"));
    assert_eq!(
        result.backoff_until,
        Some(Timestamp::from_unix_micros(30_500_000))
    );
    assert_eq!(
        scheduler.inspect("heartbeat").unwrap(),
        Some(NextRunState::WaitingUntil(Timestamp::from_unix_micros(
            1_500_000
        )))
    );
    clock.set_micros(2_000_000);
    assert_eq!(
        scheduler.inspect("heartbeat").unwrap(),
        Some(NextRunState::BackoffUntil(Timestamp::from_unix_micros(
            30_500_000
        )))
    );
}

#[test]
fn lost_lease_failure_never_sets_error_backoff() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    storage.insert(schedule(
        1,
        ExecutionConfig {
            execution_lease_seconds: Some(1.0),
            error_backoff_seconds: Some(30.0),
            ..ExecutionConfig::default()
        },
    ));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let claim = claimed_handle(&mut scheduler, "owner-a");
    clock.set_micros(1_000_000);

    let result = scheduler
        .complete_run(
            &claim,
            false,
            ExecutionOutcome::Failure {
                error: "poller failed".to_owned(),
            },
        )
        .unwrap();

    assert!(!result.lease_valid);
    assert_eq!(
        result.error.as_deref(),
        Some("schedule execution lease lost before completion")
    );
    assert_eq!(scheduler.storage().backoff_mutations, 0);
    assert!(
        scheduler
            .storage()
            .state("heartbeat")
            .error_backoff_until
            .is_none()
    );
}

#[test]
fn successful_finalized_run_clears_prior_backoff_state() {
    let clock = TestClock::at(0);
    let mut storage = InMemoryStorage::default();
    let mut state = schedule(1, ExecutionConfig::default());
    state.error_backoff_until = Some(Timestamp::from_unix_micros(-1));
    storage.insert(state);
    let mut scheduler = Scheduler::new(storage, clock);
    let claim = claimed_handle(&mut scheduler, "owner-a");

    let result = scheduler
        .complete_run(
            &claim,
            false,
            ExecutionOutcome::Success {
                emitted_refs: vec!["evt:1".to_owned()],
            },
        )
        .unwrap();

    assert!(result.lease_valid);
    assert_eq!(result.emitted_refs, vec!["evt:1"]);
    assert_eq!(scheduler.storage().backoff_mutations, 1);
    assert!(
        scheduler
            .storage()
            .state("heartbeat")
            .error_backoff_until
            .is_none()
    );
}

#[test]
fn retention_cleanup_waits_for_full_interval_boundary() {
    let clock = TestClock::at(3_599_999_999);
    let mut storage = InMemoryStorage {
        last_retention_cleanup: Some(Timestamp::from_unix_micros(0)),
        prune_result: RetentionPruneResult {
            events_deleted: 2,
            actions_deleted: 3,
        },
        ..InMemoryStorage::default()
    };
    storage.insert(schedule(1, ExecutionConfig::default()));
    let mut scheduler = Scheduler::new(storage, clock.clone());
    let policy = RetentionPolicy::new(true, Duration::from_secs(3_600), Some(7), Some(7)).unwrap();

    assert_eq!(
        scheduler.run_retention_cleanup(&policy, false).unwrap(),
        None
    );
    assert_eq!(scheduler.storage().prune_calls, 0);

    clock.set_micros(3_600_000_000);
    assert_eq!(
        scheduler.run_retention_cleanup(&policy, false).unwrap(),
        Some(RetentionPruneResult {
            events_deleted: 2,
            actions_deleted: 3
        })
    );
    assert_eq!(scheduler.storage().prune_calls, 1);
    assert_eq!(
        scheduler.storage().last_retention_cleanup,
        Some(Timestamp::from_unix_micros(3_600_000_000))
    );
    assert_eq!(
        scheduler.run_retention_cleanup(&policy, false).unwrap(),
        None
    );
    assert_eq!(scheduler.storage().prune_calls, 1);
}

#[test]
fn execution_lease_and_heartbeat_boundaries_match_python() {
    let interval_60 = ScheduleInterval::from_secs(60).unwrap();
    let interval_200 = ScheduleInterval::from_secs(200).unwrap();

    let defaults = ExecutionConfig::default();
    assert_eq!(
        defaults.execution_lease_duration(interval_60).unwrap(),
        Duration::from_secs(300)
    );
    assert_eq!(
        defaults.execution_lease_duration(interval_200).unwrap(),
        Duration::from_secs(400)
    );
    assert_eq!(
        defaults
            .execution_heartbeat_duration(Duration::from_secs(300))
            .unwrap(),
        Duration::from_secs(30)
    );
    assert_eq!(
        defaults
            .execution_heartbeat_duration(Duration::from_secs(1))
            .unwrap(),
        Duration::from_secs_f64(1.0 / 3.0)
    );

    let minimums = ExecutionConfig {
        execution_lease_seconds: Some(0.0),
        execution_heartbeat_seconds: Some(0.0),
        error_backoff_seconds: None,
    };
    let lease = minimums.execution_lease_duration(interval_60).unwrap();
    assert_eq!(lease, Duration::from_secs(1));
    assert_eq!(
        minimums.execution_heartbeat_duration(lease).unwrap(),
        Duration::from_millis(50)
    );

    let capped = ExecutionConfig {
        execution_lease_seconds: Some(9.0),
        execution_heartbeat_seconds: Some(99.0),
        error_backoff_seconds: None,
    };
    let lease = capped.execution_lease_duration(interval_60).unwrap();
    assert_eq!(lease, Duration::from_secs(9));
    assert_eq!(
        capped.execution_heartbeat_duration(lease).unwrap(),
        Duration::from_secs(3)
    );
}

#[test]
fn due_boundary_is_inclusive_and_disabled_state_is_closed() {
    let mut state = schedule(60, ExecutionConfig::default());
    state.last_run_at = Some(Timestamp::from_unix_micros(0));
    assert_eq!(
        next_run_state_at(&state, Timestamp::from_unix_micros(59_999_999)),
        NextRunState::WaitingUntil(Timestamp::from_unix_micros(60_000_000))
    );
    assert_eq!(
        next_run_state_at(&state, Timestamp::from_unix_micros(60_000_000)),
        NextRunState::Due
    );
    state.spec.enabled = false;
    assert_eq!(
        next_run_state_at(&state, Timestamp::from_unix_micros(60_000_000)),
        NextRunState::Disabled
    );
}

#[test]
fn pure_claim_decision_does_not_mutate_schedule() {
    let state = schedule(1, ExecutionConfig::default());
    let original = state.clone();
    let decision = claim_decision_at(&state, Timestamp::from_unix_micros(0), "owner-a").unwrap();
    assert!(matches!(
        decision,
        rust_baxter_scheduler::ClaimDecision::Claim(_)
    ));
    assert_eq!(state, original);
}
