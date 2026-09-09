use rust_baxter_core::{
    EventEnvelope, ExecutionMode, IMPLICIT_RETRY_SUPPORTED, MatchSpec, POLICY_EVALUATOR_VERSION,
    RateLimitSpec, RulePolicyOutcome, RulePolicyOutcomeKind, RuleSpec,
};
use serde_json::{Map, json};

#[test]
fn event_envelope_defaults_match_normalized_python_shape() {
    let event: EventEnvelope = serde_json::from_value(json!({
        "source": "telegram",
        "kind": "telegram.message.created",
        "occurred_at": "2026-09-05T10:37:30+00:00"
    }))
    .unwrap();
    assert_eq!(event.subject_ref, None);
    assert!(event.attrs.is_empty());
    assert_eq!(event.raw_ref, None);
    assert_eq!(event.trace_id, None);
    assert!(!event.cancel_propagation);

    let normalized = serde_json::to_value(&event).unwrap();
    assert_eq!(normalized["subject_ref"], json!(null));
    assert_eq!(normalized["attrs"], json!({}));
    assert_eq!(normalized["cancel_propagation"], json!(false));
}

#[test]
fn rule_defaults_and_policy_outcome_are_serde_stable() {
    let rule: RuleSpec = serde_json::from_value(json!({
        "id": "rule-a",
        "match": {"kind": "telegram.*"}
    }))
    .unwrap();
    assert!(rule.enabled);
    assert_eq!(rule.priority, 0);
    assert_eq!(rule.execution_mode, ExecutionMode::Sequential);
    assert!(!rule.stop_on_error);
    assert!(rule.actions.is_empty());
    assert!(rule.variables.is_empty());

    let outcome = RulePolicyOutcome {
        rule_id: "rule-a".to_owned(),
        outcome: RulePolicyOutcomeKind::ConflictSkipped,
        details: Map::new(),
    };
    assert_eq!(
        serde_json::to_value(outcome).unwrap()["outcome"],
        json!("conflict_skipped")
    );
}

#[test]
fn rate_limit_spec_rejects_unknown_fields_like_python() {
    let result = serde_json::from_value::<RateLimitSpec>(json!({
        "key_attr": "actor.id",
        "max_count": 1,
        "window_seconds": 60,
        "unexpected": true
    }));
    assert!(result.is_err());
}

#[test]
fn semantic_version_and_retry_markers_are_explicit() {
    assert_eq!(POLICY_EVALUATOR_VERSION, "policy-evaluator/1");
    const {
        assert!(!IMPLICIT_RETRY_SUPPORTED);
    }
}

#[test]
fn match_spec_uses_python_field_names() {
    let spec = MatchSpec {
        source: None,
        kind: "*.created".to_owned(),
        attrs: Map::new(),
    };
    let rule = RuleSpec {
        id: "r".to_owned(),
        enabled: true,
        match_spec: spec,
        actions: vec![],
        execution_mode: ExecutionMode::Sequential,
        stop_on_error: false,
        priority: 0,
        conflict_group: None,
        rate_limit: None,
        variables: Map::new(),
    };
    let value = serde_json::to_value(rule).unwrap();
    assert!(value.get("match").is_some());
    assert!(value.get("match_spec").is_none());
}
