from pathlib import Path
import json

from call_baxter.cli.app import run_cli
from call_baxter.config import RuntimeFileConfig
from call_baxter.runtime import build_runtime


def test_cli_context_event_show(tmp_path: Path) -> None:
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

    out = run_cli(['--config-file', str(config_path), 'context', 'event', 'show', 'telegram.message.new'])
    assert 'telegram.message.new' in out
    assert 'required' in out


def test_cli_context_event_show_callback_query(tmp_path: Path) -> None:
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

    out = run_cli(['--config-file', str(config_path), 'context', 'event', 'show', 'telegram.callback_query.new'])
    assert 'callback_query_id' in out
    assert 'callback_ref' in out


def test_cli_reingest_telegram_event_uses_stored_raw_update(tmp_path: Path) -> None:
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
    db_path = tmp_path / 'state.db'
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=db_path)
    first = runtime.run_ingress(
        'telegram.update',
        {
            'update_id': 7001,
            'message': {
                'message_id': 17,
                'date': 1710000000,
                'text': 'message to reingest',
                'chat': {'id': 123, 'type': 'private'},
                'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
            },
        },
    )

    output = run_cli(
        [
            '--config-file',
            str(config_path),
            '--database-url',
            str(db_path),
            'events',
            'reingest-telegram',
            first.emitted_refs[0],
        ]
    )

    parsed = json.loads(output)
    assert parsed['ingress_name'] == 'telegram.update'
    assert parsed['emitted_refs']
    events = build_runtime(RuntimeFileConfig.load(config_path), database_url=db_path).list_events(
        kind='telegram.message.new'
    )
    assert [event['attrs']['raw_update']['update_id'] for event in events] == [7001, 7001]


def test_cli_reingests_stored_ingress_run(tmp_path: Path) -> None:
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
    db_path = tmp_path / 'state.db'
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=db_path)
    payload = {'marker_path': str(tmp_path / 'marker.txt'), 'delay_seconds': 0}
    runtime.run_ingress('todo.acceptance', payload)

    output = run_cli(
        [
            '--config-file',
            str(config_path),
            '--database-url',
            str(db_path),
            'ingress',
            'reingest',
            'ing:1',
        ]
    )

    parsed = json.loads(output)
    assert parsed['ingress_name'] == 'todo.acceptance'
    assert parsed['emitted_refs']
    events = build_runtime(RuntimeFileConfig.load(config_path), database_url=db_path).list_events(
        kind='todo.acceptance.event'
    )
    assert [event['attrs']['marker_path'] for event in events] == [
        str(tmp_path / 'marker.txt'),
        str(tmp_path / 'marker.txt'),
    ]
