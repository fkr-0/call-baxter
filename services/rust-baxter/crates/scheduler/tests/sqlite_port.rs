//! Test-only SQLite realization of `SchedulerStorage` against Python schema v9.
//!
//! This file intentionally does not export a production writer. It exists to prove the storage
//! port against the real schema and SQL ownership predicates before any future single-writer
//! cutover grants Rust durable mutation authority.

use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use rust_baxter_scheduler::{
    Clock, ExecutionConfig, ExecutionOutcome, LeaseClaim, RetentionPolicy, RetentionPruneResult,
    ScheduleInterval, ScheduleSpec, ScheduleState, Scheduler, SchedulerStorage, Timestamp,
};
use serde_json::{Value, json};
use std::cell::Cell;
use std::collections::BTreeSet;
use std::rc::Rc;
use std::time::Duration;

const PYTHON_SCHEMA_V9: &str = include_str!(concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../../packages/call-baxter/src/call_baxter/store/schema.sql"
));

#[derive(Debug)]
enum TestStoreError {
    Sqlite(rusqlite::Error),
    InvalidTimestamp(String),
    InvalidConfig(String),
}

impl std::fmt::Display for TestStoreError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Sqlite(error) => error.fmt(formatter),
            Self::InvalidTimestamp(value) => write!(formatter, "invalid timestamp: {value}"),
            Self::InvalidConfig(value) => write!(formatter, "invalid schedule config: {value}"),
        }
    }
}

impl From<rusqlite::Error> for TestStoreError {
    fn from(value: rusqlite::Error) -> Self {
        Self::Sqlite(value)
    }
}

type Result<T> = std::result::Result<T, TestStoreError>;

#[derive(Clone)]
struct TestClock(Rc<Cell<Timestamp>>);

impl TestClock {
    fn at(now: Timestamp) -> Self {
        Self(Rc::new(Cell::new(now)))
    }

    fn set(&self, now: Timestamp) {
        self.0.set(now);
    }
}

impl Clock for TestClock {
    fn now(&self) -> Timestamp {
        self.0.get()
    }
}

#[derive(Debug, Clone)]
struct DesiredSchedule {
    name: &'static str,
    poller: &'static str,
    interval_seconds: u64,
    enabled: bool,
    execution: ExecutionConfig,
}

struct SqliteTestStore {
    conn: Connection,
}

impl SqliteTestStore {
    fn new() -> Self {
        let conn = Connection::open_in_memory().expect("in-memory sqlite");
        conn.execute_batch("PRAGMA foreign_keys = ON;")
            .expect("foreign keys");
        conn.execute_batch(PYTHON_SCHEMA_V9)
            .expect("python schema v9");
        conn.pragma_update(None, "user_version", 9)
            .expect("schema version");
        Self { conn }
    }

    fn sync_schedules(&mut self, desired: &[DesiredSchedule], now: Timestamp) -> Result<()> {
        let now_iso = timestamp_to_iso(now);
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut names = BTreeSet::new();

        for schedule in desired {
            names.insert(schedule.name);
            let config_json = execution_json(&schedule.execution).to_string();
            tx.execute(
                "INSERT INTO schedules (
                   name, poller, interval_seconds, enabled, config_json, created_at, updated_at
                 ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?6)
                 ON CONFLICT(name) DO UPDATE SET
                   poller=excluded.poller,
                   interval_seconds=excluded.interval_seconds,
                   enabled=excluded.enabled,
                   config_json=excluded.config_json,
                   updated_at=excluded.updated_at",
                params![
                    schedule.name,
                    schedule.poller,
                    i64::try_from(schedule.interval_seconds).map_err(|_| {
                        TestStoreError::InvalidConfig(schedule.interval_seconds.to_string())
                    })?,
                    i64::from(schedule.enabled),
                    config_json,
                    now_iso,
                ],
            )?;
        }

