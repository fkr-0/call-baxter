from __future__ import annotations

from datetime import datetime, timezone
import types
import sys

import pytest

from call_baxter.config import RuntimeFileConfig
from call_baxter.models import EventEnvelope
from call_baxter.runtime import build_runtime
from tests.contracts.fixtures.runtime_factory import build_telegram_runtime


def test_tg_04_rule_matching_exact_wildcard_source_and_attrs(tmp_path):
    tg_db = tmp_path / 'tg.db'
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / '01-exact.yml').write_text(
        '\n'.join(
            [
                'id: exact-message',
                'enabled: true',
                'match:',
                '  source: telegram',
                '  kind: telegram.message.new',
                '  attrs:',
                '    has_media: false',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: exact',
            ]
        ),
        encoding='utf-8',
    )
    (rules_dir / '02-wildcard.yml').write_text(
        '\n'.join(
            [
                'id: wildcard-telegram',
                'enabled: true',
                'match:',
                '  source: telegram',
                '  kind: telegram.*',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: wildcard',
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

    runtime.run_ingress(
        'telegram.update',
        {
            'update_id': 1001,
            'message': {
                'message_id': 99,
                'date': 1710000000,
                'text': 'hello',
                'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice'},
            },
        },
    )

    actions = runtime.list_actions(kind='log.write')
    assert len(actions) == 2
    assert actions[0]['args']['message'] == 'exact'
    assert actions[1]['args']['message'] == 'wildcard'


def test_tg_05_schema_validation_rejects_invalid_event_and_action_payloads(tmp_path):
    runtime = build_telegram_runtime(tmp_path, tg_db=tmp_path / 'tg.db')

    with pytest.raises(ValueError, match='missing required field: chat_id'):
        runtime.publish_event(
            EventEnvelope(
                source='telegram',
                kind='telegram.message.new',
                occurred_at=datetime.now(timezone.utc),
                attrs={
                    'message_id': 1,
                    'message_ref': 'msg:1/1',
                    'text': 'hello',
                    'has_media': False,
                    'media_kinds': [],
                    'raw_update': {},
                },
            )
        )

    with pytest.raises(ValueError, match='invalid type for field chat_id: expected integer'):
        runtime.execute_action(
            types.SimpleNamespace(
                kind='telegram.send_message',
                subject_ref=None,
                args={'chat_id': 'not-an-int', 'text': 'hello'},
                on_success=[],
                on_error=[],
            )
        )


def test_tg_06_sequential_error_semantics_with_followups(tmp_path):
    module = types.ModuleType('tests_contract_fail_plugin')

    exec(
        """
from call_baxter.context import ContextFieldSpec, ContextSpec
from call_baxter.models import ActionDefinition, ActionResult

def register(registry, config=None):
    registry.add_action_type(
        ActionDefinition(
            kind='test.fail',
            description='Always fail for contract tests',
            expects=ContextSpec(
                required=[ContextFieldSpec(name='reason', type='string', description='reason')],
                optional=[],
            ),
        ),
        executor=_exec_fail,
    )

def _exec_fail(action, _runtime):
    return ActionResult(ok=False, code='forced-failure', message=action.args['reason'], outputs={})
        """,
        module.__dict__,
    )
    sys.modules[module.__name__] = module

    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / '01-seq.yml').write_text(
        '\n'.join(
            [
                'id: seq-followup',
                'enabled: true',
                'match:',
                '  source: system',
                '  kind: system.heartbeat',
                'actions:',
                '  - kind: test.fail',
                '    args:',
                '      reason: boom',
                '    on_error:',
                '      - kind: log.write',
                '        args:',
                '          message: handled-error',
                '  - kind: log.write',
                '    args:',
                '      message: continues-after-failure',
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
                '  - tests_contract_fail_plugin',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')

    runtime.publish_event(
        EventEnvelope(
            source='system',
            kind='system.heartbeat',
            occurred_at=datetime.now(timezone.utc),
            attrs={'message': 'tick'},
        )
    )

    actions = runtime.list_actions()
    assert [row['kind'] for row in actions] == ['test.fail', 'log.write', 'log.write']
    assert actions[0]['status'] == 'error'
    assert actions[1]['args']['message'] == 'handled-error'
    assert actions[2]['args']['message'] == 'continues-after-failure'
