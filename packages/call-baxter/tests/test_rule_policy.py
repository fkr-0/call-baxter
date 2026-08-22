from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from call_baxter.config import RuntimeFileConfig
from call_baxter.models import RateLimitSpec, RuleSpec
from call_baxter.runtime import build_runtime
from call_baxter.runtime_rules import RuleEngine
from call_baxter.store.db import Database


def _structured_callback(update_id: int, callback_id: str) -> dict[str, object]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": callback_id,
            "chat_instance": "ci-1",
            "data": "cbx1|c|release-074|approve|agent.release",
            "from": {
                "id": 42,
                "is_bot": False,
                "first_name": "Alice",
            },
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


def test_rule_policy_fields_are_strict_and_reject_invalid_variable_graphs() -> None:
    with pytest.raises(ValidationError):
        RuleSpec.model_validate(
            {
                "id": "bad-priority",
                "priority": "10",
                "match": {"kind": "system.heartbeat"},
            }
        )
    with pytest.raises(ValidationError):
        RateLimitSpec.model_validate(
            {"key_attr": "chat id", "max_count": 1, "window_seconds": 60}
        )
    with pytest.raises(ValidationError):
        RateLimitSpec.model_validate(
            {
                "key_attr": "chat_id",
                "max_count": 1,
                "window_seconds": 60,
                "unexpected": True,
            }
        )
    with pytest.raises(ValidationError, match="recursive rule variable"):
        RuleSpec.model_validate(
            {
                "id": "cycle",
                "match": {"kind": "system.heartbeat"},
                "variables": {
                    "first": "{{ vars.second }}",
                    "second": "{{ vars.first }}",
                },
            }
        )
    with pytest.raises(ValidationError, match="undefined rule variable"):
        RuleSpec.model_validate(
            {
                "id": "missing",
                "match": {"kind": "system.heartbeat"},
                "variables": {"known": "value"},
                "actions": [
                    {
                        "kind": "log.write",
                        "args": {"message": "{{ vars.unknown }}"},
                    }
                ],
            }
        )


def test_rule_order_is_priority_then_rule_id_independent_of_input_order() -> None:
    rules = [
        RuleSpec.model_validate(
            {"id": "z-low", "priority": 1, "match": {"kind": "system.*"}}
        ),
        RuleSpec.model_validate(
            {"id": "b-high", "priority": 10, "match": {"kind": "system.*"}}
        ),
        RuleSpec.model_validate(
            {"id": "a-high", "priority": 10, "match": {"kind": "system.*"}}
        ),
    ]

    assert [rule.id for rule in RuleEngine.ordered_rules(rules)] == [
        "a-high",
        "b-high",
        "z-low",
    ]
    assert [rule.id for rule in RuleEngine.ordered_rules(list(reversed(rules)))] == [
        "a-high",
        "b-high",
        "z-low",
    ]


