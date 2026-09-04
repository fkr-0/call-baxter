from pathlib import Path
import json

import pytest

from call_baxter.cli.app import main, run_cli
from call_baxter.client import HttpRuntimeClient, build_client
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


def test_cli_default_and_group_help_are_clean() -> None:
    root = run_cli([])
    group = run_cli(['events'])

    assert root.startswith('usage: cb ')
    assert 'CB_CONFIG_FILE' in root
    assert '${VAR:-default}' in root
    assert 'ValidationError' not in root
    assert '{str,null}' not in root
    assert group.startswith('usage: cb events ')
    assert 'reingest-telegram' in group


def test_remote_client_mode_does_not_require_local_config() -> None:
    client = build_client(None, daemon_url='http://127.0.0.1:8943')
    try:
        assert isinstance(client, HttpRuntimeClient)
    finally:
        client.close()


def test_cli_missing_local_config_is_one_clean_error(capsys) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(['events', 'list'])

    captured = capsys.readouterr()
    assert exc_info.value.code == 2
    assert captured.out == ''
    assert captured.err == 'cb: error: local mode requires --config-file or CB_CONFIG_FILE\n'
    assert 'ValidationError' not in captured.err
    assert 'Traceback' not in captured.err


def test_cli_config_show_prints_effective_config_with_secrets_redacted(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins: []',
                'plugin_config:',
                '  example.plugin:',
                '    api_key: super-secret-key',
                '    nested:',
                '      password: super-secret-password',
                '      username: operator',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )

    parsed = json.loads(run_cli(['--config-file', str(config_path), 'config', 'show']))

    assert parsed['config_path'] == str(config_path.resolve())
    assert parsed['redacted'] is True
    example = parsed['config']['plugin_config']['example.plugin']
    assert example['api_key'] == '<redacted>'
    assert example['nested']['password'] == '<redacted>'
    assert example['nested']['username'] == 'operator'
    assert 'super-secret' not in json.dumps(parsed)


def test_cli_invalid_runtime_config_is_compact_not_pydantic_dump(tmp_path: Path, capsys) -> None:
    config_path = tmp_path / 'bad.yml'
    config_path.write_text(
        'retention:\n  cleanup_interval_seconds: 0\n',
        encoding='utf-8',
    )

    with pytest.raises(SystemExit) as exc_info:
        main(['--config-file', str(config_path), 'health'])

    captured = capsys.readouterr()
    assert exc_info.value.code == 2
    assert 'retention.cleanup_interval_seconds:' in captured.err
    assert 'greater than 0' in captured.err
    assert 'ValidationError' not in captured.err
    assert 'Traceback' not in captured.err


def test_cli_event_publish_accepts_sane_positionals_and_legacy_flags(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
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
    db_path = tmp_path / 'state.db'
    attrs = tmp_path / 'attrs.json'
    attrs.write_text('{"message": "hello"}', encoding='utf-8')
    prefix = ['--config-file', str(config_path), '--database-url', str(db_path)]

    positional = json.loads(
        run_cli([*prefix, 'events', 'publish', 'system.heartbeat', 'manual', str(attrs)])
    )
    legacy = json.loads(
        run_cli(
            [
                *prefix,
                'events',
                'publish',
                '--kind',
                'system.heartbeat',
                '--source',
                'manual',
                '--attrs-file',
                str(attrs),
            ]
        )
    )

    assert positional['event_ref'] == 'evt:1'
    assert legacy['event_ref'] == 'evt:2'
    events = build_runtime(RuntimeFileConfig.load(config_path), database_url=db_path).list_events(
        kind='system.heartbeat'
    )
    assert [event['source'] for event in events] == ['manual', 'manual']


def test_cli_telegram_plugin_namespace_owns_reingest(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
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
            'update_id': 7002,
            'message': {
                'message_id': 18,
                'date': 1710000000,
                'text': 'plugin boundary',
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
            'telegram',
            'reingest',
            first.emitted_refs[0],
        ]
    )

    assert json.loads(output)['ingress_name'] == 'telegram.update'
