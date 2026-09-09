use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use call_baxter_store::{CURRENT_SCHEMA_VERSION, ReadOnlyStore};
use chrono::{DateTime, SecondsFormat, Utc};
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use rust_baxter_scheduler::{
    Clock, ExecutionConfig, LeaseClaim, RetentionPolicy, RetentionPruneResult, ScheduleInterval,
    ScheduleSpec, ScheduleState, SchedulerStorage, Timestamp,
};
use serde_json::Value;

use crate::{DesiredSchedule, Result, RuntimeError};

const BUSY_TIMEOUT: Duration = Duration::from_secs(5);
const REQUIRED_SCHEDULER_TABLES: &[&str] = &["schedules", "schedule_claims", "plugin_state"];

#[derive(Debug, Clone, Copy, Default)]
pub struct SystemClock;

impl Clock for SystemClock {
    fn now(&self) -> Timestamp {
        system_timestamp()
    }
}

/// Production writable adapter for the scheduler durability domain.
///
/// It never initializes or migrates a database. The existing file must already pass the Rust store
/// compatibility gate for schema v9. This prevents a scheduler deployment from silently creating a
/// second or partially migrated durable universe.
pub struct SqliteSchedulerStore {
    path: PathBuf,
    conn: Connection,
}

impl SqliteSchedulerStore {
    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        let requested = path.as_ref();
        if requested.as_os_str().is_empty() || requested == Path::new(":memory:") {
            return Err(RuntimeError::InvalidDatabasePath(requested.to_path_buf()));
        }

        // Reuse the existing fail-closed schema/evidence validator before granting write access.
        let read_only = ReadOnlyStore::open_read_only(requested)?;
        let canonical = read_only.path().to_path_buf();
        drop(read_only);

        let conn = open_write_connection(&canonical)?;
        validate_scheduler_tables(&conn)?;
        Ok(Self {
            path: canonical,
            conn,
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn sync_schedules(&mut self, schedules: &[DesiredSchedule], now: Timestamp) -> Result<()> {
        let now_iso = timestamp_to_iso(now)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut names = BTreeSet::new();

        for schedule in schedules {
            if schedule.name.trim().is_empty() || schedule.poller.trim().is_empty() {
                return Err(RuntimeError::SchedulerConfig(
                    "schedule name and poller must not be empty".into(),
                ));
            }
            if schedule.interval_seconds == 0 {
                return Err(RuntimeError::SchedulerConfig(format!(
                    "schedule {:?} interval_seconds must be positive",
                    schedule.name
                )));
            }
            if !schedule.config.is_object() {
                return Err(RuntimeError::SchedulerConfig(format!(
                    "schedule {:?} config must be a JSON object",
                    schedule.name
                )));
            }
            let interval = i64::try_from(schedule.interval_seconds).map_err(|_| {
                RuntimeError::SchedulerConfig(format!(
                    "schedule {:?} interval_seconds exceeds SQLite INTEGER range",
                    schedule.name
                ))
            })?;
            names.insert(schedule.name.clone());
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
                    interval,
                    i64::from(schedule.enabled),
                    serde_json::to_string(&schedule.config)?,
                    now_iso,
                ],
            )?;
        }

        let existing = {
            let mut statement = tx.prepare("SELECT name FROM schedules")?;
            statement
                .query_map([], |row| row.get::<_, String>(0))?
                .collect::<std::result::Result<Vec<_>, _>>()?
        };
        for name in existing {
            if !names.contains(&name) {
                tx.execute(
                    "UPDATE schedules SET enabled = 0, updated_at = ?1 WHERE name = ?2",
                    params![now_iso, name],
                )?;
            }
        }

        tx.commit()?;
        Ok(())
    }

    pub fn enabled_schedule_names(&self) -> Result<Vec<String>> {
        let mut statement = self
            .conn
            .prepare("SELECT name FROM schedules WHERE enabled = 1 ORDER BY name ASC")?;
        Ok(statement
            .query_map([], |row| row.get::<_, String>(0))?
            .collect::<std::result::Result<Vec<_>, _>>()?)
    }

    pub fn poller_config(&self, name: &str) -> Result<Value> {
        let raw: String = self.conn.query_row(
            "SELECT config_json FROM schedules WHERE name = ?1",
            [name],
            |row| row.get(0),
        )?;
        let value: Value = serde_json::from_str(&raw)?;
        if !value.is_object() {
            return Err(RuntimeError::SchedulerConfig(format!(
                "persisted config for schedule {name:?} is not an object"
            )));
        }
        Ok(value)
    }

