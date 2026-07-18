from __future__ import annotations

from call_baxter.models import ActionInvocation, ActionResult
from call_baxter.registry import Registry

from cb_wordpress_plugin.plugin import register


class DummyRuntime:
    pass


def test_plugin_registers_against_core_registry() -> None:
    registry = Registry()
    register(registry, {})

    for kind in {
        'wordpress.create_post',
        'wordpress.upload_media',
        'wordpress.mirror_telegram_message',
        'wordpress.flush_due_media_groups',
        'wordpress.cleanup_orphan_media',
    }:
        assert kind in registry.action_definitions
        assert kind in registry.action_executors


def test_plugin_executor_returns_core_action_result() -> None:
    registry = Registry()
    register(registry, {})

    result = registry.action_executors['wordpress.mirror_telegram_message'](
        ActionInvocation(kind='wordpress.mirror_telegram_message', args={'message': {'message_id': 1, 'text': ''}}),
        DummyRuntime(),
    )

    assert isinstance(result, ActionResult)
    assert result.ok is True
    assert result.code == 'wordpress.skipped'
    assert result.outputs == {'reason': 'empty_message'}
