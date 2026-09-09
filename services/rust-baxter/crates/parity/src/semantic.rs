use call_baxter_store::{
    ACTION_EVIDENCE_FINGERPRINT_VERSION, CURRENT_SCHEMA_VERSION, canonical_json_bytes,
    fingerprint_action_evidence_payload, sha256_hex,
};
use rust_baxter_core::{
    EventEnvelope, MatchSpec, POLICY_EVALUATOR_VERSION, RateLimitSnapshot, RateLimitSnapshotEntry,
    RateLimitSpec, RuleSpec, canonical_rate_limit_key, evaluate_policy, ordered_rules,
    python_fnmatch, rule_matches,
};
use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Map, Value, json};

use crate::{EXPECTED_CORPUS_VERSION, FIXTURE_NAMES, FixtureSet, VectorResult};

pub(crate) fn verify_fixture_integrity(fixtures: &FixtureSet, vectors: &mut Vec<VectorResult>) {
    let Some(manifest) = fixtures.value("manifest.json") else {
        vectors.push(VectorResult::fail(
            "fixture.manifest.parse",
            "manifest.json is missing or malformed",
        ));
        return;
    };
    vectors.push(VectorResult::compare(
        "fixture.manifest.corpus_version",
        "corpus version must be the version understood by this verifier",
        json!(EXPECTED_CORPUS_VERSION),
        manifest
            .get("corpus_version")
            .cloned()
            .unwrap_or(Value::Null),
    ));

    let hashes = manifest.get("fixture_sha256").and_then(Value::as_object);
    for name in FIXTURE_NAMES {
        let expected = hashes
            .and_then(|map| map.get(*name))
            .and_then(Value::as_str);
        let actual = fixtures.raw(name).map(|raw| sha256_hex(raw.as_bytes()));
        match (expected, actual) {
            (Some(expected), Some(actual)) => vectors.push(VectorResult::compare(
                format!("fixture.hash.{name}"),
                "fixture bytes must match the Python-generated manifest digest",
                json!(expected),
                json!(actual),
            )),
            _ => vectors.push(VectorResult::fail(
                format!("fixture.hash.{name}"),
                "fixture or manifest digest is missing",
            )),
        }
    }
}

pub(crate) fn verify_normalized_shapes(fixtures: &FixtureSet, vectors: &mut Vec<VectorResult>) {
    let Some(root) = fixtures.value("normalized_shapes.json") else {
        vectors.push(VectorResult::fail(
            "shape.fixture.parse",
            "normalized_shapes.json is missing or malformed",
        ));
        return;
    };
    compare_round_trip::<EventEnvelope>(
        vectors,
        "shape.event_envelope",
        root.get("event_envelope_model_dump_json"),
    );
    compare_round_trip::<RuleSpec>(
        vectors,
        "shape.rule_spec",
        root.get("rule_spec_model_dump_json"),
    );

    let Some(rule_value) = root.get("rule_spec_model_dump_json") else {
        vectors.push(VectorResult::fail(
            "action_plan.normalized_shape.top_level",
            "normalized RuleSpec is missing",
        ));
        return;
    };
    match serde_json::from_value::<RuleSpec>(rule_value.clone()) {
        Ok(rule) => {
            let actual = rule
                .actions
                .iter()
                .enumerate()
                .map(|(index, action)| json!({"rule_action_index": index, "kind": action.kind}))
                .collect::<Vec<_>>();
            vectors.push(VectorResult::compare(
                "action_plan.normalized_shape.top_level",
                "the narrow P0 action-plan seam preserves top-level action index and kind",
                json!([{"rule_action_index": 0, "kind": "fixture.echo"}]),
                Value::Array(actual),
            ));
        }
        Err(error) => vectors.push(VectorResult::fail(
            "action_plan.normalized_shape.top_level",
            format!("RuleSpec decode failed: {error}"),
        )),
    }
}

fn compare_round_trip<T>(vectors: &mut Vec<VectorResult>, id: &str, source: Option<&Value>)
where
    T: DeserializeOwned + Serialize,
{
    let Some(source) = source else {
        vectors.push(VectorResult::fail(id, "normalized source shape is missing"));
        return;
    };
    match serde_json::from_value::<T>(source.clone()).and_then(serde_json::to_value) {
        Ok(actual) => vectors.push(VectorResult::compare(
            id,
            "Rust serde round-trip must equal normalized Python JSON",
            source.clone(),
            actual,
        )),
        Err(error) => vectors.push(VectorResult::fail(
            id,
            format!("shape decode failed: {error}"),
        )),
    }
}