        if names.is_empty() {
            tx.execute(
                "UPDATE schedules SET enabled = 0, updated_at = ?1",
                [&now_iso],
            )?;
        } else {
            let existing = {
                let mut stmt = tx.prepare("SELECT name FROM schedules")?;
                stmt.query_map([], |row| row.get::<_, String>(0))?
                    .collect::<std::result::Result<Vec<_>, _>>()?
            };
            for name in existing {
                if !names.contains(name.as_str()) {
                    tx.execute(
                        "UPDATE schedules SET enabled = 0, updated_at = ?1 WHERE name = ?2",
                        params![now_iso, name],
                    )?;
                }
            }
        }

        tx.commit()?;
        Ok(())
    }

    fn schedule_enabled(&self, name: &str) -> bool {
        self.conn
            .query_row(
                "SELECT enabled FROM schedules WHERE name = ?1",
                [name],
                |row| row.get::<_, i64>(0),
            )
            .expect("schedule exists")
            != 0
    }

    fn schedule_poller(&self, name: &str) -> String {
        self.conn
            .query_row(
                "SELECT poller FROM schedules WHERE name = ?1",
                [name],
                |row| row.get(0),
            )
            .expect("schedule exists")
    }

    fn claim_count(&self) -> i64 {
        self.conn
            .query_row("SELECT COUNT(*) FROM schedule_claims", [], |row| row.get(0))
            .expect("claim count")
    }

    fn backoff(&self, name: &str) -> Result<Option<Timestamp>> {
        read_plugin_timestamp(&self.conn, "system.schedule_backoff", name)
    }

    fn insert_history_fixture(&self, event_ref: &str, action_ref: &str, created_at: Timestamp) {
        let at = timestamp_to_iso(created_at);
        self.conn
            .execute(
                "INSERT INTO events (
                   ref, source, kind, occurred_at, attrs_json, cancel_propagation, received_at
                 ) VALUES (?1, 'system', 'system.test', ?2, '{}', 0, ?2)",
                params![event_ref, at],
            )
            .expect("insert event fixture");
        self.conn
            .execute(
                "INSERT INTO actions (ref, kind, args_json, status, created_at, event_ref)
                 VALUES (?1, 'system.test', '{}', 'success', ?2, ?3)",
                params![action_ref, at, event_ref],
            )
            .expect("insert action fixture");
    }
}

impl SchedulerStorage for SqliteTestStore {
    type Error = TestStoreError;

    fn load_schedule(&self, name: &str) -> Result<Option<ScheduleState>> {
        let row = self
            .conn
            .query_row(
                "SELECT poller, interval_seconds, enabled, config_json, last_run_at
                 FROM schedules WHERE name = ?1",
                [name],
                |row| {
                    Ok((
                        row.get::<_, String>(0)?,
                        row.get::<_, i64>(1)?,
                        row.get::<_, i64>(2)?,
                        row.get::<_, String>(3)?,
                        row.get::<_, Option<String>>(4)?,
                    ))
                },
            )
            .optional()?;
        let Some((poller, interval_seconds, enabled, config_json, last_run_at)) = row else {
            return Ok(None);
        };

        let claim = self
            .conn
            .query_row(
                "SELECT owner_token, lease_expires_at, claimed_at
                 FROM schedule_claims WHERE schedule_name = ?1",
                [name],
                |row| {
                    Ok((
                        row.get::<_, String>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, String>(2)?,
                    ))
                },
            )
            .optional()?
            .map(
                |(owner_token, lease_expires_at, claimed_at)| -> Result<LeaseClaim> {
                    let claimed_at = iso_to_timestamp(&claimed_at)?;
                    let lease_expires_at = iso_to_timestamp(&lease_expires_at)?;
                    let lease_duration = duration_between(claimed_at, lease_expires_at)?;
                    Ok(LeaseClaim {
                        schedule_name: name.to_owned(),
                        owner_token,
                        claimed_at,
                        lease_expires_at,
                        lease_duration,
                    })
                },
            )
            .transpose()?;

        Ok(Some(ScheduleState {
            spec: ScheduleSpec {
                name: name.to_owned(),
                poller,
                enabled: enabled != 0,
                interval: ScheduleInterval::from_secs(
                    u64::try_from(interval_seconds)
                        .map_err(|_| TestStoreError::InvalidConfig(config_json.clone()))?,
                )
                .map_err(|_| TestStoreError::InvalidConfig(config_json.clone()))?,
                execution: execution_from_json(&config_json)?,
            },
            last_run_at: last_run_at.as_deref().map(iso_to_timestamp).transpose()?,
            claim,
            error_backoff_until: self.backoff(name)?,
        }))
    }

