use call_baxter_store::{
    CanonicalJsonError, canonical_json_bytes, fingerprint_action_evidence_payload, sha256_hex,
};
use serde_json::Value;

const CANONICAL_CASES: &str = include_str!("fixtures/canonical-json-cases.json");
const ACTION_EVIDENCE: &str = include_str!("fixtures/action-evidence-payload.json");

#[test]
fn python_generated_canonical_json_fixtures_match_byte_for_byte() {
    let cases: Value = serde_json::from_str(CANONICAL_CASES).expect("parse canonical fixtures");
    for case in cases.as_array().expect("fixture array") {
        let name = case["name"].as_str().expect("fixture name");
        let expected = case["expected_canonical"]
            .as_str()
            .expect("expected canonical JSON");
        let expected_sha256 = case["expected_sha256"].as_str().expect("expected SHA-256");

        let actual = canonical_json_bytes(&case["input"]).expect("canonicalize fixture");
        assert_eq!(actual, expected.as_bytes(), "canonical bytes for {name}");
        assert_eq!(sha256_hex(&actual), expected_sha256, "SHA-256 for {name}");
    }
}

#[test]
fn reordered_object_keys_produce_identical_bytes() {
    let first: Value =
        serde_json::from_str(r#"{"z":{"b":2,"a":1},"a":"Grüße"}"#).expect("parse first object");
    let second: Value =
        serde_json::from_str(r#"{"a":"Grüße","z":{"a":1,"b":2}}"#).expect("parse second object");
    assert_eq!(
        canonical_json_bytes(&first).expect("canonical first"),
        canonical_json_bytes(&second).expect("canonical second")
    );
}

#[test]
fn duplicate_object_members_match_python_last_value_semantics() {
    let value: Value = serde_json::from_str(r#"{"k":1,"k":2,"nested":{"x":1,"x":3}}"#)
        .expect("parse duplicate-key object");
    let actual = canonical_json_bytes(&value).expect("canonical duplicate-key object");
    assert_eq!(actual, br#"{"k":2,"nested":{"x":3}}"#);
    assert_eq!(
        sha256_hex(&actual),
        "1f09b0629161537cc9f49f584229dbef7e0bc1125bfd861cb702bdd6317536d1"
    );
}

#[test]
fn python_generated_action_evidence_fingerprint_matches() {
    let fixture: Value = serde_json::from_str(ACTION_EVIDENCE).expect("parse action fixture");
    let expected = fixture["expected_fingerprint"]
        .as_str()
        .expect("expected fingerprint");
    assert_eq!(
        fingerprint_action_evidence_payload(&fixture["payload"]).expect("fingerprint payload"),
        expected
    );
}

#[test]
fn floating_point_numbers_fail_closed() {
    let value: Value = serde_json::from_str(r#"{"ratio":1.5}"#).expect("parse float");
    assert!(matches!(
        canonical_json_bytes(&value),
        Err(CanonicalJsonError::UnsupportedNumber { .. })
    ));
}

#[test]
fn integers_outside_u64_fail_closed() {
    let value: Value = serde_json::from_str(r#"{"too_large":18446744073709551616}"#)
        .expect("serde_json represents oversized integer numerically");
    assert!(matches!(
        canonical_json_bytes(&value),
        Err(CanonicalJsonError::UnsupportedNumber { .. })
    ));
}
