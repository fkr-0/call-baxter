use std::collections::BTreeMap;
use std::fmt;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;

use rust_baxter_core::{ExecutionMode, MatchSpec, RuleSpec};
use rust_baxter_plugin_protocol::{
    CapabilityManifest, ConcurrencyMode, ConcurrencyModel, MANIFEST_VERSION, PROTOCOL_VERSION,
    PollerCapability,
};
use rust_baxter_runtime_state::{
    CommitError, ConfigFileChange, FileSignature, NormalizedConfigIdentity, PluginCapability,
    PrepareError, ReloadCoordinator, RuntimeCandidate, ScheduleReconcileEffect,
    ScheduleReconcilePlan, ScheduleSpec, classify_config_file_change,
};
use serde_json::{Map, Value};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct FakeReconcileError;

impl fmt::Display for FakeReconcileError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("in-memory reconciliation rejected")
    }
}

impl std::error::Error for FakeReconcileError {}

#[derive(Debug, Default)]
struct FakeScheduleStore {
    rows: BTreeMap<String, ScheduleSpec>,
    fail_next: bool,
    apply_count: usize,
}

impl FakeScheduleStore {
    fn seeded(schedules: &[ScheduleSpec]) -> Self {
        Self {
            rows: schedules
                .iter()
                .cloned()
                .map(|schedule| (schedule.name.clone(), schedule))
                .collect(),
            fail_next: false,
            apply_count: 0,
        }
    }
}

impl ScheduleReconcileEffect for FakeScheduleStore {
    type Error = FakeReconcileError;

    fn apply(&mut self, plan: &ScheduleReconcilePlan) -> Result<(), Self::Error> {
        if self.fail_next {
            self.fail_next = false;
            return Err(FakeReconcileError);
        }

        let desired_names = plan
            .desired()
            .schedules()
            .iter()
            .map(|schedule| schedule.name.clone())
            .collect::<std::collections::BTreeSet<_>>();
        let mut replacement = self.rows.clone();
        for schedule in plan.desired().schedules() {
            replacement.insert(schedule.name.clone(), schedule.clone());
        }
        for (name, schedule) in &mut replacement {
            if !desired_names.contains(name) {
                schedule.enabled = false;
            }
        }
        self.rows = replacement;
        self.apply_count += 1;
        Ok(())
    }
}

fn candidate(generation: u64) -> RuntimeCandidate {
    let poller_name = format!("poller-{generation}");
    let manifest = CapabilityManifest {
        protocol_version: PROTOCOL_VERSION,
        manifest_version: MANIFEST_VERSION,
        helper_name: format!("plugin-{generation}"),
        helper_version: "1.0.0".to_owned(),
        concurrency: ConcurrencyModel {
            mode: ConcurrencyMode::Serial,
            max_in_flight: 1,
        },
        ingress: Vec::new(),
        pollers: vec![PollerCapability {
            name: poller_name.clone(),
            request_schema_version: "request/1".to_owned(),
            event_schema_version: "event/1".to_owned(),
            cursor_schema_version: None,
        }],
        actions: Vec::new(),
    };
    RuntimeCandidate {
        config: NormalizedConfigIdentity::new(
            Some(format!("/config/generation-{generation}.yml")),
            format!("{generation:064x}"),
        ),
        plugins: vec![PluginCapability::new(
            format!("{:064x}", generation + 1),
            manifest,
        )],
        rules: vec![RuleSpec {
            id: format!("rule-{generation}"),
            enabled: true,
            match_spec: MatchSpec {
                source: Some(format!("source-{generation}")),
                kind: format!("event.{generation}"),
                attrs: Map::new(),
            },
            actions: Vec::new(),
            execution_mode: ExecutionMode::Sequential,
            stop_on_error: false,
            priority: generation as i64,
            conflict_group: None,
            rate_limit: None,
            variables: Map::new(),
        }],
        schedules: vec![ScheduleSpec::new(
            format!("schedule-{generation}"),
            poller_name,
            generation + 1,
            true,
            Map::new(),
        )],
    }
}