pub(crate) fn verify_ordering_and_matching(fixtures: &FixtureSet, vectors: &mut Vec<VectorResult>) {
    let Some(root) = fixtures.value("ordering_and_matching.json") else {
        vectors.push(VectorResult::fail(
            "matching.fixture.parse",
            "ordering_and_matching.json is missing or malformed",
        ));
        return;
    };

    let rules = vec![
        basic_rule("zeta", 10),
        basic_rule("alpha", 10),
        basic_rule("middle", 20),
        basic_rule("low", -1),
    ];
    let actual = ordered_rules(&rules)
        .into_iter()
        .map(|rule| Value::String(rule.id.clone()))
        .collect();
    vectors.push(VectorResult::compare(
        "rules.ordering",
        "descending priority then lexical rule id",
        root.pointer("/ordering/ordered_ids")
            .cloned()
            .unwrap_or(Value::Null),
        Value::Array(actual),
    ));

    if let Some(cases) = root.get("fnmatch_kind_cases").and_then(Value::as_array) {
        for case in cases {
            let name = string_field(case, "name").unwrap_or("missing_name");
            let actual = match (
                string_field(case, "event_kind"),
                string_field(case, "pattern"),
            ) {
                (Some(event_kind), Some(pattern)) => json!(python_fnmatch(event_kind, pattern)),
                _ => Value::Null,
            };
            vectors.push(VectorResult::compare(
                format!("fnmatch.{name}"),
                "Rust owned matcher must match Python fnmatch",
                case.get("matches").cloned().unwrap_or(Value::Null),
                actual,
            ));
        }
    }

    if let Some(cases) = root
        .get("source_and_shallow_attrs_cases")
        .and_then(Value::as_array)
    {
        for case in cases {
            let name = string_field(case, "name").unwrap_or("missing_name");
            let event = case
                .get("event")
                .cloned()
                .and_then(|value| serde_json::from_value::<EventEnvelope>(value).ok());
            let match_spec = case
                .get("rule_match")
                .cloned()
                .and_then(|value| serde_json::from_value::<MatchSpec>(value).ok());
            let actual = match (event, match_spec) {
                (Some(event), Some(match_spec)) => {
                    let mut rule = basic_rule(name, 0);
                    // The corpus serializes only MatchSpec; the generator records this named case
                    // from a disabled RuleSpec, so enabled is reconstructed from the checked-in
                    // vector identity rather than invented from absent fixture data.
                    rule.enabled = name != "disabled_rule_never_matches";
                    rule.match_spec = match_spec;
                    json!(rule_matches(&rule, &event))
                }
                _ => Value::Null,
            };
            vectors.push(VectorResult::compare(
                format!("matching.{name}"),
                "exact source and shallow attrs matching must match Python",
                case.get("matches").cloned().unwrap_or(Value::Null),
                actual,
            ));
        }
    }
}

