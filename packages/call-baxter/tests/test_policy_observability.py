from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from call_baxter.cli.app import run_cli
from call_baxter.config import RuntimeFileConfig
from call_baxter.daemon.app import create_app
from call_baxter.models import ActionInvocation, RuleSpec
from call_baxter.rules import rule_set_fingerprint
from call_baxter.runtime import build_runtime
from call_baxter.runtime_policy import PolicyReadService
from call_baxter.runtime_rules import POLICY_EVALUATOR_VERSION


def _structured_callback(update_id: int, callback_id: str) -> dict[str, object]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": callback_id,
            "chat_instance": "ci-1",
            "data": "cbx1|c|release-074|approve|agent.release",
            "from": {"id": 42, "is_bot": False, "first_name": "Alice"},
            "message": {
                "message_id": 9002,
                "date": 1710000001,
                "chat": {
                    "id": -1001234567890,
                    "type": "supergroup",
                    "title": "Ops",
                },
            },
        },
    }


def _write_operator_rule(path: Path, *, priority: int = 100) -> None:
    path.write_text(
        f"""
id: operator-confirm
priority: {priority}
conflict_group: callback-operator-response
match:
  source: telegram
  kind: telegram.callback_query.new
  attrs:
    interaction_kind: confirmation
    interaction_action: approve
variables:
  chat: "{{{{ event.attrs.chat_id }}}}"
  correlation: "{{{{ event.attrs.correlation_id }}}}"
rate_limit:
  key_attr: chat_id
  max_count: 2
  window_seconds: 60
actions:
  - kind: telegram.request_confirmation
    args:
      chat_id: "{{{{ vars.chat }}}}"
      text: "Confirm follow-up for {{{{ vars.correlation }}}}"
      correlation_id: "{{{{ vars.correlation }}}}"
      source: agent.release
      default_action: reject
    on_success:
      - kind: log.write
        args:
          message: "confirmation request accepted: {{{{ result.code }}}}"
""".strip()
        + "\n",
        encoding="utf-8",
    )


def _write_runtime(tmp_path: Path) -> tuple[Path, Path, Path]:
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    operator = rules_dir / "operator.yml"
    _write_operator_rule(operator)
    (rules_dir / "fallback.yml").write_text(
        """
id: operator-fallback
priority: 10
conflict_group: callback-operator-response
match:
  source: telegram
  kind: telegram.callback_query.new
  attrs:
    interaction_kind: confirmation
    interaction_action: approve
actions:
  - kind: log.write
    args:
      message: fallback-must-not-fire
""".strip()
        + "\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        "\n".join(
            [
                "plugins:",
                "  - call_baxter.plugins.system",
                "  - module: call_baxter.plugins.telegram",
                "    config:",
                "      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi",
                f"rules_dir: {rules_dir}",
                "schedules: []",
            ]
        ),
        encoding="utf-8",
    )
    return config_path, operator, tmp_path / "state.db"


