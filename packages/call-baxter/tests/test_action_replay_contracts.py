from __future__ import annotations

from call_baxter.models import (
    ActionExecutionContract,
    ActionExecutorAuthorizationIdentity,
)
from call_baxter.plugins import (
    caldav,
    docker_watch,
    file_out,
    http_poll,
    mqtt,
    sonic_byte,
    system,
    telegram,
    zrok,
)
from call_baxter.registry import Registry


def _registered_contracts() -> dict[str, ActionExecutionContract]:
    registry = Registry()
    system.register(registry)
    telegram.register(registry, {"api_factory": "call_baxter.testing.fake_telegram:FakeTelegramApi"})
    caldav.register(registry, {})
    docker_watch.register(registry, {})
    file_out.register(registry, {"base_dir": "/tmp/call-baxter-file-out-contract"})
    http_poll.register(registry, {})
    mqtt.register(registry, {})
    sonic_byte.register(registry, {})
    zrok.register(registry, {})
    return registry.action_execution_contracts


def test_builtin_action_replay_contracts_are_explicit_and_fail_closed() -> None:
    contracts = _registered_contracts()

    assert set(contracts) == {
        "caldav.add_event",
        "caldav.add_todo",
        "caldav.complete_todo",
        "docker.restart",
        "file.out",
        "http.request",
        "log.write",
        "mqtt.publish",
        "sonic_byte.inspect",
        "sonic_byte.play",
        "sonic_byte.render",
        "telegram.answer_callback_query",
        "telegram.delete_message",
        "telegram.edit_message_text",
        "telegram.pin_chat_message",
        "telegram.persist_update",
        "telegram.request_confirmation",
        "telegram.request_decision",
        "telegram.send_document",
        "telegram.send_message",
        "telegram.send_photo",
        "telegram.send_progress",
        "telegram.set_message_reaction",
        "telegram.unpin_chat_message",
        "telegram.update_progress",
        "zrok.run",
    }
    assert {contract.version for contract in contracts.values()} == {
        "action-executor-contract/1"
    }
    assert contracts["log.write"].replay_safety == "pure_read_only"
    assert contracts["log.write"].side_effect_scope == "none"
    assert contracts["log.write"].authorization_scope == "selected_rule_policy"
    assert contracts["log.write"].idempotency == "not_required"
    assert contracts["log.write"].retry_safety == "safe"

    assert contracts["telegram.send_message"].replay_safety == "non_idempotent"
    assert contracts["telegram.send_message"].side_effect_scope == "external"
    assert contracts["telegram.send_message"].authorization_scope == "runtime_external"
    assert contracts["telegram.send_message"].idempotency == "unsupported"
    assert contracts["caldav.add_event"].replay_safety == "non_idempotent"
    assert contracts["docker.restart"].replay_safety == "non_idempotent"
    assert contracts["mqtt.publish"].replay_safety == "non_idempotent"
    assert contracts["file.out"].replay_safety == "non_idempotent"
    assert contracts["file.out"].side_effect_scope == "local"
    assert contracts["file.out"].authorization_scope == "runtime_local"
    assert contracts["file.out"].idempotency == "unsupported"
    assert contracts["file.out"].retry_safety == "unsafe"

    # These action kinds vary their side effects based on runtime configuration or
    # invocation details, so their kind-level contract must stay unknown.
    assert contracts["http.request"].replay_safety == "unknown"
    assert contracts["zrok.run"].replay_safety == "unknown"
    assert contracts["sonic_byte.inspect"].replay_safety == "unknown"
    assert contracts["telegram.persist_update"].replay_safety == "unknown"


def test_registry_defaults_unclassified_custom_action_contract_to_unknown() -> None:
    from call_baxter.context import ContextSpec
    from call_baxter.models import ActionDefinition

    registry = Registry()
    registry.add_action_type(
        ActionDefinition(kind="custom.action", description="custom", expects=ContextSpec())
    )

    contract = registry.action_execution_contracts["custom.action"]
    assert contract.version == "action-executor-contract/1"
    assert contract.replay_safety == "unknown"
    assert contract.side_effect_scope == "unknown"
    assert contract.authorization_scope == "unknown"
    assert contract.idempotency == "unknown"
    assert contract.retry_safety == "unknown"


def test_telegram_executor_authorization_identity_uses_bot_id_without_persisting_token() -> None:
    registry = Registry()
    telegram.register(
        registry,
        {"bot_token": "123456789:p7fixture"},
    )

    expected = ActionExecutorAuthorizationIdentity(
        provider="telegram_bot",
        subject="123456789",
    )
    remote_mutations = {
        "telegram.answer_callback_query",
        "telegram.delete_message",
        "telegram.edit_message_text",
        "telegram.pin_chat_message",
        "telegram.request_confirmation",
        "telegram.request_decision",
        "telegram.send_document",
        "telegram.send_message",
        "telegram.send_photo",
        "telegram.send_progress",
        "telegram.set_message_reaction",
        "telegram.unpin_chat_message",
        "telegram.update_progress",
    }
    assert {
        kind
        for kind, identity in registry.action_executor_authorization_identities.items()
        if identity == expected
    } == remote_mutations
    assert "telegram.persist_update" not in registry.action_executor_authorization_identities
    assert "p7fixture" not in repr(
        registry.action_executor_authorization_identities
    )
    assert "telegram.updates" in registry.poller_definitions


def test_telegram_executor_authorization_identity_is_unknown_for_factory_backends() -> None:
    registry = Registry()
    telegram.register(
        registry,
        {
            "bot_token": "123456789:unused",
            "api_factory": "call_baxter.testing.fake_telegram:FakeTelegramApi",
        },
    )

    assert registry.action_executor_authorization_identities == {}


def test_telegram_executor_authorization_identity_is_unknown_for_custom_api_authority() -> None:
    registry = Registry()
    telegram.register(
        registry,
        {
            "bot_token": "123456789:custom",
            "api_base": "https://telegram-proxy.example.invalid",
        },
    )

    assert registry.action_executor_authorization_identities == {}