    pub fn renew_claim_once(path: &Path, claim: &LeaseClaim) -> Result<bool> {
        let mut store = Self::open(path)?;
        store.renew_schedule_claim(claim, system_timestamp())
    }

    pub fn raw_connection(&self) -> &Connection {
        &self.conn
    }
}

impl SchedulerStorage for SqliteSchedulerStore {
    type Error = RuntimeError;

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
        let interval_seconds = u64::try_from(interval_seconds).map_err(|_| {
            RuntimeError::SchedulerConfig(format!(
                "schedule {name:?} has negative interval_seconds"
            ))
        })?;
        let interval = ScheduleInterval::from_secs(interval_seconds)
            .map_err(|error| RuntimeError::SchedulerConfig(error.to_string()))?;
        let config: Value = serde_json::from_str(&config_json)?;
        let execution = execution_config(&config, name)?;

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
                interval,
                execution,
            },
            last_run_at: last_run_at.as_deref().map(iso_to_timestamp).transpose()?,
            claim,
            error_backoff_until: read_plugin_timestamp(
                &self.conn,
                "system.schedule_backoff",
                name,
            )?,
        }))
    }

    fn try_claim_schedule(&mut self, candidate: &LeaseClaim) -> Result<bool> {
        let now_iso = timestamp_to_iso(candidate.claimed_at)?;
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
            let last_run = iso_to_timestamp(&last_run_at)?;
            let interval = Duration::from_secs(u64::try_from(interval_seconds).map_err(|_| {
                RuntimeError::SchedulerConfig(format!(
                    "schedule {:?} has invalid interval_seconds",
                    candidate.schedule_name
                ))
            })?);
            if elapsed(candidate.claimed_at, last_run).is_none_or(|value| value < interval) {
                return Ok(false);
            }
        }
        if let Some(backoff_until) =
            read_plugin_timestamp(&tx, "system.schedule_backoff", &candidate.schedule_name)?
            && backoff_until > candidate.claimed_at
        {
            return Ok(false);
        }

        let claim_expiry = tx
            .query_row(
                "SELECT lease_expires_at FROM schedule_claims WHERE schedule_name = ?1",
                [&candidate.schedule_name],
                |row| row.get::<_, String>(0),
            )
            .optional()?;
        if let Some(claim_expiry) = claim_expiry
            && iso_to_timestamp(&claim_expiry)? > candidate.claimed_at
        {
            return Ok(false);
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
                timestamp_to_iso(candidate.lease_expires_at)?,
                now_iso,
            ],
        )?;
        tx.commit()?;
        Ok(true)
    }

    fn renew_schedule_claim(&mut self, claim: &LeaseClaim, now: Timestamp) -> Result<bool> {
        let cursor = self.conn.execute(
            "UPDATE schedule_claims SET lease_expires_at = ?1
             WHERE schedule_name = ?2 AND owner_token = ?3 AND lease_expires_at > ?4",
            params![
                timestamp_to_iso(now.saturating_add(claim.lease_duration))?,
                claim.schedule_name,
                claim.owner_token,
                timestamp_to_iso(now)?,
            ],
        )?;
        Ok(cursor == 1)
    }

    fn finalize_schedule_claim(
        &mut self,
        claim: &LeaseClaim,
        completed_at: Timestamp,
    ) -> Result<bool> {
        let completed_at_iso = timestamp_to_iso(completed_at)?;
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
        let value = match until {
            Some(until) => Value::String(timestamp_to_iso(until)?),
            None => Value::Null,
        };
        set_plugin_value(
            &self.conn,
            "system.schedule_backoff",
            schedule_name,
            &value,
            system_timestamp(),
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
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut events_deleted = 0usize;
        let mut actions_deleted = 0usize;
        if let Some(days) = policy.events_days {
            let cutoff = timestamp_to_iso(subtract_days(now, days))?;
            events_deleted = tx.execute("DELETE FROM events WHERE received_at < ?1", [&cutoff])?;
        }
        if let Some(days) = policy.actions_days {
            let cutoff = timestamp_to_iso(subtract_days(now, days))?;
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
            &Value::String(timestamp_to_iso(now)?),
            now,
        )
    }
}