    fn try_claim_schedule(&mut self, candidate: &LeaseClaim) -> Result<bool> {
        let now_iso = timestamp_to_iso(candidate.claimed_at);
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let schedule = tx
            .query_row(
                "SELECT enabled, interval_seconds, last_run_at
                 FROM schedules WHERE name = ?1",
                [&candidate.schedule_name],
                |row| {
                    Ok((
                        row.get::<_, i64>(0)?,
                        row.get::<_, i64>(1)?,
                        row.get::<_, Option<String>>(2)?,
                    ))
                },
            )
            .optional()?;
        let Some((enabled, interval_seconds, last_run_at)) = schedule else {
            return Ok(false);
        };
        if enabled == 0 {
            return Ok(false);
        }
        if let Some(last_run_at) = last_run_at {
            let last = iso_to_timestamp(&last_run_at)?;
            let interval = Duration::from_secs(
                u64::try_from(interval_seconds)
                    .map_err(|_| TestStoreError::InvalidConfig(interval_seconds.to_string()))?,
            );
            if elapsed(candidate.claimed_at, last).is_none_or(|value| value < interval) {
                return Ok(false);
            }
        }

        let claim_expiry = tx
            .query_row(
                "SELECT lease_expires_at FROM schedule_claims WHERE schedule_name = ?1",
                [&candidate.schedule_name],
                |row| row.get::<_, String>(0),
            )
            .optional()?;
        if let Some(claim_expiry) = claim_expiry {
            if iso_to_timestamp(&claim_expiry)? > candidate.claimed_at {
                return Ok(false);
            }
        }

        tx.execute(
            "INSERT INTO schedule_claims (
               schedule_name, owner_token, lease_expires_at, claimed_at
             ) VALUES (?1, ?2, ?3, ?4)
             ON CONFLICT(schedule_name) DO UPDATE SET
               owner_token=excluded.owner_token,
               lease_expires_at=excluded.lease_expires_at,
               claimed_at=excluded.claimed_at",
            params![
                candidate.schedule_name,
                candidate.owner_token,
                timestamp_to_iso(candidate.lease_expires_at),
                now_iso,
            ],
        )?;
        tx.commit()?;
        Ok(true)
    }

    fn renew_schedule_claim(&mut self, claim: &LeaseClaim, now: Timestamp) -> Result<bool> {
        let now_iso = timestamp_to_iso(now);
        let lease_expires_at = timestamp_to_iso(now.saturating_add(claim.lease_duration));
        let cursor = self.conn.execute(
            "UPDATE schedule_claims SET lease_expires_at = ?1
             WHERE schedule_name = ?2 AND owner_token = ?3 AND lease_expires_at > ?4",
            params![
                lease_expires_at,
                claim.schedule_name,
                claim.owner_token,
                now_iso
            ],
        )?;
        Ok(cursor == 1)
    }

    fn finalize_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        completed_at: Timestamp,
    ) -> Result<bool> {
        let completed_at_iso = timestamp_to_iso(completed_at);
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let current = tx
            .query_row(
                "SELECT owner_token, lease_expires_at FROM schedule_claims
                 WHERE schedule_name = ?1",
                [&claim.schedule_name],
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
            )
            .optional()?;
        let Some((owner_token, lease_expires_at)) = current else {
            return Ok(false);
        };
        if owner_token != claim.owner_token || iso_to_timestamp(&lease_expires_at)? <= completed_at
        {
            return Ok(false);
        }

        tx.execute(
            "UPDATE schedules SET last_run_at = ?1, updated_at = ?1 WHERE name = ?2",
            params![completed_at_iso, claim.schedule_name],
        )?;
        tx.execute(
            "DELETE FROM schedule_claims WHERE schedule_name = ?1 AND owner_token = ?2",
            params![claim.schedule_name, claim.owner_token],
        )?;
        tx.commit()?;
        Ok(true)
    }

    fn set_schedule_backoff(
        &mut self,
        schedule_name: &str,
        until: Option<Timestamp>,
    ) -> Result<()> {
        let value = until
            .map(timestamp_to_iso)
            .map_or(Value::Null, Value::String);
        set_plugin_value(
            &self.conn,
            "system.schedule_backoff",
            schedule_name,
            &value,
            Timestamp::from_unix_micros(0),
        )
    }

    fn last_retention_cleanup(&self) -> Result<Option<Timestamp>> {
        read_plugin_timestamp(&self.conn, "system.retention", "last_cleanup_at")
    }

    fn prune_history(
        &mut self,
        now: Timestamp,
        policy: &RetentionPolicy,
    ) -> Result<RetentionPruneResult> {
        let mut events_deleted = 0;
        let mut actions_deleted = 0;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if let Some(days) = policy.events_days {
            let cutoff = timestamp_to_iso(subtract_days(now, days));
            events_deleted = tx.execute("DELETE FROM events WHERE received_at < ?1", [&cutoff])?;
        }
        if let Some(days) = policy.actions_days {
            let cutoff = timestamp_to_iso(subtract_days(now, days));
            actions_deleted = tx.execute("DELETE FROM actions WHERE created_at < ?1", [&cutoff])?;
        }
        tx.commit()?;
        Ok(RetentionPruneResult {
            events_deleted: events_deleted as u64,
            actions_deleted: actions_deleted as u64,
        })
    }

    fn set_last_retention_cleanup(&mut self, now: Timestamp) -> Result<()> {
        set_plugin_value(
            &self.conn,
            "system.retention",
            "last_cleanup_at",
            &Value::String(timestamp_to_iso(now)),
            now,
        )
    }
}

