use rust_baxter_core::{
    ActionInvocation, EventEnvelope, MatchSpec, RateLimitSnapshot, RateLimitSnapshotEntry,
    RateLimitSpec, RulePolicyOutcomeKind, RuleSpec, canonical_rate_limit_key, evaluate_policy,
    inspect_rate_limit_snapshot, ordered_rules, render_rule_variables, rule_matches,
    rule_set_fingerprint,
};
use serde_json::{Map, Value, json};

fn event(attrs: Value) -> EventEnvelope {
    EventEnvelope {
        source: "telegram".to_owned(),
        kind: "telegram.message.created".to_owned(),
        subject_ref: Some("chat:1".to_owned()),
        occurred_at: "2026-09-05T10:37:30+00:00".to_owned(),
        attrs: attrs.as_object().cloned().unwrap_or_default(),
        raw_ref: None,
        trace_id: None,
        cancel_propagation: false,
    }
}

fn rule(id: &str, priority: i64) -> RuleSpec {
    RuleSpec {
        id: id.to_owned(),
        enabled: true,
        match_spec: MatchSpec {
            source: None,
            kind: "telegram.*".to_owned(),
            attrs: Map::new(),
        },
        actions: vec![],
        execution_mode: Default::default(),
        stop_on_error: false,
        priority,
        conflict_group: None,
        rate_limit: None,
        variables: Map::new(),
    }
}

#[test]
fn ordering_is_descending_priority_then_lexical_id() {
    let rules = vec![
        rule("zeta", 10),
        rule("beta", 20),
        rule("alpha", 10),
        rule("aardvark", 20),
    ];
    let ids: Vec<&str> = ordered_rules(&rules)
        .into_iter()
        .map(|rule| rule.id.as_str())
        .collect();
    assert_eq!(ids, vec!["aardvark", "beta", "alpha", "zeta"]);
}

#[test]
fn matching_preserves_enabled_source_fnmatch_and_shallow_attrs() {
    let mut candidate = rule("match", 0);
    candidate.match_spec.source = Some("telegram".to_owned());
    candidate.match_spec.kind = "telegram.???????[.]created".to_owned();
    candidate.match_spec.attrs = json!({
        "status": "new",
        "metadata": {"nested": true},
        "missing_is_none": null
    })
    .as_object()
    .cloned()
    .unwrap();

    let matching = event(json!({
        "status": "new",
        "metadata": {"nested": true}
    }));
    assert!(rule_matches(&candidate, &matching));

    let nested_difference = event(json!({
        "status": "new",
        "metadata": {"nested": true, "extra": 1}
    }));
    assert!(!rule_matches(&candidate, &nested_difference));

    candidate.enabled = false;
    assert!(!rule_matches(&candidate, &matching));
    candidate.enabled = true;
    candidate.match_spec.source = Some("github".to_owned());
    assert!(!rule_matches(&candidate, &matching));
}

#[test]
fn conflict_group_first_matching_rule_wins_even_when_rate_limited() {
    let mut winner = rule("a-winner", 20);
    winner.conflict_group = Some("delivery".to_owned());
    winner.rate_limit = Some(RateLimitSpec {
        key_attr: "user.id".to_owned(),
        max_count: 1,
        window_seconds: 60,
    });
    let mut loser = rule("b-loser", 10);
    loser.conflict_group = Some("delivery".to_owned());

    let snapshot = RateLimitSnapshot {
        entries: vec![RateLimitSnapshotEntry {
            rule_id: winner.id.clone(),
            key_value: "int:7".to_owned(),
            window_start: "2026-09-05T10:37:00+00:00".to_owned(),
            count: 1,
        }],
    };
    let evaluated = evaluate_policy(
        &event(json!({"user": {"id": 7}})),
        &[loser, winner],
        &snapshot,
        "2026-09-05T10:37:30+00:00",
    )
    .unwrap();

    assert_eq!(evaluated.matched_rule_ids, vec!["a-winner", "b-loser"]);
    assert_eq!(
        evaluated.policy_outcomes[0].outcome,
        RulePolicyOutcomeKind::RateLimited
    );
    assert_eq!(
        evaluated.policy_outcomes[1].outcome,
        RulePolicyOutcomeKind::ConflictSkipped
    );
    assert_eq!(
        evaluated.policy_outcomes[1].details.get("winner_rule_id"),
        Some(&json!("a-winner"))
    );
}

