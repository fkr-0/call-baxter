from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from call_baxter.cli.app import run_cli
from call_baxter.config import RuntimeFileConfig
from call_baxter.daemon.app import create_app
from call_baxter.models import ActionExecutionContract, ActionInvocation
from call_baxter.plugins import telegram
from call_baxter.registry import Registry
from call_baxter.runtime import build_runtime
from call_baxter.runtime_policy import PolicyReadService
from call_baxter.runtime_state import PreparedRuntimeState
from call_baxter.testing.fake_telegram import FakeTelegramApi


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
    assert legacy_chain["actions"][0]["blockers"] == [
        "action_chain_evidence_mismatch",
        "execution_provenance_missing",
    ]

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


def test_malformed_and_unsupported_provenance_fail_closed_without_breaking_audit(
    tmp_path: Path,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61004)).emitted_refs[0]
    audit = next(
        item
        for item in runtime.list_actions()
        if item["rule_id"] == "operator-independent-audit"
    )

    runtime.db.execute(
        "UPDATE actions SET execution_provenance_json = ? WHERE ref = ?",
        ("{not-json", audit["ref"]),
    )
    malformed = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    malformed_item = next(
        item
        for chain in malformed.chains
        for item in chain.actions
        if item.ref == audit["ref"]
    )
    assert "execution_provenance_invalid_or_unsupported" in malformed_item.blockers

    original = audit["execution_provenance"]
    assert isinstance(original, dict)
    original["version"] = "action-execution-provenance/999"
    runtime.db.execute(
        "UPDATE actions SET execution_provenance_json = ? WHERE ref = ?",
        (json.dumps(original), audit["ref"]),
    )
    unsupported = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    unsupported_item = next(
        item
        for chain in unsupported.chains
        for item in chain.actions
        if item.ref == audit["ref"]
    )
    assert "execution_provenance_invalid_or_unsupported" in unsupported_item.blockers

    original["version"] = "action-execution-provenance/1"
    original["executor_contract"]["version"] = "action-executor-contract/999"
    runtime.db.execute(
        "UPDATE actions SET execution_provenance_json = ? WHERE ref = ?",
        (json.dumps(original), audit["ref"]),
    )
    unsupported_contract = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    unsupported_contract_item = next(
        item
        for chain in unsupported_contract.chains
        for item in chain.actions
        if item.ref == audit["ref"]
    )
    assert (
        "execution_provenance_invalid_or_unsupported"
        in unsupported_contract_item.blockers
    )


def test_action_chain_kind_tamper_fails_closed_even_when_executor_contract_is_unchanged(
    tmp_path: Path,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61005)).emitted_refs[0]
    confirmation = next(
        item
        for item in runtime.list_actions()
        if item["kind"] == "telegram.request_confirmation"
    )

    runtime.db.execute(
        "UPDATE actions SET kind = ? WHERE ref = ?",
        ("telegram.request_decision", confirmation["ref"]),
    )
    result = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    chain = next(
        chain for chain in result.chains if chain.action_chain_ref == confirmation["ref"]
    )
    assert "action_chain_evidence_mismatch" in chain.blockers
    root = chain.actions[0]
    assert root.recorded_executor_contract == root.active_executor_contract
    assert "executor_contract_changed" not in root.blockers


@pytest.mark.parametrize(
    ("sql", "replacement"),
    [
        ("UPDATE actions SET event_ref = ? WHERE ref = ?", None),
        (
            "UPDATE actions SET rule_id = ? WHERE ref = ?",
            "operator-independent-audit",
        ),
        ("UPDATE actions SET action_chain_ref = ? WHERE ref = ?", "self"),
    ],
)
def test_rule_event_and_action_chain_tamper_fail_closed(
    tmp_path: Path,
    sql: str,
    replacement: str | None,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61008)).emitted_refs[0]
    actions = runtime.list_actions()
    root = next(
        item for item in actions if item["kind"] == "telegram.request_confirmation"
    )
    follow_up = next(
        item
        for item in actions
        if item["kind"] == "log.write" and item["rule_id"] == "operator-confirm"
    )
    value = follow_up["ref"] if replacement == "self" else replacement
    runtime.db.execute(
        sql,
        (value, follow_up["ref"]),
    )

    result = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    root_chain = next(
        chain for chain in result.chains if chain.action_chain_ref == root["ref"]
    )

    assert root_chain.eligible is False
    assert "action_chain_evidence_mismatch" in root_chain.blockers