fn execution_json(config: &ExecutionConfig) -> Value {
    let mut values = serde_json::Map::new();
    if let Some(value) = config.execution_lease_seconds {
        values.insert("execution_lease_seconds".to_owned(), json!(value));
    }
    if let Some(value) = config.execution_heartbeat_seconds {
        values.insert("execution_heartbeat_seconds".to_owned(), json!(value));
    }
    if let Some(value) = config.error_backoff_seconds {
        values.insert("error_backoff_seconds".to_owned(), json!(value));
    }
    Value::Object(values)
}

fn execution_from_json(raw: &str) -> Result<ExecutionConfig> {
    let value: Value =
        serde_json::from_str(raw).map_err(|_| TestStoreError::InvalidConfig(raw.to_owned()))?;
    let object = value
        .as_object()
        .ok_or_else(|| TestStoreError::InvalidConfig(raw.to_owned()))?;
    Ok(ExecutionConfig {
        execution_lease_seconds: optional_f64(object, "execution_lease_seconds", raw)?,
        execution_heartbeat_seconds: optional_f64(object, "execution_heartbeat_seconds", raw)?,
        error_backoff_seconds: optional_f64(object, "error_backoff_seconds", raw)?,
    })
}

fn optional_f64(
    object: &serde_json::Map<String, Value>,
    key: &str,
    raw: &str,
) -> Result<Option<f64>> {
    object
        .get(key)
        .map(|value| {
            value
                .as_f64()
                .ok_or_else(|| TestStoreError::InvalidConfig(raw.to_owned()))
        })
        .transpose()
}