#[test]
fn canonical_rate_limit_keys_match_python_scalar_contract() {
    assert_eq!(
        canonical_rate_limit_key(&json!(42)),
        Some("int:42".to_owned())
    );
    assert_eq!(
        canonical_rate_limit_key(&json!(-7)),
        Some("int:-7".to_owned())
    );
    assert_eq!(
        canonical_rate_limit_key(&json!("alice")),
        Some("str:alice".to_owned())
    );
    assert_eq!(canonical_rate_limit_key(&json!(true)), None);
    assert_eq!(canonical_rate_limit_key(&Value::Null), None);
    assert_eq!(canonical_rate_limit_key(&json!("")), None);
    assert_eq!(canonical_rate_limit_key(&json!(1.5)), None);
}

#[test]
fn fixed_window_snapshot_decision_matches_python_inspection() {
    let snapshot = RateLimitSnapshot {
        entries: vec![RateLimitSnapshotEntry {
            rule_id: "limited".to_owned(),
            key_value: "str:alice".to_owned(),
            window_start: "2026-09-05T10:37:00+00:00".to_owned(),
            count: 2,
        }],
    };
    let denied = inspect_rate_limit_snapshot(
        &snapshot,
        "limited",
        "str:alice",
        2,
        60,
        "2026-09-05T12:37:30+02:00",
    )
    .unwrap();
    assert!(!denied.allowed);
    assert_eq!(denied.count_before, 2);
    assert_eq!(denied.count, 2);
    assert_eq!(denied.window_start, "2026-09-05T10:37:00+00:00");

    let reset = inspect_rate_limit_snapshot(
        &snapshot,
        "limited",
        "str:alice",
        2,
        60,
        "2026-09-05T10:38:00+00:00",
    )
    .unwrap();
    assert!(reset.allowed);
    assert_eq!(reset.count_before, 0);
    assert_eq!(reset.count, 1);
    assert_eq!(reset.window_start, "2026-09-05T10:38:00+00:00");
}

#[test]
fn missing_and_invalid_rate_limit_keys_have_distinct_outcomes() {
    let mut missing = rule("missing", 20);
    missing.rate_limit = Some(RateLimitSpec {
        key_attr: "user.id".to_owned(),
        max_count: 1,
        window_seconds: 60,
    });
    let missing_result = evaluate_policy(
        &event(json!({})),
        &[missing],
        &RateLimitSnapshot::default(),
        "2026-09-05T10:37:30+00:00",
    )
    .unwrap();
    assert_eq!(
        missing_result.policy_outcomes[0].outcome,
        RulePolicyOutcomeKind::RateLimitKeyMissing
    );

    let mut invalid = rule("invalid", 20);
    invalid.rate_limit = Some(RateLimitSpec {
        key_attr: "user.id".to_owned(),
        max_count: 1,
        window_seconds: 60,
    });
    let invalid_result = evaluate_policy(
        &event(json!({"user": {"id": true}})),
        &[invalid],
        &RateLimitSnapshot::default(),
        "2026-09-05T10:37:30+00:00",
    )
    .unwrap();
    assert_eq!(
        invalid_result.policy_outcomes[0].outcome,
        RulePolicyOutcomeKind::RateLimitKeyInvalid
    );
    assert_eq!(
        invalid_result.policy_outcomes[0].details.get("value_type"),
        Some(&json!("bool"))
    );
}

#[test]
fn cancel_propagation_stops_after_first_yielded_policy_outcome() {
    let mut first = rule("first", 20);
    first.rate_limit = Some(RateLimitSpec {
        key_attr: "missing.id".to_owned(),
        max_count: 1,
        window_seconds: 60,
    });
    let second = rule("second", 10);
    let mut cancelled = event(json!({}));
    cancelled.cancel_propagation = true;

    let evaluated = evaluate_policy(
        &cancelled,
        &[second, first],
        &RateLimitSnapshot::default(),
        "2026-09-05T10:37:30+00:00",
    )
    .unwrap();
    assert_eq!(evaluated.matched_rule_ids, vec!["first"]);
    assert_eq!(
        evaluated.policy_outcomes[0].outcome,
        RulePolicyOutcomeKind::RateLimitKeyMissing
    );
}