def test_action_args_tamper_and_fully_missing_sibling_chain_fail_closed(
    tmp_path: Path,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    rules_dir = tmp_path / "rules.d"
    (rules_dir / "audit.yml").write_text(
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
  - kind: log.write
    args:
      message: second-independent-action
""".strip()
        + "\n",
        encoding="utf-8",
    )
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61008)).emitted_refs[0]
    audit_actions = [
        item
        for item in runtime.list_actions()
        if item["rule_id"] == "operator-independent-audit"
    ]
    first, second = audit_actions

    runtime.db.execute(
        "UPDATE actions SET args_json = ? WHERE ref = ?",
        (json.dumps({"message": "tampered"}), first["ref"]),
    )
    runtime.db.execute("DELETE FROM actions WHERE ref = ?", (second["ref"],))

    result = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    first_chain = next(
        chain for chain in result.chains if chain.action_chain_ref == first["ref"]
    )
    assert "action_chain_evidence_mismatch" in first_chain.blockers
    assert (
        "selected_rule_action_chain_evidence_missing:operator-independent-audit:1"
        in result.blockers
    )


def test_terminal_result_corruption_is_detected_by_recorded_evidence_fingerprint(
    tmp_path: Path,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61010)).emitted_refs[0]
    audit = next(
        item
        for item in runtime.list_actions()
        if item["rule_id"] == "operator-independent-audit"
    )
    service = PolicyReadService(runtime.db, runtime.state, runtime.rules)

    before = service.action_replay_eligibility(event_ref, limit=10)
    before_chain = next(
        chain for chain in before.chains if chain.action_chain_ref == audit["ref"]
    )
    assert before_chain.eligible is True
    assert runtime.db.action_evidence_fingerprint_status(audit["ref"]) == "valid"

    runtime.db.execute(
        "UPDATE actions SET result_json = ? WHERE ref = ?",
        (
            json.dumps(
                {
                    "ok": True,
                    "code": "forged",
                    "message": "changed-after-execution",
                    "outputs": {"logged": False},
                }
            ),
            audit["ref"],
        ),
    )

    assert runtime.db.action_evidence_fingerprint_status(audit["ref"]) == "mismatch"
    after = service.action_replay_eligibility(event_ref, limit=10)
    after_chain = next(
        chain for chain in after.chains if chain.action_chain_ref == audit["ref"]
    )
    assert after_chain.eligible is False
    assert "action_evidence_fingerprint_mismatch" in after_chain.blockers


def test_action_deleted_between_listing_and_fingerprint_check_fails_closed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61011)).emitted_refs[0]
    audit = next(
        item
        for item in runtime.list_actions()
        if item["rule_id"] == "operator-independent-audit"
    )
    service = PolicyReadService(runtime.db, runtime.state, runtime.rules)
    original_status = runtime.db.action_evidence_fingerprint_status
    deleted = False

    def delete_then_check(ref: str) -> str:
        nonlocal deleted
        if ref == audit["ref"] and not deleted:
            runtime.db.execute("DELETE FROM actions WHERE ref = ?", (ref,))
            deleted = True
        return original_status(ref)

    monkeypatch.setattr(runtime.db, "action_evidence_fingerprint_status", delete_then_check)
    result = service.action_replay_eligibility(event_ref, limit=10)
    stale_chain = next(
        chain for chain in result.chains if chain.action_chain_ref == audit["ref"]
    )

    assert deleted is True
    assert stale_chain.eligible is False
    assert "action_evidence_fingerprint_mismatch" in stale_chain.blockers
    assert result.all_selected_chains_eligible is False


def test_duplicate_top_level_chain_for_same_rule_action_index_fails_closed(
    tmp_path: Path,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61009)).emitted_refs[0]
    original = next(
        item
        for item in runtime.list_actions()
        if item["rule_id"] == "operator-independent-audit"
    )
    duplicate_ref = runtime.db.record_action(
        original["kind"],
        original["subject_ref"],
        original["args"],
        event_ref=event_ref,
        rule_id="operator-independent-audit",
        rule_action_index=original["rule_action_index"],
        execution_provenance=original["execution_provenance"],
    )
    runtime.db.finish_action(
        duplicate_ref,
        original["status"],
        original["result"],
        original["error"],
    )

    result = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)

    duplicate_blocker = (
        "selected_rule_action_chain_evidence_duplicate:operator-independent-audit:0"
    )
    assert result.all_selected_chains_eligible is False
    assert duplicate_blocker in result.blockers
    audit_chains = [
        chain
        for chain in result.chains
        if chain.rule_id == "operator-independent-audit"
    ]
    assert len(audit_chains) == 2
    assert all(chain.eligible is False for chain in audit_chains)
    assert all("action_chain_evidence_mismatch" in chain.blockers for chain in audit_chains)


def test_executor_registry_contract_drift_during_analysis_fails_closed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61006)).emitted_refs[0]
    service = PolicyReadService(runtime.db, runtime.state, runtime.rules)
    original_replay = service.replay_event

    def replay_then_reload(ref: str):
        replay = original_replay(ref)
        registry, rules = runtime.state.snapshot()
        replacement: Registry = copy.copy(registry)
        replacement.action_execution_contracts = dict(registry.action_execution_contracts)
        replacement.action_execution_contracts["log.write"] = ActionExecutionContract()
        prepared = PreparedRuntimeState(
            config=runtime.state.config,
            registry=replacement,
            rule_specs=rules,
            result={},
        )
        runtime.state.commit_reload(prepared)
        return replay

    monkeypatch.setattr(service, "replay_event", replay_then_reload)
    result = service.action_replay_eligibility(event_ref, limit=10)

    assert result.all_selected_chains_eligible is False
    assert "active_executor_registry_changed_during_eligibility_analysis" in result.blockers
    assert "active_runtime_revision_changed_during_eligibility_analysis" in result.blockers


def test_same_contract_reload_with_different_executor_closure_fails_revision_check(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61012)).emitted_refs[0]
    service = PolicyReadService(runtime.db, runtime.state, runtime.rules)
    original_replay = service.replay_event

    def replay_then_equivalent_reload(ref: str):
        replay = original_replay(ref)
        registry, rules = runtime.state.snapshot()
        replacement: Registry = copy.copy(registry)
        replacement.action_executors = dict(registry.action_executors)
        original_executor = registry.action_executors["log.write"]

        def replacement_executor(action):
            return original_executor(action)

        replacement.action_executors["log.write"] = replacement_executor
        prepared = PreparedRuntimeState(
            config=runtime.state.config,
            registry=replacement,
            rule_specs=rules,
            result={},
        )
        runtime.state.commit_reload(prepared)
        return replay

    monkeypatch.setattr(service, "replay_event", replay_then_equivalent_reload)
    result = service.action_replay_eligibility(event_ref, limit=10)

    assert result.all_selected_chains_eligible is False
    assert "active_runtime_revision_changed_during_eligibility_analysis" in result.blockers
    assert "active_executor_registry_changed_during_eligibility_analysis" not in result.blockers


def test_telegram_bot_authorization_identity_is_recorded_validated_and_secret_free(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config, db_path = _runtime_files(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi",
            "      bot_token: 123456789:p7fixture",
        ),
        encoding="utf-8",
    )
    fake_apis: list[FakeTelegramApi] = []

    def fake_build_api(_config):
        api = FakeTelegramApi()
        fake_apis.append(api)
        return api

    monkeypatch.setattr(telegram, "_build_api", fake_build_api)
    runtime = build_runtime(RuntimeFileConfig.load(config), db_path)
    event_ref = runtime.run_ingress("telegram.update", _callback(61007)).emitted_refs[0]
    actions = runtime.list_actions()
    confirmation = next(
        item for item in actions if item["kind"] == "telegram.request_confirmation"
    )
    authorization = confirmation["execution_provenance"]["authorization"]
    assert authorization["executor_authorization_identity"] == {
        "version": "action-executor-authorization-identity/1",
        "provider": "telegram_bot",
        "subject": "123456789",
    }
    assert "p7fixture" not in json.dumps(
        confirmation["execution_provenance"],
        sort_keys=True,
    )
    assert confirmation["execution_provenance"]["idempotency_identity"] is None

    api_builds_before = len(fake_apis)
    writes_before = runtime.db.table_count("actions")
    result = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    assert len(fake_apis) == api_builds_before
    assert runtime.db.table_count("actions") == writes_before
    chain = next(
        chain for chain in result.chains if chain.action_chain_ref == confirmation["ref"]
    )
    root = chain.actions[0]
    assert "executor_authorization_identity_not_recorded" not in root.blockers
    assert root.active_executor_authorization_identity == root.authorization.executor_authorization_identity
    assert "executor_non_idempotent" in root.blockers
    assert "executor_idempotency_unsupported" in root.blockers

    registry, _ = runtime.state.snapshot()
    registry.action_executor_authorization_identities[
        "telegram.request_confirmation"
    ] = type(root.active_executor_authorization_identity)(
        provider="telegram_bot",
        subject="987654321",
    )
    changed = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    changed_root = next(
        item
        for chain in changed.chains
        for item in chain.actions
        if item.ref == confirmation["ref"]
    )
    assert "executor_authorization_identity_changed" in changed_root.blockers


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