fn generation_from_snapshot(snapshot: &rust_baxter_runtime_state::RuntimeSnapshot) -> u64 {
    snapshot
        .config()
        .resolved_path()
        .expect("fixture has a config path")
        .strip_prefix("/config/generation-")
        .and_then(|value| value.strip_suffix(".yml"))
        .expect("fixture path shape")
        .parse()
        .expect("fixture generation is numeric")
}

fn assert_snapshot_is_coherent(snapshot: &rust_baxter_runtime_state::RuntimeSnapshot) {
    let generation = generation_from_snapshot(snapshot);
    assert_eq!(
        snapshot.registry().plugins()[0].manifest().helper_name,
        format!("plugin-{generation}")
    );
    assert_eq!(snapshot.rules().rules()[0].id, format!("rule-{generation}"));
    assert_eq!(
        snapshot.schedules().schedules()[0].name,
        format!("schedule-{generation}")
    );
    assert_eq!(
        snapshot.schedules().schedules()[0].poller,
        format!("poller-{generation}")
    );
}

#[test]
fn preparation_is_invisible_and_invalid_replacement_keeps_old_revision() {
    let coordinator = ReloadCoordinator::new(candidate(0)).unwrap();
    let original = coordinator.snapshot();
    let prepared = coordinator.prepare_reload(candidate(1)).unwrap();

    assert_eq!(prepared.base_revision(), 0);
    assert!(Arc::ptr_eq(&original, &coordinator.snapshot()));

    let mut invalid = candidate(2);
    invalid.rules[0].priority = 1_000_001;
    assert!(matches!(
        coordinator.prepare_reload(invalid),
        Err(PrepareError::InvalidRule { .. })
    ));
    assert!(Arc::ptr_eq(&original, &coordinator.snapshot()));
    assert_eq!(coordinator.snapshot().revision(), 0);
}

#[test]
fn reconcile_failure_keeps_old_snapshot_and_revision() {
    let coordinator = ReloadCoordinator::new(candidate(0)).unwrap();
    let original = coordinator.snapshot();
    let prepared = coordinator.prepare_reload(candidate(1)).unwrap();
    let mut schedules = FakeScheduleStore::seeded(original.schedules().schedules());
    schedules.fail_next = true;

    assert!(matches!(
        coordinator.commit(prepared, &mut schedules),
        Err(CommitError::ScheduleReconcile(FakeReconcileError))
    ));
    let after = coordinator.snapshot();
    assert!(Arc::ptr_eq(&original, &after));
    assert_eq!(after.revision(), 0);
    assert_eq!(schedules.apply_count, 0);
    assert!(schedules.rows.contains_key("schedule-0"));
    assert!(!schedules.rows.contains_key("schedule-1"));
}

#[test]
fn equivalent_successful_reload_still_advances_exactly_once() {
    let initial = candidate(0);
    let coordinator = ReloadCoordinator::new(initial.clone()).unwrap();
    let mut schedules = FakeScheduleStore::seeded(coordinator.snapshot().schedules().schedules());
    let prepared = coordinator.prepare_reload(initial).unwrap();

    let committed = coordinator.commit(prepared, &mut schedules).unwrap();
    assert_eq!(committed.revision(), 1);
    assert_eq!(coordinator.snapshot().revision(), 1);
    assert_eq!(schedules.apply_count, 1);
    assert_snapshot_is_coherent(&committed);
}

#[test]
fn stale_prepared_candidate_is_rejected_before_reconcile_effect() {
    let coordinator = ReloadCoordinator::new(candidate(0)).unwrap();
    let first = coordinator.prepare_reload(candidate(1)).unwrap();
    let stale = coordinator.prepare_reload(candidate(2)).unwrap();
    let mut schedules = FakeScheduleStore::seeded(coordinator.snapshot().schedules().schedules());

    coordinator.commit(first, &mut schedules).unwrap();
    let applies_after_first = schedules.apply_count;
    assert!(matches!(
        coordinator.commit(stale, &mut schedules),
        Err(CommitError::StaleCandidate {
            prepared_revision: 0,
            current_revision: 1,
        })
    ));
    assert_eq!(schedules.apply_count, applies_after_first);
    assert_eq!(coordinator.snapshot().revision(), 1);
}

