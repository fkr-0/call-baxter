from pathlib import Path

from call_baxter.cli.app import run_cli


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