def test_rule_set_fingerprint_is_canonical_and_invalid_reload_keeps_it(tmp_path: Path) -> None:
    config_path, operator, db_path = _write_runtime(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config_path), db_path)
    _, rules = runtime.state.snapshot()

    before = rule_set_fingerprint(rules)
    assert before == rule_set_fingerprint(list(reversed(rules)))

    left = RuleSpec.model_validate(
        {
            "id": "canonical-dict",
            "match": {"kind": "system.heartbeat"},
            "actions": [{"kind": "log.write", "args": {"beta": 2, "alpha": 1}}],
        }
    )
    right = RuleSpec.model_validate(
        {
            "id": "canonical-dict",
            "match": {"kind": "system.heartbeat"},
            "actions": [{"kind": "log.write", "args": {"alpha": 1, "beta": 2}}],
        }
    )
    assert rule_set_fingerprint([left]) == rule_set_fingerprint([right])

    operator.write_text(
        operator.read_text(encoding="utf-8").replace("priority: 100", 'priority: "bad"'),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid rule set"):
        runtime.reload()

    _, still_active = runtime.state.snapshot()
    assert rule_set_fingerprint(still_active) == before


def test_phase4_event_policy_action_provenance_and_read_only_simulation(tmp_path: Path) -> None:
    config_path, operator, db_path = _write_runtime(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config_path), db_path)
    runtime.db.now = lambda: "2026-08-22T20:50:05+00:00"  # type: ignore[method-assign]

    published = runtime.run_ingress(
        "telegram.update", _structured_callback(41001, "cbq-policy-phase4")
    )
    event_ref = published.emitted_refs[0]
    event = runtime.db.get_event(event_ref)
    assert event is not None
    assert event["rule_set_fingerprint"] == rule_set_fingerprint(runtime.state.snapshot()[1])

    actions = runtime.list_actions()
    assert [action["kind"] for action in actions] == [
        "telegram.request_confirmation",
        "log.write",
    ]
    assert [action["event_ref"] for action in actions] == [event_ref, event_ref]

    policy = PolicyReadService(runtime.db, runtime.state, runtime.rules)
    audit = policy.list_outcomes(event_ref=event_ref, limit=10)
    assert [item["outcome"] for item in audit["items"]] == [
        "selected",
        "conflict_skipped",
    ]
    selected_only = policy.list_outcomes(outcome="selected", limit=1)
    assert [item["outcome"] for item in selected_only["items"]] == ["selected"]
    assert len(selected_only["items"][0]["actions"]) == 1
    assert audit["items"][0]["event"]["rule_set_fingerprint"] == event["rule_set_fingerprint"]
    assert [item["ref"] for item in audit["items"][0]["actions"]] == [
        action["ref"] for action in actions
    ]
    assert audit["semantics"]["selected"] == "policy_admission_only"
    assert audit["semantics"]["action_status"] == "execution_result"

    manual_ref, _ = runtime.execute_action(
        ActionInvocation(kind="log.write", args={"message": "manual audit action"})
    )
    manual = next(action for action in runtime.list_actions() if action["ref"] == manual_ref)
    assert manual["event_ref"] is None
    assert manual["rule_id"] is None
    assert manual["action_chain_ref"] is None
    assert manual["rule_action_index"] is None

    before_actions = runtime.db.table_count("actions")
    before_outcomes = runtime.db.table_count("rule_policy_outcomes")
    before_rate_limits = runtime.db.list_rule_rate_limits()
    first_simulation = policy.simulate_event(event_ref).model_dump()
    second_simulation = policy.simulate_event(event_ref).model_dump()

    assert second_simulation == first_simulation
    assert first_simulation["simulation"] is True
    assert first_simulation["simulation_scope"] == "current_policy"
    assert first_simulation["historical_replay"] is False
    assert first_simulation["provenance_status"] == "known_same"
    assert [item["outcome"] for item in first_simulation["policy_outcomes"]] == [
        "selected",
        "conflict_skipped",
    ]
    assert runtime.db.table_count("actions") == before_actions
    assert runtime.db.table_count("rule_policy_outcomes") == before_outcomes
    assert runtime.db.list_rule_rate_limits() == before_rate_limits

    _write_operator_rule(operator, priority=101)
    runtime.reload()
    changed = policy.simulate_event(event_ref)
    assert changed.provenance_status == "known_changed"
    assert changed.recorded_rule_set_fingerprint == event["rule_set_fingerprint"]
    assert changed.active_rule_set_fingerprint != event["rule_set_fingerprint"]
    assert changed.policy_outcomes[0].details["priority"] == 101

    legacy_ref = runtime.db.record_event(
        source=event["source"],
        kind=event["kind"],
        subject_ref=event["subject_ref"],
        occurred_at=event["occurred_at"],
        attrs=event["attrs"],
        raw_ref=event["raw_ref"],
        trace_id=event["trace_id"],
        cancel_propagation=event["cancel_propagation"],
        received_at=event["received_at"],
    )
    legacy = policy.simulate_event(legacy_ref)
    assert legacy.recorded_rule_set_fingerprint is None
    assert legacy.provenance_status == "legacy_unknown"
    assert legacy.historical_replay is False


def test_policy_daemon_and_cli_are_bounded_read_only_control_plane_surfaces(
    tmp_path: Path,
) -> None:
    config_path, _, db_path = _write_runtime(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config_path), db_path)
    runtime.db.now = lambda: "2026-08-22T20:50:05+00:00"  # type: ignore[method-assign]
    published = runtime.run_ingress(
        "telegram.update", _structured_callback(41002, "cbq-policy-control-plane")
    )
    event_ref = published.emitted_refs[0]

    app = create_app(str(config_path), str(db_path))
    with TestClient(app) as client:
        response = client.get(
            "/v1/policy/outcomes",
            params={"event_ref": event_ref, "rule_id": "operator-confirm", "limit": 10},
        )
        assert response.status_code == 200
        assert len(response.json()["items"]) == 1
        assert response.json()["items"][0]["event_ref"] == event_ref

        rejected_limit = client.get("/v1/policy/outcomes", params={"limit": 501})
        assert rejected_limit.status_code == 422

        simulated = client.post(f"/v1/policy/events/{event_ref}/simulate")
        assert simulated.status_code == 200
        assert simulated.json()["simulation"] is True
        assert simulated.json()["historical_replay"] is False

        replayed = client.post(f"/v1/policy/events/{event_ref}/replay")
        assert replayed.status_code == 200
        assert replayed.json()["historical_replay"] is True
        assert replayed.json()["replay_classification"] == "historical_replay"
        assert replayed.json()["action_replay"] is False

        missing = client.post("/v1/policy/events/evt:missing/simulate")
        assert missing.status_code == 404
        missing_replay = client.post("/v1/policy/events/evt:missing/replay")
        assert missing_replay.status_code == 404

    outcomes_output = run_cli(
        [
            "--config-file",
            str(config_path),
            "--database-url",
            str(db_path),
            "policy",
            "outcomes",
            "--event-ref",
            event_ref,
            "--limit",
            "10",
        ]
    )
    assert event_ref in outcomes_output
    assert "policy_admission_only" in outcomes_output

    simulation_output = run_cli(
        [
            "--config-file",
            str(config_path),
            "--database-url",
            str(db_path),
            "policy",
            "simulate",
            event_ref,
        ]
    )
    assert '"simulation": true' in simulation_output
    assert '"historical_replay": false' in simulation_output

    replay_output = run_cli(
        [
            "--config-file",
            str(config_path),
            "--database-url",
            str(db_path),
            "policy",
            "replay",
            event_ref,
        ]
    )
    assert '"historical_replay": true' in replay_output
    assert '"replay_classification": "historical_replay"' in replay_output
    assert '"action_replay": false' in replay_output