#[test]
fn selected_rule_exposes_only_a_narrow_top_level_action_plan() {
    let mut selected = rule("selected", 10);
    selected.actions = vec![
        ActionInvocation {
            kind: "telegram.send".to_owned(),
            subject_ref: None,
            args: Map::new(),
            on_success: vec![],
            on_error: vec![],
        },
        ActionInvocation {
            kind: "audit.note".to_owned(),
            subject_ref: None,
            args: Map::new(),
            on_success: vec![],
            on_error: vec![],
        },
    ];
    let evaluated = evaluate_policy(
        &event(json!({})),
        &[selected],
        &RateLimitSnapshot::default(),
        "2026-09-05T10:37:30+00:00",
    )
    .unwrap();
    let kinds: Vec<&str> = evaluated.selected_rules[0]
        .actions
        .iter()
        .map(|action| action.kind.as_str())
        .collect();
    assert_eq!(kinds, vec!["telegram.send", "audit.note"]);
}

#[test]
fn matched_rule_variables_render_before_selection() {
    let mut pending = rule("vars", 10);
    pending
        .variables
        .insert("name".to_owned(), json!("{{ event.attrs.name }}"));
    let evaluated = evaluate_policy(
        &event(json!({"name": "Ada"})),
        &[pending],
        &RateLimitSnapshot::default(),
        "2026-09-05T10:37:30+00:00",
    )
    .unwrap();
    assert_eq!(evaluated.matched_rule_ids, vec!["vars"]);
    assert_eq!(
        evaluated.policy_outcomes[0].outcome,
        RulePolicyOutcomeKind::Selected
    );
}

#[test]
fn variable_dependency_render_matches_python_shape() {
    let mut definitions = Map::new();
    definitions.insert("base".into(), json!("{{ event.attrs.user.name }}"));
    definitions.insert("greeting".into(), json!("hello {{ vars.base }}"));
    definitions.insert(
        "structured".into(),
        json!({"id": "{{ event.attrs.user.id }}", "label": "{{ vars.greeting }}"}),
    );
    let rendered = render_rule_variables(
        &definitions,
        &event(json!({"user": {"id": 7, "name": "Ada"}})),
    )
    .unwrap();
    assert_eq!(
        Value::Object(rendered),
        json!({
            "base": "Ada",
            "greeting": "hello Ada",
            "structured": {"id": 7, "label": "hello Ada"}
        })
    );
}

#[test]
fn invalid_variable_graphs_fail_with_python_messages() {
    let mut undefined = rule("undefined", 0);
    undefined
        .variables
        .insert("a".into(), json!("{{ vars.missing }}"));
    assert_eq!(
        undefined.validate_core_slice().unwrap_err(),
        "undefined rule variable: missing"
    );

    let mut cycle = rule("cycle", 0);
    cycle.variables.insert("a".into(), json!("{{ vars.b }}"));
    cycle.variables.insert("b".into(), json!("{{ vars.a }}"));
    assert_eq!(
        cycle.validate_core_slice().unwrap_err(),
        "recursive rule variable: a"
    );

    let mut action_undefined = rule("action-undefined", 0);
    action_undefined.variables.insert("known".into(), json!("value"));
    action_undefined.actions.push(ActionInvocation {
        kind: "fixture.echo".into(),
        subject_ref: None,
        args: json!({"value": "{{ vars.unknown }}"})
            .as_object()
            .cloned()
            .unwrap(),
        on_success: vec![],
        on_error: vec![],
    });
    assert_eq!(
        action_undefined.validate_core_slice().unwrap_err(),
        "undefined rule variable: unknown"
    );
}

#[test]
fn runtime_unresolved_variable_is_fail_closed_like_python() {
    let mut definitions = Map::new();
    definitions.insert(
        "required".into(),
        json!("{{ event.attrs.missing.path }}"),
    );
    assert_eq!(
        render_rule_variables(&definitions, &event(json!({}))).unwrap_err(),
        "rule variable \"required\": unresolved template expression: event.attrs.missing.path"
    );
}

#[test]
fn rule_set_fingerprint_matches_python_fixture() {
    let mut rules = vec![rule("z-last", 1), rule("a-first", 3), rule("b-middle", 1)];
    for candidate in &mut rules {
        candidate.match_spec.kind = "demo.*".into();
    }
    assert_eq!(
        rule_set_fingerprint(&rules).unwrap(),
        "sha256:89518a41d8fbc152f571ec06ee52f3c973f2dc8e8b0b53011f567b06150459a3"
    );
}
