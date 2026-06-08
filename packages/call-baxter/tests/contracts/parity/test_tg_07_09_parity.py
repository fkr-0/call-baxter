from __future__ import annotations

from datetime import datetime, timezone
import time
import types
import sys

import pytest

from call_baxter.config import RuntimeFileConfig
from call_baxter.models import ActionInvocation, EventEnvelope
from call_baxter.runtime import build_runtime
from tests.contracts.fixtures.runtime_factory import build_telegram_runtime


def test_tg_07_parallel_chain_semantics(tmp_path):
    module = types.ModuleType('tests_contract_sleep_plugin')
    exec(
        """
import time
from call_baxter.context import ContextFieldSpec, ContextSpec
from call_baxter.models import ActionDefinition, ActionResult

def register(registry, config=None):
    registry.add_action_type(
        ActionDefinition(
            kind='test.sleep',
            description='Sleep for N milliseconds and return',
            expects=ContextSpec(
                required=[ContextFieldSpec(name='ms', type='integer', description='sleep in ms')],
                optional=[],
            ),
        ),
        executor=_exec_sleep,
    )

def _exec_sleep(action, _runtime):
    ms = int(action.args['ms'])
    time.sleep(ms / 1000.0)
    return ActionResult(ok=True, code='slept', outputs={'ms': ms})
        """,
        module.__dict__,
    )
    sys.modules[module.__name__] = module

    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / '01-parallel.yml').write_text(
        '\n'.join(
            [
                'id: parallel-actions',
                'enabled: true',
                'execution_mode: parallel',
                'match:',
                '  source: system',
                '  kind: system.heartbeat',
                'actions:',
                '  - kind: test.sleep',
                '    args:',
                '      ms: 150',
                '  - kind: test.sleep',
                '    args:',
                '      ms: 150',
            ]
        ),
        encoding='utf-8',
    )
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - tests_contract_sleep_plugin',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')

    started = time.monotonic()
    runtime.publish_event(
        EventEnvelope(
            source='system',
            kind='system.heartbeat',
            occurred_at=datetime.now(timezone.utc),
            attrs={'message': 'tick'},
        )
    )
    elapsed = time.monotonic() - started

    actions = runtime.list_actions(kind='test.sleep')
    assert len(actions) == 2
    assert all(row['status'] == 'ok' for row in actions)
    assert elapsed < 0.28


def test_tg_08_telegram_action_contracts_send_and_callback(tmp_path):
    runtime = build_telegram_runtime(tmp_path, tg_db=tmp_path / 'tg.db')

    send_ref, send_result = runtime.execute_action(
        ActionInvocation(
            kind='telegram.send_message',
            args={'chat_id': 12345, 'text': 'hello'},
        )
    )
    assert send_ref
    assert send_result.ok
    assert send_result.code == 'telegram.send_message'
    assert send_result.outputs['payload']['chat']['id'] == 12345

    cb_ref, cb_result = runtime.execute_action(
        ActionInvocation(
            kind='telegram.answer_callback_query',
            args={'callback_query_id': 'cbq-1', 'text': 'done', 'show_alert': True},
        )
    )
    assert cb_ref
    assert cb_result.ok
    assert cb_result.code == 'telegram.answer_callback_query'
    assert cb_result.outputs['payload']['callback_query_id'] == 'cbq-1'

    with pytest.raises(ValueError, match='missing required field: chat_id'):
        runtime.execute_action(ActionInvocation(kind='telegram.send_message', args={'text': 'bad'}))


def test_tg_09_runtime_introspection_contracts(tmp_path):
    tg_db = tmp_path / 'tg.db'
    config_path = tmp_path / 'config.yml'
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / '01-r.yml').write_text(
        '\n'.join(
            [
                'id: any-telegram',
                'enabled: true',
                'match:',
                '  kind: telegram.*',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: saw telegram',
            ]
        ),
        encoding='utf-8',
    )
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                '      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi',
                f'      projection_database_url: "{tg_db}"',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')

    health = runtime.health()
    assert health.ok
    assert health.plugin_count == 2

    plugins = runtime.list_plugins()
    assert 'call_baxter.plugins.system' in plugins
    assert 'call_baxter.plugins.telegram' in plugins

    rules = runtime.list_rules()
    assert len(rules) == 1
    assert rules[0]['id'] == 'any-telegram'

    event_ctx = runtime.event_context('telegram.message.new')
    assert event_ctx['kind'] == 'telegram.message.new'
    required_fields = {field['name'] for field in event_ctx['yields']['required']}
    assert 'chat_id' in required_fields
    assert 'text' in required_fields

    action_ctx = runtime.action_context('telegram.send_message')
    assert action_ctx['kind'] == 'telegram.send_message'
    action_required = {field['name'] for field in action_ctx['expects']['required']}
    assert {'chat_id', 'text'}.issubset(action_required)