def test_phase5_historical_replay_uses_recorded_inputs_and_exact_rule_action_lineage(
    tmp_path: Path,
) -> None:
    config_path, operator, db_path = _write_runtime(tmp_path)
    (operator.parent / "independent-audit.yml").write_text(
        """
id: operator-independent-audit
priority: 50
match:
  source: telegram
  kind: telegram.callback_query.new
  attrs:
    interaction_kind: confirmation
    interaction_action: approve
actions:
  - kind: log.write
    args:
      message: independent-selected-rule
""".strip()
        + "\n",
        encoding="utf-8",
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), db_path)
    runtime.db.now = lambda: "2026-08-22T20:50:05+00:00"  # type: ignore[method-assign]

    published = runtime.run_ingress(
        "telegram.update", _structured_callback(51001, "cbq-policy-phase5")
    )
    event_ref = published.emitted_refs[0]
    event = runtime.db.get_event(event_ref)
    assert event is not None
    assert event["policy_evaluator_version"] == POLICY_EVALUATOR_VERSION

    actions = runtime.list_actions()
    assert [action["kind"] for action in actions] == [
        "telegram.request_confirmation",
        "log.write",
        "log.write",
    ]
    assert [action["rule_id"] for action in actions] == [
        "operator-confirm",
        "operator-confirm",
        "operator-independent-audit",
    ]
    assert actions[0]["action_chain_ref"] == actions[0]["ref"]
    assert actions[1]["action_chain_ref"] == actions[0]["ref"]
    assert actions[2]["action_chain_ref"] == actions[2]["ref"]
    assert [action["rule_action_index"] for action in actions] == [0, 0, 0]

    policy = PolicyReadService(runtime.db, runtime.state, runtime.rules)
    operator_audit = policy.list_outcomes(
        event_ref=event_ref,
        rule_id="operator-confirm",
        outcome="selected",
        limit=10,
    )["items"][0]
    assert [action["ref"] for action in operator_audit["actions"]] == [
        actions[0]["ref"],
        actions[1]["ref"],
    ]
    independent_audit = policy.list_outcomes(
        event_ref=event_ref,
        rule_id="operator-independent-audit",
        outcome="selected",
        limit=10,
    )["items"][0]
    assert [action["ref"] for action in independent_audit["actions"]] == [actions[2]["ref"]]

    outcomes = runtime.db.list_rule_policy_outcomes(event_ref)
    assert [item["rule_id"] for item in outcomes] == [
        "operator-confirm",
        "operator-independent-audit",
        "operator-fallback",
    ]
    assert outcomes[0]["decision_input"] == {
        "evaluator_version": POLICY_EVALUATOR_VERSION,
        "rate_limit": {
            "key_attr": "chat_id",
            "key_value": "int:-1001234567890",
            "window_start": "2026-08-22T20:50:00+00:00",
            "count_before": 0,
            "limit": 2,
            "window_seconds": 60,
        },
    }

    advanced = runtime.db.try_acquire_rule_rate_limit(
        rule_id="operator-confirm",
        key_value="int:-1001234567890",
        max_count=2,
        window_seconds=60,
        now_iso="2026-08-22T20:50:30+00:00",
    )
    assert advanced.allowed is True
    assert advanced.count_before == 1
    assert advanced.count == 2

    before_actions = runtime.db.table_count("actions")
    before_outcomes = runtime.db.table_count("rule_policy_outcomes")
    before_limits = runtime.db.list_rule_rate_limits()
    replay = policy.replay_event(event_ref)
    assert replay.historical_replay is True
    assert replay.replay_classification == "historical_replay"
    assert replay.outcomes_match is True
    assert replay.recorded_evaluator_version == POLICY_EVALUATOR_VERSION
    assert [item.outcome for item in replay.replayed_policy_outcomes] == [
        "selected",
        "selected",
        "conflict_skipped",
    ]
    assert replay.action_replay is False
    assert runtime.db.table_count("actions") == before_actions
    assert runtime.db.table_count("rule_policy_outcomes") == before_outcomes
    assert runtime.db.list_rule_rate_limits() == before_limits

    current = policy.simulate_event(event_ref)
    assert current.historical_replay is False
    assert current.simulation_scope == "current_policy"
    assert current.policy_outcomes[0].outcome == "rate_limited"
    assert current.recorded_outcomes_match is False

    _write_operator_rule(operator, priority=101)
    runtime.reload()
    changed = policy.replay_event(event_ref)
    assert changed.historical_replay is False
    assert changed.replay_classification == "known_changed"
    assert changed.replayed_policy_outcomes == []

    _write_operator_rule(operator, priority=100)
    runtime.reload()
    runtime.db.execute(
        "UPDATE events SET policy_evaluator_version = ? WHERE ref = ?",
        ("policy-evaluator/999", event_ref),
    )
    unsupported = policy.replay_event(event_ref)
    assert unsupported.historical_replay is False
    assert unsupported.replay_classification == "unsupported_evaluator"
    runtime.db.execute(
        "UPDATE events SET policy_evaluator_version = ? WHERE ref = ?",
        (POLICY_EVALUATOR_VERSION, event_ref),
    )
    runtime.db.execute(
        "UPDATE rule_policy_outcomes SET decision_input_json = NULL "
        "WHERE event_ref = ? AND rule_id = ?",
        (event_ref, "operator-confirm"),
    )
    incomplete = policy.replay_event(event_ref)
    assert incomplete.historical_replay is False
    assert incomplete.replay_classification == "incomplete_evidence"

    legacy_ref = runtime.db.record_event(
        source=event["source"],
        kind=event["kind"],
        subject_ref=event["subject_ref"],
        occurred_at=event["occurred_at"],
        attrs=event["attrs"],
        raw_ref=event["raw_ref"],
        trace_id=event["trace_id"],
        cancel_propagation=event["cancel_propagation"],
        received_at=event["received_at"],
    )
    legacy = policy.replay_event(legacy_ref)
    assert legacy.historical_replay is False
    assert legacy.replay_classification == "legacy_unknown"


