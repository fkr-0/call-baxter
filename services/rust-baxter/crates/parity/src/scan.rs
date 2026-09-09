use call_baxter_store::PersistedJsonEvidence;
use serde::{Deserialize, Serialize};

use crate::FixtureSet;

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum NumericGapKind {
    Float,
    ExponentForm,
    IntegerOutsideProvenDomain,
    NonStandardNumber,
}

pub(crate) fn scan_persisted_json_evidence(
    evidence: &[PersistedJsonEvidence],
) -> CanonicalizationScan {
    let mut scan = CanonicalizationScan::default();
    for item in evidence {
        if let Err(error) = serde_json::from_str::<serde_json::Value>(&item.raw) {
            scan.malformed_json.push(MalformedJsonFinding {
                source: item.source.clone(),
                location: format!("line:{}:column:{}", error.line(), error.column()),
                message: error.to_string(),
                required_for_writer_cutover: true,
            });
        }
        scan_number_lexemes(&item.raw, &item.source, true, &mut scan.findings);
    }
    scan
}

pub(crate) fn merge(into: &mut CanonicalizationScan, mut other: CanonicalizationScan) {
    into.findings.append(&mut other.findings);
    into.malformed_json.append(&mut other.malformed_json);
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct CanonicalizationFinding {
    pub source: String,
    pub location: String,
    pub kind: NumericGapKind,
    pub lexeme: String,
    pub required_for_writer_cutover: bool,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct MalformedJsonFinding {
    pub source: String,
    pub location: String,
    pub message: String,
    pub required_for_writer_cutover: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct CanonicalizationCounts {
    pub floats: usize,
    pub exponent_form_numbers: usize,
    pub integers_outside_proven_domain: usize,
    pub non_standard_numbers: usize,
    pub malformed_json: usize,
    pub required_findings: usize,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct CanonicalizationScan {
    pub findings: Vec<CanonicalizationFinding>,
    pub malformed_json: Vec<MalformedJsonFinding>,
    pub counts: CanonicalizationCounts,
}

pub(crate) fn scan_fixtures(fixtures: &FixtureSet) -> CanonicalizationScan {
    let mut scan = CanonicalizationScan::default();
    for (name, file) in &fixtures.files {
        if let Err(message) = &file.parsed {
            scan.malformed_json.push(MalformedJsonFinding {
                source: format!("fixture:{name}"),
                location: json_error_location(message),
                message: message.clone(),
                required_for_writer_cutover: name == "fingerprints.json",
            });
        }

        // Numeric gaps are informational for adversarial semantic fixtures (for example the
        // deliberate float-invalid rate-limit vector), but are cutover blockers in the canonical
        // evidence fixture where the store must reproduce exact bytes.
        scan_number_lexemes(
            &file.raw,
            &format!("fixture:{name}"),
            name == "fingerprints.json",
            &mut scan.findings,
        );
    }
    scan
}

pub(crate) fn sort_and_count(scan: &mut CanonicalizationScan) {
    scan.findings.sort_by(|left, right| {
        (&left.source, &left.location, &left.kind, &left.lexeme).cmp(&(
            &right.source,
            &right.location,
            &right.kind,
            &right.lexeme,
        ))
    });
    scan.malformed_json.sort_by(|left, right| {
        (&left.source, &left.location, &left.message).cmp(&(
            &right.source,
            &right.location,
            &right.message,
        ))
    });

    let mut counts = CanonicalizationCounts::default();
    for finding in &scan.findings {
        match finding.kind {
            NumericGapKind::Float => counts.floats += 1,
            NumericGapKind::ExponentForm => counts.exponent_form_numbers += 1,
            NumericGapKind::IntegerOutsideProvenDomain => {
                counts.integers_outside_proven_domain += 1;
            }
            NumericGapKind::NonStandardNumber => counts.non_standard_numbers += 1,
        }
        if finding.required_for_writer_cutover {
            counts.required_findings += 1;
        }
    }
    counts.malformed_json = scan.malformed_json.len();
    counts.required_findings += scan
        .malformed_json
        .iter()
        .filter(|finding| finding.required_for_writer_cutover)
        .count();
    scan.counts = counts;
}

fn scan_number_lexemes(
    raw: &str,
    source: &str,
    required: bool,
    findings: &mut Vec<CanonicalizationFinding>,
) {
    let bytes = raw.as_bytes();
    let mut index = 0;
    let mut in_string = false;
    let mut escaped = false;

    while index < bytes.len() {
        let byte = bytes[index];
        if in_string {
            if escaped {
                escaped = false;
            } else if byte == b'\\' {
                escaped = true;
            } else if byte == b'"' {
                in_string = false;
            }
            index += 1;
            continue;
        }
        if byte == b'"' {
            in_string = true;
            index += 1;
            continue;
        }

        if starts_token(bytes, index, b"NaN") || starts_token(bytes, index, b"Infinity") {
            let token = if starts_token(bytes, index, b"NaN") {
                "NaN"
            } else {
                "Infinity"
            };
            findings.push(finding(
                raw,
                source,
                index,
                NumericGapKind::NonStandardNumber,
                token,
                required,
            ));
            index += token.len();
            continue;
        }
        if byte == b'-' && starts_token(bytes, index + 1, b"Infinity") {
            findings.push(finding(
                raw,
                source,
                index,
                NumericGapKind::NonStandardNumber,
                "-Infinity",
                required,
            ));
            index += "-Infinity".len();
            continue;
        }

        if byte.is_ascii_digit()
            || (byte == b'-' && index + 1 < bytes.len() && bytes[index + 1].is_ascii_digit())
        {
            let start = index;
            if byte == b'-' {
                index += 1;
            }
            while index < bytes.len() && bytes[index].is_ascii_digit() {
                index += 1;
            }
            let mut fraction = false;
            if index < bytes.len() && bytes[index] == b'.' {
                fraction = true;
                index += 1;
                while index < bytes.len() && bytes[index].is_ascii_digit() {
                    index += 1;
                }
            }
            let mut exponent = false;
            if index < bytes.len() && matches!(bytes[index], b'e' | b'E') {
                exponent = true;
                index += 1;
                if index < bytes.len() && matches!(bytes[index], b'+' | b'-') {
                    index += 1;
                }
                while index < bytes.len() && bytes[index].is_ascii_digit() {
                    index += 1;
                }
            }
            let lexeme = &raw[start..index];
            if fraction || exponent {
                findings.push(finding(
                    raw,
                    source,
                    start,
                    NumericGapKind::Float,
                    lexeme,
                    required,
                ));
            }
            if exponent {
                findings.push(finding(
                    raw,
                    source,
                    start,
                    NumericGapKind::ExponentForm,
                    lexeme,
                    required,
                ));
            }
            if !fraction && !exponent {
                let supported = if lexeme.starts_with('-') {
                    lexeme.parse::<i64>().is_ok()
                } else {
                    lexeme.parse::<u64>().is_ok()
                };
                if !supported {
                    findings.push(finding(
                        raw,
                        source,
                        start,
                        NumericGapKind::IntegerOutsideProvenDomain,
                        lexeme,
                        required,
                    ));
                }
            }
            continue;
        }

        index += 1;
    }
}

fn starts_token(bytes: &[u8], index: usize, token: &[u8]) -> bool {
    index < bytes.len() && bytes[index..].starts_with(token)
}

fn finding(
    raw: &str,
    source: &str,
    byte_index: usize,
    kind: NumericGapKind,
    lexeme: &str,
    required: bool,
) -> CanonicalizationFinding {
    let (line, column) = line_column(raw, byte_index);
    CanonicalizationFinding {
        source: source.to_owned(),
        location: format!("line:{line}:column:{column}"),
        kind,
        lexeme: lexeme.to_owned(),
        required_for_writer_cutover: required,
    }
}

fn line_column(raw: &str, byte_index: usize) -> (usize, usize) {
    let prefix = &raw.as_bytes()[..byte_index.min(raw.len())];
    let line = prefix.iter().filter(|byte| **byte == b'\n').count() + 1;
    let column = prefix
        .iter()
        .rposition(|byte| *byte == b'\n')
        .map_or(prefix.len() + 1, |position| prefix.len() - position);
    (line, column)
}

fn json_error_location(message: &str) -> String {
    message
        .rsplit_once(" at line ")
        .map(|(_, location)| format!("line:{}", location.replace(" column ", ":column:")))
        .unwrap_or_else(|| "unknown".to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reports_float_exponent_and_big_integer_exact_locations() {
        let mut findings = Vec::new();
        scan_number_lexemes(
            "{\"finite\":1.5,\"exponent\":1e3,\"huge\":18446744073709551616}",
            "test",
            true,
            &mut findings,
        );
        assert!(
            findings.iter().any(|finding| {
                finding.kind == NumericGapKind::Float && finding.lexeme == "1.5"
            })
        );
        assert!(findings.iter().any(|finding| {
            finding.kind == NumericGapKind::ExponentForm && finding.lexeme == "1e3"
        }));
        assert!(findings.iter().any(|finding| {
            finding.kind == NumericGapKind::IntegerOutsideProvenDomain
                && finding.lexeme == "18446744073709551616"
        }));
        assert!(
            findings
                .iter()
                .all(|finding| finding.location.starts_with("line:1:column:"))
        );
    }

    #[test]
    fn persisted_evidence_findings_are_always_cutover_required() {
        let evidence = vec![
            PersistedJsonEvidence {
                source: "database:events.attrs_json[rowid=1]".into(),
                raw: r#"{"value":1.5}"#.into(),
            },
            PersistedJsonEvidence {
                source: "database:actions.result_json[rowid=2]".into(),
                raw: "{not-json".into(),
            },
        ];
        let mut scan = scan_persisted_json_evidence(&evidence);
        sort_and_count(&mut scan);
        assert_eq!(scan.counts.floats, 1);
        assert_eq!(scan.counts.malformed_json, 1);
        assert_eq!(scan.counts.required_findings, 2);
        assert!(
            scan.findings
                .iter()
                .all(|finding| finding.required_for_writer_cutover)
        );
        assert!(
            scan.malformed_json
                .iter()
                .all(|finding| finding.required_for_writer_cutover)
        );
    }
}
