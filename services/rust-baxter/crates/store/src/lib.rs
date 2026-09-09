//! Read-only compatibility access to the current Call Baxter SQLite evidence store.
//!
//! This crate deliberately does not initialize, migrate, or write Call Baxter state. Schema
//! version 9 is the only accepted durable format in this phase. The canonical JSON helper matches
//! Python's `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)` for the
//! explicitly supported value subset; unsupported numeric representations fail closed.

use rusqlite::{Connection, OpenFlags, OptionalExtension, Row, Transaction};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;
use thiserror::Error;

pub const CURRENT_SCHEMA_VERSION: i64 = 9;
pub const ACTION_EVIDENCE_FINGERPRINT_VERSION: &str = "action-evidence-fingerprint/1";
pub const ACTION_EVIDENCE_LEGACY_UNBOUND_VERSION: &str =
    "action-evidence-fingerprint/legacy-unbound/1";

const BUSY_TIMEOUT: Duration = Duration::from_millis(5_000);

#[derive(Debug, Error)]
pub enum CanonicalJsonError {
    #[error(
        "unsupported JSON number at {path}: {representation}; only i64/u64 integers are proven compatible"
    )]
    UnsupportedNumber {
        path: String,
        representation: String,
    },
}

#[derive(Debug, Error)]
pub enum StoreError {
    #[error("invalid database path {path:?}: {reason}")]
    InvalidDatabasePath { path: PathBuf, reason: &'static str },
    #[error("failed to inspect database path {path:?}: {source}")]
    DatabasePathIo {
        path: PathBuf,
        #[source]
        source: std::io::Error,
    },
    #[error(transparent)]
    Sqlite(#[from] rusqlite::Error),
    #[error("unsupported SQLite schema version {found}; only version {supported} is supported")]
    UnsupportedSchemaVersion { found: i64, supported: i64 },
    #[error("required evidence table {table:?} is missing")]
    MissingTable { table: &'static str },
    #[error("required column {table}.{column} is missing")]
    MissingColumn {
        table: &'static str,
        column: &'static str,
    },
    #[error("required unique constraint is missing on {table}.{column}")]
    MissingUniqueConstraint {
        table: &'static str,
        column: &'static str,
    },
    #[error("column type mismatch for {table}.{column}: expected {expected}, found {found}")]
    ColumnTypeMismatch {
        table: &'static str,
        column: &'static str,
        expected: &'static str,
        found: String,
    },
    #[error(
        "column nullability mismatch for {table}.{column}: expected not-null={expected_not_null}, found not-null={found_not_null}"
    )]
    ColumnNullabilityMismatch {
        table: &'static str,
        column: &'static str,
        expected_not_null: bool,
        found_not_null: bool,
    },
    #[error(
        "column primary-key mismatch for {table}.{column}: expected pk={expected_pk}, found pk={found_pk}"
    )]
    PrimaryKeyMismatch {
        table: &'static str,
        column: &'static str,
        expected_pk: bool,
        found_pk: bool,
    },
    #[error(
        "required foreign key missing on {table}.{from}: expected -> {target_table}.{to} ON DELETE {on_delete}"
    )]
    MissingForeignKey {
        table: &'static str,
        from: &'static str,
        target_table: &'static str,
        to: &'static str,
        on_delete: &'static str,
    },
    #[error("required connection safety pragma {pragma} is disabled")]
    ConnectionPragmaDisabled { pragma: &'static str },
    #[error("malformed persisted JSON in {field}: {source}")]
    MalformedPersistedJson {
        field: &'static str,
        #[source]
        source: serde_json::Error,
    },
    #[error(transparent)]
    CanonicalJson(#[from] CanonicalJsonError),
}

pub type Result<T> = std::result::Result<T, StoreError>;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CompatibilityReport {
    pub schema_version: i64,
    pub required_tables_validated: usize,
    pub required_unique_constraints_validated: usize,
    pub required_foreign_keys_validated: usize,
    pub query_only: bool,
    pub foreign_keys_enabled: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FingerprintStatus {
    Valid,
    Mismatch,
    LegacyUnavailable,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PersistedJsonEvidence {
    pub source: String,
    pub raw: String,
}

/// A Call Baxter database handle that is intentionally incapable of durable writes.
pub struct ReadOnlyStore {
    path: PathBuf,
    conn: Connection,
}

impl ReadOnlyStore {
    /// Open an existing filesystem database read-only and validate schema/evidence compatibility.
    ///
    /// No directory is created, no database is initialized, no migration is run, and journal mode
    /// is not changed. `query_only=ON` is also enabled as a second fail-closed guard.
    pub fn open_read_only(path: impl AsRef<Path>) -> Result<Self> {
        let requested = path.as_ref();
        if requested.as_os_str().is_empty() || requested == Path::new(":memory:") {
            return Err(StoreError::InvalidDatabasePath {
                path: requested.to_path_buf(),
                reason: "an existing filesystem database is required",
            });
        }

        let canonical =
            fs::canonicalize(requested).map_err(|source| StoreError::DatabasePathIo {
                path: requested.to_path_buf(),
                source,
            })?;
        let metadata = fs::metadata(&canonical).map_err(|source| StoreError::DatabasePathIo {
            path: canonical.clone(),
            source,
        })?;
        if !metadata.is_file() {
            return Err(StoreError::InvalidDatabasePath {
                path: canonical,
                reason: "path is not a regular file",
            });
        }

        let conn = Connection::open_with_flags(&canonical, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        conn.busy_timeout(BUSY_TIMEOUT)?;
        conn.pragma_update(None, "foreign_keys", "ON")?;
        conn.pragma_update(None, "query_only", "ON")?;

        let store = Self {
            path: canonical,
            conn,
        };
        store.validate_compatibility()?;
        Ok(store)
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Validate the exact supported schema version and the evidence-bearing table shape.
    pub fn validate_compatibility(&self) -> Result<CompatibilityReport> {
        let schema_version: i64 = self
            .conn
            .query_row("PRAGMA user_version", [], |row| row.get(0))?;
        if schema_version != CURRENT_SCHEMA_VERSION {
            return Err(StoreError::UnsupportedSchemaVersion {
                found: schema_version,
                supported: CURRENT_SCHEMA_VERSION,
            });
        }

        for table in TABLE_SPECS {
            validate_table(&self.conn, table)?;
        }
        for unique in UNIQUE_CONSTRAINTS {
            validate_unique_constraint(&self.conn, unique)?;
        }
        for foreign_key in FOREIGN_KEYS {
            validate_foreign_key(&self.conn, foreign_key)?;
        }

        let query_only = pragma_bool(&self.conn, "query_only")?;
        let foreign_keys_enabled = pragma_bool(&self.conn, "foreign_keys")?;
        if !query_only {
            return Err(StoreError::ConnectionPragmaDisabled {
                pragma: "query_only",
            });
        }
        if !foreign_keys_enabled {
            return Err(StoreError::ConnectionPragmaDisabled {
                pragma: "foreign_keys",
            });
        }

        Ok(CompatibilityReport {
            schema_version,
            required_tables_validated: TABLE_SPECS.len(),
            required_unique_constraints_validated: UNIQUE_CONSTRAINTS.len(),
            required_foreign_keys_validated: FOREIGN_KEYS.len(),
            query_only,
            foreign_keys_enabled,
        })
    }

    /// Recompute the Python-compatible action evidence fingerprint from one SQLite read snapshot.
    ///
    /// `Ok(None)` means the required attributed evidence is structurally unavailable (for example,
    /// the event is missing or there is not exactly one selected outcome). Malformed JSON or an
    /// unsupported numeric representation is an error, not a best-effort digest.
    pub fn recompute_action_evidence_fingerprint(
        &mut self,
        action_ref: &str,
    ) -> Result<Option<String>> {
        let tx = self.conn.transaction()?;
        let action = query_action(&tx, action_ref)?;
        let result = match action {
            Some(action) => build_action_evidence_payload(&tx, &action)?
                .map(|payload| fingerprint_action_evidence_payload(&payload))
                .transpose()?,
            None => None,
        };
        tx.commit()?;
        Ok(result)
    }

    /// Mirror the Python `valid` / `mismatch` / `legacy_unavailable` classification.
    ///
    /// Unsupported canonicalization inputs return an error and therefore fail closed rather than
    /// being mislabeled as compatible.
    pub fn action_evidence_fingerprint_status(
        &mut self,
        action_ref: &str,
    ) -> Result<FingerprintStatus> {
        let tx = self.conn.transaction()?;
        let Some(action) = query_action(&tx, action_ref)? else {
            tx.commit()?;
            return Ok(FingerprintStatus::Mismatch);
        };

        let status = if action.action_evidence_fingerprint_version.as_deref()
            == Some(ACTION_EVIDENCE_LEGACY_UNBOUND_VERSION)
            && action.action_evidence_fingerprint.is_none()
        {
            FingerprintStatus::LegacyUnavailable
        } else if action.action_evidence_fingerprint_version.is_none()
            && action.action_evidence_fingerprint.is_none()
        {
            if action.execution_provenance_json.is_none() {
                FingerprintStatus::LegacyUnavailable
            } else {
                FingerprintStatus::Mismatch
            }
        } else if action.action_evidence_fingerprint_version.as_deref()
            != Some(ACTION_EVIDENCE_FINGERPRINT_VERSION)
            || action.action_evidence_fingerprint.is_none()
        {
            FingerprintStatus::Mismatch
        } else {
            let expected = build_action_evidence_payload(&tx, &action)?
                .map(|payload| fingerprint_action_evidence_payload(&payload))
                .transpose()?;
            if expected.as_deref() == action.action_evidence_fingerprint.as_deref() {
                FingerprintStatus::Valid
            } else {
                FingerprintStatus::Mismatch
            }
        };

        tx.commit()?;
        Ok(status)
    }

    /// Enumerate every durable JSON-bearing field in schema-v9 using the same read-only handle.
    ///
    /// Raw text is intentionally returned without parsing so a verifier can distinguish malformed
    /// JSON, unsupported numeric lexemes, and valid canonicalization inputs. The table/column list
    /// is compile-time fixed; callers cannot inject identifiers. Ordering is stable across reads.
    pub fn persisted_json_evidence(&self) -> Result<Vec<PersistedJsonEvidence>> {
        const JSON_FIELDS: &[(&str, &str)] = &[
            ("events", "attrs_json"),
            ("ingress_runs", "payload_json"),
            ("ingress_runs", "result_json"),
            ("actions", "args_json"),
            ("actions", "result_json"),
            ("actions", "execution_provenance_json"),
            ("rule_policy_outcomes", "details_json"),
            ("rule_policy_outcomes", "decision_input_json"),
            ("schedules", "config_json"),
            ("plugin_state", "value_json"),
        ];

        let mut evidence = Vec::new();
        for (table, column) in JSON_FIELDS {
            let sql = format!(
                "SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL ORDER BY rowid ASC"
            );
            let mut statement = self.conn.prepare(&sql)?;
            let rows = statement.query_map([], |row| {
                Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?))
            })?;
            for row in rows {
                let (rowid, raw) = row?;
                evidence.push(PersistedJsonEvidence {
                    source: format!("database:{table}.{column}[rowid={rowid}]"),
                    raw,
                });
            }
        }
        Ok(evidence)
    }
}

/// Canonicalize a semantic JSON value to the Python evidence byte representation.
///
/// Compatibility is deliberately bounded to null, booleans, UTF-8 strings, arrays, objects, and
/// integers representable as `i64` or `u64`. Floating point values and larger numeric forms are
/// rejected until byte-level parity with Python has a dedicated corpus.
pub fn canonical_json_bytes(value: &Value) -> std::result::Result<Vec<u8>, CanonicalJsonError> {
    let mut output = String::new();
    write_canonical_value(value, &mut output, "$".to_owned())?;
    Ok(output.into_bytes())
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let digest = Sha256::digest(bytes);
    let mut output = String::with_capacity(64);
    for byte in digest {
        output.push(HEX[(byte >> 4) as usize] as char);
        output.push(HEX[(byte & 0x0f) as usize] as char);
    }
    output
}

pub fn fingerprint_action_evidence_payload(
    payload: &Value,
) -> std::result::Result<String, CanonicalJsonError> {
    let canonical = canonical_json_bytes(payload)?;
    Ok(format!(
        "{ACTION_EVIDENCE_FINGERPRINT_VERSION}:sha256:{}",
        sha256_hex(&canonical)
    ))
}

fn write_canonical_value(
    value: &Value,
    output: &mut String,
    path: String,
) -> std::result::Result<(), CanonicalJsonError> {
    match value {
        Value::Null => output.push_str("null"),
        Value::Bool(value) => output.push_str(if *value { "true" } else { "false" }),
        Value::Number(number) => {
            if let Some(value) = number.as_i64() {
                output.push_str(&value.to_string());
            } else if let Some(value) = number.as_u64() {
                output.push_str(&value.to_string());
            } else {
                return Err(CanonicalJsonError::UnsupportedNumber {
                    path,
                    representation: number.to_string(),
                });
            }
        }
        Value::String(value) => write_python_json_string(value, output),
        Value::Array(values) => {
            output.push('[');
            for (index, child) in values.iter().enumerate() {
                if index > 0 {
                    output.push(',');
                }
                write_canonical_value(child, output, format!("{path}[{index}]"))?;
            }
            output.push(']');
        }
        Value::Object(values) => {
            output.push('{');
            let mut keys: Vec<&String> = values.keys().collect();
            keys.sort_unstable();
            for (index, key) in keys.into_iter().enumerate() {
                if index > 0 {
                    output.push(',');
                }
                write_python_json_string(key, output);
                output.push(':');
                write_canonical_value(&values[key], output, format!("{path}.{key}"))?;
            }
            output.push('}');
        }
    }
    Ok(())
}

fn validate_unique_constraint(conn: &Connection, expected: &UniqueConstraintSpec) -> Result<()> {
    let mut stmt = conn.prepare(&format!("PRAGMA index_list({})", expected.table))?;
    let indexes = stmt
        .query_map([], |row| {
            Ok((
                row.get::<_, String>(1)?,
                row.get::<_, i64>(2)? != 0,
                row.get::<_, i64>(4)? != 0,
            ))
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;

    for (index_name, unique, partial) in indexes {
        if !unique || partial {
            continue;
        }
        let escaped = index_name.replace('\'', "''");
        let mut info = conn.prepare(&format!("PRAGMA index_info('{escaped}')"))?;
        let columns = info
            .query_map([], |row| row.get::<_, Option<String>>(2))?
            .collect::<std::result::Result<Vec<_>, _>>()?;
        if columns.len() == 1 && columns[0].as_deref() == Some(expected.column) {
            return Ok(());
        }
    }

    Err(StoreError::MissingUniqueConstraint {
        table: expected.table,
        column: expected.column,
    })
}

fn write_python_json_string(value: &str, output: &mut String) {
    output.push('"');
    for ch in value.chars() {
        match ch {
            '"' => output.push_str("\\\""),
            '\\' => output.push_str("\\\\"),
            '\u{0008}' => output.push_str("\\b"),
            '\u{0009}' => output.push_str("\\t"),
            '\u{000a}' => output.push_str("\\n"),
            '\u{000c}' => output.push_str("\\f"),
            '\u{000d}' => output.push_str("\\r"),
            ch if ch <= '\u{001f}' => output.push_str(&format!("\\u{:04x}", ch as u32)),
            ch => output.push(ch),
        }
    }
    output.push('"');
}

#[derive(Clone, Copy)]
struct ColumnSpec {
    name: &'static str,
    declared_type: &'static str,
    not_null: bool,
    primary_key: bool,
}

#[derive(Clone, Copy)]
struct TableSpec {
    name: &'static str,
    columns: &'static [ColumnSpec],
}

#[derive(Debug)]
struct ColumnInfo {
    name: String,
    declared_type: String,
    not_null: bool,
    primary_key: bool,
}

const EVENTS_COLUMNS: &[ColumnSpec] = &[
    column("id", "INTEGER", false, true),
    column("ref", "TEXT", true, false),
    column("source", "TEXT", true, false),
    column("kind", "TEXT", true, false),
    column("subject_ref", "TEXT", false, false),
    column("occurred_at", "TEXT", true, false),
    column("attrs_json", "TEXT", true, false),
    column("raw_ref", "TEXT", false, false),
    column("trace_id", "TEXT", false, false),
    column("cancel_propagation", "INTEGER", true, false),
    column("received_at", "TEXT", true, false),
    column("rule_set_fingerprint", "TEXT", false, false),
    column("policy_evaluator_version", "TEXT", false, false),
];

#[derive(Clone, Copy)]
struct UniqueConstraintSpec {
    table: &'static str,
    column: &'static str,
}

const UNIQUE_CONSTRAINTS: &[UniqueConstraintSpec] = &[
    UniqueConstraintSpec {
        table: "events",
        column: "ref",
    },
    UniqueConstraintSpec {
        table: "actions",
        column: "ref",
    },
];

const ACTIONS_COLUMNS: &[ColumnSpec] = &[
    column("id", "INTEGER", false, true),
    column("ref", "TEXT", true, false),
    column("kind", "TEXT", true, false),
    column("subject_ref", "TEXT", false, false),
    column("args_json", "TEXT", true, false),
    column("status", "TEXT", true, false),
    column("result_json", "TEXT", false, false),
    column("error", "TEXT", false, false),
    column("created_at", "TEXT", true, false),
    column("finished_at", "TEXT", false, false),
    column("event_ref", "TEXT", false, false),
    column("rule_id", "TEXT", false, false),
    column("action_chain_ref", "TEXT", false, false),
    column("rule_action_index", "INTEGER", false, false),
    column("execution_provenance_json", "TEXT", false, false),
    column("action_evidence_fingerprint_version", "TEXT", false, false),
    column("action_evidence_fingerprint", "TEXT", false, false),
];

const POLICY_OUTCOME_COLUMNS: &[ColumnSpec] = &[
    column("id", "INTEGER", false, true),
    column("event_ref", "TEXT", true, false),
    column("rule_id", "TEXT", true, false),
    column("outcome", "TEXT", true, false),
    column("details_json", "TEXT", true, false),
    column("decision_input_json", "TEXT", false, false),
    column("created_at", "TEXT", true, false),
];

const TABLE_SPECS: &[TableSpec] = &[
    TableSpec {
        name: "events",
        columns: EVENTS_COLUMNS,
    },
    TableSpec {
        name: "actions",
        columns: ACTIONS_COLUMNS,
    },
    TableSpec {
        name: "rule_policy_outcomes",
        columns: POLICY_OUTCOME_COLUMNS,
    },
];

const fn column(
    name: &'static str,
    declared_type: &'static str,
    not_null: bool,
    primary_key: bool,
) -> ColumnSpec {
    ColumnSpec {
        name,
        declared_type,
        not_null,
        primary_key,
    }
}

#[derive(Clone, Copy)]
struct ForeignKeySpec {
    table: &'static str,
    from: &'static str,
    target_table: &'static str,
    to: &'static str,
    on_delete: &'static str,
}

const FOREIGN_KEYS: &[ForeignKeySpec] = &[
    ForeignKeySpec {
        table: "actions",
        from: "event_ref",
        target_table: "events",
        to: "ref",
        on_delete: "SET NULL",
    },
    ForeignKeySpec {
        table: "actions",
        from: "action_chain_ref",
        target_table: "actions",
        to: "ref",
        on_delete: "SET NULL",
    },
    ForeignKeySpec {
        table: "rule_policy_outcomes",
        from: "event_ref",
        target_table: "events",
        to: "ref",
        on_delete: "CASCADE",
    },
];

fn validate_table(conn: &Connection, spec: &TableSpec) -> Result<()> {
    let exists = conn
        .query_row(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?1",
            [spec.name],
            |_| Ok(()),
        )
        .optional()?
        .is_some();
    if !exists {
        return Err(StoreError::MissingTable { table: spec.name });
    }

    let mut stmt = conn.prepare(&format!("PRAGMA table_info({})", spec.name))?;
    let actual = stmt
        .query_map([], |row| {
            Ok(ColumnInfo {
                name: row.get(1)?,
                declared_type: row.get(2)?,
                not_null: row.get::<_, i64>(3)? != 0,
                primary_key: row.get::<_, i64>(5)? != 0,
            })
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;

    for expected in spec.columns {
        let Some(found) = actual.iter().find(|column| column.name == expected.name) else {
            return Err(StoreError::MissingColumn {
                table: spec.name,
                column: expected.name,
            });
        };
        let found_type = found.declared_type.trim().to_ascii_uppercase();
        if found_type != expected.declared_type {
            return Err(StoreError::ColumnTypeMismatch {
                table: spec.name,
                column: expected.name,
                expected: expected.declared_type,
                found: found.declared_type.clone(),
            });
        }
        if found.not_null != expected.not_null {
            return Err(StoreError::ColumnNullabilityMismatch {
                table: spec.name,
                column: expected.name,
                expected_not_null: expected.not_null,
                found_not_null: found.not_null,
            });
        }
        if found.primary_key != expected.primary_key {
            return Err(StoreError::PrimaryKeyMismatch {
                table: spec.name,
                column: expected.name,
                expected_pk: expected.primary_key,
                found_pk: found.primary_key,
            });
        }
    }
    Ok(())
}

#[derive(Debug)]
struct ForeignKeyInfo {
    target_table: String,
    from: String,
    to: String,
    on_delete: String,
}

fn validate_foreign_key(conn: &Connection, expected: &ForeignKeySpec) -> Result<()> {
    let mut stmt = conn.prepare(&format!("PRAGMA foreign_key_list({})", expected.table))?;
    let actual = stmt
        .query_map([], |row| {
            Ok(ForeignKeyInfo {
                target_table: row.get(2)?,
                from: row.get(3)?,
                to: row.get(4)?,
                on_delete: row.get(6)?,
            })
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;

    let present = actual.iter().any(|found| {
        found.target_table == expected.target_table
            && found.from == expected.from
            && found.to == expected.to
            && found.on_delete.eq_ignore_ascii_case(expected.on_delete)
    });
    if !present {
        return Err(StoreError::MissingForeignKey {
            table: expected.table,
            from: expected.from,
            target_table: expected.target_table,
            to: expected.to,
            on_delete: expected.on_delete,
        });
    }
    Ok(())
}

fn pragma_bool(conn: &Connection, pragma: &str) -> Result<bool> {
    let sql = format!("PRAGMA {pragma}");
    let value: i64 = conn.query_row(&sql, [], |row| row.get(0))?;
    Ok(value != 0)
}

#[derive(Debug)]
struct EventRow {
    ref_value: String,
    source: String,
    kind: String,
    subject_ref: Option<String>,
    occurred_at: String,
    attrs_json: String,
    raw_ref: Option<String>,
    trace_id: Option<String>,
    cancel_propagation: i64,
    received_at: String,
    rule_set_fingerprint: Option<String>,
    policy_evaluator_version: Option<String>,
}

#[derive(Debug)]
struct OutcomeRow {
    rule_id: String,
    outcome: String,
    details_json: String,
    decision_input_json: Option<String>,
}

#[derive(Debug)]
struct ActionRow {
    ref_value: String,
    kind: String,
    subject_ref: Option<String>,
    args_json: String,
    status: String,
    result_json: Option<String>,
    error: Option<String>,
    event_ref: Option<String>,
    rule_id: Option<String>,
    action_chain_ref: Option<String>,
    rule_action_index: Option<i64>,
    execution_provenance_json: Option<String>,
    action_evidence_fingerprint_version: Option<String>,
    action_evidence_fingerprint: Option<String>,
}

fn action_from_row(row: &Row<'_>) -> rusqlite::Result<ActionRow> {
    Ok(ActionRow {
        ref_value: row.get("ref")?,
        kind: row.get("kind")?,
        subject_ref: row.get("subject_ref")?,
        args_json: row.get("args_json")?,
        status: row.get("status")?,
        result_json: row.get("result_json")?,
        error: row.get("error")?,
        event_ref: row.get("event_ref")?,
        rule_id: row.get("rule_id")?,
        action_chain_ref: row.get("action_chain_ref")?,
        rule_action_index: row.get("rule_action_index")?,
        execution_provenance_json: row.get("execution_provenance_json")?,
        action_evidence_fingerprint_version: row.get("action_evidence_fingerprint_version")?,
        action_evidence_fingerprint: row.get("action_evidence_fingerprint")?,
    })
}

fn query_action(tx: &Transaction<'_>, action_ref: &str) -> Result<Option<ActionRow>> {
    Ok(tx
        .query_row(
            "SELECT * FROM actions WHERE ref = ?1",
            [action_ref],
            action_from_row,
        )
        .optional()?)
}

fn build_action_evidence_payload(conn: &Connection, action: &ActionRow) -> Result<Option<Value>> {
    let (Some(event_ref), Some(rule_id), Some(provenance_json)) = (
        action.event_ref.as_deref(),
        action.rule_id.as_deref(),
        action.execution_provenance_json.as_deref(),
    ) else {
        return Ok(None);
    };

    let event = conn
        .query_row("SELECT * FROM events WHERE ref = ?1", [event_ref], |row| {
            Ok(EventRow {
                ref_value: row.get("ref")?,
                source: row.get("source")?,
                kind: row.get("kind")?,
                subject_ref: row.get("subject_ref")?,
                occurred_at: row.get("occurred_at")?,
                attrs_json: row.get("attrs_json")?,
                raw_ref: row.get("raw_ref")?,
                trace_id: row.get("trace_id")?,
                cancel_propagation: row.get("cancel_propagation")?,
                received_at: row.get("received_at")?,
                rule_set_fingerprint: row.get("rule_set_fingerprint")?,
                policy_evaluator_version: row.get("policy_evaluator_version")?,
            })
        })
        .optional()?;
    let Some(event) = event else {
        return Ok(None);
    };

    let mut stmt = conn.prepare(
        "SELECT * FROM rule_policy_outcomes \
         WHERE event_ref = ?1 AND rule_id = ?2 AND outcome = 'selected' ORDER BY id ASC",
    )?;
    let outcomes = stmt
        .query_map([event_ref, rule_id], |row| {
            Ok(OutcomeRow {
                rule_id: row.get("rule_id")?,
                outcome: row.get("outcome")?,
                details_json: row.get("details_json")?,
                decision_input_json: row.get("decision_input_json")?,
            })
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;
    if outcomes.len() != 1 {
        return Ok(None);
    }
    let outcome = &outcomes[0];

    let attrs = parse_persisted_json("events.attrs_json", &event.attrs_json)?;
    let details = parse_persisted_json("rule_policy_outcomes.details_json", &outcome.details_json)?;
    let decision_input = match outcome.decision_input_json.as_deref() {
        Some(raw) => parse_persisted_json("rule_policy_outcomes.decision_input_json", raw)?,
        None => Value::Null,
    };
    let args = parse_persisted_json("actions.args_json", &action.args_json)?;
    let result = match action.result_json.as_deref() {
        Some(raw) => parse_persisted_json("actions.result_json", raw)?,
        None => Value::Null,
    };
    let execution_provenance =
        parse_persisted_json("actions.execution_provenance_json", provenance_json)?;

    Ok(Some(json!({
        "version": ACTION_EVIDENCE_FINGERPRINT_VERSION,
        "event": {
            "ref": event.ref_value,
            "source": event.source,
            "kind": event.kind,
            "subject_ref": event.subject_ref,
            "occurred_at": event.occurred_at,
            "attrs": attrs,
            "raw_ref": event.raw_ref,
            "trace_id": event.trace_id,
            "cancel_propagation": event.cancel_propagation != 0,
            "received_at": event.received_at,
            "rule_set_fingerprint": event.rule_set_fingerprint,
            "policy_evaluator_version": event.policy_evaluator_version,
        },
        "policy_outcome": {
            "rule_id": outcome.rule_id,
            "outcome": outcome.outcome,
            "details": details,
            "decision_input": decision_input,
        },
        "action": {
            "ref": action.ref_value,
            "kind": action.kind,
            "subject_ref": action.subject_ref,
            "args": args,
            "status": action.status,
            "result": result,
            "error": action.error,
            "event_ref": event_ref,
            "rule_id": rule_id,
            "action_chain_ref": action.action_chain_ref,
            "rule_action_index": action.rule_action_index,
            "execution_provenance": execution_provenance,
        },
    })))
}

fn parse_persisted_json(field: &'static str, raw: &str) -> Result<Value> {
    serde_json::from_str(raw).map_err(|source| StoreError::MalformedPersistedJson { field, source })
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::params;
    use tempfile::TempDir;

    const PYTHON_SCHEMA_V9: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../../../packages/call-baxter/src/call_baxter/store/schema.sql"
    ));
    const ACTION_FIXTURE: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/action-evidence-payload.json"
    ));

    fn database_path() -> (TempDir, PathBuf) {
        let temp = TempDir::new().expect("temporary directory");
        let path = temp.path().join("call-baxter.sqlite3");
        (temp, path)
    }

    fn create_database(path: &Path, schema: &str, version: i64) -> Connection {
        let conn = Connection::open(path).expect("create test database");
        conn.execute_batch(schema).expect("install test schema");
        conn.pragma_update(None, "user_version", version)
            .expect("set schema version");
        conn
    }

    #[test]
    fn supported_schema_v9_is_accepted() {
        let (_temp, path) = database_path();
        drop(create_database(&path, PYTHON_SCHEMA_V9, 9));

        let store = ReadOnlyStore::open_read_only(&path).expect("v9 should be compatible");
        let report = store.validate_compatibility().expect("repeat validation");
        assert_eq!(report.schema_version, 9);
        assert_eq!(report.required_tables_validated, 3);
        assert_eq!(report.required_unique_constraints_validated, 2);
        assert_eq!(report.required_foreign_keys_validated, 3);
        assert!(report.query_only);
        assert!(report.foreign_keys_enabled);
    }

    #[test]
    fn newer_schema_version_is_rejected() {
        let (_temp, path) = database_path();
        drop(create_database(&path, PYTHON_SCHEMA_V9, 10));

        let error = ReadOnlyStore::open_read_only(&path)
            .err()
            .expect("newer schema must fail closed");
        assert!(matches!(
            error,
            StoreError::UnsupportedSchemaVersion {
                found: 10,
                supported: 9
            }
        ));
    }

    #[test]
    fn missing_durable_identity_uniqueness_is_rejected() {
        let (_temp, path) = database_path();
        let schema =
            PYTHON_SCHEMA_V9.replacen("  ref TEXT NOT NULL UNIQUE,\n", "  ref TEXT NOT NULL,\n", 1);
        drop(create_database(&path, &schema, 9));

        let error = ReadOnlyStore::open_read_only(&path)
            .err()
            .expect("missing event ref uniqueness must fail closed");
        assert!(matches!(
            error,
            StoreError::MissingUniqueConstraint {
                table: "events",
                column: "ref"
            }
        ));
    }

    #[test]
    fn malformed_persisted_json_is_rejected() {
        let error = parse_persisted_json("actions.args_json", "{\"broken\":")
            .expect_err("malformed persisted JSON must fail closed");
        assert!(matches!(
            error,
            StoreError::MalformedPersistedJson {
                field: "actions.args_json",
                ..
            }
        ));
    }

    #[test]
    fn older_schema_version_is_rejected_without_migration() {
        let (_temp, path) = database_path();
        drop(create_database(&path, PYTHON_SCHEMA_V9, 8));

        let error = ReadOnlyStore::open_read_only(&path)
            .err()
            .expect("older schema must not be migrated implicitly");
        assert!(matches!(
            error,
            StoreError::UnsupportedSchemaVersion {
                found: 8,
                supported: 9
            }
        ));
    }

    #[test]
    fn missing_evidence_shape_is_rejected() {
        let (_temp, path) = database_path();
        let schema = PYTHON_SCHEMA_V9.replace("  decision_input_json TEXT,\n", "");
        drop(create_database(&path, &schema, 9));

        let error = ReadOnlyStore::open_read_only(&path)
            .err()
            .expect("missing evidence column must fail closed");
        assert!(matches!(
            error,
            StoreError::MissingColumn {
                table: "rule_policy_outcomes",
                column: "decision_input_json"
            }
        ));
    }

    #[test]
    fn read_only_handle_cannot_create_or_mutate_schema() {
        let (_temp, path) = database_path();
        drop(create_database(&path, PYTHON_SCHEMA_V9, 9));

        let store = ReadOnlyStore::open_read_only(&path).expect("open read-only");
        assert!(
            store
                .conn
                .execute_batch("CREATE TABLE __rust_baxter_write_probe (id INTEGER)")
                .is_err()
        );
        assert!(
            store
                .conn
                .execute_batch("CREATE TEMP TABLE __rust_baxter_temp_probe (id INTEGER)")
                .is_err()
        );
        drop(store);

        let writable = Connection::open(&path).expect("reopen writable for assertion only");
        let exists: Option<i64> = writable
            .query_row(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = '__rust_baxter_write_probe'",
                [],
                |row| row.get(0),
            )
            .optional()
            .expect("query schema");
        assert_eq!(exists, None);
    }

    #[test]
    fn missing_database_is_not_initialized() {
        let temp = TempDir::new().expect("temporary directory");
        let path = temp.path().join("missing.sqlite3");
        assert!(ReadOnlyStore::open_read_only(&path).is_err());
        assert!(!path.exists());
    }

    #[test]
    fn database_fingerprint_recomputation_matches_python_fixture() {
        let (_temp, path) = database_path();
        let conn = create_database(&path, PYTHON_SCHEMA_V9, 9);
        let fixture: Value = serde_json::from_str(ACTION_FIXTURE).expect("parse fixture");
        let payload = &fixture["payload"];
        let event = &payload["event"];
        let outcome = &payload["policy_outcome"];
        let action = &payload["action"];
        let expected = fixture["expected_fingerprint"]
            .as_str()
            .expect("expected fingerprint");

        conn.execute(
            "INSERT INTO events (ref, source, kind, subject_ref, occurred_at, attrs_json, raw_ref, trace_id, cancel_propagation, received_at, rule_set_fingerprint, policy_evaluator_version) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            params![
                event["ref"].as_str(),
                event["source"].as_str(),
                event["kind"].as_str(),
                event["subject_ref"].as_str(),
                event["occurred_at"].as_str(),
                serde_json::to_string(&event["attrs"]).expect("attrs JSON"),
                event["raw_ref"].as_str(),
                event["trace_id"].as_str(),
                i64::from(event["cancel_propagation"].as_bool().expect("cancel bool")),
                event["received_at"].as_str(),
                event["rule_set_fingerprint"].as_str(),
                event["policy_evaluator_version"].as_str(),
            ],
        )
        .expect("insert event");
        conn.execute(
            "INSERT INTO rule_policy_outcomes (event_ref, rule_id, outcome, details_json, decision_input_json, created_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![
                event["ref"].as_str(),
                outcome["rule_id"].as_str(),
                outcome["outcome"].as_str(),
                serde_json::to_string(&outcome["details"]).expect("details JSON"),
                serde_json::to_string(&outcome["decision_input"]).expect("decision input JSON"),
                "2026-09-05T08:00:01+00:00",
            ],
        )
        .expect("insert policy outcome");
        conn.execute(
            "INSERT INTO actions (ref, kind, subject_ref, args_json, status, result_json, error, created_at, finished_at, event_ref, rule_id, action_chain_ref, rule_action_index, execution_provenance_json, action_evidence_fingerprint_version, action_evidence_fingerprint) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16)",
            params![
                action["ref"].as_str(),
                action["kind"].as_str(),
                action["subject_ref"].as_str(),
                serde_json::to_string(&action["args"]).expect("args JSON"),
                action["status"].as_str(),
                serde_json::to_string(&action["result"]).expect("result JSON"),
                action["error"].as_str(),
                "2026-09-05T08:00:01+00:00",
                "2026-09-05T08:00:02+00:00",
                action["event_ref"].as_str(),
                action["rule_id"].as_str(),
                action["action_chain_ref"].as_str(),
                action["rule_action_index"].as_i64(),
                serde_json::to_string(&action["execution_provenance"]).expect("provenance JSON"),
                ACTION_EVIDENCE_FINGERPRINT_VERSION,
                expected,
            ],
        )
        .expect("insert action");
        drop(conn);

        let mut store = ReadOnlyStore::open_read_only(&path).expect("open fixture database");
        assert_eq!(
            store
                .recompute_action_evidence_fingerprint("act:99")
                .expect("recompute"),
            Some(expected.to_owned())
        );
        assert_eq!(
            store
                .action_evidence_fingerprint_status("act:99")
                .expect("status"),
            FingerprintStatus::Valid
        );
    }

    #[test]
    fn persisted_json_evidence_is_complete_deterministic_and_raw() {
        let (_temp, path) = database_path();
        let conn = create_database(&path, PYTHON_SCHEMA_V9, 9);
        conn.execute(
            "INSERT INTO events (ref, source, kind, subject_ref, occurred_at, attrs_json, raw_ref, trace_id, cancel_propagation, received_at) VALUES ('evt:1', 'test', 'test.event', NULL, '2026-09-05T08:00:00+00:00', ?1, NULL, NULL, 0, '2026-09-05T08:00:00+00:00')",
            [r#"{"value":1.5}"#],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO plugin_state (namespace, state_key, value_json, updated_at) VALUES ('test', 'state', ?1, '2026-09-05T08:00:00+00:00')",
            [r#"{"nested":{"n":2}}"#],
        )
        .unwrap();
        drop(conn);

        let store = ReadOnlyStore::open_read_only(&path).unwrap();
        let first = store.persisted_json_evidence().unwrap();
        let second = store.persisted_json_evidence().unwrap();
        assert_eq!(first, second);
        assert_eq!(first.len(), 2);
        assert_eq!(first[0].source, "database:events.attrs_json[rowid=1]");
        assert_eq!(first[0].raw, r#"{"value":1.5}"#);
        assert_eq!(first[1].source, "database:plugin_state.value_json[rowid=1]");
        assert_eq!(first[1].raw, r#"{"nested":{"n":2}}"#);
    }
}