fn set_plugin_value(
    conn: &Connection,
    namespace: &str,
    state_key: &str,
    value: &Value,
    now: Timestamp,
) -> Result<()> {
    conn.execute(
        "INSERT INTO plugin_state (namespace, state_key, value_json, updated_at)
         VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(namespace, state_key) DO UPDATE SET
           value_json=excluded.value_json, updated_at=excluded.updated_at",
        params![
            namespace,
            state_key,
            value.to_string(),
            timestamp_to_iso(now)
        ],
    )?;
    Ok(())
}

fn read_plugin_timestamp(
    conn: &Connection,
    namespace: &str,
    state_key: &str,
) -> Result<Option<Timestamp>> {
    let raw = conn
        .query_row(
            "SELECT value_json FROM plugin_state WHERE namespace = ?1 AND state_key = ?2",
            params![namespace, state_key],
            |row| row.get::<_, String>(0),
        )
        .optional()?;
    let Some(raw) = raw else {
        return Ok(None);
    };
    match serde_json::from_str::<Value>(&raw)
        .map_err(|_| TestStoreError::InvalidTimestamp(raw.clone()))?
    {
        Value::Null => Ok(None),
        Value::String(value) => iso_to_timestamp(&value).map(Some),
        _ => Err(TestStoreError::InvalidTimestamp(raw)),
    }
}

fn duration_between(start: Timestamp, end: Timestamp) -> Result<Duration> {
    let micros = end
        .as_unix_micros()
        .checked_sub(start.as_unix_micros())
        .filter(|value| *value >= 0)
        .ok_or_else(|| TestStoreError::InvalidTimestamp(timestamp_to_iso(end)))?;
    Ok(Duration::from_micros(micros as u64))
}

fn elapsed(now: Timestamp, earlier: Timestamp) -> Option<Duration> {
    now.as_unix_micros()
        .checked_sub(earlier.as_unix_micros())
        .filter(|value| *value >= 0)
        .map(|micros| Duration::from_micros(micros as u64))
}

fn subtract_days(now: Timestamp, days: u32) -> Timestamp {
    const MICROS_PER_DAY: i128 = 86_400_000_000;
    let value = i128::from(now.as_unix_micros()) - i128::from(days) * MICROS_PER_DAY;
    Timestamp::from_unix_micros(value.clamp(i128::from(i64::MIN), i128::from(i64::MAX)) as i64)
}

fn timestamp_to_iso(timestamp: Timestamp) -> String {
    let micros = timestamp.as_unix_micros();
    let seconds = micros.div_euclid(1_000_000);
    let fractional = micros.rem_euclid(1_000_000);
    let days = seconds.div_euclid(86_400);
    let seconds_of_day = seconds.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    let hour = seconds_of_day / 3_600;
    let minute = (seconds_of_day % 3_600) / 60;
    let second = seconds_of_day % 60;
    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}.{fractional:06}+00:00")
}