fn open_write_connection(path: &Path) -> Result<Connection> {
    let metadata = fs::metadata(path)?;
    if !metadata.is_file() {
        return Err(RuntimeError::InvalidDatabasePath(path.to_path_buf()));
    }
    let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(BUSY_TIMEOUT)?;
    conn.pragma_update(None, "foreign_keys", "ON")?;
    let schema_version: i64 = conn.pragma_query_value(None, "user_version", |row| row.get(0))?;
    if schema_version != CURRENT_SCHEMA_VERSION {
        return Err(RuntimeError::SchedulerConfig(format!(
            "unsupported SQLite schema version {schema_version}; expected {CURRENT_SCHEMA_VERSION}"
        )));
    }
    Ok(conn)
}

fn validate_scheduler_tables(conn: &Connection) -> Result<()> {
    for table in REQUIRED_SCHEDULER_TABLES {
        let present: Option<i64> = conn
            .query_row(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?1",
                [table],
                |row| row.get(0),
            )
            .optional()?;
        if present.is_none() {
            return Err(RuntimeError::MissingSchedulerTable(table));
        }
    }
    Ok(())
}

fn execution_config(config: &Value, schedule_name: &str) -> Result<ExecutionConfig> {
    let object = config.as_object().ok_or_else(|| {
        RuntimeError::SchedulerConfig(format!(
            "persisted config for schedule {schedule_name:?} must be an object"
        ))
    })?;
    Ok(ExecutionConfig {
        execution_lease_seconds: optional_number(object, "execution_lease_seconds", schedule_name)?,
        execution_heartbeat_seconds: optional_number(
            object,
            "execution_heartbeat_seconds",
            schedule_name,
        )?,
        error_backoff_seconds: optional_number(object, "error_backoff_seconds", schedule_name)?,
    })
}

fn optional_number(
    object: &serde_json::Map<String, Value>,
    key: &str,
    schedule_name: &str,
) -> Result<Option<f64>> {
    object
        .get(key)
        .map(|value| {
            value.as_f64().ok_or_else(|| {
                RuntimeError::SchedulerConfig(format!(
                    "schedule {schedule_name:?} {key} must be numeric"
                ))
            })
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
            serde_json::to_string(value)?,
            timestamp_to_iso(now)?,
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
    match serde_json::from_str::<Value>(&raw)? {
        Value::Null => Ok(None),
        Value::String(value) => iso_to_timestamp(&value).map(Some),
        _ => Err(RuntimeError::SchedulerConfig(format!(
            "plugin state {namespace}/{state_key} must contain null or an ISO timestamp string"
        ))),
    }
}

fn system_timestamp() -> Timestamp {
    Timestamp::from_unix_micros(Utc::now().timestamp_micros())
}

fn timestamp_to_iso(timestamp: Timestamp) -> Result<String> {
    let value =
        DateTime::<Utc>::from_timestamp_micros(timestamp.as_unix_micros()).ok_or_else(|| {
            RuntimeError::SchedulerConfig(format!(
                "timestamp {} is outside chrono range",
                timestamp.as_unix_micros()
            ))
        })?;
    Ok(value.to_rfc3339_opts(SecondsFormat::Micros, false))
}

fn iso_to_timestamp(value: &str) -> Result<Timestamp> {
    let parsed = DateTime::parse_from_rfc3339(value)?;
    Ok(Timestamp::from_unix_micros(parsed.timestamp_micros()))
}

fn duration_between(start: Timestamp, end: Timestamp) -> Result<Duration> {
    let micros = end
        .as_unix_micros()
        .checked_sub(start.as_unix_micros())
        .filter(|value| *value >= 0)
        .ok_or_else(|| RuntimeError::SchedulerConfig("lease expiry precedes claim time".into()))?;
    Ok(Duration::from_micros(micros as u64))
}

fn elapsed(now: Timestamp, earlier: Timestamp) -> Option<Duration> {
    now.as_unix_micros()
        .checked_sub(earlier.as_unix_micros())
        .filter(|value| *value >= 0)
        .map(|value| Duration::from_micros(value as u64))
}

fn subtract_days(now: Timestamp, days: u32) -> Timestamp {
    const MICROS_PER_DAY: i128 = 86_400_000_000;
    let value = i128::from(now.as_unix_micros()) - i128::from(days) * MICROS_PER_DAY;
    Timestamp::from_unix_micros(value.clamp(i128::from(i64::MIN), i128::from(i64::MAX)) as i64)
}
