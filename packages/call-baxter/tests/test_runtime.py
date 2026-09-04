from pathlib import Path
import logging

from call_baxter.config import RuntimeFileConfig
from call_baxter.runtime import build_runtime


def test_telegram_ingress_publishes_normalized_events(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - call_baxter.plugins.telegram',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )

    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'state.db')
    result = runtime.run_ingress(
        'telegram.update',
        {
            'update_id': 1,
            'message': {
                'message_id': 99,
                'date': 1710000000,
                'text': 'hello',
                'chat': {'id': 123, 'type': 'private'},
                'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
            },
        },
    )

    assert result.emitted_refs
    stored = runtime.list_events(kind='telegram.message.new')
    assert stored[0]['kind'] == 'telegram.message.new'
    assert stored[0]['attrs']['text'] == 'hello'


def test_telegram_unknown_update_is_logged_and_recorded_for_reingest(tmp_path: Path, caplog) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join([
            'plugins:',
            '  - call_baxter.plugins.telegram',
            f'rules_dir: {rules_dir}',
            'schedules: []',
        ]),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'state.db')
    caplog.set_level(logging.INFO, logger='call_baxter.plugins.telegram')

    result = runtime.run_ingress('telegram.update', {
        'update_id': 7002,
        'chat_member': {'chat': {'id': 123, 'type': 'private'}, 'new_chat_member': {}},
    })

    assert result.emitted_refs == []
    assert result.ingress_ref == 'ing:1'
    assert 'Telegram update produced no Call Baxter events' in caplog.text
    assert 'update_id=7002' in caplog.text
    assert runtime.list_ingress_runs()[0]['ref'] == 'ing:1'


def test_runtime_records_and_reingests_generic_ingress(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.testing.operational_todo_plugin',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )

    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'state.db')
    payload = {'marker_path': str(tmp_path / 'marker.txt'), 'delay_seconds': 0}
    first = runtime.run_ingress('todo.acceptance', payload)
    runs = runtime.list_ingress_runs()

    assert first.emitted_refs
    assert runs[0]['ref'] == 'ing:1'
    assert runs[0]['ingress_name'] == 'todo.acceptance'
    assert runs[0]['payload'] == payload
    assert runs[0]['status'] == 'complete'

    second = runtime.reingest_ingress('ing:1')

    assert second.ingress_name == 'todo.acceptance'
    assert second.emitted_refs
    events = runtime.list_events(kind='todo.acceptance.event')
    assert [event['attrs']['marker_path'] for event in events] == [
        str(tmp_path / 'marker.txt'),
        str(tmp_path / 'marker.txt'),
    ]