pub(crate) fn verify_policy(fixtures: &FixtureSet, vectors: &mut Vec<VectorResult>) {
    let Some(root) = fixtures.value("policy_evaluation.json") else {
        vectors.push(VectorResult::fail(
            "policy.fixture.parse",
            "policy_evaluation.json is missing or malformed",
        ));
        return;
    };

    if let Some(cases) = root
        .get("canonical_rate_limit_keys")
        .and_then(Value::as_array)
    {
        for case in cases {
            let name = string_field(case, "name").unwrap_or("missing_name");
            let actual = case
                .get("input")
                .and_then(canonical_rate_limit_key)
                .map(Value::String)
                .unwrap_or(Value::Null);
            vectors.push(VectorResult::compare(
                format!("rate_limit.canonical_key.{name}"),
                "canonical rate-limit key must match Python",
                case.get("canonical_key").cloned().unwrap_or(Value::Null),
                actual,
            ));
        }
    }

    let fixed_now = root
        .get("fixed_now")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if let Some(scenarios) = root.get("scenarios").and_then(Value::as_array) {
        for scenario in scenarios {
            let name = string_field(scenario, "name").unwrap_or("missing_name");
            let event = scenario
                .get("event")
                .cloned()
                .and_then(|value| serde_json::from_value::<EventEnvelope>(value).ok());
            let snapshot = scenario
                .get("snapshot")
                .cloned()
                .and_then(|value| serde_json::from_value::<Vec<RateLimitSnapshotEntry>>(value).ok())
                .map(|entries| RateLimitSnapshot { entries });
            let rules = policy_rules_for(name);
            let evaluated = match (event, snapshot, rules) {
                (Some(event), Some(snapshot), Some(rules)) => {
                    evaluate_policy(&event, &rules, &snapshot, fixed_now).ok()
                }
                _ => None,
            };
            match (
                evaluated,
                scenario.get("decisions").and_then(Value::as_array),
            ) {
                (Some(evaluated), Some(expected_rows)) => {
                    let actual_rows = evaluated
                        .decisions
                        .iter()
                        .map(|decision| {
                            json!({
                                "rule_id": decision.outcome.rule_id,
                                "outcome": decision.outcome,
                                "decision_input": decision.decision_input,
                            })
                        })
                        .collect::<Vec<_>>();
                    let expected_rows = expected_rows
                        .iter()
                        .map(|row| {
                            json!({
                                "rule_id": row.get("rule_id").cloned().unwrap_or(Value::Null),
                                "outcome": row.get("outcome").cloned().unwrap_or(Value::Null),
                                "decision_input": row.get("decision_input").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect::<Vec<_>>();
                    vectors.push(VectorResult::compare(
                        format!("policy.scenario.{name}"),
                        "conflict/cancel/rate-limit decision sequence must equal Python",
                        Value::Array(expected_rows),
                        Value::Array(actual_rows),
                    ));
                }
                _ => vectors.push(VectorResult::fail(
                    format!("policy.scenario.{name}"),
                    "scenario could not be reconstructed or evaluated",
                )),
            }
        }
    }
}

fn policy_rules_for(name: &str) -> Option<Vec<RuleSpec>> {
    if matches!(
        name,
        "conflict_group_winner_and_skip" | "cancel_propagation_stops_after_first_matching_decision"
    ) {
        let mut low = basic_rule("z-low", 10);
        low.conflict_group = Some("one".to_owned());
        let mut high = basic_rule("a-high", 20);
        high.conflict_group = Some("one".to_owned());
        return Some(vec![low, high, basic_rule("b-independent", 15)]);
    }
    if name.starts_with("rate_limit_") || name == "rate_limited" {
        let mut rule = basic_rule("rate-rule", 5);
        rule.rate_limit = Some(RateLimitSpec {
            key_attr: "actor.id".to_owned(),
            max_count: 2,
            window_seconds: 60,
        });
        return Some(vec![rule]);
    }
    None
}

fn basic_rule(id: &str, priority: i64) -> RuleSpec {
    RuleSpec {
        id: id.to_owned(),
        enabled: true,
        match_spec: MatchSpec {
            source: None,
            kind: "demo.*".to_owned(),
            attrs: Map::new(),
        },
        actions: Vec::new(),
        execution_mode: Default::default(),
        stop_on_error: false,
        priority,
        conflict_group: None,
        rate_limit: None,
        variables: Map::new(),
    }
}

pub(crate) fn verify_pending_semantics(fixtures: &FixtureSet, vectors: &mut Vec<VectorResult>) {
    if let Some(root) = fixtures.value("variables.json") {
        if root.get("valid_dependency_render").is_some() {
            vectors.push(VectorResult::unsupported(
                "variables.valid_dependency_render",
                "P0 core intentionally returns VariablesPending; dependency rendering is not implemented",
            ));
        }
        if let Some(cases) = root.get("validation_cases").and_then(Value::as_object) {
            for name in cases.keys() {
                vectors.push(VectorResult::unsupported(
                    format!("variables.validation.{name}"),
                    "P0 core does not implement Python variable-reference validation/cycle semantics",
                ));
            }
        }
        if root.get("runtime_unresolved_event_reference").is_some() {
            vectors.push(VectorResult::unsupported(
                "variables.runtime_unresolved_event_reference",
                "P0 core does not implement strict rule-variable template rendering",
            ));
        }
    } else {
        vectors.push(VectorResult::fail(
            "variables.fixture.parse",
            "variables.json is missing or malformed",
        ));
    }

    if let Some(root) = fixtures.value("action_followups.json") {
        for name in ["success_parent", "error_parent"] {
            if root.get(name).is_some() {
                vectors.push(VectorResult::unsupported(
                    format!("action_followups.{name}"),
                    "P0 core intentionally lacks recursive on_success/on_error rendering and execution",
                ));
            }
        }
    } else {
        vectors.push(VectorResult::fail(
            "action_followups.fixture.parse",
            "action_followups.json is missing or malformed",
        ));
    }
}

pub(crate) fn verify_fingerprints_and_versions(
    fixtures: &FixtureSet,
    vectors: &mut Vec<VectorResult>,
) {
    let Some(root) = fixtures.value("fingerprints.json") else {
        vectors.push(VectorResult::fail(
            "fingerprints.fixture.parse",
            "fingerprints.json is missing or malformed",
        ));
        return;
    };

    vectors.push(VectorResult::compare(
        "metadata.policy_evaluator_version",
        "Rust core evaluator marker must equal Python corpus metadata",
        root.pointer("/metadata/policy_evaluator_version")
            .cloned()
            .unwrap_or(Value::Null),
        json!(POLICY_EVALUATOR_VERSION),
    ));
    vectors.push(VectorResult::compare(
        "metadata.database_schema_version",
        "Rust store schema marker must equal Python corpus metadata",
        root.pointer("/metadata/database_schema_version")
            .cloned()
            .unwrap_or(Value::Null),
        json!(CURRENT_SCHEMA_VERSION),
    ));
    vectors.push(VectorResult::compare(
        "metadata.action_evidence_fingerprint_version",
        "Rust evidence marker must equal Python corpus metadata",
        root.pointer("/metadata/action_evidence_fingerprint_version")
            .cloned()
            .unwrap_or(Value::Null),
        json!(ACTION_EVIDENCE_FINGERPRINT_VERSION),
    ));

    if let Some(normalized) = root
        .pointer("/rule_set_fingerprint/normalized_rules")
        .and_then(Value::as_array)
    {
        let parsed = normalized
            .iter()
            .cloned()
            .map(serde_json::from_value::<RuleSpec>)
            .collect::<Result<Vec<_>, _>>();
        match parsed {
            Ok(rules) => {
                let actual = ordered_rules(&rules)
                    .into_iter()
                    .map(|rule| Value::String(rule.id.clone()))
                    .collect();
                vectors.push(VectorResult::compare(
                    "rule_set_fingerprint.rule_order",
                    "normalized rules retain Python fingerprint ordering",
                    root.pointer("/rule_set_fingerprint/ordered_rule_ids")
                        .cloned()
                        .unwrap_or(Value::Null),
                    Value::Array(actual),
                ));
            }
            Err(error) => vectors.push(VectorResult::fail(
                "rule_set_fingerprint.rule_order",
                format!("normalized rules could not be decoded: {error}"),
            )),
        }
    }
    vectors.push(VectorResult::unsupported(
        "rule_set_fingerprint.digest",
        "P0 core explicitly leaves Python-compatible rule-set fingerprinting pending; lane G does not duplicate semantic authority outside core",
    ));

    let payload = root.pointer("/action_evidence_fingerprint/canonical_input");
    let canonical_expected = root
        .pointer("/action_evidence_fingerprint/canonical_json_utf8_text")
        .and_then(Value::as_str);
    let digest_expected = root
        .pointer("/action_evidence_fingerprint/helper_output")
        .and_then(Value::as_str);
    match (payload, canonical_expected, digest_expected) {
        (Some(payload), Some(canonical_expected), Some(digest_expected)) => {
            match canonical_json_bytes(payload) {
                Ok(bytes) => vectors.push(VectorResult::compare(
                    "evidence.canonical_json",
                    "Rust store canonical bytes must equal Python compact sorted-key UTF-8",
                    json!(canonical_expected),
                    json!(String::from_utf8_lossy(&bytes)),
                )),
                Err(error) => vectors.push(VectorResult::fail(
                    "evidence.canonical_json",
                    format!("Rust canonicalization rejected fixture payload: {error}"),
                )),
            }
            match fingerprint_action_evidence_payload(payload) {
                Ok(actual) => vectors.push(VectorResult::compare(
                    "evidence.fingerprint",
                    "Rust store evidence digest must equal Python helper output",
                    json!(digest_expected),
                    json!(actual),
                )),
                Err(error) => vectors.push(VectorResult::fail(
                    "evidence.fingerprint",
                    format!("Rust fingerprint rejected fixture payload: {error}"),
                )),
            }
            vectors.push(VectorResult::compare(
                "evidence.python_helper_vs_stored",
                "Python helper and persisted fixture digest must agree",
                root.pointer("/action_evidence_fingerprint/helper_output")
                    .cloned()
                    .unwrap_or(Value::Null),
                root.pointer("/action_evidence_fingerprint/stored_output")
                    .cloned()
                    .unwrap_or(Value::Null),
            ));
        }
        _ => vectors.push(VectorResult::fail(
            "evidence.fingerprint",
            "fingerprint fixture is incomplete",
        )),
    }
}

fn string_field<'a>(value: &'a Value, field: &str) -> Option<&'a str> {
    value.get(field).and_then(Value::as_str)
}