fn iso_to_timestamp(value: &str) -> Result<Timestamp> {
    if value.len() != 32
        || &value[4..5] != "-"
        || &value[7..8] != "-"
        || &value[10..11] != "T"
        || &value[13..14] != ":"
        || &value[16..17] != ":"
        || &value[19..20] != "."
        || &value[26..] != "+00:00"
    {
        return Err(TestStoreError::InvalidTimestamp(value.to_owned()));
    }
    let parse = |range: std::ops::Range<usize>| {
        value[range]
            .parse::<i64>()
            .map_err(|_| TestStoreError::InvalidTimestamp(value.to_owned()))
    };
    let year = parse(0..4)?;
    let month = parse(5..7)?;
    let day = parse(8..10)?;
    let hour = parse(11..13)?;
    let minute = parse(14..16)?;
    let second = parse(17..19)?;
    let fractional = parse(20..26)?;
    if !(1..=12).contains(&month)
        || !(1..=31).contains(&day)
        || hour > 23
        || minute > 59
        || second > 59
    {
        return Err(TestStoreError::InvalidTimestamp(value.to_owned()));
    }
    let days = days_from_civil(year, month, day);
    let seconds = days
        .checked_mul(86_400)
        .and_then(|base| base.checked_add(hour * 3_600 + minute * 60 + second))
        .ok_or_else(|| TestStoreError::InvalidTimestamp(value.to_owned()))?;
    let micros = seconds
        .checked_mul(1_000_000)
        .and_then(|base| base.checked_add(fractional))
        .ok_or_else(|| TestStoreError::InvalidTimestamp(value.to_owned()))?;
    Ok(Timestamp::from_unix_micros(micros))
}

fn days_from_civil(year: i64, month: i64, day: i64) -> i64 {
    let adjusted_year = year - i64::from(month <= 2);
    let era = adjusted_year.div_euclid(400);
    let year_of_era = adjusted_year - era * 400;
    let shifted_month = month + if month > 2 { -3 } else { 9 };
    let day_of_year = (153 * shifted_month + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era - 719_468
}

fn civil_from_days(days: i64) -> (i64, i64, i64) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let day_of_era = z - era * 146_097;
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let mut year = year_of_era + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_prime = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_prime + 2) / 5 + 1;
    let month = month_prime + if month_prime < 10 { 3 } else { -9 };
    year += i64::from(month <= 2);
    (year, month, day)
}

#[test]
fn real_schema_claim_renew_finalize_and_backoff_match_python_contract() {
    let mut store = SqliteTestStore::new();
    store
        .sync_schedules(
            &[DesiredSchedule {
                name: "heartbeat",
                poller: "system.heartbeat",
                interval_seconds: 1,
                enabled: true,
                execution: ExecutionConfig {
                    execution_lease_seconds: Some(3.0),
                    error_backoff_seconds: Some(30.0),
                    ..ExecutionConfig::default()
                },
            }],
            Timestamp::from_unix_micros(0),
        )
        .unwrap();
    let clock = TestClock::at(Timestamp::from_unix_micros(0));
    let mut scheduler = Scheduler::new(store, clock.clone());
    let claim = scheduler
        .try_claim("heartbeat", "owner-a")
        .unwrap()
        .expect("first owner claims");
    assert!(
        scheduler
            .try_claim("heartbeat", "owner-b")
            .unwrap()
            .is_none()
    );

    clock.set(Timestamp::from_unix_micros(1_000_000));
    assert!(matches!(
        scheduler.heartbeat(&claim.lease).unwrap(),
        rust_baxter_scheduler::HeartbeatOutcome::Renewed { .. }
    ));
    clock.set(Timestamp::from_unix_micros(2_000_000));
    let result = scheduler
        .complete_run_with_heartbeat(
            &claim,
            &Default::default(),
            ExecutionOutcome::Failure {
                error: "poller failed".to_owned(),
            },
        )
        .unwrap();
    assert!(result.lease_valid);
    assert_eq!(
        result.backoff_until,
        Some(Timestamp::from_unix_micros(32_000_000))
    );
    assert_eq!(scheduler.storage().claim_count(), 0);
    assert_eq!(
        scheduler.storage().backoff("heartbeat").unwrap(),
        Some(Timestamp::from_unix_micros(32_000_000))
    );

    clock.set(Timestamp::from_unix_micros(33_000_000));
    let second = scheduler
        .try_claim("heartbeat", "owner-b")
        .unwrap()
        .expect("backoff expired and interval elapsed");
    clock.set(Timestamp::from_unix_micros(33_500_000));
    let success = scheduler
        .complete_run_with_heartbeat(
            &second,
            &Default::default(),
            ExecutionOutcome::Success {
                emitted_refs: vec!["evt:success".to_owned()],
            },
        )
        .unwrap();
    assert!(success.lease_valid);
    assert_eq!(success.emitted_refs, vec!["evt:success"]);
    assert_eq!(scheduler.storage().backoff("heartbeat").unwrap(), None);
}

