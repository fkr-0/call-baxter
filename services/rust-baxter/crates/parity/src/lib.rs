//! Read-only cross-language parity verification for Rust Baxter.
//!
//! Python remains the behavioral and durable-write authority. This crate reads the checked-in
//! golden corpus and, when explicitly supplied, an existing SQLite database only through the P0
//! `ReadOnlyStore` API. It has no migration, repair, scheduler, network, plugin, or write path.

mod scan;
mod semantic;

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use call_baxter_store::{CURRENT_SCHEMA_VERSION, FingerprintStatus, ReadOnlyStore};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use thiserror::Error;

pub use scan::{
    CanonicalizationCounts, CanonicalizationFinding, CanonicalizationScan, MalformedJsonFinding,
    NumericGapKind,
};

pub const REPORT_SCHEMA_VERSION: &str = "rust-baxter-parity-report/1";
pub const EXPECTED_CORPUS_VERSION: &str = "rust-baxter-conformance/1";

pub(crate) const FIXTURE_NAMES: &[&str] = &[
    "action_followups.json",
    "fingerprints.json",
    "normalized_shapes.json",
    "ordering_and_matching.json",
    "policy_evaluation.json",
    "variables.json",
];

#[derive(Debug, Error)]
pub enum ParityError {
    #[error("failed to read {path:?}: {source}")]
    Io {
        path: PathBuf,
        #[source]
        source: std::io::Error,
    },
    #[error("failed to serialize deterministic parity report: {0}")]
    Serialize(#[from] serde_json::Error),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Classification {
    Pass,
    Fail,
    Unsupported,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GateResult {
    Pass,
    Fail,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct VectorResult {
    pub id: String,
    pub required: bool,
    pub classification: Classification,
    pub detail: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub expected: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub actual: Option<Value>,
}

impl VectorResult {
    pub(crate) fn pass(id: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            required: true,
            classification: Classification::Pass,
            detail: detail.into(),
            expected: None,
            actual: None,
        }
    }

    pub(crate) fn compare(
        id: impl Into<String>,
        detail: impl Into<String>,
        expected: Value,
        actual: Value,
    ) -> Self {
        Self {
            id: id.into(),
            required: true,
            classification: if expected == actual {
                Classification::Pass
            } else {
                Classification::Fail
            },
            detail: detail.into(),
            expected: Some(expected),
            actual: Some(actual),
        }
    }

    pub(crate) fn fail(id: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            required: true,
            classification: Classification::Fail,
            detail: detail.into(),
            expected: None,
            actual: None,
        }
    }

    pub(crate) fn unsupported(id: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            required: true,
            classification: Classification::Unsupported,
            detail: detail.into(),
            expected: None,
            actual: None,
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Summary {
    pub pass: usize,
    pub fail: usize,
    pub unsupported: usize,
    pub required_fail: usize,
    pub required_unsupported: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SingleWriterInvariant {
    pub python_and_rust_peer_durable_writers_allowed: bool,
    pub verifier_can_enable_writes: bool,
    pub verifier_can_initialize_migrate_repair_or_write_database: bool,
    pub required_cutover_model: String,
}

impl Default for SingleWriterInvariant {
    fn default() -> Self {
        Self {
            python_and_rust_peer_durable_writers_allowed: false,
            verifier_can_enable_writes: false,
            verifier_can_initialize_migrate_repair_or_write_database: false,
            required_cutover_model: "Python remains sole durable writer until an explicit quiesced single-writer cutover; rollback reverses ownership rather than enabling peer writers.".to_owned(),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DatabaseMode {
    NotRequested,
    ReadOnlyValidated,
    ReadOnlyRejected,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DatabaseReport {
    pub mode: DatabaseMode,
    pub schema_version: Option<i64>,
    pub requested_action_refs: Vec<String>,
    pub raw_evidence_scan_available_through_p0_store_api: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ParityReport {
    pub schema_version: String,
    pub corpus_version: String,
    pub authority: String,
    pub overall_gate: GateResult,
    pub writer_cutover_eligible: bool,
    pub single_writer_invariant: SingleWriterInvariant,
    pub summary: Summary,
    pub canonicalization_scan: CanonicalizationScan,
    pub database: DatabaseReport,
    pub vectors: Vec<VectorResult>,
}

impl ParityReport {
    pub fn to_deterministic_json(&self) -> Result<Vec<u8>, ParityError> {
        let mut bytes = serde_json::to_vec_pretty(self)?;
        bytes.push(b'\n');
        Ok(bytes)
    }
}

#[derive(Clone, Debug)]
pub(crate) struct FixtureFile {
    pub(crate) raw: String,
    pub(crate) parsed: Result<Value, String>,
}

#[derive(Clone, Debug, Default)]
pub(crate) struct FixtureSet {
    pub(crate) files: BTreeMap<String, FixtureFile>,
}

impl FixtureSet {
    pub(crate) fn load(directory: &Path) -> Result<Self, ParityError> {
        let mut files = BTreeMap::new();
        for name in FIXTURE_NAMES
            .iter()
            .copied()
            .chain(std::iter::once("manifest.json"))
        {
            let path = directory.join(name);
            match fs::read_to_string(&path) {
                Ok(raw) => {
                    let parsed = serde_json::from_str(&raw).map_err(|error| error.to_string());
                    files.insert(name.to_owned(), FixtureFile { raw, parsed });
                }
                Err(source) if source.kind() == std::io::ErrorKind::NotFound => {}
                Err(source) => return Err(ParityError::Io { path, source }),
            }
        }
        Ok(Self { files })
    }

    pub(crate) fn value(&self, name: &str) -> Option<&Value> {
        self.files.get(name)?.parsed.as_ref().ok()
    }

    pub(crate) fn raw(&self, name: &str) -> Option<&str> {
        self.files.get(name).map(|file| file.raw.as_str())
    }
}

pub fn default_fixture_directory() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../conformance/fixtures")
}

pub fn verify(
    fixture_directory: &Path,
    database_path: Option<&Path>,
    action_refs: &[String],
) -> Result<ParityReport, ParityError> {
    let fixtures = FixtureSet::load(fixture_directory)?;
    Ok(verify_fixture_set(fixtures, database_path, action_refs))
}

pub(crate) fn verify_fixture_set(
    fixtures: FixtureSet,
    database_path: Option<&Path>,
    action_refs: &[String],
) -> ParityReport {
    let mut vectors = Vec::new();
    semantic::verify_fixture_integrity(&fixtures, &mut vectors);
    semantic::verify_normalized_shapes(&fixtures, &mut vectors);
    semantic::verify_ordering_and_matching(&fixtures, &mut vectors);
    semantic::verify_policy(&fixtures, &mut vectors);
    semantic::verify_pending_semantics(&fixtures, &mut vectors);
    semantic::verify_fingerprints_and_versions(&fixtures, &mut vectors);

    let mut canonicalization_scan = scan::scan_fixtures(&fixtures);
    let database = verify_database(
        database_path,
        action_refs,
        &mut vectors,
        &mut canonicalization_scan,
    );

    vectors.sort_by(|left, right| left.id.cmp(&right.id));
    scan::sort_and_count(&mut canonicalization_scan);
    let summary = summarize(&vectors);
    let writer_cutover_eligible = summary.required_fail == 0
        && summary.required_unsupported == 0
        && canonicalization_scan.counts.required_findings == 0
        && matches!(database.mode, DatabaseMode::ReadOnlyValidated);

    let corpus_version = fixtures
        .value("manifest.json")
        .and_then(|value| value.get("corpus_version"))
        .and_then(Value::as_str)
        .unwrap_or("unknown")
        .to_owned();

    ParityReport {
        schema_version: REPORT_SCHEMA_VERSION.to_owned(),
        corpus_version,
        authority: "packages/call-baxter Python runtime (checked-in golden corpus)".to_owned(),
        overall_gate: if writer_cutover_eligible {
            GateResult::Pass
        } else {
            GateResult::Fail
        },
        writer_cutover_eligible,
        single_writer_invariant: SingleWriterInvariant::default(),
        summary,
        canonicalization_scan,
        database,
        vectors,
    }
}

fn verify_database(
    database_path: Option<&Path>,
    action_refs: &[String],
    vectors: &mut Vec<VectorResult>,
    canonicalization_scan: &mut CanonicalizationScan,
) -> DatabaseReport {
    let mut requested_action_refs = action_refs.to_vec();
    requested_action_refs.sort();
    requested_action_refs.dedup();

    let Some(path) = database_path else {
        vectors.push(VectorResult::unsupported(
            "database.current.compatibility",
            "no current SQLite path was supplied; verifier never guesses or initializes a database",
        ));
        vectors.push(VectorResult::unsupported(
            "database.current.canonicalization_scan",
            "P0 ReadOnlyStore exposes no raw-evidence enumeration API; lane G cannot scan current JSON values without bypassing the mandated store API",
        ));
        return DatabaseReport {
            mode: DatabaseMode::NotRequested,
            schema_version: None,
            requested_action_refs,
            raw_evidence_scan_available_through_p0_store_api: true,
        };
    };

    match ReadOnlyStore::open_read_only(path) {
        Ok(mut store) => {
            match store.validate_compatibility() {
                Ok(report) => vectors.push(VectorResult::pass(
                    "database.current.compatibility",
                    format!(
                        "schema {} validated through query-only ReadOnlyStore",
                        report.schema_version
                    ),
                )),
                Err(error) => vectors.push(VectorResult::fail(
                    "database.current.compatibility",
                    format!("read-only compatibility validation failed: {error}"),
                )),
            }
            let raw_scan_available = match store.persisted_json_evidence() {
                Ok(evidence) => {
                    let mut database_scan = scan::scan_persisted_json_evidence(&evidence);
                    scan::sort_and_count(&mut database_scan);
                    if database_scan.counts.required_findings == 0 {
                        vectors.push(VectorResult::pass(
                            "database.current.canonicalization_scan",
                            format!(
                                "{} persisted JSON values scanned read-only with no unsupported canonicalization findings",
                                evidence.len()
                            ),
                        ));
                    } else {
                        vectors.push(VectorResult::fail(
                            "database.current.canonicalization_scan",
                            format!(
                                "read-only persisted JSON scan found {} required canonicalization findings",
                                database_scan.counts.required_findings
                            ),
                        ));
                    }
                    scan::merge(canonicalization_scan, database_scan);
                    true
                }
                Err(error) => {
                    vectors.push(VectorResult::fail(
                        "database.current.canonicalization_scan",
                        format!("read-only persisted JSON enumeration failed: {error}"),
                    ));
                    false
                }
            };
            for action_ref in &requested_action_refs {
                match store.action_evidence_fingerprint_status(action_ref) {
                    Ok(FingerprintStatus::Valid) => vectors.push(VectorResult::pass(
                        format!("database.action_evidence.{action_ref}"),
                        "persisted action fingerprint is valid through ReadOnlyStore",
                    )),
                    Ok(FingerprintStatus::Mismatch) => vectors.push(VectorResult::fail(
                        format!("database.action_evidence.{action_ref}"),
                        "persisted action evidence fingerprint mismatches",
                    )),
                    Ok(FingerprintStatus::LegacyUnavailable) => {
                        vectors.push(VectorResult::unsupported(
                            format!("database.action_evidence.{action_ref}"),
                            "legacy action has no provable evidence fingerprint",
                        ))
                    }
                    Err(error) => vectors.push(VectorResult::fail(
                        format!("database.action_evidence.{action_ref}"),
                        format!("read-only evidence verification failed: {error}"),
                    )),
                }
            }
            DatabaseReport {
                mode: DatabaseMode::ReadOnlyValidated,
                schema_version: Some(CURRENT_SCHEMA_VERSION),
                requested_action_refs,
                raw_evidence_scan_available_through_p0_store_api: raw_scan_available,
            }
        }
        Err(error) => {
            vectors.push(VectorResult::fail(
                "database.current.compatibility",
                format!("database rejected by ReadOnlyStore: {error}"),
            ));
            vectors.push(VectorResult::unsupported(
                "database.current.canonicalization_scan",
                "database was not safely opened; no direct SQLite fallback is permitted",
            ));
            DatabaseReport {
                mode: DatabaseMode::ReadOnlyRejected,
                schema_version: None,
                requested_action_refs,
                raw_evidence_scan_available_through_p0_store_api: false,
            }
        }
    }
}

fn summarize(vectors: &[VectorResult]) -> Summary {
    let mut summary = Summary::default();
    for vector in vectors {
        match vector.classification {
            Classification::Pass => summary.pass += 1,
            Classification::Fail => {
                summary.fail += 1;
                if vector.required {
                    summary.required_fail += 1;
                }
            }
            Classification::Unsupported => {
                summary.unsupported += 1;
                if vector.required {
                    summary.required_unsupported += 1;
                }
            }
        }
    }
    summary
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn checked_in() -> FixtureSet {
        FixtureSet::load(&default_fixture_directory()).expect("load checked-in fixtures")
    }

    #[test]
    fn checked_in_report_is_byte_stable() {
        let one = verify_fixture_set(checked_in(), None, &[])
            .to_deterministic_json()
            .expect("serialize first report");
        let two = verify_fixture_set(checked_in(), None, &[])
            .to_deterministic_json()
            .expect("serialize second report");
        assert_eq!(one, two);
    }

    #[test]
    fn semantic_vector_tamper_fails_gate() {
        let mut fixtures = checked_in();
        let file = fixtures
            .files
            .get_mut("ordering_and_matching.json")
            .unwrap();
        let root = file.parsed.as_mut().unwrap();
        let current = root["fnmatch_kind_cases"][0]["matches"].as_bool().unwrap();
        root["fnmatch_kind_cases"][0]["matches"] = json!(!current);
        let report = verify_fixture_set(fixtures, None, &[]);
        let vector = report
            .vectors
            .iter()
            .find(|vector| vector.id == "fnmatch.star_matches_dotted_suffix")
            .unwrap();
        assert_eq!(vector.classification, Classification::Fail);
        assert!(!report.writer_cutover_eligible);
    }

    #[test]
    fn evidence_digest_tamper_fails_gate() {
        let mut fixtures = checked_in();
        let file = fixtures.files.get_mut("fingerprints.json").unwrap();
        let root = file.parsed.as_mut().unwrap();
        root["action_evidence_fingerprint"]["helper_output"] = json!(
            "action-evidence-fingerprint/1:sha256:ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
        );
        let report = verify_fixture_set(fixtures, None, &[]);
        let vector = report
            .vectors
            .iter()
            .find(|vector| vector.id == "evidence.fingerprint")
            .unwrap();
        assert_eq!(vector.classification, Classification::Fail);
        assert!(!report.writer_cutover_eligible);
    }

    #[test]
    fn peer_writers_are_never_allowed() {
        let invariant = SingleWriterInvariant::default();
        assert!(!invariant.python_and_rust_peer_durable_writers_allowed);
        assert!(!invariant.verifier_can_enable_writes);
        assert!(!invariant.verifier_can_initialize_migrate_repair_or_write_database);
    }
}
