from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from call_baxter.cli.app import run_cli
from call_baxter.config import RuntimeFileConfig
from call_baxter.daemon.app import create_app
from call_baxter.models import ActionExecutionContract, ActionInvocation
from call_baxter.runtime import build_runtime
from call_baxter.runtime_policy import PolicyReadService


def _callback(update_id: int) -> dict[str, object]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cbq-{update_id}",
            "chat_instance": "ci-eligibility",
            "data": "cbx1|c|release-074|approve|agent.release",
            "from": {"id": 42, "is_bot": False, "first_name": "Alice"},
            "message": {
                "message_id": 9002,
                "date": 1710000001,
                "chat": {"id": -1001234567890, "type": "supergroup", "title": "Ops"},
            },
        },
    }


def _runtime_files(tmp_path: Path) -> tuple[Path, Path]:
    rules = tmp_path / "rules.d"
    rules.mkdir()
    (rules / "confirm.yml").write_text(
        """
id: operator-confirm
priority: 100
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
      text: Confirm replay safety
      correlation_id: release-074
      source: agent.release
      default_action: reject
    on_success:
      - kind: log.write
        args:
          message: confirmation-follow-up
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (rules / "audit.yml").write_text(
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
    config = tmp_path / "config.yml"
    config.write_text(
        "\n".join(
            [
                "plugins:",
                "  - call_baxter.plugins.system",
                "  - module: call_baxter.plugins.telegram",
                "    config:",
                "      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi",
                f"rules_dir: {rules}",
                "schedules: []",
            ]
        ),
        encoding="utf-8",
    )
    return config, tmp_path / "state.db"


def test_action_execution_provenance_and_chain_eligibility_are_fail_closed_and_zero_write(
    tmp_path: Path,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    runtime.db.now = lambda: "2026-08-23T00:05:00+00:00"  # type: ignore[method-assign]
    published = runtime.run_ingress("telegram.update", _callback(61001))
    event_ref = published.emitted_refs[0]

    actions = runtime.list_actions()
    assert [item["kind"] for item in actions] == [
        "telegram.request_confirmation",
        "log.write",
        "log.write",
    ]
    assert all(item["execution_provenance"] is not None for item in actions)
    assert {
        item["execution_provenance"]["version"] for item in actions
    } == {"action-execution-provenance/1"}
    assert all(
        item["execution_provenance"]["authorization"]["event_ref"] == event_ref
        for item in actions
    )
    assert actions[0]["execution_provenance"]["executor_contract"]["replay_safety"] == (
        "non_idempotent"
    )
    assert actions[1]["execution_provenance"]["executor_contract"]["replay_safety"] == (
        "pure_read_only"
    )
    assert all(
        item["execution_provenance"]["idempotency_identity"] is None for item in actions
    )

    manual_ref, _ = runtime.execute_action(
        ActionInvocation(kind="log.write", args={"message": "manual-not-attributed"})
    )
    manual = next(item for item in runtime.list_actions() if item["ref"] == manual_ref)
    assert manual["event_ref"] is None
    assert manual["rule_id"] is None
    assert manual["execution_provenance"] is None

    legacy_ref = runtime.db.record_action(
        "log.write",
        None,
        {"message": "legacy-attributed-without-provenance"},
        event_ref=event_ref,
        rule_id="operator-independent-audit",
        rule_action_index=99,
    )
    runtime.db.finish_action(legacy_ref, "ok", {"ok": True})
    legacy = next(item for item in runtime.list_actions() if item["ref"] == legacy_ref)
    assert legacy["execution_provenance"] is None

    registry, _ = runtime.state.snapshot()
    registry.action_executors["telegram.request_confirmation"] = lambda *_: (_ for _ in ()).throw(
        AssertionError("eligibility analysis must never execute an action")
    )

    before = {
        "actions": runtime.db.table_count("actions"),
        "outcomes": runtime.db.table_count("rule_policy_outcomes"),
        "limits": runtime.db.list_rule_rate_limits(),
    }
    service = PolicyReadService(runtime.db, runtime.state, runtime.rules)
    first = service.action_replay_eligibility(event_ref, limit=10).model_dump()
    second = service.action_replay_eligibility(event_ref, limit=10).model_dump()
    assert second == first
    assert first["action_replay"] is False
    assert first["historical_policy_replay"] is True
    assert first["policy_replay_classification"] == "historical_replay"
    assert first["selected_chain_count"] == 3
    assert first["eligible_chain_count"] == 1
    assert first["all_selected_chains_eligible"] is False
    assert first["truncated"] is False

    by_ref = {chain["action_chain_ref"]: chain for chain in first["chains"]}
    confirm = by_ref[actions[0]["action_chain_ref"]]
    assert confirm["eligible"] is False
    assert [item["kind"] for item in confirm["actions"]] == [
        "telegram.request_confirmation",
        "log.write",
    ]
    assert "executor_non_idempotent" in confirm["actions"][0]["blockers"]
    assert "executor_authorization_identity_not_recorded" in confirm["actions"][0]["blockers"]

    audit = by_ref[actions[2]["action_chain_ref"]]
    assert audit["eligible"] is True
    assert audit["blockers"] == []
    assert audit["actions"][0]["eligible"] is True

    legacy_chain = by_ref[legacy_ref]
    assert legacy_chain["eligible"] is False
    assert legacy_chain["actions"][0]["blockers"] == ["execution_provenance_missing"]

    assert runtime.db.table_count("actions") == before["actions"]
    assert runtime.db.table_count("rule_policy_outcomes") == before["outcomes"]
    assert runtime.db.list_rule_rate_limits() == before["limits"]

    bounded = service.action_replay_eligibility(event_ref, limit=2)
    assert bounded.truncated is True
    assert sum(len(chain.actions) for chain in bounded.chains) <= 2
    assert bounded.all_selected_chains_eligible is False
    assert "bounded_action_evidence_incomplete" in bounded.blockers


def test_unknown_or_changed_executor_contract_fails_closed(tmp_path: Path) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    published = runtime.run_ingress("telegram.update", _callback(61002))
    event_ref = published.emitted_refs[0]
    registry, _ = runtime.state.snapshot()
    registry.action_execution_contracts["log.write"] = ActionExecutionContract()

    result = PolicyReadService(runtime.db, runtime.state, runtime.rules).action_replay_eligibility(
        event_ref,
        limit=10,
    )
    audit_chain = next(
        chain for chain in result.chains if chain.rule_id == "operator-independent-audit"
    )
    assert audit_chain.eligible is False
    assert "executor_contract_changed" in audit_chain.actions[0].blockers
    assert "executor_replay_safety_unknown" in audit_chain.actions[0].blockers


def test_action_replay_eligibility_daemon_client_cli_is_authenticated_and_bounded(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61003)).emitted_refs[0]

    monkeypatch.setenv("CALL_BAXTER_API_KEY", "phase6-secret")
    app = create_app(str(config), str(db_path))
    with TestClient(app) as client:
        denied = client.get(f"/v1/policy/events/{event_ref}/action-replay-eligibility")
        assert denied.status_code == 401
        response = client.get(
            f"/v1/policy/events/{event_ref}/action-replay-eligibility",
            params={"limit": 10},
            headers={"Authorization": "Bearer phase6-secret"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["action_replay"] is False
        assert body["eligible_chain_count"] == 1
        too_large = client.get(
            f"/v1/policy/events/{event_ref}/action-replay-eligibility",
            params={"limit": 501},
            headers={"Authorization": "Bearer phase6-secret"},
        )
        assert too_large.status_code == 422

    monkeypatch.delenv("CALL_BAXTER_API_KEY")
    output = run_cli(
        [
            "--config-file",
            str(config),
            "--database-url",
            str(db_path),
            "policy",
            "replay-eligibility",
            event_ref,
            "--limit",
            "10",
        ]
    )
    parsed = json.loads(output)
    assert parsed["action_replay"] is False
    assert parsed["eligible_chain_count"] == 1