#[test]
fn readers_never_observe_mixed_snapshots_under_reload_race() {
    const COMMITS: u64 = 400;
    const READERS: usize = 6;

    let coordinator = Arc::new(ReloadCoordinator::new(candidate(0)).unwrap());
    let done = Arc::new(AtomicBool::new(false));
    let mut readers = Vec::new();
    for _ in 0..READERS {
        let coordinator = Arc::clone(&coordinator);
        let done = Arc::clone(&done);
        readers.push(thread::spawn(move || {
            while !done.load(Ordering::Acquire) {
                let snapshot = coordinator.snapshot();
                assert_snapshot_is_coherent(&snapshot);
            }
            assert_snapshot_is_coherent(&coordinator.snapshot());
        }));
    }

    let mut schedules = FakeScheduleStore::seeded(coordinator.snapshot().schedules().schedules());
    for generation in 1..=COMMITS {
        let prepared = coordinator.prepare_reload(candidate(generation)).unwrap();
        let committed = coordinator.commit(prepared, &mut schedules).unwrap();
        assert_eq!(committed.revision(), generation);
    }
    done.store(true, Ordering::Release);
    for reader in readers {
        reader.join().unwrap();
    }

    let final_snapshot = coordinator.snapshot();
    assert_eq!(final_snapshot.revision(), COMMITS);
    assert_eq!(generation_from_snapshot(&final_snapshot), COMMITS);
    assert_snapshot_is_coherent(&final_snapshot);
}

#[test]
fn schedule_normalization_matches_last_duplicate_name_wins() {
    let mut replacement = candidate(1);
    replacement.schedules.push(ScheduleSpec::new(
        "schedule-1",
        "poller-final",
        99,
        false,
        Map::from_iter([("marker".to_owned(), Value::String("last".to_owned()))]),
    ));
    let coordinator = ReloadCoordinator::new(candidate(0)).unwrap();
    let prepared = coordinator.prepare_reload(replacement).unwrap();

    let desired = prepared.schedule_plan().desired().schedules();
    assert_eq!(desired.len(), 1);
    assert_eq!(desired[0].poller, "poller-final");
    assert_eq!(desired[0].interval_seconds, 99);
    assert!(!desired[0].enabled);
}

#[test]
fn file_signature_classifies_change_appearance_and_disappearance() {
    let original = FileSignature::new(7, 1_000, 42);
    assert_eq!(
        classify_config_file_change(Some(original), Some(original)),
        ConfigFileChange::Unchanged {
            signature: Some(original)
        }
    );
    assert_eq!(
        classify_config_file_change(None, None),
        ConfigFileChange::Unchanged { signature: None }
    );
    assert_eq!(
        classify_config_file_change(None, Some(original)),
        ConfigFileChange::Appeared { current: original }
    );
    assert_eq!(
        classify_config_file_change(Some(original), None),
        ConfigFileChange::Disappeared { previous: original }
    );

    for changed in [
        FileSignature::new(8, original.mtime_ns, original.size),
        FileSignature::new(original.inode, 1_001, original.size),
        FileSignature::new(original.inode, original.mtime_ns, 43),
    ] {
        assert_eq!(
            classify_config_file_change(Some(original), Some(changed)),
            ConfigFileChange::Changed {
                previous: original,
                current: changed,
            }
        );
    }
}

#[test]
fn disappeared_config_classification_keeps_published_snapshot() {
    let coordinator = ReloadCoordinator::new(candidate(0)).unwrap();
    let original = coordinator.snapshot();
    let signature = FileSignature::new(10, 20, 30);

    assert!(matches!(
        classify_config_file_change(Some(signature), None),
        ConfigFileChange::Disappeared { .. }
    ));
    assert!(Arc::ptr_eq(&original, &coordinator.snapshot()));
    assert_eq!(coordinator.snapshot().revision(), 0);
}