#[test]
fn real_schema_expired_or_wrong_owner_cannot_finalize() {
    let mut store = SqliteTestStore::new();
    store
        .sync_schedules(
            &[DesiredSchedule {
                name: "heartbeat",
                poller: "system.heartbeat",
                interval_seconds: 1,
                enabled: true,
                execution: ExecutionConfig {
                    execution_lease_seconds: Some(1.0),
                    ..ExecutionConfig::default()
                },
            }],
            Timestamp::from_unix_micros(0),
        )
        .unwrap();
    let mut scheduler = Scheduler::new(store, TestClock::at(Timestamp::from_unix_micros(0)));
    let claim = scheduler
        .try_claim("heartbeat", "owner-a")
        .unwrap()
        .expect("claim");
    let mut wrong = claim.lease.clone();
    wrong.owner_token = "owner-b".to_owned();
    assert!(
        !scheduler
            .storage_mut()
            .finalize_schedule_claim(&wrong, Timestamp::from_unix_micros(500_000))
            .unwrap()
    );
    assert!(
        !scheduler
            .storage_mut()
            .finalize_schedule_claim(&claim.lease, Timestamp::from_unix_micros(1_000_000))
            .unwrap()
    );
    assert_eq!(scheduler.storage().claim_count(), 1);
}

#[test]
fn real_schema_sync_is_transactional_last_duplicate_wins_and_disables_stale() {
    let mut store = SqliteTestStore::new();
    store
        .sync_schedules(
            &[
                DesiredSchedule {
                    name: "alpha",
                    poller: "system.first",
                    interval_seconds: 60,
                    enabled: true,
                    execution: ExecutionConfig::default(),
                },
                DesiredSchedule {
                    name: "stale",
                    poller: "system.stale",
                    interval_seconds: 60,
                    enabled: true,
                    execution: ExecutionConfig::default(),
                },
            ],
            Timestamp::from_unix_micros(0),
        )
        .unwrap();
    store
        .sync_schedules(
            &[
                DesiredSchedule {
                    name: "alpha",
                    poller: "system.old",
                    interval_seconds: 60,
                    enabled: true,
                    execution: ExecutionConfig::default(),
                },
                DesiredSchedule {
                    name: "alpha",
                    poller: "system.new",
                    interval_seconds: 120,
                    enabled: true,
                    execution: ExecutionConfig::default(),
                },
            ],
            Timestamp::from_unix_micros(1_000_000),
        )
        .unwrap();

    assert_eq!(store.schedule_poller("alpha"), "system.new");
    assert!(!store.schedule_enabled("stale"));
    assert_eq!(
        store
            .load_schedule("alpha")
            .unwrap()
            .unwrap()
            .spec
            .interval
            .duration(),
        Duration::from_secs(120)
    );
}

#[test]
fn real_schema_sync_rolls_back_all_rows_on_mid_plan_failure() {
    let mut store = SqliteTestStore::new();
    store
        .sync_schedules(
            &[DesiredSchedule {
                name: "alpha",
                poller: "system.original",
                interval_seconds: 60,
                enabled: true,
                execution: ExecutionConfig::default(),
            }],
            Timestamp::from_unix_micros(0),
        )
        .unwrap();

    let error = store
        .sync_schedules(
            &[
                DesiredSchedule {
                    name: "alpha",
                    poller: "system.partial-update",
                    interval_seconds: 120,
                    enabled: true,
                    execution: ExecutionConfig::default(),
                },
                DesiredSchedule {
                    name: "overflow",
                    poller: "system.invalid",
                    interval_seconds: u64::MAX,
                    enabled: true,
                    execution: ExecutionConfig::default(),
                },
            ],
            Timestamp::from_unix_micros(1_000_000),
        )
        .expect_err("invalid second row must abort the transaction");

    assert!(matches!(error, TestStoreError::InvalidConfig(_)));
    assert_eq!(store.schedule_poller("alpha"), "system.original");
    assert!(store.load_schedule("overflow").unwrap().is_none());
}

