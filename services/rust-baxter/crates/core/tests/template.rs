use rust_baxter_core::{ActionInvocation, ActionResult, EventEnvelope, render_action_invocation};
use serde_json::{Map, json};

fn event() -> EventEnvelope {
    EventEnvelope {
        source: "fixture-source".into(),
        kind: "demo.event.created".into(),
        subject_ref: Some("subject-42".into()),
        occurred_at: "2026-09-05T08:00:00Z".into(),
        attrs: json!({"seed": "seed-1"}).as_object().cloned().unwrap(),
        raw_ref: None,
        trace_id: None,
        cancel_propagation: false,
    }
}

fn followup() -> ActionInvocation {
    ActionInvocation {
        kind: "follow.success".into(),
        subject_ref: Some("literal-{{ result.outputs.token }}".into()),
        args: json!({
            "branch": "success",
            "code": "{{ result.code }}",
            "event_seed": "{{ event.attrs.seed }}",
            "message": "parent={{ result.message }}",
            "missing_exact": "{{ result.outputs.missing }}",
            "nested": "{{ result.outputs.nested.value }}",
            "token": "{{ result.outputs.token }}",
            "variable": "{{ vars.label }}"
        })
        .as_object()
        .cloned()
        .unwrap(),
        on_success: vec![],
        on_error: vec![],
    }
}

#[test]
fn followup_args_render_against_parent_but_subject_ref_remains_literal() {
    let result = ActionResult {
        ok: true,
        code: "done".into(),
        message: Some("worked".into()),
        outputs: json!({"token": "SUCCESS", "nested": {"value": 7}})
            .as_object()
            .cloned()
            .unwrap(),
    };
    let variables = Map::from_iter([("label".into(), json!("fixture-label"))]);
    let rendered = render_action_invocation(&followup(), &event(), Some(&result), Some(&variables))
        .unwrap();
    assert_eq!(
        serde_json::Value::Object(rendered.args),
        json!({
            "branch": "success",
            "code": "done",
            "event_seed": "seed-1",
            "message": "parent=worked",
            "missing_exact": null,
            "nested": 7,
            "token": "SUCCESS",
            "variable": "fixture-label"
        })
    );
    assert_eq!(
        rendered.subject_ref.as_deref(),
        Some("literal-{{ result.outputs.token }}")
    );
}

#[test]
fn outer_whitespace_does_not_turn_interpolation_into_exact_expression() {
    let mut action = followup();
    action.args = json!({"value": " {{ result.code }} "})
        .as_object()
        .cloned()
        .unwrap();
    let result = ActionResult {
        ok: true,
        code: "done".into(),
        message: None,
        outputs: Map::new(),
    };
    let rendered = render_action_invocation(&action, &event(), Some(&result), None).unwrap();
    assert_eq!(rendered.args["value"], json!(" done "));
}
