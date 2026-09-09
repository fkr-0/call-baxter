use call_baxter_store::{
    ACTION_EVIDENCE_FINGERPRINT_VERSION, CURRENT_SCHEMA_VERSION, canonical_json_bytes,
    fingerprint_action_evidence_payload, sha256_hex,
};
use rust_baxter_core::{
    ActionInvocation, ActionResult, EventEnvelope, MatchSpec, POLICY_EVALUATOR_VERSION,
    RateLimitSnapshot, RateLimitSnapshotEntry, RateLimitSpec, RuleSpec, canonical_rate_limit_key,
    evaluate_policy, ordered_rules, python_fnmatch, render_action_invocation,
    render_rule_variables, rule_matches, rule_set_fingerprint,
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

fn invalid_variable_validation_result(name: &str) -> Value {
    let mut rule = basic_rule("vars-invalid", 0);
    match name {
        "undefined_variable_reference" => {
            rule.variables
                .insert("a".to_owned(), json!("{{ vars.missing }}"));
        }
        "cycle" => {
            rule.variables.insert("a".to_owned(), json!("{{ vars.b }}"));
            rule.variables.insert("b".to_owned(), json!("{{ vars.a }}"));
        }
        "action_undefined_variable_reference" => {
            rule.variables.insert("known".to_owned(), json!("value"));
            rule.actions.push(ActionInvocation {
                kind: "fixture.echo".to_owned(),
                subject_ref: None,
                args: json!({"value": "{{ vars.unknown }}"})
                    .as_object()
                    .cloned()
                    .unwrap_or_default(),
                on_success: vec![],
                on_error: vec![],
            });
        }
        other => {
            return json!({
                "ok": false,
                "errors": [{
                    "loc": [],
                    "message": format!("verifier has no reconstruction for {other}"),
                    "type": "value_error"
                }]
            });
        }
    }
    match rule.validate_core_slice() {
        Ok(()) => json!({"ok": true}),
        Err(message) => json!({
            "ok": false,
            "errors": [{
                "loc": [],
                "message": format!("Value error, {message}"),
                "type": "value_error"
            }]
        }),
    }
}

fn render_followup_case(case: &Value) -> Result<Value, String> {
    let root_kind = case
        .get("root_kind")
        .and_then(Value::as_str)
        .ok_or("follow-up fixture root_kind missing")?;
    let expected_root = case
        .pointer("/executed_invocations/0")
        .cloned()
        .ok_or("follow-up fixture root invocation missing")?;
    let mut root: ActionInvocation =
        serde_json::from_value(expected_root).map_err(|error| error.to_string())?;
    root.args = json!({
        "seed": "{{ event.attrs.seed }}",
        "label": "{{ vars.label }}"
    })
    .as_object()
    .cloned()
    .unwrap_or_default();
    root.kind = root_kind.to_owned();

    let event = EventEnvelope {
        source: "fixture-source".to_owned(),
        kind: "demo.event.created".to_owned(),
        subject_ref: Some("subject-42".to_owned()),
        occurred_at: "2026-09-05T08:00:00Z".to_owned(),
        attrs: json!({"seed": "seed-1"})
            .as_object()
            .cloned()
            .unwrap_or_default(),
        raw_ref: None,
        trace_id: None,
        cancel_propagation: false,
    };
    let variables = Map::from_iter([("label".to_owned(), json!("fixture-label"))]);
    let rendered_root = render_action_invocation(&root, &event, None, Some(&variables))
        .map_err(|error| format!("root rendering failed: {error}"))?;
    let parent_result: ActionResult = serde_json::from_value(
        case.pointer("/stored_actions/0/result")
            .cloned()
            .ok_or("parent result missing")?,
    )
    .map_err(|error| error.to_string())?;
    let branch = if parent_result.ok {
        &rendered_root.on_success
    } else {
        &rendered_root.on_error
    };
    let mut invocations = vec![rendered_root.clone()];
    for child in branch {
        invocations.push(
            render_action_invocation(child, &event, Some(&parent_result), Some(&variables))
                .map_err(|error| format!("follow-up rendering failed: {error}"))?,
        );
    }

    let stored = case
        .get("stored_actions")
        .and_then(Value::as_array)
        .ok_or("stored action results missing")?;
    let mut chain_ok = true;
    for action in stored {
        let result: ActionResult = serde_json::from_value(
            action
                .get("result")
                .cloned()
                .ok_or("stored action result missing")?,
        )
        .map_err(|error| error.to_string())?;
        chain_ok &= result.ok;
    }
    Ok(json!({
        "chain_ok": chain_ok,
        "executed_invocations": invocations,
    }))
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
        match (
            root.pointer("/valid_dependency_render/rule").cloned(),
            root.pointer("/valid_dependency_render/event").cloned(),
        ) {
            (Some(rule), Some(event)) => match (
                serde_json::from_value::<RuleSpec>(rule),
                serde_json::from_value::<EventEnvelope>(event),
            ) {
                (Ok(rule), Ok(event)) => match rule
                    .validate_core_slice()
                    .and_then(|_| render_rule_variables(&rule.variables, &event))
                {
                    Ok(rendered) => vectors.push(VectorResult::compare(
                        "variables.valid_dependency_render",
                        "Rust dependency-ordered rule-variable rendering must equal Python",
                        root.pointer("/valid_dependency_render/rendered_variables")
                            .cloned()
                            .unwrap_or(Value::Null),
                        Value::Object(rendered),
                    )),
                    Err(error) => vectors.push(VectorResult::fail(
                        "variables.valid_dependency_render",
                        format!("Rust variable rendering failed: {error}"),
                    )),
                },
                (Err(error), _) | (_, Err(error)) => vectors.push(VectorResult::fail(
                    "variables.valid_dependency_render",
                    format!("variable fixture decode failed: {error}"),
                )),
            },
            _ => vectors.push(VectorResult::fail(
                "variables.valid_dependency_render",
                "valid variable fixture is incomplete",
            )),
        }
        if let Some(cases) = root.get("validation_cases").and_then(Value::as_object) {
            for (name, expected) in cases {
                let actual = invalid_variable_validation_result(name);
                vectors.push(VectorResult::compare(
                    format!("variables.validation.{name}"),
                    "Rust RuleSpec validation must match Python variable-reference/cycle errors",
                    expected.clone(),
                    actual,
                ));
            }
        }
        if let Some(expected) = root.get("runtime_unresolved_event_reference") {
            let event = EventEnvelope {
                source: "fixture-source".to_owned(),
                kind: "demo.event.created".to_owned(),
                subject_ref: Some("subject-42".to_owned()),
                occurred_at: "2026-09-05T08:00:00Z".to_owned(),
                attrs: Map::new(),
                raw_ref: None,
                trace_id: None,
                cancel_propagation: false,
            };
            let definitions = json!({"required": "{{ event.attrs.missing.path }}"})
                .as_object()
                .cloned()
                .unwrap_or_default();
            let actual = match render_rule_variables(&definitions, &event) {
                Ok(_) => json!({"ok": true}),
                Err(error) => json!({"ok": false, "error": error}),
            };
            vectors.push(VectorResult::compare(
                "variables.runtime_unresolved_event_reference",
                "strict runtime variable rendering must fail closed on unresolved event paths",
                expected.clone(),
                actual,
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
            if let Some(expected) = root.get(name) {
                match render_followup_case(expected) {
                    Ok(actual) => vectors.push(VectorResult::compare(
                        format!("action_followups.{name}"),
                        "pure Rust chain planning must choose the Python branch and render child args from the parent result",
                        json!({
                            "chain_ok": expected.get("chain_ok").cloned().unwrap_or(Value::Null),
                            "executed_invocations": expected.get("executed_invocations").cloned().unwrap_or(Value::Null),
                        }),
                        actual,
                    )),
                    Err(error) => vectors.push(VectorResult::fail(
                        format!("action_followups.{name}"),
                        error,
                    )),
                }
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
                match rule_set_fingerprint(&rules) {
                    Ok(actual) => vectors.push(VectorResult::compare(
                        "rule_set_fingerprint.digest",
                        "Rust normalized rule-set digest must equal Python compact sorted-key UTF-8 SHA-256",
                        root.pointer("/rule_set_fingerprint/output")
                            .cloned()
                            .unwrap_or(Value::Null),
                        json!(actual),
                    )),
                    Err(error) => vectors.push(VectorResult::fail(
                        "rule_set_fingerprint.digest",
                        format!("Rust rule-set fingerprinting failed: {error}"),
                    )),
                }
            }
            Err(error) => vectors.push(VectorResult::fail(
                "rule_set_fingerprint.rule_order",
                format!("normalized rules could not be decoded: {error}"),
            )),
        }
    }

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