#[test]
fn real_schema_retention_uses_python_cutoffs_and_foreign_keys() {
    let mut store = SqliteTestStore::new();
    let now = Timestamp::from_unix_micros(10 * 86_400_000_000);
    store.insert_history_fixture(
        "evt:old",
        "act:old",
        Timestamp::from_unix_micros(86_400_000_000),
    );
    store.insert_history_fixture(
        "evt:new",
        "act:new",
        Timestamp::from_unix_micros(9 * 86_400_000_000),
    );
    let event_policy = RetentionPolicy::new(true, Duration::from_secs(60), Some(7), None).unwrap();
    let event_result = store.prune_history(now, &event_policy).unwrap();
    assert_eq!(event_result.events_deleted, 1);
    assert_eq!(event_result.actions_deleted, 0);

    let old_action_event: Option<String> = store
        .conn
        .query_row(
            "SELECT event_ref FROM actions WHERE ref = 'act:old'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(old_action_event, None);

    let action_policy = RetentionPolicy::new(true, Duration::from_secs(60), None, Some(7)).unwrap();
    let action_result = store.prune_history(now, &action_policy).unwrap();
    assert_eq!(action_result.events_deleted, 0);
    assert_eq!(action_result.actions_deleted, 1);
    let retained_events: i64 = store
        .conn
        .query_row("SELECT COUNT(*) FROM events", [], |row| row.get(0))
        .unwrap();
    assert_eq!(retained_events, 1);
}

#[test]
fn real_schema_retention_cadence_persists_last_cleanup_state() {
    let store = SqliteTestStore::new();
    let now = Timestamp::from_unix_micros(10 * 86_400_000_000);
    store.insert_history_fixture(
        "evt:old",
        "act:old",
        Timestamp::from_unix_micros(86_400_000_000),
    );
    let policy = RetentionPolicy::new(true, Duration::from_secs(3_600), Some(7), None).unwrap();
    let mut scheduler = Scheduler::new(store, TestClock::at(now));

    let first = scheduler
        .run_retention_cleanup(&policy, false)
        .unwrap()
        .expect("first cleanup is immediately due");
    assert_eq!(first.events_deleted, 1);
    assert_eq!(
        scheduler.storage().last_retention_cleanup().unwrap(),
        Some(now)
    );
    assert_eq!(
        scheduler.run_retention_cleanup(&policy, false).unwrap(),
        None
    );
}

#[test]
fn deleting_schedule_cascades_claim_in_real_python_schema() {
    let mut store = SqliteTestStore::new();
    store
        .sync_schedules(
            &[DesiredSchedule {
                name: "heartbeat",
                poller: "system.heartbeat",
                interval_seconds: 60,
                enabled: true,
                execution: ExecutionConfig::default(),
            }],
            Timestamp::from_unix_micros(0),
        )
        .unwrap();
    let mut scheduler = Scheduler::new(store, TestClock::at(Timestamp::from_unix_micros(0)));
    assert!(
        scheduler
            .try_claim("heartbeat", "owner-a")
            .unwrap()
            .is_some()
    );
    assert_eq!(scheduler.storage().claim_count(), 1);
    scheduler
        .storage_mut()
        .conn
        .execute("DELETE FROM schedules WHERE name = 'heartbeat'", [])
        .unwrap();
    assert_eq!(scheduler.storage().claim_count(), 0);
}
