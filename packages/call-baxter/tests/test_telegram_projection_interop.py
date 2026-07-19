from datetime import datetime, timezone
import logging
from pathlib import Path
import sys
from types import ModuleType

import pytest

from call_baxter.config import RuntimeFileConfig
from call_baxter.models import ActionInvocation, EventEnvelope
from call_baxter.runtime import build_runtime


def test_telegram_plugin_projection_pipeline_populates_tg_projection_db(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    tg_db = tmp_path / 'tg-projection.db'
    media_dir = tmp_path / 'media'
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
                '      projection_media_storage_mode: file',
                f'      projection_media_base_dir: "{media_dir}"',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )

    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')
    result = runtime.run_ingress(
        'telegram.update',
        {
            'update_id': 9001,
            'callback_query': {
                'id': 'cbq-1',
                'chat_instance': 'ci-1',
                'data': 'approve',
                'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
                'message': {
                    'message_id': 88,
                    'date': 1710000000,
                    'caption': 'diagram',
                    'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                    'from': {'id': 7, 'is_bot': True, 'first_name': 'Bot', 'username': 'opsbot'},
                    'document': {
                        'file_id': 'doc-1',
                        'file_unique_id': 'uniq-doc-1',
                        'file_name': 'diagram.pdf',
                        'mime_type': 'application/pdf',
                        'file_size': 128,
                    },
                },
            },
        },
    )

    assert result.emitted_refs
    assert runtime.list_events(kind='telegram.update.incoming') == []

    from tg_agent_cli.services.callbacks import CallbackQueryService
    from tg_agent_cli.services.media import MediaQueryService
    from tg_agent_cli.services.messages import MessageQueryService
    from tg_agent_cli.store.db import Database

    tgdb = Database(tg_db)
    messages = MessageQueryService(tgdb).list_messages(chat_ref='chat:-1001234567890')
    callbacks = CallbackQueryService(tgdb).list_callbacks()
    media = MediaQueryService(tgdb).list_media(message_ref='msg:-1001234567890/88')

    assert len(messages) == 1
    assert len(callbacks) == 1
    assert len(media) == 1
    assert media[0].download_status == 'downloaded'


def test_telegram_poller_emits_events_from_plugin_api_factory(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                '      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )

    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')
    result = runtime.run_poller('telegram.updates', {'allowed_updates': ['message']})

    assert result.emitted_refs
    events = runtime.list_events(kind='telegram.message.new')
    assert events[0]['attrs']['text'] == 'from-poller'


def test_telegram_poll_schedule_warns_at_startup_without_offset_persistence(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                '      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi',
                f'rules_dir: {rules_dir}',
                'schedules:',
                '  - name: telegram-poll',
                '    poller: telegram.updates',
                '    interval_seconds: 10',
            ]
        ),
        encoding='utf-8',
    )

    caplog.set_level(logging.WARNING, logger='call_baxter.runtime')
    build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')

    warnings = [
        record.message
        for record in caplog.records
        if 'neither an explicit offset nor a projection database' in record.message
    ]
    assert len(warnings) == 1


def test_telegram_plugin_closes_temporary_api_clients(tmp_path: Path) -> None:
    module = ModuleType('tests.tracking_telegram_api')
    instances: list[object] = []

    class TrackingApi:
        def __init__(self) -> None:
            self.close_count = 0
            instances.append(self)

        def close(self) -> None:
            self.close_count += 1

        def get_updates(self, **kwargs: object) -> list[dict[str, object]]:
            return [
                {
                    'update_id': 8101,
                    'message': {
                        'message_id': 201,
                        'date': 1710000000,
                        'text': 'tracked poll',
                        'chat': {'id': -1001, 'type': 'channel'},
                    },
                }
            ]

        def send_message(
            self,
            chat_id: int,
            text: str,
            reply_to_message_id: int | None = None,
            reply_markup: dict | str | None = None,
        ) -> dict[str, object]:
            return {'message_id': 1, 'chat': {'id': chat_id}, 'text': text}

    module.TrackingApi = TrackingApi  # type: ignore[attr-defined]
    sys.modules[module.__name__] = module
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    projection_db = tmp_path / 'tg.db'
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                f'      api_factory: {module.__name__}:TrackingApi',
                f'      projection_database_url: "{projection_db}"',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path),
        database_url=tmp_path / 'cb.db',
    )

    runtime.run_poller('telegram.updates')
    runtime.run_ingress(
        'telegram.update',
        {
            'update_id': 8102,
            'message': {
                'message_id': 202,
                'date': 1710000001,
                'text': 'tracked ingress',
                'chat': {'id': -1001, 'type': 'channel'},
            },
        },
    )
    _, action_result = runtime.execute_action(
        ActionInvocation(
            kind='telegram.send_message',
            args={'chat_id': -1001, 'text': 'tracked action'},
        )
    )

    assert action_result.ok is True
    assert len(instances) == 3
    assert [getattr(instance, 'close_count') for instance in instances] == [1, 1, 1]


def test_cancel_propagation_stops_additional_rule_chains(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / '01-first.yml').write_text(
        '\n'.join(
            [
                'id: first-rule',
                'enabled: true',
                'match:',
                '  source: system',
                '  kind: system.*',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: first',
            ]
        ),
        encoding='utf-8',
    )
    (rules_dir / '02-second.yml').write_text(
        '\n'.join(
            [
                'id: second-rule',
                'enabled: true',
                'match:',
                '  source: system',
                '  kind: system.*',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: second',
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
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')

    result = runtime.publish_event(
        EventEnvelope(
            source='system',
            kind='system.heartbeat',
            occurred_at=datetime.now(timezone.utc),
            attrs={'message': 'tick'},
            cancel_propagation=True,
        )
    )

    assert result.matched_rule_ids == ['first-rule']
    actions = runtime.list_actions(kind='log.write')
    assert len(actions) == 1
    assert actions[0]['args']['message'] == 'first'