def test_database_rate_limit_is_atomic_across_database_instances(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    db = Database(db_path)
    db.init_schema()
    databases = [Database(db_path) for _ in range(8)]

    def acquire(index: int) -> bool:
        decision = databases[index].try_acquire_rule_rate_limit(
            rule_id="operator-confirm",
            key_value="int:-1001234567890",
            max_count=3,
            window_seconds=60,
            now_iso="2026-08-22T20:50:05+00:00",
        )
        return decision.allowed

    with ThreadPoolExecutor(max_workers=8) as pool:
        allowed = list(pool.map(acquire, range(8)))

    assert sum(allowed) == 3
    state = db.list_rule_rate_limits()
    assert state == [
        {
            "rule_id": "operator-confirm",
            "key_value": "int:-1001234567890",
            "window_start": "2026-08-22T20:50:00+00:00",
            "count": 3,
            "updated_at": "2026-08-22T20:50:05+00:00",
        }
    ]


def test_database_rate_limit_resets_at_fixed_utc_window_boundary(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()

    first = db.try_acquire_rule_rate_limit(
        rule_id="operator-confirm",
        key_value="int:7",
        max_count=1,
        window_seconds=60,
        now_iso="2026-08-22T20:50:59.999999+00:00",
    )
    blocked = db.try_acquire_rule_rate_limit(
        rule_id="operator-confirm",
        key_value="int:7",
        max_count=1,
        window_seconds=60,
        now_iso="2026-08-22T20:50:59.999999+00:00",
    )
    next_window = db.try_acquire_rule_rate_limit(
        rule_id="operator-confirm",
        key_value="int:7",
        max_count=1,
        window_seconds=60,
        now_iso="2026-08-22T20:51:00+00:00",
    )

    assert first.allowed is True
    assert blocked.allowed is False
    assert next_window.allowed is True
    assert next_window.window_start == "2026-08-22T20:51:00+00:00"
    assert next_window.count == 1


def test_structured_callback_policy_conflict_variables_and_rate_limit(tmp_path: Path) -> None:
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    (rules_dir / "operator.yml").write_text(
        """
id: operator-confirm
priority: 100
conflict_group: callback-operator-response
match:
  source: telegram
  kind: telegram.callback_query.new
  attrs:
    interaction_kind: confirmation
    interaction_action: approve
variables:
  chat: "{{ event.attrs.chat_id }}"
  correlation: "{{ event.attrs.correlation_id }}"
  source: "{{ event.attrs.interaction_source }}"
  audit:
    callback_ref: "{{ event.attrs.callback_ref }}"
    correlation_id: "{{ vars.correlation }}"
rate_limit:
  key_attr: chat_id
  max_count: 1
  window_seconds: 60
actions:
  - kind: telegram.request_confirmation
    args:
      chat_id: "{{ vars.chat }}"
      text: "Confirm follow-up for {{ vars.correlation }} from {{ vars.audit.callback_ref }}"
      correlation_id: "{{ vars.correlation }}"
      source: "{{ vars.source }}"
      default_action: reject
""".strip()
        + "\n",
        encoding="utf-8",
    )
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
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path), database_url=tmp_path / "state.db"
    )
    runtime.db.now = lambda: "2026-08-22T20:50:05+00:00"  # type: ignore[method-assign]

    first = runtime.run_ingress(
        "telegram.update", _structured_callback(41001, "cbq-policy-1")
    )
    second = runtime.run_ingress(
        "telegram.update", _structured_callback(41002, "cbq-policy-2")
    )

    assert first.matched_rule_ids == ["operator-confirm", "operator-fallback"]
    assert second.matched_rule_ids == ["operator-confirm", "operator-fallback"]
    actions = runtime.list_actions()
    assert [action["kind"] for action in actions] == ["telegram.request_confirmation"]
    assert actions[0]["args"] == {
        "chat_id": -1001234567890,
        "text": "Confirm follow-up for release-074 from cbq:cbq-policy-1",
        "correlation_id": "release-074",
        "source": "agent.release",
        "default_action": "reject",
    }
    outcomes = runtime.db.list_rule_policy_outcomes()
    assert [outcome["outcome"] for outcome in outcomes] == [
        "selected",
        "conflict_skipped",
        "rate_limited",
        "conflict_skipped",
    ]
    assert outcomes[1]["details"] == {
        "conflict_group": "callback-operator-response",
        "winner_rule_id": "operator-confirm",
    }
    assert outcomes[2]["details"]["key_attr"] == "chat_id"
    assert outcomes[2]["details"]["count"] == 1
    assert outcomes[2]["details"]["limit"] == 1
    assert second.action_refs == []


def test_missing_rate_limit_key_fails_closed_without_action(tmp_path: Path) -> None:
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    (rules_dir / "guarded.yml").write_text(
        """
id: guarded
match:
  source: system
  kind: system.heartbeat
rate_limit:
  key_attr: missing_chat
  max_count: 1
  window_seconds: 60
actions:
  - kind: log.write
    args:
      message: should-not-run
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
                f"rules_dir: {rules_dir}",
                "schedules: []",
            ]
        ),
        encoding="utf-8",
    )
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path), database_url=tmp_path / "state.db"
    )

    runtime.run_poller("system.heartbeat", {"message": "tick"})

    assert runtime.list_actions() == []
    assert runtime.db.list_rule_policy_outcomes()[0]["outcome"] == "rate_limit_key_missing"


def test_invalid_rate_limit_key_fails_closed_without_action(tmp_path: Path) -> None:
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    (rules_dir / "guarded.yml").write_text(
        """
id: guarded
match:
  source: system
  kind: system.heartbeat
rate_limit:
  key_attr: routing
  max_count: 1
  window_seconds: 60
actions:
  - kind: log.write
    args:
      message: should-not-run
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
                f"rules_dir: {rules_dir}",
                "schedules: []",
            ]
        ),
        encoding="utf-8",
    )
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path), database_url=tmp_path / "state.db"
    )

    runtime.publish_event(
        runtime.events.state.registry.poller_handlers["system.heartbeat"](
            {"message": "tick"}
        )[0].model_copy(update={"attrs": {"message": "tick", "routing": [1, 2]}})
    )

    assert runtime.list_actions() == []
    outcome = runtime.db.list_rule_policy_outcomes()[0]
    assert outcome["outcome"] == "rate_limit_key_invalid"
    assert outcome["details"] == {"key_attr": "routing", "value_type": "list"}