def test_exact_rule_action_audit_order_ignores_parallel_insertion_timing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path, operator, db_path = _write_runtime(tmp_path)
    operator.write_text(
        """
id: operator-confirm
priority: 100
conflict_group: callback-operator-response
execution_mode: parallel
match:
  source: telegram
  kind: telegram.callback_query.new
  attrs:
    interaction_kind: confirmation
    interaction_action: approve
actions:
  - kind: telegram.request_confirmation
    args:
      chat_id: -1001234567890
      text: parallel-first
      correlation_id: release-074
      source: agent.release
      default_action: reject
    on_success:
      - kind: log.write
        args:
          message: parallel-first-follow-up
  - kind: log.write
    args:
      message: parallel-second
""".strip()
        + "\n",
        encoding="utf-8",
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), db_path)
    original_execute = runtime.actions.execute

    def delayed_first_chain(action, *args, **kwargs):
        if action.kind == "telegram.request_confirmation":
            time.sleep(0.05)
        return original_execute(action, *args, **kwargs)

    monkeypatch.setattr(runtime.actions, "execute", delayed_first_chain)
    published = runtime.run_ingress(
        "telegram.update", _structured_callback(52001, "cbq-policy-parallel-order")
    )
    event_ref = published.emitted_refs[0]

    insertion_order = runtime.list_actions()
    assert [item["kind"] for item in insertion_order] == [
        "log.write",
        "telegram.request_confirmation",
        "log.write",
    ]

    audit = PolicyReadService(runtime.db, runtime.state, runtime.rules).list_outcomes(
        event_ref=event_ref,
        rule_id="operator-confirm",
        outcome="selected",
        limit=10,
    )["items"][0]["actions"]
    assert [item["kind"] for item in audit] == [
        "telegram.request_confirmation",
        "log.write",
        "log.write",
    ]
    assert [item["rule_action_index"] for item in audit] == [0, 0, 1]
    assert audit[0]["action_chain_ref"] == audit[0]["ref"]
    assert audit[1]["action_chain_ref"] == audit[0]["ref"]
    assert audit[2]["action_chain_ref"] == audit[2]["ref"]
